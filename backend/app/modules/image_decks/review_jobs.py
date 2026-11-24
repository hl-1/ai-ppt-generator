"""Independent saved-page audits; one failed page never blocks another page."""

import copy
from datetime import UTC, datetime

from app.core.config import get_settings
from app.modules.agents import outbox
from app.modules.agents.budgets import root_limits
from app.modules.agents.service import TERMINAL, add_event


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
    from app.modules.agents.orchestrator import finish_root, role_progress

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
    done = [c for c in children if c.status in TERMINAL]
    reviewed = [c for c in done if c.status == "completed" and c.result is not None]
    passed = [c for c in reviewed if c.result.get("acceptable")]
    rejected = [c for c in reviewed if not c.result.get("acceptable")]
    errors = [c for c in done if c not in reviewed]
    root.state = {
        **root.state,
        "role_progress": role_progress(children),
        "progress": f"已处理 {len(done)}/{len(children)} 页，{len(passed)} 页通过"
        + (f"，{len(errors)} 页执行失败" if errors else ""),
    }
    if len(done) == len(children):
        state = copy.deepcopy(project.image_deck)
        project_review_failures(state, root, errors)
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
        if not failed:
            root.state = {**root.state, "progress": f"复核完成：{len(passed)} 页通过"}
        await finish_root(
            session, project, root, "failed" if failed else "completed", message if failed else None
        )
