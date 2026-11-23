"""Image roles reuse the current planners, provider, sample policy and visual review."""

import hashlib
import uuid

import httpx
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.infrastructure.database.session import async_session_factory
from app.infrastructure.storage.media import load_image, media_key_from_url, media_url, store_image
from app.modules.agents import budgets
from app.modules.agents.models import AgentCall
from app.modules.agents.runtime import execution_context
from app.modules.image_decks.planner import (
    align_sample_style,
    image_prompt,
    plan_deck_design,
    plan_visual_slide,
    review_visual_slide,
)
from app.modules.image_decks.provider import SlideImageProvider, validate_image
from app.modules.image_decks.resources import planning_resources
from app.modules.image_decks.schemas import DeckDesignPlan


class ImageContentDraft(BaseModel):
    visible_text: list[str] = Field(min_length=1)
    speaker_notes: str
    gaps: list[str] = Field(default_factory=list)


def references(snapshot):
    key = snapshot.get("sample_key")
    return [load_image(key)] if key else []


def review_candidate(image, review):
    return {
        "version_id": image["id"],
        "sha256": image["sha256"],
        "url": image["url"],
        "visible_text": image["visible_text"],
        "gaps": image.get("gaps", []),
        "source_entries": image.get("source_entries", []),
        "issues": [
            {"severity": "error", "message": issue, "code": "visual_review"}
            for issue in (
                review["issues"] or [review.get("repair_instruction") or "图片审核未通过"]
            )
        ]
        if not review["acceptable"]
        else [],
    }


async def design_deck(chat, snapshot, instruction):
    refs = references(snapshot)
    if snapshot.get("design_plan"):
        design = DeckDesignPlan.model_validate(snapshot["design_plan"])
        if refs and snapshot.get("sample_version") != snapshot.get("design_sample_version"):
            design = await align_sample_style(chat, design, refs[0])
        return design.model_dump(mode="json")
    return (
        await plan_deck_design(
            chat,
            {
                "title": snapshot["title"],
                "pages": snapshot["pages"],
                "sources": snapshot["sources"],
                "style": snapshot["bundle"]["style_text"],
                "design_resources": planning_resources(snapshot["bundle"]),
                "user_instruction": instruction,
            },
            images=refs or None,
        )
    ).model_dump(mode="json")


async def content_page(chat, snapshot, page, feedback):
    import json

    draft = await chat.complete(
        ImageContentDraft,
        system=(
            "只输出 JSON visible_text、speaker_notes、gaps。根"
            "据页面大纲和材料写上屏文案和讲稿；封面文字不超过120个非空白字符，其他页不超过36"
            "0。讲稿不混入上屏文案。不能确认的事实列入gaps，不编造数值。"
        ),
        user=json.dumps(
            {
                "page": page,
                "sources": [
                    s
                    for s in snapshot["sources"]
                    if s["ref"] in page.get("source_refs", []) or s["ref"].startswith("R:")
                ],
                "feedback": feedback,
            },
            ensure_ascii=False,
        ),
        purpose="撰写图片页面文案",
        max_tokens=4000,
    )
    limit = 120 if page["position"] == 1 else 360
    if sum(len("".join(t.split())) for t in draft.visible_text) > limit:
        raise ValueError("上屏文案超过当前页文字限额")
    return draft.model_dump(mode="json")


async def plan_page(chat, snapshot, page, design, content, instruction):
    design = DeckDesignPlan.model_validate(design)
    direction = next(d for d in design.slides if d.page_id == page["id"])
    plan = await plan_visual_slide(
        chat,
        {
            "deck_title": snapshot["title"],
            "style": snapshot["bundle"]["style_text"],
            "design_rules": planning_resources(snapshot["bundle"]),
            "visual_system": design.visual_system,
            "core_message": design.core_message,
            "speaking_style": design.speaking_style,
            "direction": direction.model_dump(),
            "page": page,
            "text_budget": 120 if page["position"] == 1 else 360,
            "deck_outline": [
                {"title": p["title"], "objective": p.get("objective")} for p in snapshot["pages"]
            ],
            "sources": [
                s for s in snapshot["sources"] if s["ref"] in page.get("source_refs", [])
            ]
            + content.get("source_entries", []),
            "approved_content": content,
            "user_instruction": instruction + "\n必须逐字保留approved_content.visible_text；"
            "讲稿使用approved_content.speaker_notes。",
        },
    )
    if plan.visible_text != content["visible_text"]:
        raise ValueError("视觉计划修改了绑定的上屏文案，请重试设计任务")
    plan.speaker_notes = content["speaker_notes"]
    return {
        **plan.model_dump(mode="json"),
        "prompt": image_prompt(
            snapshot["bundle"]["style_text"],
            design,
            plan,
            style_reference=bool(
                references(snapshot) and snapshot["model_config"].get("references_enabled")
            ),
        ),
        "gaps": content.get("gaps", []),
        "source_entries": content.get("source_entries", []),
    }


async def generate_image(run, root, plan, worker, feedback=None):
    # A completed operation is reusable even if the process died before publishing its artifact.
    async with async_session_factory() as session:
        cached = await session.scalar(
            select(AgentCall)
            .where(
                AgentCall.run_id == run.id,
                AgentCall.kind == "image",
                AgentCall.status == "completed",
            )
            .order_by(AgentCall.created_at.desc())
        )
        if cached:
            return cached.data["result"]
    call_id = await budgets.reserve(run, "image")
    prompt = plan["prompt"]
    if feedback:
        prompt += "\nFix the following observed problems without changing approved text:\n" + str(
            feedback
        )
    refs = references(root.input) if root.input["model_config"].get("references_enabled") else []
    async with httpx.AsyncClient() as client:
        provider = worker.get("skill_image_provider") or SlideImageProvider(
            root.input["model_config"], client
        )
        data = await provider.generate(prompt, refs or None)
    width, height = validate_image(data)
    key = store_image(
        user_id=uuid.UUID(root.input["user_id"]),
        project_id=root.project_id,
        data=data,
        extension=".png",
    )
    result = {
        "id": uuid.uuid4().hex,
        "url": media_url(key),
        "prompt": prompt,
        "speaker_notes": plan["speaker_notes"],
        "visible_text": plan["visible_text"],
        "width": width,
        "height": height,
        "sha256": hashlib.sha256(data).hexdigest(),
        "model": root.input["model_config"]["model"],
        "text_model": root.input["text_model_config"]["model"],
        "review": {"acceptable": False, "issues": ["图片检查尚未完成"]},
        "gaps": plan.get("gaps", []),
        "source_entries": plan.get("source_entries", []),
    }
    await budgets.settle(run, call_id, data=result)
    await execution_context.get().emit("image_saved", {"message": "图片候选已保存，等待独立审核"})
    return result


async def review_image(chat, snapshot, image, design):
    review = await review_visual_slide(
        chat,
        data=load_image(media_key_from_url(image["url"])),
        visible_text=image["visible_text"],
        visual_system=design["visual_system"],
        references=references(snapshot),
        design_prompt=image["prompt"],
    )
    if image.get("gaps"):
        review.acceptable = False
        review.issues.extend(image["gaps"])
    return {**review.model_dump(mode="json"), "version_id": image["id"]}
