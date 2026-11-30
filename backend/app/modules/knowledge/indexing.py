"""Durable ES progress; SQL remains authoritative and index writes are idempotent."""

import logging
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert

from app.core.config import get_settings
from app.infrastructure.database.session import async_session_factory
from app.modules.knowledge import search_backend as backend
from app.modules.knowledge.models import (
    KnowledgeChunk,
    KnowledgeItem,
    KnowledgeParse,
    KnowledgeSearchIndex,
    KnowledgeVersion,
)

logger = logging.getLogger(__name__)
INDEX_TIMEOUT = 240


def current_profile():
    try:
        return backend.profile()
    except backend.SearchUnavailable:
        logger.warning("Knowledge search configuration is invalid")
        return None


async def schedule_parse(session, item, parse, current=None):
    current = current or current_profile()
    if current is None:
        return
    await session.execute(
        insert(KnowledgeSearchIndex)
        .values(
            id=uuid.uuid4(),
            user_id=item.user_id,
            parse_id=parse.id,
            generation=current.generation,
            index_name=current.index,
            title=item.title,
            status="queued",
            lexical_cursor=0,
            vector_cursor=0,
            lexical_ready=False,
            attempts=0,
            error="",
        )
        .on_conflict_do_nothing(index_elements=["parse_id", "generation"])
    )


async def ensure_backend(current):
    async with backend.SearchClient(current) as client:
        created = await client.ensure_index()
    if created:
        async with async_session_factory() as session:
            await session.execute(
                update(KnowledgeSearchIndex)
                .where(
                    KnowledgeSearchIndex.generation == current.generation,
                    KnowledgeSearchIndex.status.not_in(["deleting", "deleted"]),
                )
                .values(
                    status="queued",
                    lexical_cursor=0,
                    vector_cursor=0,
                    lexical_ready=False,
                    attempts=0,
                    retry_at=None,
                    lease_id=None,
                    error="",
                )
            )
            await session.commit()


async def discover_indexes(*, user_id=None):
    current = current_profile()
    if current is None:
        return []
    await ensure_backend(current)
    async with async_session_factory() as session:
        registered = select(KnowledgeSearchIndex.parse_id).where(
            KnowledgeSearchIndex.generation == current.generation
        )
        statement = (
            select(KnowledgeItem, KnowledgeParse)
            .join(KnowledgeVersion, KnowledgeVersion.item_id == KnowledgeItem.id)
            .join(KnowledgeParse, KnowledgeParse.version_id == KnowledgeVersion.id)
            .where(
                KnowledgeItem.deleted_at.is_(None),
                KnowledgeParse.status.in_(["ready", "partial"]),
                KnowledgeParse.id.not_in(registered),
            )
            .order_by(KnowledgeParse.created_at, KnowledgeParse.id)
            .limit(64)
        )
        if user_id:
            statement = statement.where(KnowledgeItem.user_id == user_id)
        for item, parse in (await session.execute(statement)).all():
            await schedule_parse(session, item, parse, current)
        statement = (
            select(KnowledgeSearchIndex, KnowledgeItem, KnowledgeVersion)
            .join(KnowledgeParse, KnowledgeParse.id == KnowledgeSearchIndex.parse_id)
            .join(KnowledgeVersion, KnowledgeVersion.id == KnowledgeParse.version_id)
            .join(KnowledgeItem, KnowledgeItem.id == KnowledgeVersion.item_id)
            .where(
                or_(
                    KnowledgeItem.deleted_at.is_not(None),
                    (KnowledgeSearchIndex.generation == current.generation)
                    & (KnowledgeSearchIndex.title != KnowledgeItem.title),
                    (KnowledgeSearchIndex.status == "indexing")
                    & (
                        KnowledgeSearchIndex.updated_at
                        < datetime.now(UTC) - timedelta(seconds=INDEX_TIMEOUT + 30)
                    ),
                ),
                KnowledgeSearchIndex.status != "deleted",
            )
            .limit(64)
            .with_for_update(of=KnowledgeSearchIndex, skip_locked=True)
        )
        if user_id:
            statement = statement.where(KnowledgeSearchIndex.user_id == user_id)
        for row, item, _version in (await session.execute(statement)).all():
            if item.deleted_at:
                if row.status != "deleting":
                    row.status, row.lease_id, row.retry_at = "deleting", None, None
                    row.attempts = 0
            elif row.status == "indexing" and row.updated_at >= datetime.now(UTC) - timedelta(
                seconds=INDEX_TIMEOUT + 30
            ):
                continue
            else:
                row.status, row.lease_id, row.retry_at = "queued", None, None
                if row.title != item.title:
                    row.title, row.lexical_cursor, row.lexical_ready = item.title, 0, False
                row.attempts, row.error = 0, ""
        await session.commit()
        statement = (
            select(KnowledgeSearchIndex.id)
            .where(
                or_(
                    KnowledgeSearchIndex.generation == current.generation,
                    KnowledgeSearchIndex.status == "deleting",
                ),
                KnowledgeSearchIndex.status.in_(["queued", "partial", "failed", "deleting"]),
                or_(
                    KnowledgeSearchIndex.retry_at.is_(None),
                    KnowledgeSearchIndex.retry_at <= datetime.now(UTC),
                ),
                or_(KnowledgeSearchIndex.attempts < 5, KnowledgeSearchIndex.status == "deleting"),
            )
            .order_by(KnowledgeSearchIndex.updated_at, KnowledgeSearchIndex.id)
            .limit(16)
        )
        if user_id:
            statement = statement.where(KnowledgeSearchIndex.user_id == user_id)
        return list(await session.scalars(statement))


def chunk_document(item, version, chunk):
    _, content_hash = backend.text_identity(chunk.heading, chunk.text)
    return {
        "user_id": str(item.user_id),
        "item_id": str(item.id),
        "version_id": str(version.id),
        "parse_id": str(chunk.parse_id),
        "title": item.title,
        "heading": chunk.heading,
        "text": chunk.text,
        "content_hash": content_hash,
    }


async def execute_knowledge_index(worker, job_id):
    from app.modules.knowledge.service import valid_origin

    current = current_profile()
    if current is None:
        return
    identifier, lease = uuid.UUID(job_id), uuid.uuid4()
    async with async_session_factory() as session:
        row = await session.get(KnowledgeSearchIndex, identifier, with_for_update=True)
        if (
            not row
            or row.status not in {"queued", "partial", "failed", "deleting"}
            or (row.attempts >= 5 and row.status != "deleting")
            or (row.retry_at and row.retry_at > datetime.now(UTC))
        ):
            return
        parse = await session.get(KnowledgeParse, row.parse_id)
        version = await session.get(KnowledgeVersion, parse.version_id)
        item = await session.get(KnowledgeItem, version.item_id)
        removing = bool(
            row.status == "deleting"
            or item.deleted_at
            or not await valid_origin(session, item, version)
        )
        if row.generation != current.generation and not removing:
            return
        await session.execute(text("SELECT pg_advisory_xact_lock(78234616)"))
        running = await session.scalar(
            select(func.count())
            .select_from(KnowledgeSearchIndex)
            .where(KnowledgeSearchIndex.status == "indexing")
        )
        if running >= 2:
            return
        row.status, row.lease_id, row.attempts = "indexing", lease, row.attempts + 1
        row.updated_at = datetime.now(UTC)
        lexical_cursor, vector_cursor, lexical_ready = (
            row.lexical_cursor,
            row.vector_cursor,
            row.lexical_ready,
        )
        index_name, user_id, parse_id = row.index_name, row.user_id, row.parse_id
        last_position = await session.scalar(
            select(func.max(KnowledgeChunk.position)).where(KnowledgeChunk.parse_id == parse_id)
        )
        total = last_position + 1 if last_position is not None else 0
        lexical = (
            list(
                await session.scalars(
                    select(KnowledgeChunk)
                    .where(
                        KnowledgeChunk.parse_id == parse_id,
                        KnowledgeChunk.position >= lexical_cursor,
                    )
                    .order_by(KnowledgeChunk.position)
                    .limit(128)
                )
            )
            if not removing and not lexical_ready
            else []
        )
        vectors = (
            list(
                await session.scalars(
                    select(KnowledgeChunk)
                    .where(
                        KnowledgeChunk.parse_id == parse_id,
                        KnowledgeChunk.position >= vector_cursor,
                    )
                    .order_by(KnowledgeChunk.position)
                    .limit(get_settings().knowledge_embedding_batch_size)
                )
            )
            if not removing and current.semantic
            else []
        )
        await session.commit()
    message = ""
    try:
        async with backend.SearchClient(current) as client:
            if removing:
                await client.delete_parse(user_id, parse_id, index_name)
            else:
                await client.bulk(
                    [(chunk.id, chunk_document(item, version, chunk)) for chunk in lexical]
                )
                if lexical:
                    lexical_cursor = lexical[-1].position + 1
                lexical_ready = lexical_cursor >= total
                if lexical_ready and current.semantic and vectors:
                    texts = dict(
                        backend.text_identity(chunk.heading, chunk.text)[::-1] for chunk in vectors
                    )
                    cache = await client.cached_vectors(user_id, list(texts))
                    missing = [key for key in texts if key not in cache]
                    if missing:
                        embedded = await backend.embed(
                            [texts[key] for key in missing], current.dimensions
                        )
                        cache.update(zip(missing, embedded, strict=True))
                    await client.bulk(
                        [
                            (
                                chunk.id,
                                {
                                    "embedding": cache[
                                        backend.text_identity(chunk.heading, chunk.text)[1]
                                    ]
                                },
                            )
                            for chunk in vectors
                        ]
                    )
                    vector_cursor = vectors[-1].position + 1
    except Exception as error:
        message = (
            str(error)
            if isinstance(error, backend.SearchUnavailable)
            else "搜索索引处理失败，后台将重试"
        )
        logger.warning("Knowledge indexing failed (%s)", type(error).__name__)
    async with async_session_factory() as session:
        row = await session.get(KnowledgeSearchIndex, identifier, with_for_update=True)
        if not row or row.lease_id != lease:
            if row and row.status in {"deleting", "deleted"}:
                async with backend.SearchClient(current) as client:
                    await client.delete_parse(user_id, parse_id, index_name)
            return
        item = await session.get(KnowledgeItem, item.id)
        if item.deleted_at and not removing:
            row.status, row.lease_id = "deleting", None
            await session.commit()
            return
        row.lexical_cursor, row.vector_cursor, row.lexical_ready = (
            lexical_cursor,
            vector_cursor,
            lexical_ready,
        )
        row.lease_id, row.updated_at, row.error = None, datetime.now(UTC), message
        if message:
            row.status = "deleting" if removing else "partial" if lexical_ready else "failed"
            row.retry_at = datetime.now(UTC) + timedelta(
                seconds=min(900, 30 * 2 ** min(row.attempts, 5))
            )
        else:
            row.status = (
                "deleted"
                if removing
                else "ready"
                if lexical_ready and (not current.semantic or vector_cursor >= total)
                else "queued"
            )
            row.attempts, row.retry_at = 0, None
        await session.commit()


async def status(session, user_id):
    current = current_profile()
    if current is None:
        return {
            "enabled": False,
            "mode": "postgresql",
            "states": {},
            "lexical_chunks": 0,
            "vector_chunks": 0,
        }
    rows = list(
        await session.scalars(
            select(KnowledgeSearchIndex).where(
                KnowledgeSearchIndex.user_id == user_id,
                KnowledgeSearchIndex.generation == current.generation,
                KnowledgeSearchIndex.status.not_in(["deleted", "deleting"]),
            )
        )
    )
    counts = {}
    for row in rows:
        counts[row.status] = counts.get(row.status, 0) + 1
    return {
        "enabled": True,
        "mode": "hybrid" if current.semantic else "lexical",
        "states": counts,
        "lexical_chunks": sum(row.lexical_cursor for row in rows),
        "vector_chunks": sum(row.vector_cursor for row in rows),
        "failures": [{"id": str(row.id), "error": row.error} for row in rows if row.error][:10],
    }


async def retry_indexes(session, user_id):
    current = current_profile()
    if current is None:
        raise backend.SearchUnavailable("搜索索引尚未配置")
    await session.execute(
        update(KnowledgeSearchIndex)
        .where(
            KnowledgeSearchIndex.user_id == user_id,
            KnowledgeSearchIndex.generation == current.generation,
            KnowledgeSearchIndex.status.not_in(["indexing", "deleting", "deleted"]),
        )
        .values(
            status="queued",
            lexical_cursor=0,
            vector_cursor=0,
            lexical_ready=False,
            attempts=0,
            error="",
            retry_at=None,
        )
    )
    await session.commit()
