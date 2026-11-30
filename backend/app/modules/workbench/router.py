import asyncio
import uuid
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select

from app.modules.projects.router import CurrentUser, QueueDep, SessionDep
from app.modules.workbench import service
from app.modules.workbench.intent import IntentRequest
from app.modules.workbench.models import WorkbenchConversation, WorkbenchTask
from app.modules.workbench.naming import conversation_sources, enqueue_title, metadata

router = APIRouter(prefix="/workbench", tags=["workbench"])


@router.get("/presentation-history")
async def refresh_presentation_history(
    run_id: uuid.UUID, session: SessionDep, current_user: CurrentUser
):
    from app.modules.documents.models import DocumentRun
    from app.modules.workbench.history import history_message, presentation_history
    from app.modules.workbench.intent import HistoryFilter

    run = await session.scalar(
        select(DocumentRun).where(DocumentRun.id == run_id, DocumentRun.user_id == current_user.id)
    )
    if not run or not run.result.get("history"):
        raise HTTPException(404, "历史查询不存在")
    saved = run.request.get("resolved_intent", {}).get("history") or {}
    result = await presentation_history(
        session, current_user.id, HistoryFilter.model_validate(saved)
    )
    return {"history": result, "message": history_message(result)}


@router.post("/route")
async def resolve_request(body: IntentRequest, session: SessionDep, current_user: CurrentUser):
    submitted_at = datetime.now(UTC)
    from app.modules.documents.models import DocumentFile, DocumentRun
    from app.modules.workbench.intent import resolve_intent, ticket

    files = list(
        await session.scalars(
            select(DocumentFile).where(
                DocumentFile.user_id == current_user.id,
                DocumentFile.id.in_(body.file_ids),
            )
        )
    )
    if len(files) != len(set(body.file_ids)):
        raise HTTPException(404, "输入文件不存在")
    history = []
    if body.workbench_conversation_id:
        await service.owned_conversation(session, current_user.id, body.workbench_conversation_id)
        rows = list(
            await session.scalars(
                select(DocumentRun)
                .join(
                    WorkbenchTask,
                    WorkbenchTask.source_id == DocumentRun.id,
                )
                .where(
                    DocumentRun.user_id == current_user.id,
                    WorkbenchTask.conversation_id == body.workbench_conversation_id,
                    WorkbenchTask.source_kind == "document",
                )
                .order_by(DocumentRun.created_at.desc())
                .limit(4)
            )
        )
        history = [
            {
                "instruction": row.request.get("instruction", ""),
                "answer": row.result.get("message", "")[:3000],
            }
            for row in reversed(rows)
        ]
    if body.context_task_ids:
        if not body.workbench_conversation_id:
            raise HTTPException(422, "请先选择参考任务所属的对话")
        await service.context_text(
            session, current_user.id, body.workbench_conversation_id, body.context_task_ids
        )
    from app.infrastructure.llm.errors import (
        InvalidModelOutputError,
        LLMNotConfiguredError,
        LLMUnavailableError,
    )

    try:
        async with asyncio.timeout(45):
            result = await resolve_intent(
                body, [{"name": f.filename, "format": f.format} for f in files], history
            )
    except (
        TimeoutError,
        LLMNotConfiguredError,
        LLMUnavailableError,
        InvalidModelOutputError,
    ) as error:
        raise HTTPException(503, "暂时无法识别请求，请重试。") from error
    history_text = None
    result.submitted_at = submitted_at
    if result.history:
        from app.modules.workbench.history import history_message, presentation_history

        inventory = await presentation_history(session, current_user.id, result.history)
        result.history_snapshot = inventory
        history_text = history_message(inventory)
    return {
        **result.model_dump(mode="json"),
        "route_token": ticket(body, result, current_user.id),
        "history_message": history_text,
    }


class PresentationStart(BaseModel):
    request_key: uuid.UUID
    route_token: str
    method: str


@router.post("/presentations", status_code=201)
async def start_presentation(
    body: PresentationStart, session: SessionDep, current_user: CurrentUser
):
    from app.modules.projects.models import Project
    from app.modules.projects.schemas import ProjectCreate, ProjectDetail, TextSourceCreate
    from app.modules.projects.sources import add_text_source
    from app.modules.workbench.intent import read_ticket, signature

    request, intent = read_ticket(body.route_token, current_user.id)
    if intent.action != "create-presentation" or body.method != "native":
        raise HTTPException(422, "当前请求不适用于原生制作入口")
    if intent.method and intent.method != body.method:
        raise HTTPException(409, "制作方式与原始请求不一致")
    await session.refresh(current_user, with_for_update=True)
    project = await session.scalar(
        select(Project).where(
            Project.user_id == current_user.id,
            Project.skill_session["request_key"].astext == str(body.request_key),
        )
    )
    if project:
        if project.skill_session.get("start_hash") != signature(request):
            raise HTTPException(409, "请求标识已用于其他内容")
    else:
        project = Project(
            user_id=current_user.id,
            title_state={"automatic": True},
            **ProjectCreate(
                title=request.instruction[:100] or "新建演示文稿",
                page_count_mode="auto",
                discuss_before_outline=True,
            ).model_dump(exclude={"auto_title", "discuss_before_outline"}),
        )
        project.outline_proposal = {"required": True}
        project.skill_session = {
            "request_key": str(body.request_key),
            "start_hash": signature(request),
            "resolved_intent": intent.model_dump(mode="json"),
        }
        session.add(project)
        await session.flush()
        await service.bind_source(
            session, current_user.id, "project", project, request.workbench_conversation_id
        )
        if request.instruction:
            await add_text_source(
                session,
                project,
                TextSourceCreate(
                    kind="topic",
                    content=(
                        f"{request.clarification_context}\n当前补充：{request.instruction}"
                        if request.clarification_context
                        else request.instruction
                    ),
                ),
                commit=False,
            )
        await session.commit()
    if not project.skill_session.get("intake_complete"):
        await attach_request_sources(session, current_user.id, project, request, intent)
        project.skill_session = {**project.skill_session, "intake_complete": True}
        await session.commit()
    await session.refresh(project)
    return ProjectDetail.model_validate(project)


async def attach_request_sources(session, user_id, project, request, intent):
    from app.infrastructure.storage import get_storage
    from app.modules.documents.models import DocumentFile
    from app.modules.documents.storage import file_key
    from app.modules.projects.schemas import TextSourceCreate
    from app.modules.projects.sources import add_document_source, add_text_source

    files = list(
        await session.scalars(
            select(DocumentFile).where(
                DocumentFile.user_id == user_id, DocumentFile.id.in_(request.file_ids)
            )
        )
    )
    if len(files) != len(set(request.file_ids)):
        raise HTTPException(404, "输入文件不存在")
    for file in files:
        data = get_storage().load(file_key(user_id, file.id))
        await add_document_source(session, project, file.filename, None, data)
    references = []
    if request.context_task_ids:
        from app.modules.workbench.service import task_link

        link = await task_link(session, "project", project.id)
        references.append(
            await service.context_text(
                session, user_id, link.conversation_id, request.context_task_ids
            )
        )
    if intent.history:
        from app.modules.workbench.history import history_message, presentation_history

        references.append(
            history_message(
                intent.history_snapshot
                or await presentation_history(session, user_id, intent.history)
            )
        )
    if references:
        await session.refresh(project, attribute_names=["sources"])
        content = "以下是本轮查询及用户选择的参考数据：\n" + "\n".join(references)
        from app.modules.projects.ingest.plain import PlainTextParser

        sections = [
            section.model_dump() for section in PlainTextParser().parse(content.encode()).sections
        ]
        if not any(source.sections == sections for source in project.sources):
            await add_text_source(session, project, TextSourceCreate(kind="text", content=content))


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
