"""Approval, recovery, and native opening for scoped local document jobs."""

import asyncio
import stat
import sys
import uuid
from subprocess import DEVNULL, CalledProcessError, TimeoutExpired, run
from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, select

from app.engine.documents.common import DocumentError
from app.modules.documents.local_agent import add_event
from app.modules.documents.local_files import MUTATIONS, LocalFiles, allowed_root, local_error
from app.modules.documents.models import DocumentRun
from app.modules.documents.router import _check_pending, _dispatch, _owned
from app.modules.documents.schemas import ACTIVE, RunInfo
from app.modules.projects.router import CurrentUser, QueueDep, SessionDep

router = APIRouter(prefix="/documents/local-files", tags=["local-files"])


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    approve: bool


class OpenLocalFile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target: Literal["default", "finder", "vscode"]


@router.get("/capability")
async def capability(current_user: CurrentUser):
    root = allowed_root(current_user.email)
    return {"enabled": root is not None, "root": str(root) if root else None}


@router.get("/recoveries")
async def recoveries(session: SessionDep, current_user: CurrentUser, offset: int = Query(0, ge=0)):
    if allowed_root(current_user.email) is None:
        return []
    action = DocumentRun.result["local_action"]
    rows = await session.scalars(
        select(DocumentRun)
        .where(
            DocumentRun.user_id == current_user.id,
            action["operation"].astext.in_(sorted(MUTATIONS)),
            action["state"].astext.in_(("executing", "done", "rolled_back")),
            func.coalesce(action["rollback"].astext, "false") == "false",
        )
        .order_by(DocumentRun.created_at.desc(), DocumentRun.id.desc())
        .offset(offset)
        .limit(20)
    )
    return [
        {
            "id": row.id,
            "status": row.status,
            "created_at": row.created_at,
            "action": row.result["local_action"],
        }
        for row in rows
    ]


def _check_scope(current_user, action):
    root = allowed_root(current_user.email)
    if root is None or str(root) != action.get("root"):
        raise HTTPException(403, "本地文件授权已变化，请检查授权目录")
    return root


def _launch_local_file(root, path, target):
    service = LocalFiles(root)
    relative = service.relative(path)
    info = service.inspect(relative)
    if info is None or not stat.S_ISREG(info.st_mode):
        raise DocumentError("本地文件已不存在", "missing_local_file")
    arguments = {"default": [], "finder": ["-R"], "vscode": ["-b", "com.microsoft.VSCode"]}
    run(
        ["/usr/bin/open", *arguments[target], str(root / relative)],
        stdout=DEVNULL,
        stderr=DEVNULL,
        timeout=10,
        check=True,
    )


@router.post("/runs/{run_id}/open", status_code=204)
async def open_local_file(
    run_id: uuid.UUID, body: OpenLocalFile, session: SessionDep, current_user: CurrentUser
):
    original = await _owned(session, current_user.id, run_id)
    action = original.result.get("local_action", {})
    if (
        original.status != "completed"
        or action.get("operation") not in {"save", "read"}
        or action.get("state") != "done"
        or action.get("rollback")
        or not action.get("path")
    ):
        raise HTTPException(404, "找不到可打开的本地文件")
    root = _check_scope(current_user, action)
    if sys.platform != "darwin":
        raise HTTPException(422, "当前环境不支持打开 Mac 应用")
    try:
        await asyncio.to_thread(_launch_local_file, root, action["path"], body.target)
    except (CalledProcessError, TimeoutExpired) as error:
        raise HTTPException(422, "无法打开文件，请检查所选应用是否已安装") from error
    except (OSError, DocumentError) as error:
        error = local_error(error)
        status = 404 if error.code == "missing_local_file" else 422
        raise HTTPException(status, str(error)) from error


async def _child(session, current_user, original, action, *, rollback=False):
    await _check_pending(session, current_user.id, 1)
    label = "回滚本地文件操作" if rollback else "确认执行本地文件操作"
    row = DocumentRun(
        id=uuid.uuid4(),
        user_id=current_user.id,
        request_key=uuid.uuid4(),
        request={
            "mode": "auto",
            "plugin": "local-files",
            "instruction": f"{label} · {action['path']}",
            "file_ids": original.request["file_ids"],
            "input_filenames": original.request.get("input_filenames", []),
            "parent_run_id": str(original.id),
            "conversation_id": original.request.get("conversation_id") or str(original.id),
            "local_action": action,
            "local_rollback": rollback,
            "local_origin_id": str(original.id),
            "knowledge": original.request.get("knowledge"),
            "analysis_instruction": original.request.get("instruction", ""),
        },
    )
    session.add(row)
    from app.modules.workbench.service import bind_source

    await bind_source(
        session, current_user.id, "document", row, original.request.get("workbench_conversation_id")
    )
    return row


@router.post("/runs/{run_id}/decision", response_model=RunInfo)
async def decide(
    run_id: uuid.UUID,
    body: Decision,
    session: SessionDep,
    current_user: CurrentUser,
    queue: QueueDep,
):
    await session.refresh(current_user, with_for_update=True)
    original = await _owned(session, current_user.id, run_id, lock=True)
    action = original.result.get("local_action", {})
    if body.approve and action.get("execution_id"):
        row = await _owned(session, current_user.id, uuid.UUID(action["execution_id"]))
    elif not body.approve and action.get("state") == "rejected":
        row = original
    else:
        if original.status != "waiting_user" or action.get("state") != "pending":
            raise HTTPException(409, "该操作已处理或已终止")
        if body.approve:
            _check_scope(current_user, action)
            row = await _child(session, current_user, original, action)
            original.status = "completed"
            original.result = {
                **original.result,
                "message": "已批准，执行结果见后续任务。",
                "local_action": {**action, "state": "submitted", "execution_id": str(row.id)},
            }
            add_event(original, "decision", message="用户批准操作")
        else:
            original.status = "cancelled"
            original.result = {
                **original.result,
                "message": "已拒绝本地文件操作。",
                "local_action": {**action, "state": "rejected"},
            }
            add_event(original, "decision", message="用户拒绝操作")
            row = original
    await session.commit()
    await session.refresh(row)
    await _dispatch(queue, [row])
    return row


@router.post("/runs/{run_id}/rollback", response_model=RunInfo)
async def rollback(
    run_id: uuid.UUID, session: SessionDep, current_user: CurrentUser, queue: QueueDep
):
    await session.refresh(current_user, with_for_update=True)
    original = await _owned(session, current_user.id, run_id, lock=True)
    action = original.result.get("local_action", {})
    if action.get("operation") not in MUTATIONS or action.get("rollback"):
        raise HTTPException(409, "该任务没有可回滚的文件操作")
    _check_scope(current_user, action)
    row = None
    if key := action.get("rollback_id"):
        previous = await _owned(session, current_user.id, uuid.UUID(key))
        if previous.status in (*ACTIVE, "completed"):
            row = previous
    if row is None:
        if original.status not in {"completed", "failed", "cancelled"} or action.get(
            "state"
        ) not in {"executing", "done"}:
            raise HTTPException(409, "文件操作尚未结束或已回滚")
        row = await _child(session, current_user, original, action, rollback=True)
        original.result = {
            **original.result,
            "local_action": {**action, "rollback_id": str(row.id)},
        }
        add_event(original, "decision", message="已提交回滚任务")
    await session.commit()
    await session.refresh(row)
    await _dispatch(queue, [row])
    return row
