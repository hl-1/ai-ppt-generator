import uuid
from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select

from app.modules.projects.router import CurrentUser, SessionDep
from app.modules.workbench import service
from app.modules.workbench.models import WorkbenchConversation, WorkbenchTask

router = APIRouter(prefix="/workbench", tags=["workbench"])


@router.get("/conversations")
async def conversations(
    session: SessionDep,
    current_user: CurrentUser,
    offset: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=100),
):
    # Source timestamps determine ordering, including work performed in specialized editors.
    rows = (
        await session.execute(
            select(
                WorkbenchConversation.id,
                WorkbenchConversation.title,
                WorkbenchConversation.created_at,
            ).where(WorkbenchConversation.user_id == current_user.id)
        )
    ).all()
    summaries = {}
    for kind, model in service.SOURCES.items():
        entries = (
            await session.execute(
                select(WorkbenchTask.conversation_id, model.id, model.status, model.updated_at)
                .join(
                    WorkbenchTask,
                    (WorkbenchTask.source_id == model.id) & (WorkbenchTask.source_kind == kind),
                )
                .where(model.user_id == current_user.id)
            )
        ).all()
        for conversation_id, identifier, status, updated_at in entries:
            summaries.setdefault(conversation_id, []).append((kind, identifier, status, updated_at))
    result = []
    for row in rows:
        updated = row.created_at
        statuses = []
        available = []
        for kind, identifier, status, updated_at in summaries.get(row.id, []):
            updated = max(updated, updated_at)
            statuses.append(status)
            available.append({"kind": kind, "id": identifier})
        if available:
            result.append(
                {
                    "id": row.id,
                    "title": row.title,
                    "updated_at": updated,
                    "running": any(
                        status in {"queued", "running", "generating"} for status in statuses
                    ),
                    "sources": available,
                }
            )
    result.sort(key=lambda row: (row["updated_at"], str(row["id"])), reverse=True)
    return {
        "items": result[offset : offset + limit],
        "next_offset": offset + limit if len(result) > offset + limit else None,
    }


class ResolveInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["document", "project", "knowledge"]
    source_id: uuid.UUID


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
        "id": row.id,
        "title": row.title,
        "tasks": result,
        "next_offset": offset + limit if len(tasks) > limit else None,
    }
