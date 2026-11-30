import asyncio
import json
import stat
import uuid
from datetime import UTC, datetime
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, File, HTTPException, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict
from redis.exceptions import RedisError
from sqlalchemy import String, cast, func, select

from app.engine.documents.common import (
    MAX_FILE,
    MIME_TYPES,
    DocumentError,
    file_format,
    validate_file,
)
from app.engine.documents.render import PANDOC_READERS
from app.engine.documents.word import WordContent
from app.infrastructure.storage import get_storage
from app.modules.documents.artifact_visibility import removed_artifacts
from app.modules.documents.changes import compare_versions
from app.modules.documents.inputs import AnswerRequest, PendingInput, validate_answer
from app.modules.documents.models import DocumentBatch, DocumentFile, DocumentRun
from app.modules.documents.operations import OPERATION_MODES, operation_arguments, operation_schema
from app.modules.documents.schemas import (
    ACTIVE,
    BatchInfo,
    BatchRequest,
    BatchSummary,
    ConversationInfo,
    ConversationRunInfo,
    FileInfo,
    OperationRequest,
    RunInfo,
    RunRequest,
    awaiting_delete_path,
)
from app.modules.documents.storage import file_key, preview_key, safe_filename
from app.modules.documents.templates import find_template
from app.modules.documents.templates import router as templates_router
from app.modules.projects.router import CurrentUser, QueueDep, SessionDep
from app.modules.workbench.service import bind_source, context_text
from app.worker.isolation import signal_stop, wait_stopped

router = APIRouter(prefix="/documents", tags=["documents"])
router.include_router(templates_router)
JOB = "execute_document_run"
MAX_PENDING = 10


class UndoRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_key: uuid.UUID
    expected_file_id: uuid.UUID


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


def _change(run, change_id):
    change = next(
        (
            item
            for item in run.result.get("file_changes", [])
            if item["change_id"] == str(change_id)
        ),
        None,
    )
    if change is None:
        raise HTTPException(404, "文件变更不存在")
    return change


@router.get("/runs/{run_id}/file-changes/{change_id}")
async def file_change_detail(
    run_id: uuid.UUID,
    change_id: uuid.UUID,
    session: SessionDep,
    current_user: CurrentUser,
):
    run = await _owned(session, current_user.id, run_id)
    change = _change(run, change_id)
    after_id = uuid.UUID(change["after_file_id"])
    after = await session.get(DocumentFile, after_id)
    before_id = change.get("before_file_id")
    before = await session.get(DocumentFile, uuid.UUID(before_id)) if before_id else None
    if (
        after is None
        or after.user_id != current_user.id
        or (before_id and (before is None or before.user_id != current_user.id))
    ):
        raise HTTPException(404, "文件版本不存在")
    detail = {**change, "items": [], "mode": "operation", "message": "文件已创建，可查看交付版本。"}
    if before:
        left = await _load(file_key(current_user.id, before.id))
        right = await _load(file_key(current_user.id, after.id))
        detail.update(
            await asyncio.to_thread(
                compare_versions,
                after.format,
                left,
                right,
                change.get("summary", {}).get("locators", []),
            )
        )
    return detail


@router.post(
    "/runs/{run_id}/file-changes/{change_id}/undo", response_model=RunInfo, status_code=202
)
async def undo_file_change(
    run_id: uuid.UUID,
    change_id: uuid.UUID,
    body: UndoRequest,
    session: SessionDep,
    current_user: CurrentUser,
    queue: QueueDep,
):
    await session.refresh(current_user, with_for_update=True)
    original = await _owned(session, current_user.id, run_id, lock=True)
    change = _change(original, change_id)
    if str(body.expected_file_id) != change["after_file_id"]:
        raise HTTPException(409, "文件版本不匹配，请刷新后重试")
    undo = change.get("undo", {})
    row = None
    if undo.get("run_id"):
        previous = await _owned(session, current_user.id, uuid.UUID(undo["run_id"]))
        if previous.status in (*ACTIVE, "completed", "partial"):
            row = previous
    if row is None:
        if not undo.get("available") or not change.get("before_file_id"):
            raise HTTPException(409, "该操作无法撤销")
        existing = await session.scalar(
            select(DocumentRun).where(
                DocumentRun.user_id == current_user.id,
                DocumentRun.request_key == body.request_key,
            )
        )
        if existing is not None:
            if existing.request.get("undo_change") == {
                "run_id": str(run_id),
                "change_id": str(change_id),
            }:
                row = existing
            else:
                raise HTTPException(409, "该请求标识已用于其他任务")
        else:
            await session.get(DocumentFile, uuid.UUID(change["root_id"]), with_for_update=True)
            newest = await session.scalar(
                select(DocumentFile)
                .where(
                    DocumentFile.root_id == uuid.UUID(change["root_id"]),
                    DocumentFile.user_id == current_user.id,
                )
                .order_by(DocumentFile.version.desc())
                .limit(1)
            )
            if newest is None or newest.id != body.expected_file_id:
                raise HTTPException(409, "文件已有更新，请查看最新版本")
            await _check_pending(session, current_user.id, 1)
            row = DocumentRun(
                id=uuid.uuid4(),
                user_id=current_user.id,
                request_key=body.request_key,
                request={
                    "mode": "edit",
                    "instruction": f"撤销对 {change['filename']} 的修改",
                    "file_ids": [change["after_file_id"], change["before_file_id"]],
                    "input_filenames": [change["filename"], change["filename"]],
                    "parent_run_id": str(run_id),
                    "conversation_id": original.request.get("conversation_id") or str(run_id),
                    "undo_change": {"run_id": str(run_id), "change_id": str(change_id)},
                },
            )
            session.add(row)
            await bind_source(
                session,
                current_user.id,
                "document",
                row,
                original.request.get("workbench_conversation_id"),
            )
        original.result = {
            **original.result,
            "execution_finished_at": original.result.get("execution_finished_at")
            or original.updated_at.isoformat(),
            "file_changes": [
                {**item, "undo": {**undo, "status": "pending", "run_id": str(row.id)}}
                if item["change_id"] == str(change_id)
                else item
                for item in original.result["file_changes"]
            ],
        }
    await session.commit()
    await session.refresh(row)
    await _dispatch(queue, [row])
    return row


@router.get("/runs", response_model=list[RunInfo])
async def list_runs(session: SessionDep, current_user: CurrentUser, offset: int = 0):
    rows = list(
        await session.scalars(
            select(DocumentRun)
            .where(DocumentRun.user_id == current_user.id)
            .order_by(DocumentRun.created_at.desc(), DocumentRun.id)
            .offset(max(0, offset))
            .limit(30)
        )
    )
    from app.modules.knowledge.context import document_public

    return [await document_public(session, row) for row in rows]


async def _validate_inputs(session, user_id, file_ids):
    if len(set(file_ids)) != len(file_ids):
        raise HTTPException(422, "请去掉重复的文件")
    files = list(
        await session.scalars(
            select(DocumentFile).where(
                DocumentFile.id.in_(file_ids),
                DocumentFile.user_id == user_id,
            )
        )
    )
    if len(files) != len(file_ids):
        raise HTTPException(404, "输入文件不存在")
    if sum(item.size for item in files) > 64 * 1024**2:
        raise HTTPException(422, "一次任务的输入总大小不能超过 64 MB")
    return {item.id: item.filename for item in files}


async def _prepare_run(session, user_id, body: RunRequest):
    request = body.model_dump(mode="json")
    if body.route_token:
        from app.modules.workbench.intent import read_ticket

        routed, intent = read_ticket(body.route_token, user_id)
        if (
            routed.instruction != body.instruction
            or set(routed.file_ids) != set(body.file_ids)
            or routed.plugin != body.plugin
            or routed.workbench_conversation_id != body.workbench_conversation_id
            or routed.context_task_ids != body.context_task_ids
            or intent.action not in {"message", "history"}
        ):
            raise HTTPException(409, "路由内容与提交内容不一致，请重新发送")
        if intent.route:
            request["resolved_route"] = intent.route.model_dump()
        request["resolved_intent"] = intent.model_dump(mode="json")
        if intent.submitted_at:
            request["submitted_at"] = intent.submitted_at.isoformat()
    if body.conversion_target:
        if body.mode != "convert" or body.plugin not in {"auto", "documents", "pdf"}:
            raise HTTPException(422, "Pandoc 目标格式仅用于文档转换")
        if len(body.file_ids) != 1:
            raise HTTPException(422, "每次请选择一个文件进行 Pandoc 转换")
    elif not body.instruction and body.mode != "render":
        raise HTTPException(422, "请输入文档要求")
    if body.mode not in {"create", "auto"} and not body.file_ids:
        raise HTTPException(422, "请选择输入文件")
    if body.mode == "render" and len(body.file_ids) != 1:
        raise HTTPException(422, "每次请选择一个文档生成预览")
    filenames = await _validate_inputs(session, user_id, body.file_ids)
    request["input_filenames"] = [filenames[key] for key in body.file_ids]
    if body.conversion_target and file_format(filenames[body.file_ids[0]]) not in PANDOC_READERS:
        raise HTTPException(422, "Pandoc 转换支持 Markdown、HTML 和 LaTeX 源文件")
    if body.template_id is not None:
        if body.mode not in {"create", "convert"} or body.plugin not in {
            "auto",
            "documents",
            "pdf",
        }:
            raise HTTPException(422, "Word 样式模板用于创建或转换文档")
        template = await find_template(session, user_id, body.template_id, body.template_version)
        request["template_file_id"] = str(template.file_id)
        request["resolved_template_version"] = template.version
    elif body.template_version is not None:
        raise HTTPException(422, "请同时指定模板 ID")
    identifier = uuid.uuid4()
    parent = None
    if body.parent_run_id is not None:
        parent = await _owned(session, user_id, body.parent_run_id)
        if parent.request.get("batch_id") or parent.request.get("operation"):
            raise HTTPException(422, "该任务不属于对话")
        if parent.status in (*ACTIVE, "waiting_user") and not (
            body.reply_to == parent.id and awaiting_delete_path(parent.result)
        ):
            raise HTTPException(409, "请等上一条任务完成后再继续")
    if body.reply_to is not None:
        if (
            body.mode != "auto"
            or body.plugin not in {"auto", "local-files"}
            or body.file_ids
            or body.template_id
        ):
            raise HTTPException(422, "补充路径时只需提供本地文件路径")
        if (
            parent is None
            or parent.id != body.reply_to
            or parent.status not in {"completed", "failed", "waiting_user"}
            or not awaiting_delete_path(parent.result)
        ):
            raise HTTPException(409, "这条问题已失效，请刷新对话后再继续")
        child = await session.scalar(
            select(DocumentRun.id)
            .where(
                DocumentRun.user_id == user_id,
                DocumentRun.request["parent_run_id"].astext == str(parent.id),
            )
            .limit(1)
        )
        if child is not None:
            raise HTTPException(409, "这条问题已有后续消息，请刷新对话后再继续")
    if parent and body.save_destination is None:
        ancestor = parent
        for _ in range(12):
            if destination := ancestor.request.get("save_destination"):
                request["save_destination"] = destination
                if path := ancestor.request.get("destination_path"):
                    request["destination_path"] = path
                break
            if not ancestor.request.get("parent_run_id"):
                break
            ancestor = await _owned(session, user_id, uuid.UUID(ancestor.request["parent_run_id"]))
    if "保存到工作台" in body.instruction or "保存在工作台" in body.instruction:
        request["save_destination"] = "workspace"
        request.pop("destination_path", None)
    request["conversation_id"] = (
        str(identifier)
        if parent is None
        else (parent.request.get("conversation_id") or str(parent.id))
    )
    return DocumentRun(
        id=identifier, user_id=user_id, request_key=body.request_key, request=request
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
            "local_permission": "ask",
            "parent_run_id": None,
            "template_id": None,
            "template_version": None,
        }
        if (
            row.request.get("batch_id")
            or row.request.get("conversion_target") != body.conversion_target
            or row.request.get("reply_to") != request.get("reply_to")
            or {**defaults, **previous} != request
        ):
            raise HTTPException(409, "该请求标识已用于其他任务")
    else:
        await _check_pending(session, current_user.id, 1)
        active = await session.scalar(
            select(DocumentRun.id)
            .where(
                DocumentRun.user_id == current_user.id,
                DocumentRun.status.in_(ACTIVE),
                DocumentRun.request["batch_id"].astext.is_(None),
            )
            .offset(1)
            .limit(1)
        )
        if active is not None:
            raise HTTPException(409, "请等当前文档任务完成后再提交")
        row = await _prepare_run(session, current_user.id, body)
        session.add(row)
        await bind_source(session, current_user.id, "document", row, body.workbench_conversation_id)
        if body.context_task_ids:
            await context_text(
                session,
                current_user.id,
                uuid.UUID(row.request["workbench_conversation_id"]),
                body.context_task_ids,
            )
        if body.reply_to:
            original = await _owned(session, current_user.id, body.reply_to, lock=True)
            question = original.result.get("pending_input") or {
                "prompt": "请提供本地文件路径",
                "kind": "local_delete_path",
            }
            result = {
                key: value
                for key, value in original.result.items()
                if key not in {"pending_input", "local_clarification"}
            }
            original.status = "completed"
            original.result = {
                **result,
                "execution_finished_at": result.get("execution_finished_at")
                or original.updated_at.isoformat(),
                "answered_input": {
                    "question": question,
                    "text": body.instruction,
                    "continuation_run_id": str(row.id),
                },
            }
    await session.commit()
    await session.refresh(row)
    await _dispatch(queue, [row])
    return row


async def _dispatch(queue, rows):
    for row in rows:
        if row.status == "queued":
            try:
                await enqueue(queue, row.id)
            except RedisError:
                # The worker reconciles committed requests if the immediate dispatch fails.
                return


@router.post("/runs/{run_id}/answer", response_model=RunInfo, status_code=202)
async def answer_run(
    run_id: uuid.UUID,
    body: AnswerRequest,
    session: SessionDep,
    current_user: CurrentUser,
    queue: QueueDep,
):
    await session.refresh(current_user, with_for_update=True)
    original = await _owned(session, current_user.id, run_id, lock=True)
    signature = body.model_dump(mode="json", exclude={"request_key"})
    answered = original.result.get("answered_input", {})
    if answered:
        if answered.get("signature") != signature:
            raise HTTPException(409, "这条问题已经回答，请刷新对话")
        row = await _owned(session, current_user.id, uuid.UUID(answered["continuation_run_id"]))
    else:
        pending = original.result.get("pending_input") or {}
        if original.status != "waiting_user" or pending.get("question_id") != str(body.question_id):
            raise HTTPException(409, "这条问题已失效，请刷新对话")
        question = PendingInput.model_validate(pending)
        if question.revision != body.revision:
            raise HTTPException(409, "这条问题已更新，请刷新对话")
        try:
            answer = validate_answer(question, body)
            request = dict(original.result.get("resume_request") or original.request)
            if question.kind == "save_destination":
                request["save_destination"] = answer["option_id"]
                if answer["option_id"] != "workspace":
                    from app.modules.documents.local_files import LocalFiles, require_root

                    service = LocalFiles(require_root(current_user.email))
                    relative = service.relative(answer["text"])
                    info = service.inspect(relative)
                    if info is None or not stat.S_ISDIR(info.st_mode):
                        raise DocumentError("请选择已存在的授权目录", "invalid_path")
                    request["destination_path"] = str(service.root / relative)
            elif question.kind == "local_delete_path":
                from app.modules.documents.local_files import LocalFiles, require_root

                LocalFiles(require_root(current_user.email)).relative(answer["text"])
                request.update(instruction=answer["text"], reply_to=str(original.id))
            else:
                request["input_answers"] = [
                    *request.get("input_answers", []),
                    {
                        "prompt": question.prompt,
                        **answer,
                    },
                ]
        except DocumentError as error:
            raise HTTPException(422, str(error)) from error
        existing = await session.scalar(
            select(DocumentRun).where(
                DocumentRun.user_id == current_user.id,
                DocumentRun.request_key == body.request_key,
            )
        )
        if existing:
            raise HTTPException(409, "该请求标识已用于其他任务")
        await _check_pending(session, current_user.id, 1)
        request.update(
            parent_run_id=str(original.id),
            conversation_id=original.request.get("conversation_id") or str(original.id),
            answered_question_id=str(question.question_id),
        )
        row = DocumentRun(
            id=uuid.uuid4(), user_id=current_user.id, request_key=body.request_key, request=request
        )
        session.add(row)
        if batch_id := original.request.get("batch_id"):
            batch = await session.get(DocumentBatch, uuid.UUID(batch_id), with_for_update=True)
            if batch and batch.user_id == current_user.id:
                batch.run_ids = [*batch.run_ids, str(row.id)]
        await bind_source(
            session,
            current_user.id,
            "document",
            row,
            original.request.get("workbench_conversation_id"),
        )
        original.status = "completed"
        result = {
            key: value
            for key, value in original.result.items()
            if key not in {"pending_input", "resume_request", "local_clarification"}
        }
        original.result = {
            **result,
            "execution_finished_at": result.get("execution_finished_at")
            or original.updated_at.isoformat(),
            "answered_input": {
                **answer,
                "question": pending,
                "signature": signature,
                "continuation_run_id": str(row.id),
                "answered_at": datetime.now(UTC).isoformat(),
            },
        }
    await session.commit()
    await session.refresh(row)
    await _dispatch(queue, [row])
    return row


@router.get("/operations")
async def list_operations(_current_user: CurrentUser):
    return {name: operation_schema(name).model_json_schema() for name in OPERATION_MODES}


async def _prepare_operation(session, user_id, body):
    request = body.model_dump(mode="json")
    if len(json.dumps(request["arguments"], ensure_ascii=False).encode()) > 512 * 1024:
        raise HTTPException(422, "操作参数最多 512 KB")
    try:
        args = operation_arguments(body.operation, body.arguments)
    except DocumentError as error:
        raise HTTPException(422, str(error)) from error
    authorized = set(body.file_ids)
    targets = [*getattr(args, "file_ids", []), getattr(args, "file_id", None)]
    if any(key is not None and key not in authorized for key in targets):
        raise HTTPException(422, "目标文件须在 file_ids 中明确授权")
    filenames = await _validate_inputs(session, user_id, body.file_ids)
    request["input_filenames"] = [filenames[key] for key in body.file_ids]
    if body.template_id is not None:
        if body.operation == "create_document" and not isinstance(args.content, WordContent):
            raise HTTPException(422, "Word 样式模板用于创建或转换文档")
        if body.operation not in {"create_document", "convert_document"} or args.template_id:
            raise HTTPException(422, "请只指定一种 Word 样式模板来源")
        template = await find_template(session, user_id, body.template_id, body.template_version)
        request["template_file_id"] = str(template.file_id)
        request["resolved_template_version"] = template.version
    elif body.template_version is not None:
        raise HTTPException(422, "请同时指定模板 ID")
    request["mode"] = OPERATION_MODES[body.operation]
    return DocumentRun(
        id=uuid.uuid4(), user_id=user_id, request_key=body.request_key, request=request
    )


async def _check_pending(session, user_id, count):
    existing = await session.scalar(
        select(func.count())
        .select_from(DocumentRun)
        .where(DocumentRun.user_id == user_id, DocumentRun.status.in_(ACTIVE))
    )
    if existing + count > MAX_PENDING:
        raise HTTPException(409, "当前排队和执行中的任务已达上限")


@router.post("/operations", response_model=RunInfo, status_code=202)
async def start_operation(
    body: OperationRequest,
    session: SessionDep,
    current_user: CurrentUser,
    queue: QueueDep,
):
    await session.refresh(current_user, with_for_update=True)
    row = await session.scalar(
        select(DocumentRun).where(
            DocumentRun.user_id == current_user.id, DocumentRun.request_key == body.request_key
        )
    )
    if row is None:
        await _check_pending(session, current_user.id, 1)
        row = await _prepare_operation(session, current_user.id, body)
        session.add(row)
        await bind_source(session, current_user.id, "document", row)
    else:
        expected = body.model_dump(mode="json")
        if row.request.get("batch_id") or any(
            row.request.get(key) != value for key, value in expected.items()
        ):
            raise HTTPException(409, "该请求标识已用于其他任务")
    await session.commit()
    await session.refresh(row)
    await _dispatch(queue, [row])
    return row


async def _batch_rows(session, batch, *, lock=False):
    identifiers = [uuid.UUID(key) for key in batch.run_ids]
    query = (
        select(DocumentRun)
        .where(DocumentRun.user_id == batch.user_id, DocumentRun.id.in_(identifiers))
        .order_by(DocumentRun.id)
    )
    if lock:
        query = query.with_for_update()
    rows = {row.id: row for row in await session.scalars(query)}
    return [rows[key] for key in identifiers]


async def _batch_info(session, batch, rows):
    from app.modules.knowledge.context import document_public

    states = {row.status for row in rows}
    if len(states) == 1:
        status = rows[0].status
    elif states.intersection(ACTIVE):
        status = "running"
    else:
        status = "partial"
    return BatchInfo(
        id=batch.id,
        status=status,
        runs=[await document_public(session, row) for row in rows],
        created_at=batch.created_at,
    )


async def _get_batch(session, user_id, batch_id):
    batch = await session.scalar(
        select(DocumentBatch).where(DocumentBatch.id == batch_id, DocumentBatch.user_id == user_id)
    )
    if batch is None:
        raise HTTPException(404, "批量任务不存在")
    return batch


@router.post("/batches", response_model=BatchInfo, status_code=202)
async def start_batch(
    body: BatchRequest,
    session: SessionDep,
    current_user: CurrentUser,
    queue: QueueDep,
):
    await session.refresh(current_user, with_for_update=True)
    request = body.model_dump(mode="json")
    batch = await session.scalar(
        select(DocumentBatch).where(
            DocumentBatch.user_id == current_user.id,
            DocumentBatch.request_key == body.request_key,
        )
    )
    if batch is None:
        await _check_pending(session, current_user.id, len(body.items))
        keys = [item.request_key for item in body.items]
        if len(set(keys)) != len(keys):
            raise HTTPException(422, "每条任务应使用不同的请求标识")
        if await session.scalar(
            select(DocumentRun.id)
            .where(DocumentRun.user_id == current_user.id, DocumentRun.request_key.in_(keys))
            .limit(1)
        ):
            raise HTTPException(409, "批量任务包含已使用的请求标识")
        identifier = uuid.uuid4()
        rows = []
        for item in body.items:
            if isinstance(item, OperationRequest):
                row = await _prepare_operation(session, current_user.id, item)
            else:
                from app.modules.documents.local_agent import is_local_request

                if is_local_request(item.model_dump(mode="json")):
                    raise HTTPException(422, "本地文件操作请逐项提交")
                if item.parent_run_id:
                    raise HTTPException(422, "批量任务应为独立请求")
                row = await _prepare_run(session, current_user.id, item)
            row.request["batch_id"] = str(identifier)
            rows.append(row)
        batch = DocumentBatch(
            id=identifier,
            user_id=current_user.id,
            request_key=body.request_key,
            request=request,
            run_ids=[str(row.id) for row in rows],
        )
        session.add_all([batch, *rows])
        conversation_id = body.workbench_conversation_id
        for row in rows:
            conversation_id = await bind_source(
                session, current_user.id, "document", row, conversation_id
            )
            if row.request.get("context_task_ids"):
                await context_text(
                    session,
                    current_user.id,
                    conversation_id,
                    [uuid.UUID(value) for value in row.request["context_task_ids"]],
                )
    else:
        if batch.request != request:
            raise HTTPException(409, "该请求标识已用于其他批量任务")
        rows = await _batch_rows(session, batch)
    await session.commit()
    await _dispatch(queue, rows)
    return await _batch_info(session, batch, rows)


@router.get("/batches/{batch_id}", response_model=BatchInfo)
async def get_batch(batch_id: uuid.UUID, session: SessionDep, current_user: CurrentUser):
    batch = await _get_batch(session, current_user.id, batch_id)
    return await _batch_info(session, batch, await _batch_rows(session, batch))


@router.get("/batches", response_model=list[BatchSummary])
async def list_batches(session: SessionDep, current_user: CurrentUser):
    rows = await session.execute(
        select(
            DocumentBatch.id,
            DocumentBatch.created_at,
            DocumentBatch.request["items"][0]["instruction"].astext,
        )
        .where(DocumentBatch.user_id == current_user.id)
        .order_by(DocumentBatch.created_at.desc(), DocumentBatch.id)
        .limit(20)
    )
    return [
        BatchSummary(id=key, created_at=created, title=(instruction or "文件批量任务")[:72])
        for key, created, instruction in rows
    ]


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
        .where(
            DocumentRun.user_id == current_user.id,
            DocumentRun.request["batch_id"].astext.is_(None),
            DocumentRun.request["operation"].astext.is_(None),
        )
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


@router.get("/runs/{run_id}/conversation", response_model=list[ConversationRunInfo])
async def get_conversation(run_id: uuid.UUID, session: SessionDep, current_user: CurrentUser):
    latest = await _owned(session, current_user.id, run_id)
    root = latest.request.get("conversation_id") or str(latest.id)
    conversation = (
        func.coalesce(DocumentRun.request["conversation_id"].astext, cast(DocumentRun.id, String))
        == root
    )
    rows = list(
        await session.scalars(
            select(DocumentRun)
            .where(DocumentRun.user_id == current_user.id, conversation)
            .order_by(DocumentRun.created_at.desc(), DocumentRun.id.desc())
            .limit(30)
        )
    )
    # A recovery link can target an operation older than the recent transcript.
    if latest.id not in {row.id for row in rows}:
        rows.append(latest)
    rollback_id = latest.result.get("local_action", {}).get("rollback_id")
    if rollback_id and uuid.UUID(rollback_id) not in {row.id for row in rows}:
        rollback_row = await _owned(session, current_user.id, uuid.UUID(rollback_id))
        rows.append(rollback_row)
    removed = await removed_artifacts(session, current_user.id, conversation, rows)
    from app.modules.knowledge.context import document_public

    return [
        (await document_public(session, row, ConversationRunInfo)).model_copy(
            update={"removed_artifact_file_ids": removed.get(row.id, [])}
        )
        for row in sorted(rows, key=lambda row: (row.created_at, row.id))
    ]


@router.get("/runs/{run_id}", response_model=RunInfo)
async def get_run(run_id: uuid.UUID, session: SessionDep, current_user: CurrentUser):
    from app.modules.knowledge.context import document_public

    return await document_public(session, await _owned(session, current_user.id, run_id))


@router.post("/runs/{run_id}/force-stop", response_model=RunInfo)
@router.post("/runs/{run_id}/cancel", response_model=RunInfo)
async def cancel_run(
    run_id: uuid.UUID, session: SessionDep, current_user: CurrentUser, queue: QueueDep
):
    return await _force_stop_run(session, current_user.id, queue, run_id)


async def _force_stop_run(session, user_id, queue, run_id):
    row = await _owned(session, user_id, run_id, lock=True)
    if row.status == "waiting_user":
        _mark_cancelled(row)
        await session.commit()
        await session.refresh(row)
        return row
    if row.status not in ACTIVE:
        execution_id = row.result.get("local_action", {}).get("execution_id")
        if execution_id:
            await session.commit()
            return await _force_stop_run(session, user_id, queue, uuid.UUID(execution_id))
        return row
    # Release the row lock before waiting for the isolated worker to exit.
    await session.commit()
    scope = {f"document:{run_id}"}
    try:
        await signal_stop(queue, scope)
        stopped = await wait_stopped(queue, run_id, scope)
    except RedisError as error:
        raise HTTPException(503, "暂时无法确认进程已终止，请重试") from error
    if not stopped:
        raise HTTPException(503, "进程尚未确认终止，请重试")
    row = await _owned(session, user_id, run_id, lock=True)
    await session.refresh(row)
    if row.status in (*ACTIVE, "waiting_user"):
        _mark_cancelled(row)
        await session.commit()
        await session.refresh(row)
    return row


def _mark_cancelled(row):
    row.status = "cancelled"
    action = row.result.get("local_action")
    if action and action.get("state") == "pending":
        row.result = {**row.result, "local_action": {**action, "state": "rejected"}}
    result = {key: value for key, value in row.result.items() if key != "pending_input"}
    row.result = {
        **result,
        "message": "任务已终止",
        "retryable": True,
        "execution_finished_at": result.get("execution_finished_at")
        or datetime.now(UTC).isoformat(),
    }


@router.post("/batches/{batch_id}/cancel", response_model=BatchInfo)
async def cancel_batch(
    batch_id: uuid.UUID,
    session: SessionDep,
    current_user: CurrentUser,
    queue: QueueDep,
):
    batch = await _get_batch(session, current_user.id, batch_id)
    rows = await _batch_rows(session, batch)
    active = [row.id for row in rows if row.status in (*ACTIVE, "waiting_user")]
    for identifier in active:
        await _force_stop_run(session, current_user.id, queue, identifier)
    return await _batch_info(session, batch, await _batch_rows(session, batch))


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
