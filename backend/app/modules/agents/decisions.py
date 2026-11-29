"""Explicit recovery decisions and selective retry share the frozen root budget."""

import copy
from datetime import UTC, datetime, timedelta

from fastapi import HTTPException
from sqlalchemy import select

from app.core.skill_catalog import is_image_method
from app.modules.agents.models import AgentCall, AgentDecision, AgentRun
from app.modules.agents.orchestrator import ACTIVE
from app.modules.agents.service import add_event


async def retry_workflow(session, project, root, request_key, *, page_id=None, additional_images=0):
    await session.refresh(project, with_for_update=True)
    await session.refresh(root, with_for_update=True)
    old = await session.scalar(
        select(AgentDecision).where(
            AgentDecision.root_run_id == root.id, AgentDecision.request_key == request_key
        )
    )
    decision = {"kind": "retry", **({"page_id": page_id} if page_id else {})}
    if additional_images:
        decision["additional_images"] = additional_images
    if old:
        if old.decision != decision:
            raise HTTPException(409, "请求标识已用于其他决定")
        await session.commit()
        return root
    from app.modules.agents.recovery import recovery_plan, retryable_child

    assessment, rows, limits = await recovery_plan(session, project, root, page_id=page_id)
    if additional_images:
        budget = assessment.get("image_budget")
        if (
            assessment["code"] != "quota_exhausted"
            or not budget
            or additional_images != budget["additional_images"]
        ):
            raise HTTPException(409, "修复所需额度已变化，请刷新任务恢复信息后重新确认")
        limits["images"] += additional_images
        assessment.update(eligible=True, code="visual_repair", action="resume")
        assessment["failure"]["repairable_page_ids"] = budget["page_ids"]
    if not assessment["eligible"]:
        raise HTTPException(409, assessment["message"])
    from app.modules.agents.budgets import (
        refresh_image_accounting,
        refresh_token_accounting,
        tracks_image_results,
    )

    await refresh_token_accounting(session, root, close_stale=True)
    await refresh_image_accounting(session, root, close_stale=True)
    uncertain = set()
    if tracks_image_results(root):
        uncertain = set(
            await session.scalars(
                select(AgentCall.run_id).where(
                    AgentCall.root_run_id == root.id,
                    AgentCall.kind == "image",
                    AgentCall.status == "external_outcome_unknown",
                )
            )
        )
    if delivery_id := root.input.get("delivery_id"):
        import uuid

        from app.modules.agents.models import AgentDelivery

        delivery = await session.get(AgentDelivery, uuid.UUID(delivery_id), with_for_update=True)
        shared = copy.deepcopy(delivery.state)
        shared["limits"] = {
            key: max(value, shared["limits"].get(key, 0)) for key, value in limits.items()
        }
        delivery.state = shared
    failed = [r for r in rows if retryable_child(root, r)]
    react = root.executor_version == "multi-react-v1"
    now = datetime.now(UTC)
    state = copy.deepcopy(root.state)
    repair_pages = set()
    if assessment["code"] == "visual_repair":
        repair_pages = {page_id} if page_id else set(assessment["failure"]["repairable_page_ids"])
        by_id = {str(row.id): row for row in rows}
        caps = state.setdefault("image_repair_caps", {})
        for sid in repair_pages:
            image = by_id[state["image"][sid]]
            caps[sid] = image.input.get("local_round", 0) + 1
            state["fixed_failures"].pop(sid, None)
    stopped_at = state.pop("finished_at", None)
    state.pop("paused_at", None)
    stopped = datetime.fromisoformat(stopped_at) if stopped_at else root.updated_at
    state["paused_seconds"] = state.get("paused_seconds", 0) + max(
        0, (now - stopped).total_seconds()
    )
    if root.deadline and (root.deadline <= now or repair_pages):
        from app.core.config import get_settings

        cfg = get_settings()
        timeout = (
            cfg.skill_deck_timeout_seconds
            if is_image_method(root.skill_name)
            else cfg.agent_timeout_seconds
        )
        root.deadline = now + timedelta(seconds=timeout)
    root.attempt += 1
    root.cancel_requested = False
    root.state = {
        **state,
        "limits": limits,
        "budget_policy_version": 4 if react else 2,
    }
    root.state.pop("failure", None)
    for row in rows:
        if row not in failed and row.status != "blocked" and row.id not in uncertain:
            continue
        copy_limited = row.state.get("failure", {}).get("code") == "visible_text_limit" or (
            row.error == "上屏文案超过页面文字限额，请缩短，解释移入讲稿"
        )
        row.status = "waiting_user" if row.id in uncertain else "pending"
        row.cancel_requested = False
        row.error = "生图请求结果不确定，重发可能再次计费" if row.id in uncertain else None
        row.finish_reason = None
        row.attempt += 1
        row.state = {k: v for k, v in row.state.items() if k != "finished_at"}
        if root.executor_version == "multi-react-v1":
            # User-requested retries grant another bounded decision window while keeping
            # observations, artifacts and cumulative root usage.
            row.state = copy.deepcopy(row.state)
            for checkpoint in row.state.get("loops", {}).values():
                checkpoint["rounds"] = 0
            row.state.pop("not_before", None)
            row.state.pop("tool_failures", None)
            row.state.pop("failure", None)
            draft = row.state.get("react_candidate", {}).get("content_draft")
            if draft:
                # An explicit user retry grants one more local correction, preserving the draft.
                draft["repair_attempt"] = 0
                draft["copy_repair_attempt"] = 0
                if copy_limited:
                    draft.pop("regenerate", None)
            review = row.state.get("react_candidate", {}).get("review_draft")
            if review:
                review["repair_attempt"] = 0
    for row in rows:
        if row.status in ACTIVE:
            row.deadline = root.deadline
    root.status, root.error, root.finish_reason = "waiting_dependencies", None, None
    if tracks_image_results(root):
        root.state = {**root.state, "pending_image_decisions": len(uncertain)}
        if uncertain and not root.input.get("delivery_capacity"):
            root.status = "waiting_user"
            root.state = {
                **root.state,
                "paused_at": now.isoformat(),
                "progress": "有外部请求结果待确认，请查看任务详情",
            }
    if root.input.get("preparation_only"):
        project.outline.content_preparation = {
            **project.outline.content_preparation,
            "status": "preparing",
            "message": "正在恢复内容准备",
        }
    elif not root.input.get("workflow_phase"):
        project.status = "generating"
    if is_image_method(root.skill_name) and not (
        root.input.get("preparation_only") or root.input.get("workflow_phase")
    ):
        state = copy.deepcopy(project.image_deck)
        state["active_run_id"] = str(root.id)
        state["phase"] = "generating"
        state["workflow_review"] = {
            "run_id": str(root.id),
            "status": root.status,
            "error": None,
        }
        for page in state.get("pages", []):
            if (
                page["id"] in (repair_pages or root.input.get("targets", []))
                and page.get("status") == "failed"
            ):
                page.update(
                    status="generating",
                    stage="reviewing" if page.get("url") else "planning",
                    error=None,
                )
                page.pop("failure_phase", None)
        state["revision"] = state.get("revision", 0) + 1
        project.image_deck = state
    session.add(
        AgentDecision(
            root_run_id=root.id,
            request_key=request_key,
            expected_hash=root.input_hash,
            decision=decision,
        )
    )
    if additional_images:
        await add_event(
            session,
            root,
            "image_budget_extended",
            {
                "message": (
                    f"已确认追加 {additional_images} 次生图额度，仅修复 {len(repair_pages)} 页"
                ),
                "additional_images": additional_images,
                "page_ids": sorted(repair_pages),
                "limit": limits["images"],
            },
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
    parallel = bool(root.input.get("delivery_capacity"))
    valid_states = {"waiting_user", "waiting_dependencies"} if parallel else {"waiting_user"}
    if (
        root.execution_mode != "multi"
        or root.input_hash != body.expected_hash
        or root.status not in valid_states
        or root.cancel_requested
    ):
        raise HTTPException(409, "任务状态或确认版本已变化")
    child = await session.get(AgentRun, body.child_run_id, with_for_update=True)
    if root.input.get("delivery_id") and datetime.now(UTC) >= root.deadline:
        raise HTTPException(409, "本次 600 秒交付期限已到，已保留完成产物")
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
    # Resume the confirmed page. Historical roots still pause until all are confirmed.
    child.status = "pending"
    child.error = None
    child.finish_reason = None
    child.attempt += 1
    remaining = any(row.status == "waiting_user" for row in descendants)
    state["pending_image_decisions"] = sum(row.status == "waiting_user" for row in descendants)
    if not parallel and not remaining:
        paused = state.pop("paused_at", None)
        if paused:
            duration = datetime.now(UTC) - datetime.fromisoformat(paused)
            if not root.input.get("delivery_id"):
                root.deadline += duration
            state["paused_seconds"] = state.get("paused_seconds", 0) + duration.total_seconds()
        for descendant in descendants:
            if descendant.status in ACTIVE:
                descendant.deadline = root.deadline
    root.status = "waiting_user" if remaining and not parallel else "waiting_dependencies"
    root.state = state
    from app.modules.agents.budgets import refresh_image_accounting

    await refresh_image_accounting(session, root)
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
