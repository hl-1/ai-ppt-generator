import uuid
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select

from app.modules.projects.router import CurrentUser, QueueDep, SessionDep
from app.modules.workbench import service
from app.modules.workbench.models import WorkbenchConversation, WorkbenchTask
from app.modules.workbench.naming import conversation_sources, enqueue_title, metadata

router = APIRouter(prefix="/workbench", tags=["workbench"])


@router.get("/capabilities")
def available_capabilities(current_user: CurrentUser):
    from app.core.capabilities import capabilities
    from app.modules.documents.local_files import allowed_root

    result = capabilities()
    for item in result:
        item["available"] = True
        item["unavailable_reason"] = None
        if item["id"] == "local-file-workflow" and not allowed_root(current_user.email):
            item["available"] = False
            item["unavailable_reason"] = "尚未配置授权的本地目录"
    return result


@router.get("/presentation-methods")
def available_presentation_methods(current_user: CurrentUser):
    from app.core.capabilities import presentation_methods

    return presentation_methods()


@router.get("/conversations")
async def conversations(
    session: SessionDep,
    current_user: CurrentUser,
    offset: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=100),
):
    # Source timestamps determine ordering, including work performed in specialized editors.
    rows = list(
        await session.scalars(
            select(WorkbenchConversation).where(WorkbenchConversation.user_id == current_user.id)
        )
    )
    summaries = await conversation_sources(session, current_user.id, [row.id for row in rows])
    result = []
    for row in rows:
        updated = row.created_at
        statuses = []
        available = []
        for task, source in summaries[row.id]:
            updated = max(updated, source.updated_at)
            statuses.append(source.status)
            available.append({"kind": task.source_kind, "id": source.id})
        if available:
            result.append(
                {
                    **metadata(row, summaries[row.id]),
                    "updated_at": updated,
                    "running": any(
                        status in {"queued", "running", "generating"} for status in statuses
                    ),
                    "sources": available,
                }
            )
    result.sort(
        key=lambda row: (
            row["pinned_at"] is not None,
            row["pinned_at"] or row["updated_at"],
            str(row["id"]),
        ),
        reverse=True,
    )
    return {
        "items": result[offset : offset + limit],
        "next_offset": offset + limit if len(result) > offset + limit else None,
    }


class ResolveInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["document", "project", "knowledge"]
    source_id: uuid.UUID


class ConversationUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str | None = Field(default=None, min_length=1, max_length=100)
    pinned: bool | None = None
    is_unread: bool | None = None

    @field_validator("title", mode="before")
    @classmethod
    def clean_title(cls, value):
        if not isinstance(value, str) or not value.strip():
            raise ValueError("会话名称不能为空")
        return " ".join(value.split())

    @field_validator("pinned", "is_unread", mode="before")
    @classmethod
    def require_boolean(cls, value):
        if not isinstance(value, bool):
            raise ValueError("请选择有效状态")
        return value


async def locked_conversation(session, user_id, identity):
    row = await session.scalar(
        select(WorkbenchConversation)
        .where(WorkbenchConversation.id == identity, WorkbenchConversation.user_id == user_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None:
        raise HTTPException(404, "工作台会话不存在")
    return row


@router.patch("/conversations/{conversation_id}")
async def update_conversation(
    conversation_id: uuid.UUID,
    body: ConversationUpdate,
    session: SessionDep,
    current_user: CurrentUser,
):
    row = await locked_conversation(session, current_user.id, conversation_id)
    if "title" in body.model_fields_set:
        row.custom_title = body.title
    if "pinned" in body.model_fields_set:
        row.pinned_at = (row.pinned_at or datetime.now(UTC)) if body.pinned else None
    if "is_unread" in body.model_fields_set:
        row.is_unread = body.is_unread
    await session.commit()
    sources = (await conversation_sources(session, current_user.id, [row.id]))[row.id]
    return metadata(row, sources)


@router.post("/conversations/{conversation_id}/title")
async def name_conversation(
    conversation_id: uuid.UUID,
    session: SessionDep,
    current_user: CurrentUser,
    queue: QueueDep,
):
    row = await locked_conversation(session, current_user.id, conversation_id)
    sources = (await conversation_sources(session, current_user.id, [row.id]))[row.id]
    await enqueue_title(session, row, sources, queue)
    return metadata(row, sources)


@router.post("/resolve")
async def resolve(body: ResolveInput, session: SessionDep, current_user: CurrentUser):
    await session.refresh(current_user, with_for_update=True)
    identifier = await service.resolve_source(session, current_user.id, body.kind, body.source_id)
    await session.commit()
    return {"conversation_id": identifier}


@router.get("/conversations/{conversation_id}")
async def conversation(
    conversation_id: uuid.UUID,
    session: SessionDep,
    current_user: CurrentUser,
    offset: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=100),
):
    row = await service.owned_conversation(session, current_user.id, conversation_id)
    tasks = list(
        await session.scalars(
            select(WorkbenchTask)
            .where(WorkbenchTask.conversation_id == row.id)
            .order_by(WorkbenchTask.position)
            .offset(offset)
            .limit(limit + 1)
        )
    )
    result = []
    for task in tasks[:limit]:
        try:
            status, instruction, updated, data = await service.source_data(
                session, current_user.id, task
            )
        except HTTPException as error:
            if error.status_code != 404:
                raise
            status, instruction, updated, data = (
                "unavailable",
                "原任务已不可用",
                task.created_at,
                None,
            )
        result.append(
            {
                "id": task.id,
                "kind": task.source_kind,
                "source_id": task.source_id,
                "status": status,
                "instruction": instruction,
                "created_at": task.created_at,
                "updated_at": updated,
                "data": data,
            }
        )
    return {
        **metadata(row, (await conversation_sources(session, current_user.id, [row.id]))[row.id]),
        "tasks": result,
        "next_offset": offset + limit if len(tasks) > limit else None,
    }
