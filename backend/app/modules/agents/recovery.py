"""One recovery assessment for UI discovery and locked retry admission."""

import uuid
from datetime import UTC, datetime

from sqlalchemy import select

from app.core.skill_catalog import is_image_method
from app.modules.agents.budgets import image_accounting, tracks_image_results, workflow_limits
from app.modules.agents.fixed_image import VISUAL_FAILURES
from app.modules.agents.models import AgentCall, AgentDependency, AgentRun


def retryable_child(root, row):
    return row.status in {"failed", "budget_exhausted"} or (
        row.status == "cancelled"
        and (
            row.finish_reason in {"root_stopped", "root_timeout"}
            # Compatibility with roots stopped by the old deadline handler.
            or (
                row.finish_reason == "cancelled"
                and root.status == "budget_exhausted"
                and root.error == "整稿达到阶段耗时上限，已保存候选结果"
            )
        )
    )


def page_review_failure(root, rows):
    """Explain failed review outcomes even though their worker tasks completed."""
    failure = dict(root.state.get("failure", {}))
    if root.input.get("image_action") == "review":
        from app.modules.image_decks.review_jobs import saved_review_failure

        return saved_review_failure(
            root,
            [
                r
                for r in rows
                if str(r.id) in root.state.get("reviews", {}).values()
                and r.result
                and not r.result.get("acceptable")
            ],
        )
    if failure.get("code") != "page_review_failed":
        return failure
    by_id = {str(row.id): row for row in rows}
    blocked = set(failure.get("page_ids", []))
    details = []
    for number, page in enumerate(root.input.get("pages", []), 1):
        sid = page["id"]
        if sid not in blocked:
            continue
        issues = {}
        for key in ("preflight_tasks", "dependency_reviews", "reviews"):
            review = by_id.get(root.state.get(key, {}).get(sid))
            report = (review.result or {}) if review else {}
            for issue in report.get("issues", []):
                if key == "reviews" and isinstance(issue, str) and not report.get("acceptable"):
                    issues.setdefault(issue, {"message": issue, "acceptance": ""})
                    continue
                if (
                    isinstance(issue, dict)
                    and issue.get("page_id") == sid
                    and issue.get("severity") == "error"
                ):
                    issues.setdefault(
                        issue["message"],
                        {"message": issue["message"], "acceptance": issue.get("acceptance", "")},
                    )
        visual = by_id.get(root.state.get("reviews", {}).get(sid))
        repair_instruction = (visual.result or {}).get("repair_instruction", "") if visual else ""
        details.append(
            {
                "page_id": sid,
                "page_number": number,
                "title": page.get("title", ""),
                "reason": root.state.get("fixed_failures", {}).get(sid, "审核未通过"),
                "issues": list(issues.values()),
                "repair_instruction": repair_instruction,
            }
        )
    return {**failure, "page_details": details}


def visual_repair_pages(root, rows):
    if (
        not tracks_image_results(root)
        or root.input.get("delivery_id")
        or root.input.get("image_action") == "review"
        or root.state.get("failure", {}).get("code") != "page_review_failed"
    ):
        return []
    blocked = root.state.get("fixed_failures", {})
    by_id = {str(row.id): row for row in rows}
    repairable = []
    for sid, reason in blocked.items():
        image = by_id.get(root.state.get("image", {}).get(sid))
        review = by_id.get(root.state.get("reviews", {}).get(sid))
        if (
            reason in VISUAL_FAILURES
            and image
            and image.status == "completed"
            and image.result
            and review
            and review.status == "completed"
            and review.result
            and not review.result.get("acceptable")
            and review.result.get("version_id") == image.result.get("id")
            and review.input.get("image_run_id") == str(image.id)
        ):
            repairable.append(sid)
    # A content blocker requires a revised brief. Never bypass that review gate.
    return repairable if set(repairable) == set(blocked) else []


async def recovery_plan(session, project, root, *, page_id=None):
    from app.modules.agents.orchestrator import ACTIVE

    rows = list(
        (await session.scalars(select(AgentRun).where(AgentRun.root_run_id == root.id))).all()
    )
    if root.executor_version == "multi-react-v1":
        current = {
            root.state.get(key)
            for key in (
                "coordinator_task",
                "baseline_task",
                "plan_review_task",
                "plan_task",
                "visual_system_task",
                "sample_review_task",
                "review_task",
            )
        }
        for key in (
            "drafts",
            "preflight_tasks",
            "dependency_reviews",
            "content",
            "design",
            "visual_plan",
            "image",
            "reviews",
        ):
            current.update(root.state.get(key, {}).values())
        edges = (
            await session.scalars(
                select(AgentDependency)
                .join(AgentRun, AgentRun.id == AgentDependency.downstream_id)
                .where(AgentRun.root_run_id == root.id)
            )
        ).all()
        while True:
            parents = {str(d.upstream_id) for d in edges if str(d.downstream_id) in current}
            if parents <= current:
                break
            current |= parents
        rows = [row for row in rows if str(row.id) in current]
    failed = [r for r in rows if retryable_child(root, r)]
    policy = workflow_limits(root)
    limits = {k: max(v, root.state.get("limits", {}).get(k, 0)) for k, v in policy.items()}
    usage = dict(root.state.get("usage", {}))
    fixed = tracks_image_results(root)
    if fixed:
        usage.update(await image_accounting(session, root))
    result = {
        "run_id": str(root.id),
        "eligible": False,
        "code": "not_retryable",
        "action": "none",
        "message": "任务当前不可继续",
        "failure": page_review_failure(root, rows),
        "no_images_generated": usage.get("image_completed", usage.get("images", 0)) == 0,
    }

    def blocked(code, message, action="none"):
        result.update(code=code, message=message, action=action)
        return result, rows, limits

    if root.input.get("delivery_id") and root.deadline <= datetime.now(UTC):
        return blocked("delivery_expired", "提交后 600 秒期限已到，已保存材料和完成产物", "restart")

    if root.execution_mode != "multi" or root.parent_run_id:
        return blocked("not_retryable", "请从多智能体根任务继续生成")
    if root.state.get("force_stopped"):
        return blocked("force_stopped", "任务已终止；重试将新建任务并复用可用成果", "restart")
    if root.status == "cancelled":
        return blocked("cancelled", "任务已取消；重试将新建任务并复用可用成果", "restart")
    if root.status == "waiting_user":
        return blocked("confirmation_required", "生图请求结果不确定，请在执行记录中确认是否重发")
    if root.status not in {"failed", "budget_exhausted"}:
        return result, rows, limits
    if not inputs_current(project, root):
        return blocked("inputs_changed", "大纲、资料或风格已更新，请按当前输入重新发起", "restart")
    if not root.input.get("preparation_only") and not root.input.get("workflow_phase"):
        latest = (project.image_deck or {}).get("workflow_review", {}).get("run_id")
        if is_image_method(root.skill_name) and latest and latest != str(root.id):
            return blocked("superseded", "已有后续图片任务，请使用最新任务的结果")
    active = await session.scalar(
        select(AgentRun.id).where(
            AgentRun.project_id == project.id,
            AgentRun.parent_run_id.is_(None),
            AgentRun.status.in_(ACTIVE),
            AgentRun.id != root.id,
        )
    )
    if active:
        return blocked("active_task", "项目已有其他活动任务，请先等待完成或取消")
    uncertain = set(
        await session.scalars(
            select(AgentCall.run_id).where(
                AgentCall.root_run_id == root.id,
                AgentCall.status.in_(["reserved", "external_outcome_unknown"]),
                AgentCall.kind == "image",
            )
        )
    )
    recoverable = {r.id for r in rows if r.stage == "image" and r.status != "completed"}
    if uncertain and (not fixed or not uncertain <= recoverable):
        return blocked("confirmation_required", "存在结果不确定的生图请求，请先确认是否重发")
    if uncertain:
        failed.extend(r for r in rows if r.id in uncertain and r not in failed)
    if root.input.get("image_action") == "review" and not failed:
        from app.modules.image_decks.review_jobs import needs_text_repair

        if page_id:
            return blocked("not_retryable", "请从复核任务继续自动处理未通过的页面")
        by_id = {str(r.id): r for r in rows}
        pending_repairs = [
            r
            for r in rows
            if str(r.id) in root.state.get("reviews", {}).values()
            and r.status == "completed"
            and r.result
            and not r.result.get("acceptable")
            and r.result.get("source_review", {}).get("acceptable") is True
            and needs_text_repair(root.state, r.input["page_id"], by_id)
        ]
        if pending_repairs:
            count = len(pending_repairs)
            if all(
                usage.get(key, 0) + required <= limits[key]
                for key, required in {
                    "model_calls": 5 * count,
                    "tool_calls": 3 * count,
                    "tokens": 8192 * count,
                }.items()
            ):
                result.update(
                    eligible=True,
                    code="automatic_text_repair",
                    action="resume",
                    message="继续原任务，由设计 Agent 自动修复并独立复核，无需重新生图",
                )
                return result, rows, limits
            return blocked("quota_exhausted", "剩余文字处理预算不足，审核意见和原图已保留")
        if result["failure"].get("code") == "review_rejected":
            return blocked(
                "review_rejected",
                "自动修复未能解决所有问题，请查看具体审核意见；原图及已通过页面已保留",
            )
    repairable = visual_repair_pages(root, rows)
    if failed or uncertain:
        repairable = []
    if page_id and page_id not in repairable:
        return blocked("not_retryable", "该页面当前不能单独修复")
    repair_pages = [page_id] if page_id else repairable
    if repairable:
        result["failure"]["repairable_page_ids"] = repairable
    if not failed and not repair_pages:
        if result["failure"].get("code") == "page_review_failed":
            if root.state.get("copy_policy_version", 0) < 2:
                return blocked(
                    "needs_changes",
                    "旧任务的文案补充和审核流程已更新，可以重试生成并复用已有成果，也可先按审核意见调整大纲。",
                    "restart",
                )
            return blocked(
                "needs_changes",
                "部分页面审核未通过，请查看具体页面和审核意见，调整大纲或补充资料后继续生成。已完成成果保留。",
            )
        coordinator = next(
            (r for r in rows if str(r.id) == root.state.get("coordinator_task")), None
        )
        if root.executor_version == "multi-react-v1" and (
            root.state.get("idle_cycles", 0) >= 2
            or (coordinator and (coordinator.result or {}).get("action") == "blocked")
        ):
            return blocked(
                "needs_changes",
                "自动修复已停止，请先调整大纲、资料或制作要求，再发起任务；已完成成果保留",
            )
        return blocked("no_failed_work", "没有可接续的失败子任务，请重新发起", "restart")
    if delivery_id := root.input.get("delivery_id"):
        from app.modules.agents.models import AgentDelivery

        delivery = await session.get(AgentDelivery, uuid.UUID(delivery_id))
        if delivery:
            delivery_usage = dict(delivery.state.get("usage", {}))
            if fixed:
                delivery_usage.update(
                    await image_accounting(session, root, delivery_id=delivery_id)
                )
            usage = {key: max(usage.get(key, 0), delivery_usage.get(key, 0)) for key in limits}
    requested = max(
        (
            r.state.get("failure", {}).get("requested", 0)
            for r in failed
            if r.state.get("failure", {}).get("code") == "tokens"
        ),
        default=0,
    )
    needs_image = any(r.stage in {"image", "assets"} and r.status != "completed" for r in rows)
    count = len(repair_pages) or 1
    for key, required in {
        "model_calls": count,
        "tool_calls": 2 * count if repair_pages else 1,
        "tokens": max(4096 * count, requested),
        **({"images": count} if needs_image or repair_pages else {}),
    }.items():
        if key == "images" and repair_pages:
            result["image_budget"] = {
                "used": usage.get("images", 0),
                "limit": limits["images"],
                "required_images": count,
                "additional_images": max(0, usage.get("images", 0) + count - limits["images"]),
                "page_ids": repair_pages,
            }
        if usage.get(key, 0) + required > limits[key]:
            label = {
                "model_calls": "模型调用",
                "tool_calls": "工具调用",
                "tokens": "Token",
                "images": "图片",
            }[key]
            if (
                repairable
                and usage.get(key, 0)
                + (2 if key == "tool_calls" else 4096 if key == "tokens" else 1)
                > limits[key]
            ):
                result["failure"]["repairable_page_ids"] = []
            if key == "images" and repair_pages:
                budget = result["image_budget"]
                return blocked(
                    "quota_exhausted",
                    f"已使用 {budget['used']} / {budget['limit']} 次生图额度；"
                    f"修复 {count} 页需要 {count} 次，"
                    f"可追加 {budget['additional_images']} 次额度后修复。"
                    "已有成果和累计用量保留。",
                )
            return blocked(
                "quota_exhausted", f"剩余{label}额度不足，请调整任务预算后再继续；累计用量不会清零"
            )
    result.update(
        eligible=True,
        code="visual_repair" if repair_pages else "resumable",
        action="resume",
        message=(
            f"继续修复 {len(repair_pages)} 页图片，使用上一版图片与审核意见，已通过的页面保留"
            if repair_pages
            else "恢复原任务，结果不确定的生图请求须确认重发，已有图片和调用记录均保留"
            if uncertain
            else "接续原任务并开启新的执行时段，只补做中断阶段，保留已完成成果和累计用量"
            if root.deadline and root.deadline <= datetime.now(UTC)
            else "接续原任务，只补做失败阶段，保留已完成成果和累计用量"
        ),
    )
    return result, rows, limits


def inputs_current(project, root):
    from app.modules.agents.contracts import fingerprint
    from app.modules.outlines.inputs import project_input_signature

    if root.input.get("preparation_only"):
        from app.modules.image_decks.content_center import project_context

        return bool(
            project.outline
            and project.outline.status == "confirmed"
            and fingerprint(project_context(project)) == root.input.get("preparation_hash")
        )
    if root.input.get("signature"):
        from app.modules.image_decks.service import signature

        return signature(project) == root.input["signature"]
    if root.input.get("input_version") != project_input_signature(project):
        return False
    if root.input.get("workflow_phase"):
        return True
    return bool(
        project.outline
        and project.outline.status == "confirmed"
        and project.outline.revision == root.input.get("outline_revision")
        and project.theme_id == root.input.get("theme_id")
        and project.theme_overrides == root.input.get("theme_overrides")
        and project.layout_mode == root.input.get("layout_mode")
        and project.content_density == root.input.get("content_density")
    )
