import asyncio
import uuid
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, File, HTTPException, UploadFile
from fastapi.responses import Response
from redis.exceptions import RedisError
from sqlalchemy import String, cast, func, select

from app.engine.documents.common import (
    MAX_FILE,
    MIME_TYPES,
    DocumentError,
    file_format,
    validate_file,
)
from app.infrastructure.storage import get_storage
from app.modules.documents.models import DocumentFile, DocumentRun
from app.modules.documents.schemas import ACTIVE, ConversationInfo, FileInfo, RunInfo, RunRequest
from app.modules.documents.storage import file_key, preview_key, safe_filename
from app.modules.documents.templates import find_template
from app.modules.documents.templates import router as templates_router
from app.modules.projects.router import CurrentUser, QueueDep, SessionDep
from app.worker.isolation import stop_key

router = APIRouter(prefix="/documents", tags=["documents"])
router.include_router(templates_router)
JOB = "execute_document_run"


async def enqueue(queue, identifier: uuid.UUID) -> None:
    await queue.enqueue_job(JOB, str(identifier), _job_id=f"document:{identifier}")


@router.get("/files", response_model=list[FileInfo])
async def list_files(session: SessionDep, current_user: CurrentUser, offset: int = 0):
    return list(
        await session.scalars(
            select(DocumentFile)
            .where(DocumentFile.user_id == current_user.id)
            .order_by(DocumentFile.created_at.desc(), DocumentFile.id)
            .offset(max(0, offset))
            .limit(100)
        )
    )


@router.post("/files", response_model=FileInfo, status_code=201)
async def upload(
    session: SessionDep, current_user: CurrentUser, file: Annotated[UploadFile, File()]
):
    filename = file.filename or ""
    size_limit = MAX_FILE
    try:
        kind = file_format(filename)
        contents = await file.read(size_limit + 1)
        await asyncio.to_thread(validate_file, kind, contents)
    except DocumentError as error:
        raise HTTPException(422, str(error)) from error
    finally:
        await file.close()
    identifier = uuid.uuid4()
    key = file_key(current_user.id, identifier)
    storage = get_storage()
    row = DocumentFile(
        id=identifier,
        root_id=identifier,
        user_id=current_user.id,
        version=1,
        format=kind,
        filename=safe_filename(filename, kind),
        size=len(contents),
    )
    try:
        await asyncio.to_thread(storage.save, key, contents)
        session.add(row)
        await session.commit()
    except Exception:
        await asyncio.to_thread(storage.delete, key)
        raise
    await session.refresh(row)
    return row


async def _load(key: str) -> bytes:
    try:
        return await asyncio.to_thread(get_storage().load, key)
    except FileNotFoundError as error:
        raise HTTPException(404, "文件不存在") from error


@router.get("/files/{file_id}/download")
async def download(file_id: uuid.UUID, session: SessionDep, current_user: CurrentUser):
    row = await session.get(DocumentFile, file_id)
    if row is None or row.user_id != current_user.id:
        raise HTTPException(404, "文件不存在")
    return Response(
        await _load(file_key(current_user.id, file_id)),
        media_type=MIME_TYPES[row.format],
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(row.filename, safe='')}",
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


async def _owned(session: SessionDep, user_id: uuid.UUID, run_id: uuid.UUID, *, lock=False):
    row = await session.scalar(
        select(DocumentRun)
        .where(DocumentRun.id == run_id, DocumentRun.user_id == user_id)
        .with_for_update()
        if lock
        else select(DocumentRun).where(DocumentRun.id == run_id, DocumentRun.user_id == user_id)
    )
    if row is None:
        raise HTTPException(404, "文档任务不存在")
    return row


@router.get("/runs", response_model=list[RunInfo])
async def list_runs(session: SessionDep, current_user: CurrentUser, offset: int = 0):
    return list(
        await session.scalars(
            select(DocumentRun)
            .where(DocumentRun.user_id == current_user.id)
            .order_by(DocumentRun.created_at.desc(), DocumentRun.id)
            .offset(max(0, offset))
            .limit(30)
        )
    )


@router.post("/runs", response_model=RunInfo, status_code=202)
async def start_run(
    body: RunRequest, session: SessionDep, current_user: CurrentUser, queue: QueueDep
):
    await session.refresh(current_user, with_for_update=True)
    request = body.model_dump(mode="json")
    row = await session.scalar(
        select(DocumentRun).where(
            DocumentRun.user_id == current_user.id,
            DocumentRun.request_key == body.request_key,
        )
    )
    if row is not None:
        # Older runs predate plugin selection and conversation threading.
        previous = {key: value for key, value in row.request.items() if key in request}
        defaults = {
            "plugin": "auto",
            "parent_run_id": None,
            "template_id": None,
            "template_version": None,
        }
        if {**defaults, **previous} != request:
            raise HTTPException(409, "该请求标识已用于其他任务")
    else:
        active = await session.scalar(
            select(DocumentRun.id)
            .where(
                DocumentRun.user_id == current_user.id,
                DocumentRun.status.in_(ACTIVE),
            )
            .offset(1)
            .limit(1)
        )
        if active is not None:
            raise HTTPException(409, "请等当前文档任务完成后再提交")
        if not body.instruction and body.mode != "render":
            raise HTTPException(422, "请输入文档要求")
        if len(set(body.file_ids)) != len(body.file_ids):
            raise HTTPException(422, "请去掉重复的文件")
        if body.mode not in {"create", "auto"} and not body.file_ids:
            raise HTTPException(422, "请选择输入文件")
        if body.mode == "render" and len(body.file_ids) != 1:
            raise HTTPException(422, "每次请选择一个文档生成预览")
        files = list(
            await session.scalars(
                select(DocumentFile).where(
                    DocumentFile.id.in_(body.file_ids),
                    DocumentFile.user_id == current_user.id,
                )
            )
        )
        if len(files) != len(body.file_ids):
            raise HTTPException(404, "输入文件不存在")
        if sum(item.size for item in files) > 64 * 1024**2:
            raise HTTPException(422, "一次任务的输入总大小不能超过 64 MB")
        if body.template_id is not None:
            if body.mode not in {"create", "convert"} or body.plugin not in {
                "auto",
                "documents",
                "pdf",
            }:
                raise HTTPException(422, "Word 样式模板用于创建或转换文档")
            template = await find_template(
                session, current_user.id, body.template_id, body.template_version
            )
            request["template_file_id"] = str(template.file_id)
            request["resolved_template_version"] = template.version
        elif body.template_version is not None:
            raise HTTPException(422, "请同时指定模板 ID")
        identifier = uuid.uuid4()
        parent = None
        if body.parent_run_id is not None:
            parent = await _owned(session, current_user.id, body.parent_run_id)
            if parent.status in ACTIVE:
                raise HTTPException(409, "请等上一条任务完成后再继续")
        request["conversation_id"] = (
            str(identifier)
            if parent is None
            else (parent.request.get("conversation_id") or str(parent.id))
        )
        row = DocumentRun(
            id=identifier, user_id=current_user.id, request_key=body.request_key, request=request
        )
        session.add(row)
    await session.commit()
    await session.refresh(row)
    if row.status == "queued":
        try:
            await enqueue(queue, row.id)
        except RedisError:
            # The worker reconciles committed requests if the immediate dispatch fails.
            pass
    return row


@router.get("/conversations", response_model=list[ConversationInfo])
async def list_conversations(session: SessionDep, current_user: CurrentUser):
    root = func.coalesce(
        DocumentRun.request["conversation_id"].astext, cast(DocumentRun.id, String)
    )
    partition = {"partition_by": root, "order_by": (DocumentRun.created_at, DocumentRun.id)}
    ranked = (
        select(
            root.label("root"),
            DocumentRun.id.label("run_id"),
            DocumentRun.status,
            DocumentRun.updated_at,
            func.first_value(DocumentRun.request["instruction"].astext)
            .over(**partition)
            .label("title"),
            func.row_number()
            .over(
                partition_by=root, order_by=(DocumentRun.created_at.desc(), DocumentRun.id.desc())
            )
            .label("position"),
        )
        .where(DocumentRun.user_id == current_user.id)
        .subquery()
    )
    rows = (
        await session.execute(
            select(ranked)
            .where(ranked.c.position == 1)
            .order_by(ranked.c.updated_at.desc())
            .limit(60)
        )
    ).all()
    return [
        ConversationInfo(
            id=row.root,
            run_id=row.run_id,
            status=row.status,
            updated_at=row.updated_at,
            title=(row.title or "文件任务")[:100],
        )
        for row in rows
    ]


@router.get("/runs/{run_id}/conversation", response_model=list[RunInfo])
async def get_conversation(run_id: uuid.UUID, session: SessionDep, current_user: CurrentUser):
    latest = await _owned(session, current_user.id, run_id)
    root = latest.request.get("conversation_id") or str(latest.id)
    rows = list(
        await session.scalars(
            select(DocumentRun)
            .where(
                DocumentRun.user_id == current_user.id,
                func.coalesce(
                    DocumentRun.request["conversation_id"].astext, cast(DocumentRun.id, String)
                )
                == root,
            )
            .order_by(DocumentRun.created_at.desc(), DocumentRun.id.desc())
            .limit(30)
        )
    )
    return list(reversed(rows))


@router.get("/runs/{run_id}", response_model=RunInfo)
async def get_run(run_id: uuid.UUID, session: SessionDep, current_user: CurrentUser):
    return await _owned(session, current_user.id, run_id)


@router.post("/runs/{run_id}/cancel", response_model=RunInfo)
async def cancel_run(
    run_id: uuid.UUID, session: SessionDep, current_user: CurrentUser, queue: QueueDep
):
    row = await _owned(session, current_user.id, run_id, lock=True)
    if row.status in ACTIVE:
        row.status = "cancelled"
        row.result = {"message": "任务已取消", "retryable": True}
        await session.commit()
        await session.refresh(row)
        try:
            key = stop_key(f"document:{run_id}")
            async with queue.pipeline(transaction=True) as pipe:
                pipe.set(key, "1", ex=1800)
                pipe.publish(key, "stop")
                await pipe.execute()
        except RedisError:
            # The checkpoint callback also observes the durable cancellation.
            pass
    return row


@router.get("/runs/{run_id}/previews/{file_id}/{page}")
async def preview(
    run_id: uuid.UUID, file_id: uuid.UUID, page: int, session: SessionDep, current_user: CurrentUser
):
    row = await _owned(session, current_user.id, run_id)
    if not any(
        item["file_id"] == str(file_id) and page in item["pages"]
        for item in row.result.get("previews", [])
    ):
        raise HTTPException(404, "页面预览不存在")
    return Response(
        await _load(preview_key(current_user.id, run_id, file_id, page)),
        media_type="image/png",
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )
