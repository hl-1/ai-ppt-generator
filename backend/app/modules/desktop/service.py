"""Durable proposals stored with the owning document run, using row locks."""

import hashlib
import secrets
import uuid
from datetime import UTC, datetime, timedelta

from fastapi import HTTPException


def now():
    return datetime.now(UTC)


def public(proposal):
    return {key: value for key, value in proposal.items() if key != "claim_hash"}


def proposal(device_id, operation, *, path="", file=None):
    return {
        "proposal_id": str(uuid.uuid4()),
        "revision": 1,
        "device_id": str(device_id),
        "operation": operation,
        "suggested_path": path[:4000],
        "file_id": str(file.id) if file else None,
        "filename": file.filename if file else None,
        "file_version": file.version if file else None,
        "state": "pending",
        "created_at": now().isoformat(),
    }


def find(run, proposal_id):
    rows = run.result.get("desktop_actions", [])
    item = next((row for row in rows if row["proposal_id"] == str(proposal_id)), None)
    if item is None:
        raise HTTPException(404, "找不到桌面操作提议")
    return dict(item)


def replace(run, item):
    run.result = {
        **run.result,
        "desktop_actions": [
            item if row["proposal_id"] == item["proposal_id"] else row
            for row in run.result.get("desktop_actions", [])
        ],
    }


def claim(run, item, device_id, revision):
    if run.status in {"cancelled", "failed"}:
        raise HTTPException(409, "在线任务已结束，不能执行本地提议")
    if item["device_id"] != str(device_id) or revision != item["revision"]:
        raise HTTPException(409, "提议设备或版本不匹配")
    if item["state"] != "pending":
        # An expired lease cannot safely be handed to another executor.
        raise HTTPException(409, "提议已认领或已有结果，请核对本机记录")
    token = secrets.token_urlsafe(32)
    item.update(
        state="claimed",
        claim_hash=hashlib.sha256(token.encode()).hexdigest(),
        lease_until=(now() + timedelta(minutes=5)).isoformat(),
    )
    replace(run, item)
    return token


def receipt(run, item, device_id, revision, token, operation_id, state):
    if item["device_id"] != str(device_id) or item["revision"] != revision:
        raise HTTPException(409, "提议设备或版本不匹配")
    if not secrets.compare_digest(
        item.get("claim_hash", ""), hashlib.sha256(token.encode()).hexdigest()
    ):
        raise HTTPException(403, "执行回执凭证无效")
    result = {"operation_id": str(operation_id), "state": state}
    if item.get("receipt"):
        if item["receipt"] != result:
            raise HTTPException(409, "该提议已有不同的执行结果")
        return
    if item["state"] != "claimed":
        raise HTTPException(409, "当前提议没有有效认领")
    item.update(state="reported", receipt=result, reported_at=now().isoformat())
    replace(run, item)
    if run.status == "waiting_user" and all(
        row.get("receipt") for row in run.result["desktop_actions"]
    ):
        # This is a bounded local-file turn; record its result rather than rerun file tools.
        run.status = (
            "completed"
            if all(row["receipt"]["state"] == "committed" for row in run.result["desktop_actions"])
            else "partial"
        )
        run.result = {
            **run.result,
            "message": "本机文件操作已完成"
            if run.status == "completed"
            else "本机操作已结束，请查看本地记录",
            "execution_finished_at": now().isoformat(),
        }
    run.events = [
        *run.events,
        {"seq": len(run.events) + 1, "type": "decision", "message": f"已收到本地执行结果：{state}"},
    ]


async def prepare_local_run(identifier, user_id, request, inputs, model, api_key):
    """Plan a local action without reading any server filesystem or device grant."""
    from app.infrastructure.database.session import async_session_factory
    from app.modules.documents.local_agent import LocalPlan, requested_delete
    from app.modules.documents.models import DocumentRun

    path = requested_delete(request)
    if path is not None:
        plan = LocalPlan(
            operation="delete" if path else "clarify",
            path=path or "",
            message="请到本地文件中选定操作对象",
        )
    elif request.get("delivery_save"):
        delivery = request["delivery_save"]
        plan = LocalPlan(operation="save", path=delivery["path"], file_id=delivery["file_id"])
    elif model and api_key:
        import json

        from app.infrastructure.llm.client import StructuredChatClient

        plan = await StructuredChatClient(model=model, api_key=api_key).complete(
            LocalPlan,
            system=(
                "仅规划本机文件操作。不能读取磁盘、建立授权或执行命令。"
                "删除必须有明确对象；缺信息返回 clarify。保存只能使用给定 file_id。"
            ),
            user=json.dumps(
                {
                    "instruction": request["instruction"],
                    "files": [
                        {"file_id": str(key), "filename": file.filename}
                        for key, file in inputs.items()
                    ],
                },
                ensure_ascii=False,
            ),
            purpose="规划桌面文件提议",
            max_tokens=1500,
        )
    else:
        plan = LocalPlan(operation="clarify", message="请使用本地文件入口选定目录和文件")
    async with async_session_factory() as session:
        run = await session.get(DocumentRun, identifier, with_for_update=True)
        if not run or run.user_id != user_id or run.status != "running":
            return
        if plan.operation not in {"save", "delete"} or (
            plan.operation == "save" and plan.file_id not in inputs
        ):
            run.status = "completed"
            run.result = {
                "message": plan.message or "请打开本地文件与恢复，选定目录后进行读取、删除或恢复。",
                "desktop_local_entry": True,
            }
        else:
            action = proposal(
                request["desktop_device_id"],
                plan.operation,
                path=plan.path,
                file=inputs.get(plan.file_id),
            )
            run.status = "waiting_user"
            run.result = {
                "message": "请在当前电脑选择目标并确认，在线服务不会直接修改本地文件。",
                "desktop_actions": [action],
            }
        run.events = [
            *run.events,
            {"seq": len(run.events) + 1, "type": "decision", "message": run.result["message"]},
        ]
        await session.commit()
