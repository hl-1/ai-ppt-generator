"""Independent saved-page audits; one failed page never blocks another page."""

import copy
from datetime import UTC, datetime

from app.core.config import get_settings
from app.modules.agents import outbox
from app.modules.agents.budgets import root_limits
from app.modules.agents.service import TERMINAL, add_event

TEXT_REPAIR_POLICY_VERSION = 2


def needs_text_repair(state, sid, by_id):
    previous = by_id.get(state.get("local_text_repairs", {}).get(sid))
    return previous is None or (
        previous.status == "completed"
        and not (previous.result or {}).get("repaired")
        and previous.input.get("text_repair_policy_version", 0) < TEXT_REPAIR_POLICY_VERSION
    )


def saved_review_failure(root, rejected=()):
    """Also explain historical review roots that did not persist a failure code."""
    result = root.result or {}
    if root.input.get("image_action") != "review" or not (
        result.get("rejected") or result.get("execution_failures")
    ):
        return root.state.get("failure", {})
    reports = {c.input["page_id"]: c.result for c in rejected}
    issues = result.get("review", {}).get("issues", [])
    ids = set(reports) | {i["page_id"] for i in issues if i.get("severity") == "error"}
    details = []
    for number, page in enumerate(root.input.get("pages", []), 1):
        sid = page["id"]
        if sid not in ids:
            continue
        report = reports.get(sid, {})
        details.append(
            {
                "page_id": sid,
                "page_number": page.get("position") or number,
                "title": page.get("title", ""),
                "reason": root.state.get("local_repair_reasons", {}).get(sid)
                or (
                    "自动文字修复后仍未通过审核"
                    if sid in root.state.get("local_text_repairs", {})
                    else "图片审核未通过"
                ),
                "issues": [
                    {"message": i["message"], "acceptance": i.get("acceptance", "")}
                    for i in issues
                    if i.get("page_id") == sid and i.get("severity") == "error"
                ],
                "repair_instruction": report.get("visual_review", {}).get("repair_instruction", ""),
            }
        )
    return {
        "code": "review_execution_failed"
        if result.get("execution_failures")
        else "review_rejected",
        "message": root.error or "部分页面复核未通过，已保留具体审核意见",
        "page_ids": sorted(ids),
        "page_details": details,
    }


def project_review_failures(state, root, children):
    """Keep model execution failures separate from the last valid review verdict."""
    frozen = root.input.get("saved_candidates", {})
    for child in children:
        if child.status not in TERMINAL or child.status == "completed":
            continue
        page_id = child.input.get("page_id")
        expected = frozen.get(page_id, {}).get("version", {})
        page = next((p for p in state.get("pages", []) if p["id"] == page_id), None)
        if not page or page.get("url") != expected.get("url"):
            continue
        page.update(
            status="awaiting_review",
            stage="awaiting_review",
            error=None,
            review_attempt={
                "status": "error",
                "run_id": str(root.id),
                "version_id": expected["id"],
                "error": child.error or "复核执行未完成，请重试",
            },
        )


async def initialize_reviews(session, root):
    from app.modules.agents.orchestrator import node

    reviews = {}
    for page_id in root.input["targets"]:
        child = await node(
            session,
            root,
            f"saved-review:{page_id}",
            "reviewer",
            "saved_review",
            {"page_id": page_id},
        )
        reviews[page_id] = str(child.id)
    root.state = {
        **root.state,
        "graph_initialized": True,
        "review_pipeline_version": 2,
        "limits": root_limits(len(reviews)),
        "reviews": reviews,
        "targets": root.input["targets"],
        "progress": "正在逐页复核已有图片",
    }
    root.status, root.stage = "waiting_dependencies", "saved_review"
    root.lease_owner, root.lease_until = None, None
    await add_event(
        session,
        root,
        "graph_ready",
        {
            "message": "正在逐页复核已有图片",
            "total": len(reviews),
        },
    )


async def advance_reviews(session, project, root, children):
    from app.modules.agents.orchestrator import finish_root, node, role_progress

    state = copy.deepcopy(root.state)
    by_id = {str(c.id): c for c in children}
    repairs = state.setdefault("local_text_repairs", {})
    for sid, review_id in list(state["reviews"].items()):
        review = by_id[review_id]
        report = review.result or {}
        if (
            review.status != "completed"
            or report.get("acceptable")
            or report.get("source_review", {}).get("acceptable") is not True
            or review.input.get("repair_candidate")
        ):
            continue
        repair = by_id.get(repairs.get(sid))
        if needs_text_repair(state, sid, by_id):
            repair = await node(
                session,
                root,
                f"saved-text-repair:{sid}:v{TEXT_REPAIR_POLICY_VERSION}",
                "design",
                "auto_text_repair",
                {
                    "page_id": sid,
                    "original": root.input["saved_candidates"][sid]["version"],
                    "review": report,
                    "text_repair_policy_version": TEXT_REPAIR_POLICY_VERSION,
                },
            )
            repairs[sid] = str(repair.id)
            state.setdefault("local_repair_reasons", {}).pop(sid, None)
            by_id[str(repair.id)] = repair
            children.append(repair)
            deck = copy.deepcopy(project.image_deck)
            page = next(p for p in deck["pages"] if p["id"] == sid)
            page.update(status="generating", stage="repairing", error=None)
            project.image_deck = deck
            await add_event(
                session,
                root,
                "repair_started",
                {"page_id": sid, "message": "设计 Agent 正在自动修复文字，完成后继续独立复核"},
            )
        if repair.status == "completed" and repair.result.get("repaired"):
            child = await node(
                session,
                root,
                f"saved-repaired-review:{sid}",
                "reviewer",
                "saved_review",
                {"page_id": sid, "repair_candidate": repair.result["candidate"]},
            )
            state["reviews"][sid] = str(child.id)
            by_id[str(child.id)] = child
            children.append(child)
        elif repair.status == "completed":
            state.setdefault("local_repair_reasons", {})[sid] = repair.result.get(
                "reason", "无法可靠修复"
            )
    root.state = state

    cfg = get_settings()
    active = [c for c in children if c.status in {"queued", "running"}]
    slots = max(1, min(cfg.slide_concurrency, cfg.skill_llm_concurrency)) - len(active)
    now = datetime.now(UTC)
    pending = sorted(
        (
            c
            for c in children
            if c.status == "pending"
            and (
                not c.state.get("not_before")
                or datetime.fromisoformat(c.state["not_before"]) <= now
            )
        ),
        key=lambda c: c.input.get("page_position") or 0,
    )
    for child in pending[: max(0, slots)]:
        child.status = "queued"
        await outbox.enqueue(session, child)
    current = [by_id[rid] for rid in state["reviews"].values()]
    done = [c for c in current if c.status in TERMINAL]
    reviewed = [c for c in done if c.status == "completed" and c.result is not None]
    passed = [c for c in reviewed if c.result.get("acceptable")]
    rejected = [c for c in reviewed if not c.result.get("acceptable")]
    errors = [c for c in done if c not in reviewed]
    errors.extend(
        c
        for c in children
        if c.stage == "auto_text_repair" and c.status in TERMINAL and c.status != "completed"
    )
    root.state = {
        **root.state,
        "role_progress": role_progress(children),
        "progress": f"已处理 {len(done)}/{len(current)} 页，{len(passed)} 页通过"
        + (f"，{len(errors)} 页执行失败" if errors else ""),
    }
    if any(c.stage == "auto_text_repair" and c.status not in TERMINAL for c in children):
        root.state = {**root.state, "progress": "正在自动修复未通过页面，随后继续独立复核"}
    if all(c.status in TERMINAL for c in children):
        state = copy.deepcopy(project.image_deck)
        project_review_failures(state, root, errors)
        execution_errors = {c.input.get("page_id") for c in errors}
        for child in rejected:
            page = next(p for p in state["pages"] if p["id"] == child.input["page_id"])
            if page["id"] not in execution_errors:
                page.update(status="failed", stage="failed", error="本页有待处理的审核意见")
        project.image_deck = state
        root.result = {
            "image_deck": True,
            "attempted": len(done),
            "reviewed": len(reviewed),
            "passed": len(passed),
            "rejected": len(rejected),
            "execution_failures": [
                {
                    "page_id": c.input.get("page_id"),
                    "position": c.input.get("page_position"),
                    "message": c.error or "复核执行未完成，请重试",
                }
                for c in errors
            ],
            "review": {"issues": [i for c in reviewed for i in c.result.get("issues", [])]},
        }

        def positions(items):
            return "、".join(
                str(p or "未知")
                for p in sorted((c.input.get("page_position") for c in items), key=lambda p: p or 0)
            )

        message = f"复核结果：{len(passed)} 页通过"
        if rejected:
            message += f"；第 {positions(rejected)} 页审核不通过"
        if errors:
            message += f"；第 {positions(errors)} 页执行失败，请重试"
        failed = bool(rejected or errors)
        if failed:
            root.state = {**root.state, "failure": saved_review_failure(root, rejected)}
        if not failed:
            root.state = {**root.state, "progress": f"复核完成：{len(passed)} 页通过"}
        await finish_root(
            session, project, root, "failed" if failed else "completed", message if failed else None
        )
