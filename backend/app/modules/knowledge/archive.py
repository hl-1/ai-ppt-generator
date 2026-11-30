"""Bounded outbox consumption and resumable, owner-scoped history registration."""

import asyncio
import hashlib
import uuid
from datetime import UTC, datetime

from sqlalchemy import func, or_, select

from app.infrastructure.database.session import async_session_factory
from app.infrastructure.storage import get_storage
from app.modules.auth.models import User
from app.modules.documents.models import DocumentFile
from app.modules.knowledge.capture import (
    capture_file,
    capture_ppt,
    capture_source,
    digest,
    snapshot_order,
)
from app.modules.knowledge.models import (
    KnowledgeBackfill,
    KnowledgeIngestEvent,
    KnowledgeItem,
    KnowledgeJob,
    KnowledgeMembership,
    KnowledgeRendition,
    KnowledgeSource,
    KnowledgeSpace,
    KnowledgeVersion,
)
from app.modules.knowledge.parsers import FORMATS
from app.modules.projects.models import Project, ProjectSource

SYSTEM_SPACES = {
    "inputs": ("项目资料", "业务上传和项目输入材料自动归档"),
    "outputs": ("生成成果", "正式文档、编辑版本和 PPT 定稿文字自动归档"),
}


async def ensure_spaces(session, user_id):
    from sqlalchemy.dialects.postgresql import insert

    for key, (name, description) in SYSTEM_SPACES.items():
        await session.execute(
            insert(KnowledgeSpace)
            .values(
                id=uuid.uuid4(),
                user_id=user_id,
                system_key=key,
                name=name,
                description=description,
            )
            .on_conflict_do_nothing(index_elements=["user_id", "system_key"])
        )
    return {
        row.system_key: row
        for row in await session.scalars(
            select(KnowledgeSpace).where(
                KnowledgeSpace.user_id == user_id, KnowledgeSpace.system_key.is_not(None)
            )
        )
    }


def content_identity(payload):
    source = payload.get("source", {})
    if "pages" in source:
        return digest(
            {
                "title": payload["title"],
                "pages": source["pages"],
                "expected_pages": source.get("expected_pages", len(source["pages"])),
                "lineage": [
                    {k: v for k, v in ref.items() if k != "version_id"}
                    for ref in source.get("lineage", [])
                ],
            }
        )
    if "sections" in source:
        return digest({"sections": source["sections"]})
    return digest(source)


async def resolve_lineage(session, user_id, references):
    resolved = []
    for ref in references:
        if ref["kind"] == "knowledge_version":
            version = await session.get(KnowledgeVersion, uuid.UUID(ref["version_id"]))
            item = await session.get(KnowledgeItem, version.item_id) if version else None
            if item and item.user_id == user_id:
                resolved.append(ref)
            continue
        if "event_id" in ref:
            event = (
                await session.get(KnowledgeIngestEvent, uuid.UUID(ref["event_id"]))
                if ref["event_id"]
                else None
            )
            resolved.append(
                {**ref, "version_id": str(event.version_id) if event and event.version_id else None}
            )
            continue
        statement = (
            select(KnowledgeIngestEvent)
            .join(KnowledgeSource)
            .where(KnowledgeSource.user_id == user_id)
        )
        if ref["kind"] == "file":
            statement = statement.where(
                KnowledgeIngestEvent.payload["file_id"].astext == ref["key"]
            )
        else:
            statement = statement.where(
                KnowledgeSource.kind == ref["kind"], KnowledgeSource.key == ref["key"]
            )
        event = await session.scalar(
            statement.order_by(
                KnowledgeIngestEvent.created_at.desc(), KnowledgeIngestEvent.sequence.desc()
            ).limit(1)
        )
        resolved.append(
            {
                **ref,
                "event_id": str(event.id) if event else None,
                "version_id": str(event.version_id) if event and event.version_id else None,
            }
        )
    return resolved


async def materialize_event(session, event):
    binding = await session.get(KnowledgeSource, event.source_id)
    # Same lock as manual imports, preventing races between upload/import/outbox.
    await session.get(User, binding.user_id, with_for_update=True)
    await session.refresh(binding, with_for_update=True)
    item = await session.get(KnowledgeItem, binding.item_id) if binding.item_id else None
    if binding.suppressed or (item and item.deleted_at):
        event.status = "suppressed"
        return None
    pending = await session.scalar(
        select(func.count())
        .select_from(KnowledgeJob)
        .where(
            KnowledgeJob.user_id == binding.user_id,
            KnowledgeJob.status.in_(["queued", "parsing", "indexing"]),
        )
    )
    if pending >= 100:
        return None  # backpressure leaves the persistent event pending, never loses the original
    payload = event.payload
    source = dict(payload.get("source", {}))
    origin = {
        **payload["origin"],
        "retention": "managed",
        "automatic": True,
        "source_kind": binding.kind,
        "source_key": binding.key,
    }
    source["origin"] = origin
    source["captured_at"] = event.created_at.isoformat()
    source["capture_sequence"] = event.sequence
    processed = await session.scalar(
        select(KnowledgeIngestEvent)
        .where(
            KnowledgeIngestEvent.source_id == binding.id,
            KnowledgeIngestEvent.status == "completed",
        )
        .order_by(
            KnowledgeIngestEvent.payload["source"]["business_version"]
            .as_integer()
            .desc()
            .nulls_last(),
            KnowledgeIngestEvent.sequence.desc(),
        )
        .limit(1)
    )
    source["historical_only"] = bool(
        processed
        and snapshot_order(source)
        < snapshot_order(
            processed.payload.get("source", {}),
            processed.created_at.isoformat(),
            processed.sequence,
        )
    )
    source["lineage"] = await resolve_lineage(session, binding.user_id, source.get("lineage", []))
    if payload.get("storage_key"):
        source["storage_key"] = payload["storage_key"]
    source["filename"] = payload["title"]
    file_id = uuid.UUID(payload["file_id"]) if payload.get("file_id") else None
    if file_id:
        raw = await asyncio.to_thread(get_storage().load, payload["storage_key"])
        content_hash = hashlib.sha256(raw).hexdigest()
    else:
        content_hash = content_identity(payload)
    if not item:
        origin_key = (
            "root_id"
            if binding.kind == "file"
            else "source_id"
            if binding.kind == "project_source"
            else None
        )
        if origin_key:
            item = await session.scalar(
                select(KnowledgeItem)
                .where(
                    KnowledgeItem.user_id == binding.user_id,
                    KnowledgeItem.origin[origin_key].astext == origin[origin_key],
                    KnowledgeItem.origin["retention"].astext == "managed",
                )
                .order_by(KnowledgeItem.deleted_at.is_not(None), KnowledgeItem.created_at.desc())
                .limit(1)
            )
            if item and item.deleted_at:
                binding.item_id, binding.suppressed, event.status = item.id, True, "suppressed"
                return None
        if not item:
            item = KnowledgeItem(
                id=uuid.uuid4(),
                user_id=binding.user_id,
                title=payload["title"][:240],
                format=payload["format"],
                origin=origin,
                tags=[],
            )
            session.add(item)
            await session.flush()
        binding.item_id = item.id
    latest = (
        await session.get(KnowledgeVersion, item.latest_version_id)
        if item.latest_version_id
        else None
    )
    # Repeated bytes keep one content version. A later revert creates a new version.
    same_snapshot = (
        latest
        and ("pages" in source or "sections" in source)
        and content_identity(payload)
        == content_identity(
            {
                "title": latest.source.get("filename", item.title),
                "source": latest.source,
            }
        )
    )
    same_basis = not file_id or (
        latest and latest.source.get("lineage", []) == source.get("lineage", [])
    )
    if latest and ((latest.content_hash == content_hash and same_basis) or same_snapshot):
        version = latest
    else:
        number = (
            await session.scalar(
                select(func.max(KnowledgeVersion.version)).where(
                    KnowledgeVersion.item_id == item.id
                )
            )
            or 0
        ) + 1
        version = KnowledgeVersion(
            id=uuid.uuid4(),
            item_id=item.id,
            version=number,
            file_id=file_id,
            content_hash=content_hash,
            source=source,
        )
        session.add(version)
        if not source["historical_only"] and (
            not latest
            or snapshot_order(source)
            >= snapshot_order(latest.source, latest.created_at.isoformat())
        ):
            item.latest_version_id = version.id
        await session.flush()
    if (
        item.latest_version_id == version.id
        and item.origin.get("automatic")
        and not item.origin.get("custom_title")
    ):
        item.title = payload["title"][:240]
    if item.latest_version_id == version.id:
        item.origin = {**item.origin, **origin}
    spaces = await ensure_spaces(session, binding.user_id)
    space = spaces[payload["category"]]
    if str(space.id) not in binding.removed_spaces and not await session.get(
        KnowledgeMembership, (space.id, item.id)
    ):
        session.add(KnowledgeMembership(space_id=space.id, item_id=item.id))
    assets = list(payload.get("assets", []))
    if payload.get("storage_key") and not version.file_id and not version.source.get("storage_key"):
        assets.append(
            {
                "storage_key": payload["storage_key"],
                "filename": payload["title"],
                "details": {"kind": "original"},
            }
        )
    for asset in assets:
        from sqlalchemy.dialects.postgresql import insert

        await session.execute(
            insert(KnowledgeRendition)
            .values(
                id=uuid.uuid4(),
                version_id=version.id,
                storage_key=asset["storage_key"],
                filename=asset["filename"][:255],
                details=asset.get("details", {}),
            )
            .on_conflict_do_nothing(index_elements=["version_id", "storage_key"])
        )
    job = await session.scalar(
        select(KnowledgeJob)
        .where(KnowledgeJob.version_id == version.id)
        .order_by(KnowledgeJob.created_at)
        .limit(1)
    )
    if not job:
        job = KnowledgeJob(
            id=uuid.uuid4(),
            user_id=binding.user_id,
            request_key=event.id,
            request_hash=content_hash,
            item_id=item.id,
            version_id=version.id,
        )
        # Structured snapshots can be indexed independently of their container format.
        if payload["format"] not in FORMATS and not ("sections" in source or "pages" in source):
            job.status = "archived"
            job.error = "原件已归档，该格式暂不支持内容索引"
        session.add(job)
    event.status, event.version_id, event.error = "completed", version.id, ""
    return job.id


async def drain_events(*, user_id=None, limit=24):
    async with async_session_factory() as session:
        statement = (
            select(KnowledgeIngestEvent.id)
            .join(KnowledgeSource)
            .where(
                or_(
                    KnowledgeIngestEvent.status == "pending",
                    (KnowledgeIngestEvent.status == "failed") & (KnowledgeIngestEvent.attempts < 3),
                ),
            )
        )
        if user_id:
            statement = statement.where(KnowledgeSource.user_id == user_id)
        ids = list(
            await session.scalars(
                statement.order_by(
                    KnowledgeIngestEvent.created_at, KnowledgeIngestEvent.sequence
                ).limit(limit)
            )
        )
    jobs = []
    for identifier in ids:
        async with async_session_factory() as session:
            event = await session.scalar(
                select(KnowledgeIngestEvent)
                .where(
                    KnowledgeIngestEvent.id == identifier,
                    KnowledgeIngestEvent.status.in_(["pending", "failed"]),
                )
                .with_for_update(skip_locked=True)
            )
            if not event:
                continue
            try:
                async with session.begin_nested():
                    job_id = await materialize_event(session, event)
                event.attempts += 1
                if job_id:
                    jobs.append(job_id)
            except Exception as error:
                event.status, event.error = (
                    "failed",
                    f"归档处理失败（{type(error).__name__}），可重试",
                )
                event.attempts += 1
            await session.commit()
    return jobs


async def start_backfill(session, user_id):
    await session.get(User, user_id, with_for_update=True)
    row = await session.scalar(
        select(KnowledgeBackfill).where(KnowledgeBackfill.user_id == user_id)
    )
    if not row:
        row = KnowledgeBackfill(user_id=user_id)
        session.add(row)
    elif row.status == "completed":
        row.status, row.cursors, row.counts = "pending", {}, {}
    elif row.status == "failed":
        row.status = "pending"
        row.cursors = {k: v for k, v in row.cursors.items() if k != "error"}
    await ensure_spaces(session, user_id)
    await session.commit()
    return row


async def backfill_batch(*, user_id=None, limit=24):
    async with async_session_factory() as session:
        statement = select(KnowledgeBackfill).where(
            KnowledgeBackfill.status.in_(["pending", "running"])
        )
        if user_id:
            statement = statement.where(KnowledgeBackfill.user_id == user_id)
        rows = list(await session.scalars(statement.limit(4).with_for_update(skip_locked=True)))
        for backfill in rows:
            cursors, counts = dict(backfill.cursors), dict(backfill.counts)
            remaining = limit
            failed = False
            for kind, model in (
                ("files", DocumentFile),
                ("sources", ProjectSource),
                ("projects", Project),
            ):
                if cursors.get(kind) == "done":
                    continue
                statement = select(model.__table__)
                if model is ProjectSource:
                    statement = statement.join(Project).where(Project.user_id == backfill.user_id)
                else:
                    statement = statement.where(model.user_id == backfill.user_id)
                if cursors.get(kind):
                    statement = statement.where(model.id > uuid.UUID(cursors[kind]))
                values = list(
                    (
                        await session.execute(statement.order_by(model.id).limit(remaining))
                    ).mappings()
                )
                for value in values:

                    def register(sync_session, model=model, value=value):
                        connection = sync_session.connection()
                        if model is DocumentFile:
                            capture_file(connection, value)
                        elif model is ProjectSource:
                            capture_source(connection, value)
                        else:
                            capture_ppt(connection, value["id"])

                    try:
                        async with session.begin_nested():
                            await session.run_sync(register)
                    except Exception as error:
                        cursors["error"] = f"历史扫描中断（{type(error).__name__}），可重试继续"
                        failed = True
                        break
                    counts[kind] = counts.get(kind, 0) + 1
                    cursors[kind] = str(value["id"])
                if failed:
                    break
                if len(values) < remaining:
                    cursors[kind] = "done"
                remaining -= len(values)
                if remaining <= 0:
                    break
            backfill.cursors, backfill.counts = cursors, counts
            backfill.status = (
                "failed"
                if failed
                else (
                    "completed"
                    if all(cursors.get(k) == "done" for k in ("files", "sources", "projects"))
                    else "running"
                )
            )
            backfill.updated_at = datetime.now(UTC)
        await session.commit()


async def retains_blob(session, key):
    # Both pending registrations and published versions retain the original, without copying blobs.
    return bool(
        await session.scalar(
            select(KnowledgeIngestEvent.id)
            .where(
                KnowledgeIngestEvent.payload["storage_key"].astext == key,
            )
            .limit(1)
        )
        or await session.scalar(
            select(KnowledgeVersion.id)
            .where(
                KnowledgeVersion.source["storage_key"].astext == key,
            )
            .limit(1)
        )
    )
