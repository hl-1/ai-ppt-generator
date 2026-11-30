"""Plan and execute one scoped local operation through the document worker."""

import asyncio
import json
import re
import stat
import uuid
from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy import select

from app.engine.documents.common import TEXT_FORMATS, DocumentError, file_format, validate_file
from app.infrastructure.database.session import async_session_factory
from app.infrastructure.llm.client import StructuredChatClient
from app.infrastructure.storage import get_storage
from app.modules.agents.registry import load_agent
from app.modules.agents.runtime import ExecutionContext, RunCancelled, execution_context
from app.modules.auth.models import User
from app.modules.documents.inputs import InputField, PendingInput
from app.modules.documents.local_files import (
    HISTORY,
    MUTATIONS,
    TOOLS,
    LocalFiles,
    fingerprint,
    local_error,
    require_root,
)
from app.modules.documents.models import DocumentFile, DocumentRun
from app.modules.documents.schemas import LOCAL_DELETE_PATH, awaiting_delete_path
from app.modules.documents.storage import file_key, safe_filename

ROLE = "local-file-agent"
SKILL = "local-file-workflow"
DELETE_VERBS = r"删除|删掉|删了|移除"
DELETE_COMMAND = re.compile(
    r"(?:(?:请|你|帮我|给我|再|去|直接)\s*|please\s+)*"
    rf"(?:(?:{DELETE_VERBS}|delete\s+|trash\s+)\s*(?P<after>.+?)"
    rf"|(?:把|将)\s*(?P<before>.+?)\s*(?:给我?|帮我)?\s*(?:{DELETE_VERBS}))"
    r"(?:\s*吧)?\s*[。！!.]?",
    re.IGNORECASE,
)
FILE_REFERENCE = re.compile(
    r"(?:(?:刚才|刚刚)\s*)?(?:这[个份]|那[个份]|上一[份个]|的)?\s*"
    r"(?:(?:本地的?|Mac\s*上的?)\s*)?(?:文件|文档|副本)"
    r"|(?:this|that|the local)\s+file",
    re.IGNORECASE,
)
LOCAL_FILE_PREFIX = re.compile(r"^(?:本地(?:的)?|Mac\s*上(?:的)?)\s*(?:文件|文档|副本)\s+", re.I)
PATH_LIST_MARKER = re.compile(r"^(?:[·•‧▪*-]|\d+[.、)])[ \t]+")
PATH_LABEL = re.compile(r"^(?:本地)?(?:文件)?路径(?:\s*(?:是|为)\s*[:：]?|\s*[:：])\s*")
PATH_QUOTES = {'"': '"', "'": "'", "「": "」", "“": "”", "《": "》", "\x60": "\x60"}
DELETE_PATH_PROMPT = "请提供一个要删除的本地文件路径，可以使用完整路径或相对于授权目录的路径。"


class LocalPlan(BaseModel):
    operation: Literal["list", "read", "save", "mkdir", "delete", "clarify"]
    path: str = Field(default="", max_length=4000)
    file_id: uuid.UUID | None = None
    message: str = Field(default="", max_length=1000)


def _literal_path(value):
    value = value.strip()
    quoted = len(value) >= 2 and PATH_QUOTES.get(value[0]) == value[-1]
    if quoted:
        value = value[1:-1]
    if not re.fullmatch(
        r"[\w./~ -]+" if quoted else r"[\w./~-]+",
        value,
    ):
        return None
    if "/" in value or ("." in value.strip(".") and not value.endswith(".")):
        return value
    return None


def _path_reply(instruction, *, explicit=False):
    lines = [line.strip() for line in instruction.splitlines() if line.strip()]
    for line in lines:
        candidate = PATH_LABEL.sub("", PATH_LIST_MARKER.sub("", line, count=1), count=1)
        path = _literal_path(candidate)
        if not path:
            if len(candidate) >= 2 and PATH_QUOTES.get(candidate[0]) == candidate[-1]:
                candidate = candidate[1:-1]
            if explicit or candidate.startswith(("/", "~/", "./", "../")):
                path = candidate
        if path:
            # Multiple paths or an oversized path need clarification in the same flow.
            return path if len(lines) == 1 and len(path) <= 4000 else ""
    return None


def requested_delete(request, previous=None):
    """Return an explicit path, an empty string for a reference, or None for other requests."""
    if request.get("mode") != "auto" or request.get("plugin", "auto") not in {
        "auto",
        "local-files",
    }:
        return None
    instruction = request["instruction"].strip()
    if request.get("reply_to"):
        return _path_reply(instruction, explicit=True) or ""
    if match := DELETE_COMMAND.fullmatch(instruction):
        target = match["after"] or match["before"]
        if FILE_REFERENCE.fullmatch(target):
            return ""
        target = LOCAL_FILE_PREFIX.sub("", target, count=1)
        if path := _literal_path(target):
            return path
    if previous and awaiting_delete_path(previous):
        return _path_reply(instruction)
    return None


def local_followup_result(history):
    if not history:
        return None
    parent = history[0]
    if parent.status == "completed" or awaiting_delete_path(parent.result):
        return parent.result
    # Older workers sometimes routed the path reply to the text assistant and lost the prompt.
    if parent.status != "failed" or parent.result.get("local_action") or len(history) < 2:
        return None
    grandparent = history[1]
    previous = grandparent.result
    answered_question = previous.get("answered_input", {}).get("question", {})
    if answered_question.get("kind") == LOCAL_DELETE_PATH:
        previous = {**previous, "pending_input": answered_question}
    if (
        grandparent.status == "completed"
        and awaiting_delete_path(previous)
        and requested_delete(parent.request, previous) is not None
    ):
        return previous
    return None


async def _recent_local_path(history, inputs, user_id, root):
    roots = {file.root_id for file in inputs.values()}
    if len(roots) > 1:
        return None
    candidates = {}
    later_writes = set()
    for turn in history if inputs else history[:1]:
        action = turn.result.get("local_action", {})
        path, operation, state = action.get("path"), action.get("operation"), action.get("state")
        if not path or action.get("root") != str(root) or path in later_writes:
            continue
        if operation in {"save", "delete"} and state in {"done", "executing"}:
            later_writes.add(path)
        if turn.status != "completed" or state != "done" or operation not in {"save", "read"}:
            continue
        if action.get("directory") or action.get("rollback"):
            continue
        if not inputs:
            return path
        ids = (
            [action.get("file_id")]
            if operation == "save"
            else [file.get("file_id") for file in turn.result.get("files", [])]
        )
        candidates.setdefault(path, set()).update(uuid.UUID(file_id) for file_id in ids if file_id)
    if not candidates:
        return None
    candidate_ids = {file_id for file_ids in candidates.values() for file_id in file_ids}
    async with async_session_factory() as session:
        matches = set(
            await session.scalars(
                select(DocumentFile.id).where(
                    DocumentFile.id.in_(candidate_ids),
                    DocumentFile.user_id == user_id,
                    DocumentFile.root_id.in_(roots),
                )
            )
        )
    paths = [path for path, file_ids in candidates.items() if file_ids & matches]
    return paths[0] if len(paths) == 1 else None


def is_local_request(request, previous=None):
    if request.get("local_read_completed"):
        return False
    if request.get("local_action") or request.get("plugin") == "local-files":
        return True
    if requested_delete(request, previous) is not None:
        return True
    instruction = request.get("instruction", "")
    return (
        request.get("mode") == "auto"
        and ("/Users/" in instruction or "/home/" in instruction or "~/" in instruction)
        and any(
            word in instruction.lower()
            for word in (
                "保存",
                "存到",
                "写入",
                "删除",
                "移除",
                "读取",
                "导入",
                "打开",
                "列出",
                "查看",
                "目录",
                "文件夹",
                "save",
                "delete",
                "read",
                "list",
            )
        )
    )


async def service_for(user_id):
    async with async_session_factory() as session:
        user = await session.get(User, user_id)
    return LocalFiles(require_root(user.email if user else ""))


def prepare_action(service, plan, inputs, permission, instruction):
    relative = service.relative(plan.path)
    info = service.inspect(relative)
    if plan.operation == "save":
        file_id = plan.file_id
        if file_id is None and len(inputs) == 1:
            file_id = next(iter(inputs))
        if file_id not in inputs:
            raise DocumentError("请先选择要保存的文件，或生成文件后再保存", "missing_input")
        file = inputs[file_id]
        if info and stat.S_ISDIR(info.st_mode):
            relative = service.relative(str(service.root / relative / file.filename))
            info = service.inspect(relative)
        if info is not None:
            raise DocumentError("目标文件已存在，请选择新文件名，原文件已保留", "local_conflict")
        if file_format(relative) != file.format:
            raise DocumentError("文件扩展名应与原文件格式一致", "invalid_path")
    else:
        file_id = None
        if plan.operation in {"read", "delete"} and info is None:
            raise DocumentError("指定的文件或目录不存在", "missing_local_file")
        if plan.operation == "delete" and relative == ".":
            raise DocumentError("不能删除授权目录本身", "invalid_path")
        if plan.operation == "mkdir" and info is not None:
            raise DocumentError("目标路径已经存在", "local_conflict")
        if plan.operation == "read" and not stat.S_ISREG(info.st_mode):
            raise DocumentError("请选择需要读取的文件")
    # A path guessed by the model never qualifies for automatic execution.
    explicit_path = bool(
        re.search(
            r"(?:^|[\s\"'「（：:])" + re.escape(plan.path) + r"(?=$|[\s\"'」），。！？,;；])",
            instruction,
        )
    )
    op_words = {
        "list": ("列出", "查看", "list"),
        "read": ("读取", "导入", "read", "import"),
        "save": ("保存", "存到", "save"),
        "mkdir": ("创建目录", "新建目录", "创建文件夹", "新建文件夹", "mkdir"),
        "delete": ("删除", "移除", "delete", "trash"),
    }
    explicit_operation = any(word in instruction.lower() for word in op_words[plan.operation])
    needs_approval = (
        permission == "ask"
        or not explicit_operation
        or any(
            word in instruction.lower()
            for word in ("不要", "不允许", "禁止", "别", "do not", "don't", "never")
        )
        or not explicit_path
        or plan.operation == "delete"
    )
    token = str(uuid.uuid4())
    scope = service.scope_identity(relative)
    expected = fingerprint(info) if info is not None else None
    deletion_digest = (
        service.deletion_snapshot(relative, expected, scope) if plan.operation == "delete" else None
    )
    return {
        "token": token,
        "operation": plan.operation,
        "relative": relative,
        "path": str(service.root / relative),
        "root": str(service.root),
        "scope_identity": scope,
        "deletion_digest": deletion_digest,
        "file_id": str(file_id) if file_id else None,
        "fingerprint": expected,
        "directory": bool(info and stat.S_ISDIR(info.st_mode)),
        "state": "pending" if needs_approval else "ready",
        "backup_path": service.backup_path(token) if plan.operation in MUTATIONS else None,
        "recovery_path": str(service.root / HISTORY / token)
        if plan.operation in MUTATIONS
        else None,
    }


def result_for(action=None, **data):
    return {
        "agent": ROLE,
        "skill": SKILL,
        "issues": [],
        **({"local_action": action} if action else {}),
        **data,
    }


def add_event(run, kind, **data):
    run.events = [*run.events, {"seq": len(run.events) + 1, "type": kind, **data}]


async def _request_delete_path(identifier, error=None):
    async with async_session_factory() as session:
        run = await session.get(DocumentRun, identifier, with_for_update=True)
        if run is None or run.status != "running":
            raise RunCancelled
        run.status = "waiting_user"
        run.result = result_for(
            message=f"{error}。{DELETE_PATH_PROMPT}" if error else DELETE_PATH_PROMPT,
            pending_input=PendingInput(
                kind=LOCAL_DELETE_PATH,
                prompt=DELETE_PATH_PROMPT,
                input=InputField(type="path", label="本地文件路径"),
            ).model_dump(mode="json"),
            **({"code": error.code, "retryable": True} if error else {}),
        )
        await session.commit()


async def run_local_agent(identifier, user_id, request, inputs, model, api_key, *, history):
    if action := request.get("local_action"):
        await execute_action(
            identifier,
            await service_for(user_id),
            action,
            inputs,
            rollback=request.get("local_rollback", False),
        )
        await continue_read_analysis(identifier, user_id, request)
        return

    role = load_agent(ROLE)
    skill = role.skills[SKILL]

    async def record(kind, data, _state=None):
        async with async_session_factory() as session:
            run = await session.get(DocumentRun, identifier, with_for_update=True)
            if run is None or run.status != "running":
                raise RunCancelled
            add_event(run, kind, **data)
            await session.commit()

    await record("agent_selected", {"agent": ROLE})
    service = await service_for(user_id)
    await record("skill_loaded", {"skill": SKILL, "version": skill.version})
    if request.get("input_answers"):
        request = {
            **request,
            "instruction": request["instruction"]
            + "\n用户补充："
            + json.dumps(request["input_answers"], ensure_ascii=False),
        }
    previous = local_followup_result(history)
    delete_target = requested_delete(request, previous)
    if delivery := request.get("delivery_save"):
        plan = LocalPlan(operation="save", path=delivery["path"], file_id=delivery["file_id"])
    elif delete_target is None:
        plan = await _plan_with_model(role, skill, service, request, inputs, model, api_key, record)
    else:
        path = delete_target
        if not path and not awaiting_delete_path(previous or {}):
            path = await _recent_local_path(history, inputs, user_id, service.root)
        if not path:
            await _request_delete_path(identifier)
            return
        plan = LocalPlan(operation="delete", path=path)
    if plan.operation == "clarify":
        async with async_session_factory() as session:
            run = await session.get(DocumentRun, identifier, with_for_update=True)
            if run is None or run.status != "running":
                raise RunCancelled
            run.status = "waiting_user"
            prompt = plan.message or "请明确要操作的文件及目标路径。"
            run.result = result_for(
                message=prompt,
                pending_input=PendingInput(
                    kind="local_path",
                    prompt=prompt,
                    input=InputField(type="path", label="文件路径"),
                ).model_dump(mode="json"),
            )
            await session.commit()
        return
    if TOOLS[plan.operation] not in role.tools_for(skill):
        raise DocumentError("不支持该文件操作", "invalid_operation")
    try:
        action = await asyncio.to_thread(
            prepare_action,
            service,
            plan,
            inputs,
            "ask" if request.get("reply_to") else request.get("local_permission") or "ask",
            request["instruction"],
        )
    except (OSError, DocumentError) as error:
        failure = local_error(error)
        if delete_target is not None:
            await _request_delete_path(identifier, failure)
            return
        raise failure from error
    if action["state"] == "pending":
        async with async_session_factory() as session:
            run = await session.get(DocumentRun, identifier, with_for_update=True)
            if run is None or run.status != "running":
                raise RunCancelled
            run.status = "waiting_user"
            run.result = result_for(action, message="请确认以下本地文件操作。")
            add_event(run, "decision", message="等待用户批准本地文件操作")
            await session.commit()
        return
    await execute_action(identifier, service, action, inputs)
    await continue_read_analysis(identifier, user_id, request)


async def continue_read_analysis(identifier, user_id, request):
    instruction = request.get("analysis_instruction") or request["instruction"]
    # A filename such as /reports/分析报告.docx is not an analysis request.
    intent = re.sub(
        r"(?:[/~.][^\s，。；;]+|[^\s/]+\.(?:docx|pdf|xlsx|pptx|txt|md))", "", instruction
    )
    if not re.search(
        r"总结|概括|分析|对比|比较|汇总|计算|生成|制作|summari|analy|compar", intent, re.I
    ):
        return
    async with async_session_factory() as session:
        run = await session.get(DocumentRun, identifier, with_for_update=True)
        if (
            not run
            or run.user_id != user_id
            or run.status != "completed"
            or run.result.get("continuation_run_id")
            or run.result.get("local_action", {}).get("operation") != "read"
            or not run.result.get("files")
        ):
            return
        child = DocumentRun(
            id=uuid.uuid4(),
            user_id=user_id,
            request_key=uuid.uuid5(identifier, "read-analysis"),
            request={
                "mode": "auto",
                "plugin": "auto",
                "instruction": instruction,
                "file_ids": [f["file_id"] for f in run.result["files"]],
                "local_read_completed": True,
                "knowledge": request.get("knowledge"),
                "parent_run_id": str(identifier),
                "conversation_id": run.request.get("conversation_id") or str(identifier),
                "save_destination": "workspace",
            },
        )
        session.add(child)
        from app.modules.workbench.service import bind_source

        await bind_source(
            session, user_id, "document", child, run.request.get("workbench_conversation_id")
        )
        run.result = {
            **run.result,
            "continuation_run_id": str(child.id),
            "message": "本地文件已读取，正在继续分析并按需查找相关资料。",
        }
        await session.commit()
    from app.infrastructure.redis.queue import get_arq_pool
    from app.modules.documents.router import enqueue

    try:
        await enqueue(await get_arq_pool(), child.id)
    except Exception:
        pass  # The normal document reconciler dispatches durable queued work after Redis recovers.


async def _plan_with_model(role, skill, service, request, inputs, model, api_key, record):
    if model is None or not api_key:
        raise DocumentError("当前未配置本地文件 Agent 使用的文本模型", "model_unavailable")
    context = ExecutionContext(
        skill=skill, role_spec=role, max_model_calls=3, max_tool_calls=5, timeout_seconds=120
    )
    context.record = record
    token = execution_context.set(context)
    try:
        return await StructuredChatClient(model=model, api_key=api_key).complete(
            LocalPlan,
            system=role.instructions + "\n" + skill.instructions,
            user=json.dumps(
                {
                    "instruction": request["instruction"],
                    "authorized_root": str(service.root),
                    "knowledge_material": request.get("knowledge_material", ""),
                    "available_files": [
                        {"file_id": str(key), "filename": file.filename}
                        for key, file in inputs.items()
                    ],
                },
                ensure_ascii=False,
            ),
            purpose="规划本地文件操作",
            max_tokens=1500,
        )
    finally:
        execution_context.reset(token)


async def execute_action(identifier, service, action, inputs, *, rollback=False):
    if str(service.root) != action["root"]:
        raise DocumentError("授权目录已变化，请重新提交", "local_access_denied")
    operation = action["operation"]
    if (
        rollback
        and action.get("backup_digest")
        and action.get("backup_path") != service.backup_path(action["token"])
    ):
        raise DocumentError("独立备份目录已变化，请恢复原备份配置", "local_backup_unavailable")
    tool = TOOLS["rollback" if rollback else operation]
    action = {**action, "state": "executing", "rollback": rollback}
    # Persist a receipt BEFORE touching user files. Cancellation and recovery keep it.
    async with async_session_factory() as session:
        run = await session.get(DocumentRun, identifier, with_for_update=True)
        if run is None or run.status != "running":
            raise RunCancelled
        if operation == "delete" and not rollback:
            # Approval is a durable server-side decision bound to this exact child and token.
            origin_id = run.request.get("local_origin_id")
            origin = await session.get(DocumentRun, uuid.UUID(origin_id)) if origin_id else None
            approved = origin.result.get("local_action", {}) if origin else {}
            if (
                origin is None
                or origin.user_id != run.user_id
                or origin.status != "completed"
                or approved.get("state") != "submitted"
                or approved.get("execution_id") != str(run.id)
                or approved.get("token") != action["token"]
                or approved.get("operation") != "delete"
                or approved.get("relative") != action["relative"]
                or approved.get("fingerprint") != action["fingerprint"]
                or not action.get("deletion_digest")
                or approved.get("deletion_digest") != action["deletion_digest"]
                or approved.get("scope_identity") != action["scope_identity"]
                or approved.get("root") != action["root"]
            ):
                raise DocumentError("删除必须逐次由用户确认，已停止操作", "local_approval_required")
        if operation in MUTATIONS and not rollback:
            action = {**action, "backup_path": service.backup_path(action["token"])}
        run.result = result_for(action, message="正在执行本地文件操作")
        if not any(event["type"] == "agent_selected" for event in run.events):
            add_event(run, "agent_selected", agent=ROLE)
            add_event(
                run, "skill_loaded", skill=SKILL, version=load_agent(ROLE).skills[SKILL].version
            )
        add_event(run, "tool_started", tool=tool, message=action["path"])
        await session.commit()

    imported = None
    content = None
    result = {}
    try:
        if operation == "save" and (not rollback or not action.get("backup_digest")):
            file = inputs.get(uuid.UUID(action["file_id"]))
            if file is None:
                raise DocumentError("原文件已不可用", "missing_input")
            content = await asyncio.to_thread(get_storage().load, file_key(file.user_id, file.id))
        if rollback:
            service.rollback(action, content)
            message = "回滚完成，已保留文件或恢复副本。"
        elif operation in MUTATIONS:
            # Record the snapshot before the second, write-enabled sandbox starts.
            async with async_session_factory() as session:
                run = await session.get(DocumentRun, identifier, with_for_update=True)
                if run is None or run.status != "running":
                    raise RunCancelled
                add_event(run, "tool_started", tool="backup_local_file", message=action["path"])
                await session.commit()
            digest = service.backup(action, content)
            action = {**action, "backup_digest": digest}
            async with async_session_factory() as session:
                run = await session.get(DocumentRun, identifier, with_for_update=True)
                if run is None or run.status != "running":
                    raise RunCancelled
                run.result = result_for(action, message="独立备份已完成，正在执行文件操作")
                add_event(
                    run,
                    "tool_completed",
                    tool="backup_local_file",
                    ok=True,
                    message="独立备份已完成并校验",
                )
                await session.commit()
            service.apply(action, content)
            message = {
                "save": "文件已保存到本地。",
                "mkdir": "目录已创建。",
                "delete": "已移入可恢复的本地废纸篓。",
            }[operation]
        elif operation == "list":
            if service.scope_identity(action["relative"]) != action["scope_identity"]:
                raise DocumentError("目录已变化，请重新确认", "local_conflict")
            entries, truncated = await asyncio.to_thread(
                service.list, action["relative"], action["fingerprint"]
            )
            result["local_entries"] = entries
            result["local_truncated"] = truncated
            message = "目录读取完成。"
        elif operation == "read":
            info = service.inspect(action["relative"])
            if (
                service.scope_identity(action["relative"]) != action["scope_identity"]
                or info is None
                or fingerprint(info) != action["fingerprint"]
            ):
                raise DocumentError("文件已变化，请重新确认", "local_conflict")
            content = await asyncio.to_thread(
                service.read, action["relative"], expected=action["fingerprint"]
            )
            name = service.root.joinpath(action["relative"]).name
            kind = file_format(name)
            validate_file(kind, content)
            file_id = uuid.uuid4()
            imported = DocumentFile(
                id=file_id,
                root_id=file_id,
                version=1,
                run_id=identifier,
                filename=safe_filename(name, kind),
                format=kind,
                size=len(content),
            )
            if kind in TEXT_FORMATS:
                result["local_preview"] = content.decode("utf-8-sig")[:12000]
            message = "本地文件已读取并导入工作台，可继续处理。"
        else:
            raise DocumentError("不支持该操作", "invalid_operation")
    except (OSError, DocumentError) as error:
        exc = local_error(error)
        async with async_session_factory() as session:
            run = await session.get(DocumentRun, identifier, with_for_update=True)
            if run and run.status == "running":
                add_event(run, "tool_completed", tool=tool, ok=False, message=str(exc))
                await session.commit()
        raise exc from error

    action = {**action, "state": "rolled_back" if rollback else "done"}
    if imported:
        async with async_session_factory() as session:
            run = await session.get(DocumentRun, identifier, with_for_update=True)
            if run is None or run.status != "running":
                raise RunCancelled
            run.pending_keys = [file_key(run.user_id, imported.id)]
            await session.commit()
    async with async_session_factory() as session:
        run = await session.get(DocumentRun, identifier, with_for_update=True)
        if run is None or run.status != "running":
            raise RunCancelled
        if imported:
            imported.user_id = run.user_id
            key = file_key(run.user_id, imported.id)
            await asyncio.to_thread(get_storage().save, key, content)
            session.add(imported)
            result["files"] = [
                {
                    "file_id": str(imported.id),
                    "filename": imported.filename,
                    "format": imported.format,
                    "version": 1,
                }
            ]
        run.status = "completed"
        run.pending_keys = []
        run.result = result_for(action, message=message, **result)
        add_event(run, "tool_completed", tool=tool, ok=True, message=action["path"])
        if rollback and (original_id := run.request.get("local_origin_id")):
            original = await session.get(DocumentRun, uuid.UUID(original_id), with_for_update=True)
            if original and original.user_id == run.user_id:
                old_action = original.result.get("local_action", {})
                original.result = {
                    **original.result,
                    "execution_finished_at": original.result.get("execution_finished_at")
                    or original.updated_at.isoformat(),
                    "local_action": {**old_action, "state": "rolled_back"},
                }
                add_event(original, "decision", message="本地文件操作已回滚")
        await session.commit()
