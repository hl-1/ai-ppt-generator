import asyncio
import hashlib
import json
import uuid
from datetime import UTC, datetime

from fastapi import HTTPException
from sqlalchemy import delete, func, or_, select

from app.infrastructure.storage import get_storage
from app.modules.documents.models import DocumentFile
from app.modules.documents.storage import file_key
from app.modules.knowledge.models import (
    KnowledgeChunk,
    KnowledgeIngestEvent,
    KnowledgeItem,
    KnowledgeJob,
    KnowledgeMembership,
    KnowledgeParse,
    KnowledgeSearchIndex,
    KnowledgeSource,
    KnowledgeSpace,
    KnowledgeVersion,
)
from app.modules.knowledge.parsers import FORMATS
from app.modules.knowledge.retrieval import score, terms
from app.modules.knowledge.schemas import Scope
from app.modules.projects.models import Project, ProjectSource


def fingerprint(value):
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode()
    ).hexdigest()


async def owned(session, model, identifier, user_id):
    row = await session.get(model, identifier)
    if row is None or row.user_id != user_id or getattr(row, "deleted_at", None):
        raise HTTPException(404, "资料或知识库不存在")
    return row


async def own_space(session, identifier, user_id):
    return await owned(session, KnowledgeSpace, identifier, user_id)


async def valid_origin(session, item, version=None):
    origin = (version.source.get("origin") if version else None) or item.origin or {}
    if origin.get("retention") != "linked":
        return True
    if origin.get("source_id"):
        return bool(
            await session.scalar(
                select(ProjectSource.id)
                .join(Project)
                .where(
                    ProjectSource.id == uuid.UUID(origin["source_id"]),
                    Project.user_id == item.user_id,
                )
            )
        )
    if origin.get("file_id"):
        return bool(
            await session.scalar(
                select(DocumentFile.id).where(
                    DocumentFile.id == uuid.UUID(origin["file_id"]),
                    DocumentFile.user_id == item.user_id,
                )
            )
        )
    return True


async def item_info(session, item):
    latest = (
        await session.get(KnowledgeVersion, item.latest_version_id)
        if item.latest_version_id
        else None
    )
    job = await session.scalar(
        select(KnowledgeJob)
        .where(KnowledgeJob.item_id == item.id, KnowledgeJob.version_id == item.latest_version_id)
        .order_by(KnowledgeJob.created_at.desc())
        .limit(1)
    )
    published = (
        await session.get(KnowledgeVersion, item.published_version_id)
        if item.published_version_id
        else None
    )
    parse = (
        await session.get(KnowledgeParse, published.published_parse_id)
        if published and published.published_parse_id
        else None
    )
    spaces = list(
        await session.scalars(
            select(KnowledgeMembership.space_id).where(KnowledgeMembership.item_id == item.id)
        )
    )
    binding = await session.scalar(
        select(KnowledgeSource).where(KnowledgeSource.item_id == item.id).limit(1)
    )
    captured = (
        await session.scalar(
            select(KnowledgeIngestEvent)
            .where(KnowledgeIngestEvent.source_id == binding.id)
            .order_by(
                KnowledgeIngestEvent.payload["source"]["business_version"]
                .as_integer()
                .desc()
                .nulls_last(),
                KnowledgeIngestEvent.sequence.desc(),
            )
            .limit(1)
        )
        if binding
        else None
    )
    metadata = captured.payload.get("source", {}) if captured else (latest.source if latest else {})
    return {
        "id": str(item.id),
        "title": item.title,
        "format": item.format,
        "tags": item.tags,
        "space_ids": [str(v) for v in spaces],
        "created_at": item.created_at,
        "latest_version_id": str(latest.id) if latest else None,
        "published_version_id": str(published.id) if published else None,
        "latest_version": latest.version if latest else None,
        "published_version": published.version if published else None,
        "status": job.status if job else "queued",
        "job_id": str(job.id) if job else None,
        "error": job.error if job else "",
        "warnings": parse.warnings if parse else [],
        "coverage": parse.coverage if parse else {},
        "available": await valid_origin(session, item),
        "retention": item.origin.get("retention", "managed"),
        "automatic": bool(binding),
        "source_kind": (latest.source.get("origin", item.origin) if latest else item.origin).get(
            "kind", "user_document"
        ),
        "business_source": binding.kind if binding else "manual",
        "quality": metadata.get("quality", "source_text"),
        "lineage": (latest.source if latest else {}).get("lineage", []),
        "archive_warnings": metadata.get("warnings", []),
    }


async def create_import(session, user, body):
    await session.refresh(user, with_for_update=True)
    request_hash = fingerprint(body.model_dump(mode="json"))
    existing = await session.scalar(
        select(KnowledgeJob).where(
            KnowledgeJob.user_id == user.id, KnowledgeJob.request_key == body.request_key
        )
    )
    if existing:
        if existing.request_hash != request_hash:
            raise HTTPException(409, "该请求标识已用于不同的导入参数")
        return existing
    pending = await session.scalar(
        select(func.count())
        .select_from(KnowledgeJob)
        .where(
            KnowledgeJob.user_id == user.id,
            KnowledgeJob.status.in_(["queued", "parsing", "indexing"]),
        )
    )
    if pending >= 100:
        raise HTTPException(429, "待处理资料已达上限，请等待解析完成后继续")
    await own_space(session, body.space_id, user.id)
    title, kind, source, file_id = body.title, "txt", {}, None
    origin = {"retention": body.retention}
    if body.file_id:
        file = await session.get(DocumentFile, body.file_id)
        if file is None or file.user_id != user.id:
            raise HTTPException(404, "输入文件不存在")
        if file.format not in FORMATS:
            raise HTTPException(422, "该文件格式尚未支持知识库解析")
        kind, title, file_id = file.format, title or file.filename, file.id
        source = {"file_id": str(file.id)}
        origin.update(file_id=str(file.id), root_id=str(file.root_id))
        origin["kind"] = "derived_document" if file.run_id else "user_document"
        try:
            raw = await asyncio.to_thread(get_storage().load, file_key(user.id, file.id))
        except FileNotFoundError as error:
            raise HTTPException(409, "原文件已不可用，请重新上传") from error
        digest = hashlib.sha256(raw).hexdigest()
    elif body.source_id:
        row = await session.scalar(
            select(ProjectSource)
            .join(Project)
            .where(ProjectSource.id == body.source_id, Project.user_id == user.id)
        )
        if row is None:
            raise HTTPException(404, "项目材料不存在")
        source = {"sections": row.sections}
        origin.update(source_id=str(row.id))
        origin["kind"] = {
            "topic": "model_generated",
            "web": "external_document",
            "text": "user_statement",
        }.get(row.kind, "user_document")
        title = title or row.filename or "项目材料"
        digest = fingerprint(source)
        if row.storage_key:
            from pathlib import PurePath

            source.update(
                storage_key=row.storage_key,
                filename=row.filename or title,
                file_format=PurePath(row.filename or "").suffix.lstrip(".").lower(),
            )
    else:
        source = {"text": body.text}
        origin["kind"] = "user_statement"
        title = title or "文本资料"
        digest = fingerprint(source)
    source["origin"] = origin
    item_id = body.item_id
    if not item_id and (body.file_id or body.source_id):
        origin_key = "root_id" if body.file_id else "source_id"
        item_id = await session.scalar(
            select(KnowledgeItem.id)
            .where(
                KnowledgeItem.user_id == user.id,
                KnowledgeItem.deleted_at.is_(None),
                KnowledgeItem.origin[origin_key].astext == origin[origin_key],
                KnowledgeItem.origin["retention"].astext == body.retention,
            )
            .limit(1)
        )
    if item_id:
        item = await owned(session, KnowledgeItem, item_id, user.id)
        if item.format != kind:
            raise HTTPException(422, "更新版本的文件格式必须与原条目相同")
        previous = await session.get(KnowledgeVersion, item.latest_version_id)
        number = previous.version + 1
        if previous.content_hash == digest and (
            previous.source.get("origin") == origin or item.origin.get("automatic")
        ):
            version = previous
        else:
            version = KnowledgeVersion(
                id=uuid.uuid4(),
                item_id=item.id,
                version=number,
                file_id=file_id,
                content_hash=digest,
                source=source,
            )
            session.add(version)
            item.latest_version_id = version.id
        item.title = body.title.strip() or item.title
        if "tags" in body.model_fields_set:
            item.tags = body.tags
        if not item.origin.get("automatic"):
            item.origin = origin
    else:
        item = KnowledgeItem(
            id=uuid.uuid4(),
            user_id=user.id,
            title=title,
            format=kind,
            tags=body.tags,
            origin=origin,
        )
        session.add(item)
        await session.flush()
        version = KnowledgeVersion(
            id=uuid.uuid4(),
            item_id=item.id,
            version=1,
            file_id=file_id,
            content_hash=digest,
            source=source,
        )
        session.add(version)
        item.latest_version_id = version.id
    await session.flush()
    if not await session.get(KnowledgeMembership, (body.space_id, item.id)):
        session.add(KnowledgeMembership(space_id=body.space_id, item_id=item.id))
    job = KnowledgeJob(
        id=uuid.uuid4(),
        user_id=user.id,
        request_key=body.request_key,
        request_hash=request_hash,
        item_id=item.id,
        version_id=version.id,
    )
    if version.published_parse_id:
        parse = await session.get(KnowledgeParse, version.published_parse_id)
        job.status, job.parse_id = parse.status, parse.id
        item.published_version_id = version.id
    session.add(job)
    if (body.file_id or body.source_id) and body.retention == "managed":
        binding = await session.scalar(
            select(KnowledgeSource)
            .where(
                KnowledgeSource.user_id == user.id,
                KnowledgeSource.kind == ("file" if body.file_id else "project_source"),
                KnowledgeSource.key == str(file.root_id if body.file_id else body.source_id),
            )
            .with_for_update()
        )
        if binding and not binding.suppressed:
            binding.item_id = item.id
    await session.commit()
    await session.refresh(job)
    return job


def job_info(job):
    return {
        "id": str(job.id),
        "item_id": str(job.item_id),
        "version_id": str(job.version_id),
        "parse_id": str(job.parse_id) if job.parse_id else None,
        "status": job.status,
        "error": job.error,
        "attempts": job.attempts,
        "retryable": job.status == "failed",
    }


async def resolve_scope(session, user_id, scope: Scope, *, frozen=None):
    statement = select(KnowledgeItem).where(
        KnowledgeItem.user_id == user_id, KnowledgeItem.deleted_at.is_(None)
    )
    if scope.space_ids:
        for identifier in set(scope.space_ids):
            await own_space(session, identifier, user_id)
        statement = statement.where(
            KnowledgeItem.id.in_(
                select(KnowledgeMembership.item_id).where(
                    KnowledgeMembership.space_id.in_(scope.space_ids)
                )
            )
        )
    elif scope.item_ids:
        statement = statement.where(KnowledgeItem.id.in_(scope.item_ids))
    elif scope.version_ids:
        statement = statement.where(
            KnowledgeItem.id.in_(
                select(KnowledgeVersion.item_id).where(KnowledgeVersion.id.in_(scope.version_ids))
            )
        )
    items = list(
        await session.scalars(statement.order_by(KnowledgeItem.created_at, KnowledgeItem.id))
    )
    if scope.item_ids and len(items) != len(set(scope.item_ids)):
        raise HTTPException(404, "所选资料不存在或已失效")
    versions, warnings = [], []
    frozen_map = {}
    for entry in frozen or []:
        frozen_map.setdefault(entry["item_id"], []).append(entry)
    if frozen is not None and not set(frozen_map).issubset({str(item.id) for item in items}):
        raise HTTPException(409, "任务的资料范围已变化，已停止访问")
    for item in items:
        if frozen is not None and str(item.id) not in frozen_map:
            continue
        ids = scope.version_ids if scope.version_ids else [item.published_version_id]
        if frozen is not None:
            ids = [uuid.UUID(e["version_id"]) for e in frozen_map[str(item.id)]]
        for identifier in dict.fromkeys(ids):
            version = await session.get(KnowledgeVersion, identifier) if identifier else None
            if version is None or version.item_id != item.id:
                continue
            if not await valid_origin(session, item, version):
                if frozen is not None:
                    raise HTTPException(409, "任务引用的资料来源已失效")
                warnings.append(f"{item.title}：来源不可用")
                continue
            parse_id = (
                uuid.UUID(
                    next(
                        e["parse_id"]
                        for e in frozen_map[str(item.id)]
                        if e["version_id"] == str(version.id)
                    )
                )
                if frozen is not None
                else version.published_parse_id
            )
            parse = await session.get(KnowledgeParse, parse_id) if parse_id else None
            if (
                parse is None
                or parse.version_id != version.id
                or parse.status not in {"ready", "partial"}
            ):
                warnings.append(f"{item.title}：资料仍在处理或解析失败")
                continue
            versions.append((item, version, parse))
            if parse.status == "partial":
                warnings.append(f"{item.title}：仅部分内容可检索")
            warnings.extend(f"{item.title}：{warning}" for warning in parse.warnings)
        if not item.published_version_id:
            warnings.append(f"{item.title}：尚无可检索版本")
        elif item.latest_version_id != item.published_version_id:
            warnings.append(f"{item.title}：新版本处理中，当前使用已发布版本")
    if scope.version_ids and frozen is None:
        found = {version.id for _, version, _ in versions}
        if not set(scope.version_ids).issubset(found):
            raise HTTPException(409, "所选历史版本不存在、尚未就绪或不可访问")
    if frozen is not None and len(versions) != len(frozen):
        raise HTTPException(409, "任务引用的固定版本已不可用")
    return versions, list(dict.fromkeys(warnings))


def snapshot(versions):
    return [
        {"item_id": str(item.id), "version_id": str(version.id), "parse_id": str(parse.id)}
        for item, version, parse in versions
    ]


def match_info(item, version, parse, chunk, weight):
    return {
        "chunk_id": str(chunk.id),
        "item_id": str(item.id),
        "version_id": str(version.id),
        "parse_id": str(parse.id),
        "node_id": chunk.node_id,
        "title": item.title,
        "format": item.format,
        "version": version.version,
        "locator": chunk.locator,
        "heading": chunk.heading,
        "text": chunk.text,
        "range": [chunk.start, chunk.end],
        "score": round(weight, 4),
        "warnings": parse.warnings,
        "source_kind": version.source.get("origin", item.origin).get("kind", "user_document"),
        "download": f"/knowledge/versions/{version.id}/download"
        if version.file_id or version.source.get("storage_key") or version.source.get("pages")
        else None,
    }


async def search(session, user_id, body, *, frozen=None, overview=False):
    versions, warnings = await resolve_scope(session, user_id, body.scope, frozen=frozen)
    versions = [
        (i, v, p)
        for i, v, p in versions
        if (not body.formats or i.format in body.formats)
        and (not body.tags or set(body.tags).issubset(i.tags))
    ]
    lookup = {parse.id: (item, version, parse) for item, version, parse in versions}
    if not lookup:
        return {"matches": [], "warnings": warnings, "partial": bool(warnings), "scope": []}
    retrieval = {"backend": "postgresql", "mode": "overview" if overview else "lexical"}
    hybrid = None
    if not overview:
        from app.modules.knowledge.hybrid import retrieve

        hybrid, search_warnings, retrieval = await retrieve(session, user_id, body, lookup)
        warnings.extend(search_warnings)
    statement = select(KnowledgeChunk).where(KnowledgeChunk.parse_id.in_(lookup))
    words = terms(body.query)
    if not overview and words:
        title_ids = [p.id for i, _, p in versions if set(words).intersection(terms(i.title))]
        statement = statement.where(
            or_(KnowledgeChunk.terms.overlap(words), KnowledgeChunk.parse_id.in_(title_ids))
        )
    chunks = (
        list(
            await session.scalars(
                statement.order_by(KnowledgeChunk.parse_id, KnowledgeChunk.position).limit(5001)
            )
        )
        if hybrid is None
        else []
    )
    if len(chunks) > 5000:
        warnings.append("候选片段超过本次处理上限，请缩小范围或细化查询")
        chunks = chunks[:5000]
    candidates = []
    for chunk in chunks:
        item, version, parse = lookup[chunk.parse_id]
        weight = score(body.query, item.title + " " + chunk.heading, chunk.text)
        if weight or overview:
            candidates.append((weight, item, version, parse, chunk))
    if hybrid is not None:
        for weight, chunk in hybrid:
            item, version, parse = lookup[chunk.parse_id]
            candidates.append((weight, item, version, parse, chunk))
    candidates.sort(key=lambda row: (-row[0], str(row[1].id), row[4].position))
    selected, spans, counts = [], [], {}
    if overview:
        candidates.sort(key=lambda row: (row[4].position, str(row[1].id)))
    cap = 80 if overview else body.limit
    budget = 48_000 if overview else 16_000
    used = 0
    for weight, item, version, parse, chunk in candidates:
        if any(
            pid == parse.id
            and node == chunk.node_id
            and max(0, min(end, chunk.end) - max(start, chunk.start))
            > 0.8 * min(end - start, chunk.end - chunk.start)
            for pid, node, start, end in spans
        ):
            continue
        if not overview and counts.get(item.id, 0) >= max(2, (cap + 1) // 2) and len(versions) > 1:
            continue
        entry = match_info(item, version, parse, chunk, weight)
        entry["ref"] = f"K{len(selected) + 1}"
        cost = len(json.dumps(entry, ensure_ascii=False))
        if used + cost > budget:
            continue
        selected.append(entry)
        spans.append((parse.id, chunk.node_id, chunk.start, chunk.end))
        counts[item.id] = counts.get(item.id, 0) + 1
        used += cost
        if len(selected) >= cap:
            break
    if overview:
        selected_ids = {entry["chunk_id"] for entry in selected}
        if len(selected_ids) < len(chunks):
            warnings.append("本次总结未读取全部片段，回答仅覆盖列出的引用范围")
    for item, _, _ in versions:
        if overview and not any(entry["item_id"] == str(item.id) for entry in selected):
            warnings.append(f"{item.title}：本次未选入有效证据")
    # ES/Embedding requests can take seconds; permission changes during them apply immediately.
    await resolve_scope(session, user_id, body.scope, frozen=snapshot(versions))
    return {
        "matches": selected,
        "warnings": list(dict.fromkeys(warnings)),
        "partial": bool(warnings),
        "scope": snapshot(versions),
        "retrieval": retrieval,
    }


async def read_content(
    session,
    user_id,
    version_id,
    parse_id=None,
    node_id=None,
    offset=0,
    limit=30,
    cursor=None,
    max_characters=14000,
):
    from app.engine.documents.reading import cursor_scope, read_window, validate_cursor

    version = await session.get(KnowledgeVersion, version_id)
    if version is None:
        raise HTTPException(404, "文件版本不存在")
    item = await owned(session, KnowledgeItem, version.item_id, user_id)
    if not await valid_origin(session, item, version):
        raise HTTPException(404, "原始资料已不可用")
    parse = (
        await session.get(KnowledgeParse, parse_id or version.published_parse_id)
        if (parse_id or version.published_parse_id)
        else None
    )
    if not parse or parse.version_id != version.id or parse.status not in {"ready", "partial"}:
        raise HTTPException(409, "该版本尚无可读取内容")
    nodes = parse.nodes
    scope = cursor_scope(str(version.id), str(parse.id), node_id)
    validate_cursor(cursor, scope)
    offset = cursor["offset"] if cursor else offset
    if node_id:
        index = next((i for i, node in enumerate(nodes) if node["id"] == node_id), None)
        if index is None:
            raise HTTPException(404, "原文位置不存在")
        nodes = nodes[max(0, index - 1) : index + 2]
    window = read_window(
        nodes[offset : offset + limit],
        offset=offset,
        cursor=cursor,
        max_characters=max_characters,
        total=len(nodes),
    )
    if window["next_cursor"]:
        window["next_cursor"]["scope"] = scope
    return {
        "item_id": str(item.id),
        "title": item.title,
        "format": item.format,
        "file_id": str(version.file_id) if version.file_id else None,
        "downloadable": bool(
            version.file_id or version.source.get("storage_key") or version.source.get("pages")
        ),
        "lineage": version.source.get("lineage", []),
        "quality": version.source.get("quality", "source_text"),
        "version_id": str(version.id),
        "version": version.version,
        "parse_id": str(parse.id),
        "nodes": window.pop("records"),
        **window,
        "warnings": parse.warnings,
        "source_coverage": parse.coverage,
    }


async def remove_item(session, item):
    jobs = list(
        await session.scalars(
            select(KnowledgeJob)
            .where(KnowledgeJob.item_id == item.id)
            .order_by(KnowledgeJob.id)
            .with_for_update()
        )
    )
    await session.refresh(item, with_for_update=True)
    item.deleted_at = datetime.now(UTC)
    from sqlalchemy import update

    await session.execute(
        update(KnowledgeSource).where(KnowledgeSource.item_id == item.id).values(suppressed=True)
    )
    for job in jobs:
        if job.status in {"queued", "parsing", "indexing"}:
            job.status = "cancelled"
            if job.parse_id:
                parse = await session.get(KnowledgeParse, job.parse_id)
                if parse and parse.status == "parsing":
                    parse.status = "cancelled"
    parses = (
        select(KnowledgeParse.id).join(KnowledgeVersion).where(KnowledgeVersion.item_id == item.id)
    )
    await session.execute(
        update(KnowledgeSearchIndex)
        .where(
            KnowledgeSearchIndex.parse_id.in_(parses),
            KnowledgeSearchIndex.status != "deleted",
        )
        .values(status="deleting", lease_id=None, attempts=0, retry_at=None)
    )
    await session.execute(delete(KnowledgeChunk).where(KnowledgeChunk.parse_id.in_(parses)))
    await session.commit()


async def scoped_read(session, user_id, body, *, frozen=None):
    versions, _ = await resolve_scope(session, user_id, body.scope, frozen=frozen)
    if body.version_id not in {version.id for _, version, _ in versions}:
        raise HTTPException(404, "该版本不在本次授权范围内")
    return await read_content(
        session,
        user_id,
        body.version_id,
        body.parse_id,
        body.node_id,
        body.offset,
        body.limit,
        body.cursor,
        body.max_characters,
    )
