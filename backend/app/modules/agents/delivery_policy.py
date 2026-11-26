"""Server-owned automatic delivery choice and one wall clock from submission."""

import uuid
from datetime import UTC, datetime, timedelta

from app.modules.agents.fixed_image import POLICY
from app.modules.agents.models import AgentDelivery


def automatic(project):
    return (project.skill_session or {}).get("delivery", {}).get("execution_policy") == POLICY


def limits(pages):
    from app.core.config import get_settings

    cfg = get_settings()
    # The previous 40K/page allowance predates 64K review responses. Reuse the
    # project budget settings and cover two reviews plus one content response.
    per_page = max(
        cfg.agent_budget_tokens_per_page,
        2 * cfg.skill_review_max_output_tokens + cfg.skill_content_max_output_tokens,
    )
    batches = (pages + 2) // 3
    return {
        "model_calls": 8 + batches * 6 + pages * 2,
        "tool_calls": 30 + pages * 12,
        "images": pages + min(4, pages),
        "tokens": min(cfg.agent_budget_max_tokens, cfg.agent_budget_base_tokens + pages * per_page),
    }


def new_delivery(project, submitted_at=None):
    now = datetime.now(UTC)
    # A client timestamp can include request transit, but cannot extend the deadline.
    start = min(submitted_at, now) if submitted_at else now
    row = AgentDelivery(
        id=uuid.uuid4(),
        project_id=project.id,
        deadline=start + timedelta(seconds=600),
        state={"limits": limits(project.page_count), "usage": {}, "attempts": {}},
    )
    return row, {
        "id": str(row.id),
        "execution_policy": POLICY,
        "submitted_at": start.isoformat(),
        "deadline": row.deadline.isoformat(),
        "status": "receiving",
        "auto_complete": True,
    }


def call_timeout(run, root):
    if root.input.get("execution_policy") != POLICY:
        return None
    remaining = (root.deadline - datetime.now(UTC)).total_seconds()
    stage = run.stage
    if not root.input.get("delivery_id"):
        # Interactive roots have separate user confirmations and clocks. They do
        # not own the automatic delivery's first-150-second preparation budget.
        from app.core.config import get_settings

        cfg = get_settings()
        cap = (
            cfg.skill_image_timeout_seconds
            if stage == "image"
            else root.input.get("text_model_config", {}).get(
                "timeout_seconds", cfg.skill_llm_timeout_seconds
            )
        )
        return max(0, min(cap, remaining))
    cap, reserve = {
        "image": (120, 50),
        "review_image": (30, 20),
        "review": (15, 5),
        "outline_draft": (35, 450),
        "content_baseline": (5, 450),
        "visual_system": (30, 450),
        "content_plan_review": (20, 450),
        "content_batch": (35, 450),
        "content_batch_review": (20, 450),
        "dependency_review": (20, 450),
        "content_research": (15, 450),
    }.get(stage, (15, 20))
    # Content repairs share the first 150 seconds; never consume the image reserve.
    return max(0, min(cap, remaining - reserve))
