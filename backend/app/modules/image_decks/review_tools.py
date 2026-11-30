"""Read-only review tools bound to one frozen image and the reviewer role."""

import asyncio
import copy

from langchain_core.tools import tool

from app.infrastructure.storage.media import media_key_from_url
from app.modules.agents import image_workflow
from app.modules.agents.native import review_candidates
from app.modules.agents.registry import AgentSpec
from app.modules.agents.runtime import execution_context
from app.modules.agents.skills import Skill
from app.modules.image_decks.recovery import _image_digest


def build_saved_review_tool(run, root, chat, image, design):
    spec = AgentSpec.model_validate(run.agent_spec)
    if (
        run.agent_role != "reviewer"
        or run.stage not in {"review_image", "saved_review"}
        or "review_saved_slide" not in spec.tools_for(Skill.model_validate(run.skill))
        or root.input.get("image_action") != "review"
    ):
        raise ValueError("已有图片复核工具只允许审核 Agent 在复核任务中调用")
    page_id = run.input["page_id"]
    frozen = root.input.get("saved_candidates", {}).get(page_id, {}).get("version")
    bound = run.input.get("repair_candidate") or frozen
    if run.input.get("repair_candidate") and (
        not frozen
        or image.get("repair", {}).get("method") != "automatic-text-repair-v1"
        or image["repair"].get("original_version") != frozen["id"]
        or image.get("visible_text") != frozen.get("visible_text")
    ):
        raise ValueError("修复候选与原图或已审核文案不一致")
    if not bound or any(
        bound.get(key) != image.get(key)
        for key in ("id", "url", "sha256", "prompt", "visible_text")
    ):
        raise ValueError("待复核图片与本次任务冻结的版本不一致")
    image = copy.deepcopy(image)

    @tool
    async def review_saved_slide(page_id: str, version_id: str) -> dict:
        """依据当前图片文案、像素和原始资料独立复核指定版本，返回通过状态和具体问题。

        只能检查绑定的 page_id/version_id；不修改图片、不生成新图、不放宽导出条件。
        返回 acceptable、issues、version_id、visual_review 和 source_review。
        """
        if page_id != run.input["page_id"] or version_id != image["id"]:
            raise ValueError("页面或版本不在本次复核授权范围内")
        context = execution_context.get()
        context.check_budget()
        key = f"{page_id}:{version_id}:{image['sha256']}"
        cached = context.state.setdefault("saved_image_reviews", {})
        if key in cached:
            return copy.deepcopy(cached[key])
        await context.emit(
            "tool_started",
            {
                "tool": "review_saved_slide",
                "page_id": page_id,
                "version_id": version_id,
                "message": "审核 Agent 正在复核已保存的图片与来源",
            },
        )
        media_key = media_key_from_url(image["url"])
        if not media_key or await asyncio.to_thread(_image_digest, media_key) != image["sha256"]:
            raise ValueError("待复核图片校验失败，原图已保留")
        # Reassess current claims from primary sources, without old review flags or gap lists.
        candidate = {key: image[key] for key in ("visible_text", "speaker_notes") if key in image}
        candidate["visible_text"] = image.get("review_visible_text", image["visible_text"])
        sources = {s["ref"]: s for s in root.input.get("sources", [])}
        for source in image.get("source_entries", []):
            sources[source["ref"]] = {**source, **sources.get(source["ref"], {})}
        report = await review_candidates(
            chat,
            {page_id: candidate},
            list(sources.values()),
            content_only=True,
        )
        source_review = {
            "acceptable": not any(i["severity"] == "error" for i in report["issues"]),
            "issues": report["issues"],
            "run_id": str(run.id),
        }
        # Visual review sees the actual pixels and current copy, not prior audit instructions.
        review = await image_workflow.review_image(
            chat,
            {**root.input, "sample_key": None},
            {**image, "prompt": "", "visible_text": candidate["visible_text"]},
            design,
        )
        visual_reasons = review.get("issues") or ["图片可读性检查未通过"]
        visual_issues = [
            {
                "severity": "error",
                "owner": "design",
                "page_id": page_id,
                "message": issue,
                "acceptance": review.get("repair_instruction", ""),
            }
            for issue in visual_reasons
            if not review["acceptable"]
        ]
        result = {
            "acceptable": source_review["acceptable"] and review["acceptable"],
            "version_id": version_id,
            "page_id": page_id,
            "page_position": run.input.get("page_position"),
            "visual_review": review,
            "source_review": source_review,
            "issues": [*report["issues"], *visual_issues],
            "method": "review-saved-slide-v2",
        }
        cached[key] = result
        await context.emit(
            "tool_completed",
            {
                "tool": "review_saved_slide",
                "page_id": page_id,
                "version_id": version_id,
                "result": result,
                "message": "已有图片复核通过" if result["acceptable"] else "已有图片需要修改",
            },
        )
        return copy.deepcopy(result)

    return review_saved_slide
