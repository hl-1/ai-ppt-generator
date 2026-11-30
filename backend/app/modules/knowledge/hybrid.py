"""Fuse ES lexical/vector ranks; only SQL-authorized chunk text can leave the server."""

import asyncio
import uuid

from sqlalchemy import or_, select

from app.modules.knowledge import search_backend as backend
from app.modules.knowledge.models import KnowledgeChunk, KnowledgeSearchIndex
from app.modules.knowledge.retrieval import score, terms


def hit_ids(response):
    if response.get("timed_out") or response.get("_shards", {}).get("failed", 0):
        raise backend.SearchUnavailable("搜索索引响应不完整")
    identifiers = []
    for hit in response.get("hits", {}).get("hits", []):
        try:
            identifiers.append(uuid.UUID(hit["_id"]))
        except (KeyError, ValueError, TypeError):
            continue
    return identifiers


async def retrieve(session, user_id, body, lookup):
    warnings = []
    fallback = {"backend": "postgresql", "mode": "lexical"}
    try:
        current = backend.profile()
    except backend.SearchUnavailable:
        return None, ["搜索服务配置无效，已回退数据库关键词检索"], fallback
    if current is None:
        return None, warnings, fallback
    states = list(
        await session.scalars(
            select(KnowledgeSearchIndex).where(
                KnowledgeSearchIndex.generation == current.generation,
                KnowledgeSearchIndex.user_id == user_id,
                KnowledgeSearchIndex.parse_id.in_(lookup),
                KnowledgeSearchIndex.status.not_in(["deleted", "deleting"]),
            )
        )
    )
    complete = {
        row.parse_id
        for row in states
        if row.lexical_ready and row.title == lookup[row.parse_id][0].title
    }
    missing = set(lookup) - complete
    semantic_available = current.semantic and any(row.vector_cursor for row in states)
    limit = max(40, body.limit * 8)
    rankings, mode = [], "lexical"
    try:
        async with backend.SearchClient(current) as client:
            rankings.append(hit_ids(await client.lexical(user_id, lookup, body.query, limit)))
            if semantic_available:
                try:
                    async with asyncio.timeout(8):
                        vector = (
                            await backend.embed([body.query], current.dimensions, query=True)
                        )[0]
                        rankings.append(
                            hit_ids(await client.vector(user_id, lookup, vector, limit))
                        )
                    mode = "hybrid"
                except (backend.SearchUnavailable, TimeoutError):
                    warnings.append("语义检索暂不可用，本次使用关键词检索")
            elif current.semantic:
                warnings.append("所选资料的语义索引正在构建，本次使用关键词检索")
    except backend.SearchUnavailable:
        return None, ["全文搜索服务暂不可用，已回退数据库关键词检索"], fallback
    if current.semantic and any(row.status != "ready" for row in states):
        warnings.append("部分资料的语义索引尚未完成，可能遗漏相近表达")
    identifiers = {identifier for ranking in rankings for identifier in ranking}
    chunks = (
        {
            chunk.id: chunk
            for chunk in await session.scalars(
                select(KnowledgeChunk).where(
                    KnowledgeChunk.id.in_(identifiers),
                    KnowledgeChunk.parse_id.in_(lookup),
                )
            )
        }
        if identifiers
        else {}
    )
    if missing:
        warnings.append("部分资料的搜索索引正在构建，已补充数据库关键词检索")
        words = terms(body.query)
        title_ids = [key for key in missing if set(words).intersection(terms(lookup[key][0].title))]
        statement = select(KnowledgeChunk).where(KnowledgeChunk.parse_id.in_(missing))
        if words:
            statement = statement.where(
                or_(KnowledgeChunk.terms.overlap(words), KnowledgeChunk.parse_id.in_(title_ids))
            )
        rows = list(
            await session.scalars(
                statement.order_by(KnowledgeChunk.parse_id, KnowledgeChunk.position).limit(5001)
            )
        )
        if len(rows) > 5000:
            warnings.append("待索引资料的候选片段超过上限，请缩小查询范围")
        ranked = []
        for chunk in rows[:5000]:
            weight = score(
                body.query, lookup[chunk.parse_id][0].title + " " + chunk.heading, chunk.text
            )
            if weight:
                chunks[chunk.id] = chunk
                ranked.append((weight, chunk))
        ranked.sort(key=lambda row: (-row[0], str(row[1].id)))
        rankings.append([chunk.id for _, chunk in ranked])
    weights = backend.fuse([[key for key in ranking if key in chunks] for ranking in rankings])
    return (
        [(weight, chunks[key]) for key, weight in weights.items()],
        warnings,
        {"backend": "elasticsearch", "mode": mode},
    )
