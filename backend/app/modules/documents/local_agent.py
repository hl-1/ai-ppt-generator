"""Plan and execute one scoped local operation through the document worker."""

import asyncio
import json
import re
import stat
import uuid
from typing import Literal

from pydantic import BaseModel, Field

from app.engine.documents.common import TEXT_FORMATS, DocumentError, file_format, validate_file
from app.infrastructure.database.session import async_session_factory
from app.infrastructure.llm.client import StructuredChatClient
from app.infrastructure.storage import get_storage
from app.modules.agents.registry import load_agent
from app.modules.agents.runtime import ExecutionContext, RunCancelled, execution_context
from app.modules.auth.models import User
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
from app.modules.documents.storage import file_key, safe_filename

ROLE = "local-file-agent"
SKILL = "local-file-workflow"


class LocalPlan(BaseModel):
    operation: Literal["list", "read", "save", "mkdir", "delete", "clarify"]
    path: str = Field(default="", max_length=4000)
    file_id: uuid.UUID | None = None
    message: str = Field(default="", max_length=1000)


def is_local_request(request):
    if request.get("local_action") or request.get("plugin") == "local-files":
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
    # Deletion only runs automatically for a standalone, unambiguous instruction.
    explicit_delete = bool(
        re.fullmatch(
            r"""\s*(?:请\s*)?(?:删除|移除|delete|trash)\s*["'「]?"""
            + re.escape(plan.path)
            + r"""["'」]?\s*""",
            instruction,
            re.IGNORECASE,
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
        or (not explicit_path and not explicit_delete)
        or (
            plan.operation == "delete"
            and (permission != "full" or not explicit_delete or stat.S_ISDIR(info.st_mode))
        )
    )
    token = str(uuid.uuid4())
    return {
        "token": token,
        "operation": plan.operation,
        "relative": relative,
        "path": str(service.root / relative),
        "root": str(service.root),
        "scope_identity": service.scope_identity(relative),
        "file_id": str(file_id) if file_id else None,
        "fingerprint": fingerprint(info) if info is not None else None,
        "directory": bool(info and stat.S_ISDIR(info.st_mode)),
        "state": "pending" if needs_approval else "ready",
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


async def run_local_agent(identifier, user_id, request, inputs, model, api_key):
    service = await service_for(user_id)
    if action := request.get("local_action"):
        await execute_action(
            identifier, service, action, inputs, rollback=request.get("local_rollback", False)
        )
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
    await record("skill_loaded", {"skill": SKILL, "version": skill.version})
    if model is None or not api_key:
        raise DocumentError("当前未配置本地文件 Agent 使用的文本模型", "model_unavailable")
    context = ExecutionContext(
        skill=skill, role_spec=role, max_model_calls=3, max_tool_calls=5, timeout_seconds=120
    )
    context.record = record
    token = execution_context.set(context)
    try:
        plan = await StructuredChatClient(model=model, api_key=api_key).complete(
            LocalPlan,
            system=role.instructions + "\n" + skill.instructions,
            user=json.dumps(
                {
                    "instruction": request["instruction"],
                    "authorized_root": str(service.root),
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
    if plan.operation == "clarify":
        async with async_session_factory() as session:
            run = await session.get(DocumentRun, identifier, with_for_update=True)
            if run is None or run.status != "running":
                raise RunCancelled
            run.status = "completed"
            run.result = result_for(message=plan.message or "请明确要操作的文件及目标路径。")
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
            request.get("local_permission") or "ask",
            request["instruction"],
        )
    except (OSError, DocumentError) as error:
        raise local_error(error) from error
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


async def execute_action(identifier, service, action, inputs, *, rollback=False):
    if str(service.root) != action["root"]:
        raise DocumentError("授权目录已变化，请重新提交", "local_access_denied")
    operation = action["operation"]
    tool = TOOLS["rollback" if rollback else operation]
    action = {**action, "state": "executing", "rollback": rollback}
    # Persist a receipt BEFORE touching user files. Cancellation and recovery keep it.
    async with async_session_factory() as session:
        run = await session.get(DocumentRun, identifier, with_for_update=True)
        if run is None or run.status != "running":
            raise RunCancelled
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
        if operation == "save":
            file = inputs.get(uuid.UUID(action["file_id"]))
            if file is None:
                raise DocumentError("原文件已不可用", "missing_input")
            content = await asyncio.to_thread(get_storage().load, file_key(file.user_id, file.id))
        if rollback:
            service.rollback(action, content)
            message = "回滚完成，已保留文件或恢复副本。"
        elif operation in MUTATIONS:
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
                    "local_action": {**old_action, "state": "rolled_back"},
                }
                add_event(original, "decision", message="本地文件操作已回滚")
        await session.commit()
