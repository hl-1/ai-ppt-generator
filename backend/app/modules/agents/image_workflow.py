"""Image roles reuse the current planners, provider, sample policy and visual review."""

import asyncio
import hashlib
import json
import time
import uuid

import httpx
from fastapi import HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.infrastructure.database.session import async_session_factory
from app.infrastructure.storage.media import load_image, media_key_from_url, media_url, store_image
from app.modules.agents import budgets
from app.modules.agents.models import AgentCall, AgentRun
from app.modules.agents.runtime import execution_context
from app.modules.image_decks.citations import (
    image_has_internal_refs,
    visible_copy,
    without_internal_refs,
)
from app.modules.image_decks.planner import (
    align_sample_style,
    image_prompt,
    plan_deck_design,
    plan_directions,
    plan_page_design,
    plan_sample_slide,
    plan_visual_prompt,
    plan_visual_slide,
    plan_visual_system,
    review_visual_slide,
)
from app.modules.image_decks.provider import (
    SlideImageNotSent,
    SlideImageProvider,
    SlideImageRequestRejected,
    validate_image,
)
from app.modules.image_decks.resources import planning_resources
from app.modules.image_decks.schemas import DeckDesignPlan, VisualSlidePlan


class ImageContentDraft(BaseModel):
    visible_text: list[str] = Field(min_length=1)
    speaker_notes: str
    gaps: list[str] = Field(
        default_factory=list, description="当前文案中无依据的事实或明确要求缺失的内容"
    )
    warnings: list[str] = Field(
        default_factory=list, description="不影响本页现有内容成立的资料提示"
    )


class SampleGapAssessment(BaseModel):
    blocking_gaps: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


async def reassess_sample_gaps(chat, snapshot, image):
    import json

    return await chat.complete(
        SampleGapAssessment,
        system=(
            "复核已有样张遗留的证据缺口，不修改图片或文案。只有本页已经声称但无来源的事实、"
            "与来源冲突或用户明确要求但缺失导致本页不能交付的内容，列入 blocking_gaps。"
            "本页没有引用的其他章节、未使用的实现细节、未提供官网更新时间等列入 warnings，"
            "不能因未提供整站资料而拒绝当前材料已支持的页面。仍须核对当前文案与来源，"
            "不能把实际缺乏依据的断言降为提示。只返回当前 Schema 的 JSON。"
        ),
        user=json.dumps(
            {
                "visible_text": image["visible_text"],
                "speaker_notes": image["speaker_notes"],
                "previous_gaps": image["gaps"],
                "sources": snapshot["sources"],
            },
            ensure_ascii=False,
        ),
        purpose="复核已有样张的资料缺口",
        max_tokens=3000,
    )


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
        "warnings": image.get("warnings", []),
        "gap_policy_version": image.get("gap_policy_version", 1),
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


def compact_outline(snapshot):
    return [
        {key: p[key] for key in ("id", "title", "objective", "page_role") if key in p}
        for p in snapshot["pages"]
    ]


def page_sources(snapshot, pages):
    refs = {ref for p in pages for ref in p.get("source_refs", [])}
    return [s for s in snapshot["sources"] if s["ref"] in refs or s["ref"].startswith("R:")]


async def design_deck(chat, snapshot, instruction):
    refs = references(snapshot)
    optimized = snapshot.get("image_pipeline_version", 1) >= 2
    pages = (
        [p for p in snapshot["pages"] if p["id"] in snapshot["targets"]]
        if optimized
        else snapshot["pages"]
    )
    if snapshot.get("design_plan"):
        design = DeckDesignPlan.model_validate(snapshot["design_plan"])
        if refs and snapshot.get("sample_version") != snapshot.get("design_sample_version"):
            design = await align_sample_style(chat, design, refs[0])
        if snapshot.get("image_pipeline_version", 1) >= 3:
            return design.model_dump(mode="json")
        missing = [p for p in pages if p["id"] not in {d.page_id for d in design.slides}]
        if missing:
            directions = await plan_directions(
                chat,
                {
                    "pages": missing,
                    "deck_outline": compact_outline(snapshot),
                    "visual_system": design.visual_system,
                    "core_message": design.core_message,
                    "planned_directions": [s.model_dump() for s in design.slides],
                    "sources": page_sources(snapshot, missing),
                    "user_instruction": instruction,
                },
            )
            design = design.model_copy(update={"slides": [*design.slides, *directions.slides]})
        return design.model_dump(mode="json")
    if snapshot.get("image_pipeline_version", 1) >= 3:
        system = await plan_visual_system(
            chat,
            {
                "title": snapshot["title"],
                "deck_outline": compact_outline(snapshot),
                "style": snapshot["bundle"]["style_text"],
                "design_resources": planning_resources(snapshot["bundle"]),
                "user_instruction": instruction,
            },
            images=refs or None,
        )
        return DeckDesignPlan(**system.model_dump()).model_dump(mode="json")
    return (
        await plan_deck_design(
            chat,
            {
                "title": snapshot["title"],
                "pages": pages,
                "sources": page_sources(snapshot, pages) if optimized else snapshot["sources"],
                **({"deck_outline": compact_outline(snapshot)} if optimized else {}),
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
            "只输出 JSON visible_text、speaker_notes、gaps、warnings。根"
            "据页面大纲和材料写上屏文案和讲稿；封面文字不超过120个非空白字符，其他页不超过36"
            "0。讲稿不混入上屏文案。不编造数值。gaps只记录当前文案中无依据的事实、"
            "与来源冲突或用户明确要求但缺失的关键内容。没有被本页声称的其他章节、"
            "未提供官网更新时间等仅记warnings；不能因缺少整站材料而阻塞来源已支持的概述。"
            "来源编号只用于内部追溯，不要将S1:3或R:等内部编号写入visible_text。"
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
    return {
        **draft.model_dump(mode="json"),
        "visible_text": visible_copy(draft.visible_text),
        "speaker_notes": without_internal_refs(draft.speaker_notes),
        "gap_policy_version": 2,
    }


async def plan_page(chat, snapshot, page, design, content, instruction):
    design = DeckDesignPlan.model_validate(design)
    if snapshot.get("image_pipeline_version", 1) >= 5:
        plan = VisualSlidePlan(
            prompt=(
                "Canvas: 16:9 slide.\nLayout and visual relationships:\n"
                + content["composition"]
                + "\nRender the exact approved text below; do not invent data or relationships."
            ),
            visible_text=content["visible_text"],
            speaker_notes=content["speaker_notes"],
        )
        return {
            **finalized_plan(snapshot, design, plan, content),
            **{k: content[k] for k in ("composition", "approval_key", "approval_hash")},
            "direction": {
                "page_id": page["id"],
                "role": page.get("page_role", "content"),
                "key_message": page.get("key_message") or page["title"],
                "composition": content["composition"],
            },
        }
    direction = next((d for d in design.slides if d.page_id == page["id"]), None)
    if snapshot.get("image_pipeline_version", 1) >= 3:
        prompt = await plan_page_design(
            chat,
            {
                "visual_system": design.visual_system,
                "core_message": design.core_message,
                "page": {k: v for k, v in page.items() if k != "source_refs"},
                "deck_outline": compact_outline(snapshot),
                "approved_visible_text": content["visible_text"],
                "user_instruction": instruction,
            },
        )
        plan = VisualSlidePlan(
            prompt=prompt.prompt,
            visible_text=content["visible_text"],
            speaker_notes=content["speaker_notes"],
        )
        return {
            **finalized_plan(snapshot, design, plan, content),
            "direction": prompt.direction.model_dump(mode="json"),
        }
    if direction is None:
        raise ValueError("视觉系统缺少本页构图")
    if snapshot.get("image_pipeline_version", 1) >= 2:
        prompt = await plan_visual_prompt(
            chat,
            {
                "visual_system": design.visual_system,
                "direction": direction.model_dump(),
                "approved_visible_text": content["visible_text"],
                "user_instruction": instruction,
            },
        )
        plan = VisualSlidePlan(
            prompt=prompt.prompt,
            visible_text=content["visible_text"],
            speaker_notes=content["speaker_notes"],
        )
        return finalized_plan(snapshot, design, plan, content)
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
            "sources": [s for s in snapshot["sources"] if s["ref"] in page.get("source_refs", [])]
            + content.get("source_entries", []),
            "approved_content": content,
            "user_instruction": instruction + "\n必须逐字保留approved_content.visible_text；"
            "讲稿使用approved_content.speaker_notes。",
        },
    )
    if plan.visible_text != content["visible_text"]:
        raise ValueError("视觉计划修改了绑定的上屏文案，请重试设计任务")
    plan.speaker_notes = content["speaker_notes"]
    return finalized_plan(snapshot, design, plan, content)


def finalized_plan(snapshot, design, plan, content):
    plan = plan.model_copy(update={"visible_text": visible_copy(plan.visible_text)})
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
        "warnings": content.get("warnings", []),
        "gap_policy_version": content.get("gap_policy_version", 1),
        "source_entries": content.get("source_entries", []),
        **(
            {"evidence": content.get("evidence", [])}
            if snapshot.get("image_pipeline_version", 1) >= 5
            else {}
        ),
    }


async def sample_bundle(chat, snapshot, instruction):
    page = next(p for p in snapshot["pages"] if p["id"] == snapshot["targets"][0])
    value = await plan_sample_slide(
        chat,
        {
            "title": snapshot["title"],
            "page": page,
            "deck_outline": compact_outline(snapshot),
            "sources": page_sources(snapshot, [page]),
            "style": snapshot["bundle"]["style_text"],
            "design_resources": planning_resources(snapshot["bundle"]),
            "approved_design": snapshot.get("design_plan"),
            "user_instruction": instruction,
            "text_budget": 120 if page["position"] == 1 else 360,
        },
        images=references(snapshot) or None,
    )
    design = DeckDesignPlan(
        core_message=value.core_message,
        visual_system=value.visual_system,
        speaking_style=value.speaking_style,
        slides=[value.direction],
    )
    if snapshot.get("design_plan"):
        previous = DeckDesignPlan.model_validate(snapshot["design_plan"])
        design = previous.model_copy(
            update={
                "slides": [s for s in previous.slides if s.page_id != page["id"]]
                + [value.direction]
            }
        )
    content = {
        "visible_text": visible_copy(value.visible_text),
        "speaker_notes": without_internal_refs(value.speaker_notes),
        "gaps": value.gaps + value.conflicts,
        "source_entries": [],
    }
    plan = VisualSlidePlan(
        prompt=without_internal_refs(value.prompt),
        visible_text=content["visible_text"],
        speaker_notes=content["speaker_notes"],
    )
    return {
        "visual_system": design.model_dump(mode="json"),
        "content": content,
        "visual_plan": finalized_plan(snapshot, design, plan, content),
        "evidence": {"gaps": value.gaps, "conflicts": value.conflicts},
    }


async def approved_source_review(run, root, plan):
    if root.input.get("image_pipeline_version", 1) < 4:
        return None
    async with async_session_factory() as session:
        streaming = root.input.get("image_pipeline_version", 1) >= 5
        from app.modules.agents.fixed_image import enabled, page_passed

        fixed = enabled(root)
        approval_id = (
            root.state["preflight_tasks"][run.input["page_id"]]
            if streaming
            else root.state["preflight_task"]
        )
        preflight = await session.get(AgentRun, uuid.UUID(approval_id))
        if (
            preflight.status != "completed"
            or (not streaming and preflight.result.get("content_run_ids") != root.state["content"])
            or (
                streaming
                and not (
                    page_passed(preflight.result, run.input["page_id"])
                    if fixed
                    else preflight.result.get("acceptable")
                )
            )
            or any(
                i["severity"] == "error" and (not fixed or i["page_id"] == run.input["page_id"])
                for i in preflight.result["issues"]
            )
        ):
            raise ValueError("当前文案尚未通过来源校验，未发送生图请求")
        content = await session.get(
            AgentRun, uuid.UUID(root.state["content"][run.input["page_id"]])
        )
        if plan["visible_text"] != content.result["visible_text"]:
            raise ValueError("生图文案与已审核版本不一致，未发送生图请求")
        if streaming:
            from app.modules.agents.contracts import fingerprint

            approved = preflight.result["pages"][run.input["page_id"]]
            if (
                fingerprint(preflight.result["pages"]) != preflight.result["content_hash"]
                or content.result["visible_text"] != approved["visible_text"]
                or plan["speaker_notes"] != approved["speaker_notes"]
                or plan.get("composition") != approved["composition"]
                or plan.get("approval_hash") != preflight.result["content_hash"]
                or plan.get("approval_key") != preflight.result["key"]
            ):
                raise ValueError("分片定稿或讲稿与审核版本不一致，未发送生图请求")
        if root.executor_version == "multi-react-v1":
            from app.modules.agents.react_scheduler import (
                candidate_review_pages,
                required_review_pages,
                valid_dependency_review,
            )

            sid = run.input["page_id"]
            full_scope = required_review_pages(root, sid)
            scope = (
                set(run.input["relation_scope"])
                if fixed and "relation_scope" in run.input
                else full_scope
            )
            if fixed and scope not in (full_scope, candidate_review_pages(root, root.state, sid)):
                raise ValueError("跨页候选审核范围已变化，未发送生图请求")
            rows = [preflight]
            for peer in scope:
                approval_id = root.state.get("preflight_tasks", {}).get(peer)
                cross_id = root.state.get("dependency_reviews", {}).get(peer)
                for row_id in {approval_id, cross_id} - {None}:
                    rows.append(await session.get(AgentRun, uuid.UUID(row_id)))
            by_id = {str(row.id): row for row in rows if row}
            if not valid_dependency_review(root, root.state, by_id, sid, scope=scope):
                raise ValueError("跨页关系尚未通过当前文案版本审核，未发送生图请求")
        return {
            "acceptable": True,
            "run_id": str(preflight.id),
            **(
                {"relation_pending": True}
                if root.executor_version == "multi-react-v1" and scope != full_scope
                else {}
            ),
            "issues": [
                i for i in preflight.result["issues"] if i["page_id"] == run.input["page_id"]
            ],
        }


async def generate_image(run, root, plan, worker, feedback=None, previous_image=None):
    if root.input.get("image_action") == "review":
        raise ValueError("复核发现图片需要修改，原图已保留；请按审核意见单独修复")
    source_review = await approved_source_review(run, root, plan)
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
            if image_has_internal_refs(cached.data["result"]):
                raise ValueError("已保存图片含内部来源编号，请重新生成本页")
            return cached.data["result"]
    if root.input.get("image_action") == "all" and not root.input.get("regenerate_all"):
        from app.modules.image_decks.recovery import assert_no_uncertain_images

        async with async_session_factory() as session:
            try:
                await assert_no_uncertain_images(session, root.project_id, [run.input["page_id"]])
            except HTTPException as error:
                raise ValueError(error.detail) from error
    prompt = plan["prompt"]
    if feedback:
        prompt += (
            "\nFix the following observed problems without changing approved text:\n"
            + json.dumps(feedback, ensure_ascii=False)
        )
    refs = references(root.input) if root.input["model_config"].get("references_enabled") else []
    if repair_version := run.input.get("repair_version_id"):
        if not previous_image or previous_image.get("id") != repair_version:
            raise ValueError("重绘必须绑定上一版图片")
        if root.input["model_config"].get("references_enabled"):
            previous_data = load_image(media_key_from_url(previous_image["url"]))
            if hashlib.sha256(previous_data).hexdigest() != previous_image["sha256"]:
                raise ValueError("上一版图片校验失败，无法重绘")
            prompt += (
                "\nReference image 1 is the exact previous candidate to correct. Edit only the "
                "reported problems; preserve all correct text, relationships and layout. "
                "Check the repaired relationships and arrow directions before returning "
                "the entire slide."
            )
            if refs:
                prompt += " Reference image 2 is the approved style sample only."
            refs = [previous_data, *refs]
    prompt = without_internal_refs(prompt)
    async with httpx.AsyncClient() as client:
        provider = worker.get("skill_image_provider") or SlideImageProvider(
            root.input["model_config"], client
        )
        started = time.monotonic()
        for attempt in range(3):
            call_id = await budgets.reserve(run, "image")
            try:
                data = await provider.generate(prompt, refs or None)
                break
            except SlideImageNotSent:
                await budgets.settle(run, call_id, data={"reason": "not_sent"}, status="failed")
                if attempt == 2:
                    raise
                await asyncio.sleep(attempt + 1)
            except SlideImageRequestRejected as error:
                await budgets.settle(
                    run, call_id, data={"http_status": error.status_code}, status="failed"
                )
                raise
        provider_ms = round((time.monotonic() - started) * 1000, 2)
    width, height = validate_image(data)
    key = await asyncio.to_thread(
        store_image,
        user_id=uuid.UUID(root.input["user_id"]),
        project_id=root.project_id,
        data=data,
        extension=".png",
    )
    result = {
        "id": uuid.uuid4().hex,
        "url": media_url(key),
        "prompt": prompt,
        "speaker_notes": without_internal_refs(plan["speaker_notes"]),
        "visible_text": visible_copy(plan["visible_text"]),
        "width": width,
        "height": height,
        "sha256": hashlib.sha256(data).hexdigest(),
        "model": root.input["model_config"]["model"],
        "text_model": root.input["text_model_config"]["model"],
        "review": {"acceptable": False, "issues": ["图片检查尚未完成"]},
        "gaps": plan.get("gaps", []),
        "warnings": plan.get("warnings", []),
        "gap_policy_version": plan.get("gap_policy_version", 1),
        "source_review": source_review,
        "source_entries": plan.get("source_entries", []),
        **(
            {"composition": plan["composition"], "evidence": plan.get("evidence", [])}
            if root.input.get("image_pipeline_version", 1) >= 5
            else {}
        ),
    }
    await budgets.settle(run, call_id, data=result)
    await execution_context.get().emit(
        "image_saved",
        {"message": "图片候选已保存，等待独立审核", "provider_ms": provider_ms},
    )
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
    # Evidence gaps belong to content review; redrawing identical text cannot fix them.
    return {**review.model_dump(mode="json"), "version_id": image["id"]}
