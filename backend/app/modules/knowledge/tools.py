"""Agent tools bind account and scope in trusted code, never in model arguments."""

import uuid

from langchain_core.tools import tool

from app.infrastructure.database.session import async_session_factory
from app.modules.knowledge.schemas import ReadInput, Scope, SearchInput
from app.modules.knowledge.service import scoped_read, search


def build_tools(user_id: uuid.UUID, scope: Scope, *, frozen=None):
    scope = scope.model_copy(deep=True)

    @tool
    async def search_knowledge(query: str, limit: int = 5) -> dict:
        """在会话选定的资料范围搜索原文，返回固定版本、位置与引用。"""
        body = SearchInput(query=query, scope=scope, limit=limit)
        async with async_session_factory() as session:
            return await search(session, user_id, body, frozen=frozen)

    @tool
    async def read_knowledge(
        version_id: uuid.UUID,
        parse_id: uuid.UUID | None = None,
        node_id: str | None = None,
        offset: int = 0,
    ) -> dict:
        """回读选定范围内的原文和相邻节点；不能扩大到其他资料。"""
        body = ReadInput(
            scope=scope,
            version_id=version_id,
            parse_id=parse_id,
            node_id=node_id,
            offset=offset,
        )
        async with async_session_factory() as session:
            return await scoped_read(session, user_id, body, frozen=frozen)

    return [search_knowledge, read_knowledge]
