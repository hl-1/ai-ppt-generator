"""Explicit recovery decisions and selective retry share the frozen root budget."""

import copy
from datetime import UTC, datetime

from fastapi import HTTPException
from sqlalchemy import select

from app.modules.agents.budgets import root_limits
from app.modules.agents.models import AgentCall, AgentDecision, AgentRun
from app.modules.agents.orchestrator import ACTIVE
from app.modules.agents.service import add_event


async def retry_workflow(session, project, root, request_key):
    await session.refresh(project, with_for_update=True)
    await session.refresh(root, with_for_update=True)
    old = await session.scalar(
        select(AgentDecision).where(
            AgentDecision.root_run_id == root.id, AgentDecision.request_key == request_key
        )
    )
    if old:
        if old.decision != {"kind": "retry"}:
            raise HTTPException(409, "请求标识已用于其他决定")
        await session.commit()
        return root
    if root.status not in {"failed", "budget_exhausted"}:
        raise HTTPException(409, "任务当前不可重试")
    if root.deadline <= datetime.now(UTC):
        raise HTTPException(409, "原任务阶段期限已到，请按当前输入发起新任务；已有候选可在详情查看")
    active = await session.scalar(
        select(AgentRun.id).where(
            AgentRun.project_id == project.id,
            AgentRun.parent_run_id.is_(None),
            AgentRun.status.in_(ACTIVE),
            AgentRun.id != root.id,
        )
    )
    if active:
        raise HTTPException(409, "项目已有其他活动任务")
    rows = (
        await session.scalars(
            select(AgentRun).where(AgentRun.root_run_id == root.id).with_for_update()
        )
    ).all()
    failed = [r for r in rows if r.status in {"failed", "budget_exhausted"}]
    if not failed:
        raise HTTPException(409, "没有可补做的失败子任务，请根据输入冲突重新生成")
    # An explicit retry may adopt a raised policy; usage and the original deadline are retained.
    limits = root_limits(len(root.state.get("targets", [])))
    root.state = {
        **root.state,
        "limits": {
            key: max(value, root.state["limits"].get(key, 0)) for key, value in limits.items()
        },
        "budget_policy_version": 2,
    }
    for row in rows:
        if row not in failed and row.status != "blocked":
            continue
        row.status = "pending"
        row.error = None
        row.finish_reason = None
        row.attempt += 1
        row.state = {**row.state, "elapsed_seconds": row.state.get("elapsed_seconds", 0)}
    root.status, root.error, root.finish_reason = "waiting_dependencies", None, None
    project.status = "generating"
    if root.skill_name in {"baoyu-slide-deck", "codex-ppt"}:
        state = copy.deepcopy(project.image_deck)
        state["active_run_id"] = str(root.id)
        state["phase"] = "generating"
        state["revision"] = state.get("revision", 0) + 1
        project.image_deck = state
    session.add(
        AgentDecision(
            root_run_id=root.id,
            request_key=request_key,
            expected_hash=root.input_hash,
            decision={"kind": "retry"},
        )
    )
    await add_event(
        session,
        root,
        "retry_requested",
        {"message": "只补做失败任务，保留已有产物和累计用量", "limits": root.state["limits"]},
    )
    await session.commit()
    return root


async def decide_resend(session, project, root, body):
    await session.refresh(project, with_for_update=True)
    await session.refresh(root, with_for_update=True)
    old = await session.scalar(
        select(AgentDecision).where(
            AgentDecision.root_run_id == root.id, AgentDecision.request_key == body.request_key
        )
    )
    decision = {"kind": "resend", "child_run_id": str(body.child_run_id)}
    if old:
        if old.decision != decision or old.expected_hash != body.expected_hash:
            raise HTTPException(409, "请求标识已用于其他决定")
        await session.commit()
        return root
    if (
        root.execution_mode != "multi"
        or root.input_hash != body.expected_hash
        or root.status != "waiting_user"
    ):
        raise HTTPException(409, "任务状态或确认版本已变化")
    child = await session.get(AgentRun, body.child_run_id, with_for_update=True)
    if not child or child.root_run_id != root.id or child.status != "waiting_user":
        raise HTTPException(404, "待确认任务不存在")
    rows = (
        await session.scalars(
            select(AgentCall)
            .where(AgentCall.run_id == child.id, AgentCall.status == "external_outcome_unknown")
            .with_for_update()
        )
    ).all()
    if not rows:
        raise HTTPException(409, "没有结果不确定的请求")
    for call in rows:
        call.status = "resend_authorized"
    state = copy.deepcopy(root.state)
    descendants = (
        await session.scalars(select(AgentRun).where(AgentRun.root_run_id == root.id))
    ).all()
    # Resume scheduling after all uncertain operations have an explicit decision.
    child.status = "pending"
    child.error = None
    child.attempt += 1
    remaining = any(row.status == "waiting_user" for row in descendants)
    if not remaining:
        paused = state.pop("paused_at", None)
        if paused:
            duration = datetime.now(UTC) - datetime.fromisoformat(paused)
            root.deadline += duration
            state["paused_seconds"] = state.get("paused_seconds", 0) + duration.total_seconds()
        for descendant in descendants:
            if descendant.status in ACTIVE:
                descendant.deadline = root.deadline
    root.status = "waiting_user" if remaining else "waiting_dependencies"
    root.state = state
    session.add(
        AgentDecision(
            root_run_id=root.id,
            request_key=body.request_key,
            expected_hash=body.expected_hash,
            decision=decision,
        )
    )
    await add_event(
        session,
        root,
        "decision_received",
        {"message": "已确认重发生图请求", "child_run_id": str(child.id)},
    )
    await session.commit()
    return root
