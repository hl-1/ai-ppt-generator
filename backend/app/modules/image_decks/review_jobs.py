"""Independent saved-page audits; one failed page never blocks another page."""

from datetime import UTC, datetime

from app.core.config import get_settings
from app.modules.agents import outbox
from app.modules.agents.budgets import root_limits
from app.modules.agents.service import TERMINAL, add_event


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
    passed = [c for c in done if c.status == "completed" and (c.result or {}).get("acceptable")]
    root.state = {
        **root.state,
        "role_progress": role_progress(children),
        "progress": f"已复核 {len(done)}/{len(children)} 页，{len(passed)} 页通过",
    }
    if len(done) == len(children):
        failed = [c.input.get("page_position") for c in done if c not in passed]
        root.result = {
            "image_deck": True,
            "reviewed": len(done),
            "passed": len(passed),
            "review": {"issues": [i for c in done for i in (c.result or {}).get("issues", [])]},
        }
        message = (
            (
                f"复核完成：{len(passed)}/{len(done)} 页通过；第 "
                + "、".join(str(p or "未知") for p in sorted(failed, key=lambda p: p or 0))
                + " 页需处理"
            )
            if failed
            else None
        )
        if not failed:
            root.state = {**root.state, "progress": f"复核完成：{len(passed)} 页通过"}
        await finish_root(session, project, root, "failed" if failed else "completed", message)
