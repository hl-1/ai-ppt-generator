"""Server-owned automatic delivery choice and one wall clock from submission."""

import uuid
from datetime import UTC, datetime, timedelta
from math import ceil

from fastapi import HTTPException
from sqlalchemy import select, text

from app.modules.agents.fixed_image import POLICY
from app.modules.agents.models import AgentDelivery, AgentRun

DEADLINE_SECONDS = 600
PAGE_BATCH_SIZE = 3
MAX_REDRAW_PAGES = 4
STAGE_BUDGETS = {
    "outline_draft": 35,
    "content_baseline": 5,
    "visual_system": 30,
    "content_plan_review": 20,
    "content_batch": 35,
    "content_batch_review": 20,
    "dependency_review": 20,
    "content_research": 15,
    "approved_content": 15,
    "visual_plan": 15,
    "review_image": 30,
    "review": 15,
}
PUBLISH_RESERVE_SECONDS = 20
# New deliveries allow slow individual calls to consume spare time. The estimate
# and the actual time to reach the shared deadline are accounted for separately.
STAGE_TIMEOUTS = {
    "outline_draft": 90,
    "visual_system": 60,
    "content_plan_review": 60,
    "content_batch": 90,
    "content_batch_review": 60,
    "dependency_review": 60,
    "image": 120,
    "review_image": 60,
    "auto_text_repair": 60,
}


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
    batches = ceil(pages / PAGE_BATCH_SIZE)
    return {
        "model_calls": 8 + batches * 6 + pages * 2,
        "tool_calls": 30 + pages * 12,
        "images": pages + min(MAX_REDRAW_PAGES, pages),
        "tokens": min(cfg.agent_budget_max_tokens, cfg.agent_budget_base_tokens + pages * per_page),
    }


def capacity_plan(pages, remaining=DEADLINE_SECONDS, *, text_slots=None, image_slots=None):
    """Estimate request waves using configured slots and stage planning budgets."""
    from app.core.config import get_settings

    cfg = get_settings()
    text_slots = min(pages, text_slots or cfg.skill_delivery_text_concurrency)
    image_slots = min(pages, image_slots or cfg.skill_delivery_image_concurrency)
    batches = ceil(pages / PAGE_BATCH_SIZE)
    redraws = min(MAX_REDRAW_PAGES, pages)
    image_waves = ceil(pages / image_slots)
    redraw_waves = ceil(redraws / image_slots)
    copy_wave = STAGE_BUDGETS["content_batch"] + STAGE_BUDGETS["content_batch_review"]
    parts = {
        "outline_and_shared": STAGE_BUDGETS["outline_draft"]
        + max(
            STAGE_BUDGETS["visual_system"],
            STAGE_BUDGETS["content_baseline"] + STAGE_BUDGETS["content_plan_review"],
        ),
        "content": ceil(batches / text_slots) * copy_wave,
        "local_copy_repair": copy_wave,
        "cross_page": STAGE_BUDGETS["dependency_review"],
        "image": (image_waves + redraw_waves) * cfg.skill_delivery_image_estimate_seconds,
        "image_review": (ceil(pages / text_slots) + ceil(redraws / text_slots))
        * STAGE_BUDGETS["review_image"],
        "publish": PUBLISH_RESERVE_SECONDS,
        "queue_and_overhead": 60,
    }
    estimated = sum(parts.values())
    return {
        "pages": pages,
        "text_concurrency": text_slots,
        "image_concurrency": image_slots,
        "image_waves": image_waves,
        "redraw_waves": redraw_waves,
        "stages_seconds": parts,
        "estimated_seconds": estimated,
        "remaining_seconds": max(0, int(remaining)),
        "eligible": estimated <= remaining,
    }


def capacity_error(plan):
    return (
        f"当前并发下，{plan['pages']} 页预计需 {plan['estimated_seconds']} 秒，"
        f"本次交付剩余 {plan['remaining_seconds']} 秒。"
        "材料已保存，未启动生成。可减少页数或在容量恢复后重新提交。"
    )


async def check_capacity(session, project, deadline):
    from app.core.config import get_settings
    from app.infrastructure.llm.skill import skill_api_key
    from app.modules.agents.service import TERMINAL
    from app.modules.image_decks.provider import api_key

    # Serialize estimates against the same provider pools. Count each active
    # delivery once, including during the handoff from outline to images.
    await session.execute(text("SELECT pg_advisory_xact_lock(3917303)"))
    now = datetime.now(UTC)
    remaining = (deadline - now).total_seconds()
    if not 5 <= project.page_count <= 20:
        raise HTTPException(422, "自动整稿支持 5–20 页")
    plan = capacity_plan(project.page_count, remaining)
    if not plan["eligible"]:
        raise HTTPException(409, capacity_error(plan))
    if not skill_api_key() or not api_key():
        raise HTTPException(503, "文本或生图服务尚未配置，材料已保存")
    active = dict(
        (
            await session.execute(
                select(
                    AgentRun.input["delivery_id"].astext,
                    AgentRun.input["delivery_capacity"],
                ).where(
                    AgentRun.root_run_id.is_(None),
                    AgentRun.project_id != project.id,
                    AgentRun.status.not_in(TERMINAL),
                    AgentRun.deadline > now,
                    AgentRun.input["delivery_capacity"].astext.is_not(None),
                )
            )
        ).all()
    )
    cfg = get_settings()
    text_slots = cfg.skill_delivery_text_concurrency - sum(
        plan["text_concurrency"] for plan in active.values()
    )
    image_slots = cfg.skill_delivery_image_concurrency - sum(
        plan["image_concurrency"] for plan in active.values()
    )
    if min(text_slots, image_slots) <= 0:
        raise HTTPException(503, "自动整稿容量正忙，材料已保存，可以稍后重试")
    plan = capacity_plan(
        project.page_count, remaining, text_slots=text_slots, image_slots=image_slots
    )
    if not plan["eligible"]:
        raise HTTPException(503, "空闲生成容量不足以按时完成，材料已保存，可以稍后重试")
    return plan


def new_delivery(project, submitted_at=None, *, delivery_id=None):
    now = datetime.now(UTC)
    # A client timestamp can include upload transit, but cannot extend the deadline.
    start = min(submitted_at, now) if submitted_at else now
    row = AgentDelivery(
        id=delivery_id or uuid.uuid4(),
        project_id=project.id,
        deadline=start + timedelta(seconds=DEADLINE_SECONDS),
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
    if root.input.get("delivery_capacity"):
        stage_cap = STAGE_TIMEOUTS.get(stage, STAGE_BUDGETS.get(stage, 15))
        reserve = 5 if stage == "review" else PUBLISH_RESERVE_SECONDS
        return max(0, min(stage_cap, remaining - reserve))
    cap, reserve = {
        "image": (120, 50),
        "review_image": (30, 20),
        "auto_text_repair": (60, 50),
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
