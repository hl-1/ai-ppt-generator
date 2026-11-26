"""Content and design exchange immutable candidates; neither writes Slide rows."""

import copy
import json

from pydantic import BaseModel

from app.engine.content.slide_draft import FlexSlideDraft, SlideDraft
from app.engine.layout.flex_layout import FlexContainer, iter_leaf_block_ids
from app.engine.layout.layout import get_layout
from app.infrastructure.llm.base import SlideGenerationInput
from app.modules.agents.contracts import PageContentDraft, ReviewIssue, ReviewReport, fingerprint
from app.modules.decks.workflow import build_slide_workflow, prepare_slide_input


class DesignLayout(BaseModel):
    layout_tree: FlexContainer


def with_evidence(payload, entries):
    payload = copy.deepcopy(payload)
    known = {section["ref"] for section in payload["sections"]}
    for entry in entries:
        if entry["ref"] not in known:
            payload["sections"].append(
                {
                    "ref": entry["ref"],
                    "text": entry.get("text", ""),
                    "heading": entry.get("title") or entry.get("heading"),
                    "level": entry.get("level", 0),
                    "locator": entry.get("url") or entry.get("locator", ""),
                }
            )
            known.add(entry["ref"])
    return payload


async def draft_content(chat, payload, feedback=None):
    page = prepare_slide_input(SlideGenerationInput.model_validate(payload))
    # Structured travel facts remain the responsibility of the existing domain renderer.
    if page.travel_context:
        from app.infrastructure.llm.slide import DeepSeekSlideGenerator

        draft = await DeepSeekSlideGenerator(chat=chat).generate(page)
        blocks = draft.model_dump(mode="json")["blocks"]
        for block in blocks:
            if "slot_id" in block:
                block["id"] = block.pop("slot_id")
        result = PageContentDraft(blocks=blocks, speaker_notes=draft.speaker_notes or "")
    else:
        fixed = page.layout_mode == "fixed"
        result = await chat.complete(
            PageContentDraft,
            system=(
                "输出 JSON 内容草稿，不输出布局树。blocks 使用唯一 id，正文不得与其他页重复。"
                "id=title 的 text 为标题；其余块按内容选类型。数值必须有来源，"
                "每项 claims.source_refs 仅使用提供的材料 ref。不能确认的事实放 gaps，不能猜测。"
                "讲稿与上屏文本分开。不要求固定摘要页、决策页或卡片。"
                + ("固定布局的块 id 必须等于给定槽位 id，类型和容量遵守槽位。" if fixed else "")
            ),
            user=json.dumps(
                {
                    "page": page.model_dump(mode="json", exclude={"blueprint"}),
                    "brief": page.blueprint.model_dump(exclude={"page_count_reason"}),
                    "slots": get_layout(page.layout_id).model_dump(mode="json") if fixed else None,
                    "feedback": feedback,
                },
                ensure_ascii=False,
            ),
            purpose="撰写页面内容",
            max_tokens=6000,
        )
    ids = [b.id for b in result.blocks]
    if len(ids) != len(set(ids)):
        raise ValueError("内容块编号重复")
    refs = {s.ref for s in page.sections}
    if any(ref not in refs for claim in result.claims for ref in claim.source_refs):
        raise ValueError("内容引用未绑定的来源")
    return result.model_dump(mode="json")


async def draft_design(chat, payload, content, slide_id, theme, feedback=None):
    sources = content.get("source_entries", [])
    payload = with_evidence(payload, sources)
    page = prepare_slide_input(SlideGenerationInput.model_validate(payload))
    content = PageContentDraft.model_validate(content)
    blocks = [b.model_dump(mode="json") for b in content.blocks]
    if page.layout_mode == "flex":
        layout = await chat.complete(
            DesignLayout,
            system=(
                "只输出 JSON layout_tree，叶子 block_id 恰好覆盖输入全部块"
                " id 一次。不得修改内容。树深度不超过3，row最多4个子节点。根据内容安排清晰的"
                "阅读顺序和留白。"
            ),
            user=json.dumps(
                {"title": page.page_title, "blocks": blocks, "feedback": feedback},
                ensure_ascii=False,
            ),
            purpose="设计页面布局",
            max_tokens=4000,
        )
        leaves = list(iter_leaf_block_ids(layout.layout_tree))
        if set(leaves) != {b["id"] for b in blocks} or len(leaves) != len(blocks):
            raise ValueError("设计布局未完整保留内容块")
        draft = FlexSlideDraft(
            blocks=blocks, layout_tree=layout.layout_tree, speaker_notes=content.speaker_notes
        )
    else:
        slots = [{"slot_id": b.pop("id"), **b} for b in copy.deepcopy(blocks)]
        draft = SlideDraft(blocks=slots, speaker_notes=content.speaker_notes)
        from app.infrastructure.llm.slide import DeepSeekSlideGenerator

        DeepSeekSlideGenerator(chat=chat)._validate_draft(draft, get_layout(page.layout_id))
    result = await build_slide_workflow(None).ainvoke(
        {
            "input": page,
            "draft": draft,
            "slide_id": str(slide_id),
            "theme_id": theme["id"],
            "theme_overrides": theme["overrides"],
        }
    )
    slide = result["slide"]
    if page.travel_context:
        manifest = "\n".join(
            f"{s['id']} {s['title']} {s['url']}" for s in page.travel_context.get("sources", [])
        )
        slide = slide.model_copy(
            update={
                "speaker_notes": (
                    f"{slide.speaker_notes or ''}\n\n"
                    f"旅行资料版本：{page.travel_context['version']}\n"
                    "价格按官方规则/报价/估算/待查询分别标记。游览时段为建议。\n"
                    f"资料来源：\n{manifest}"
                )
            }
        )
    # A continuation changes the confirmed manifest and requires a revised outline.
    issues = [i.model_dump(mode="json") for i in result.get("issues", [])]
    if result.get("pagination_ready"):
        issues.append(
            {
                "severity": "error",
                "code": "manifest_revision_required",
                "message": "表格需要分页，请调整已确认大纲后重试",
                "slide_id": str(slide_id),
            }
        )
    return {
        "slide": slide.model_dump(mode="json"),
        "issues": issues,
        "gaps": content.gaps,
        "claims": [claim.model_dump(mode="json") for claim in content.claims],
        "source_entries": sources,
    }


async def review_candidates(
    chat,
    candidates,
    sources,
    *,
    model_review=True,
    assess_legacy_gaps=False,
    content_only=False,
    review_context=None,
):
    manifest_hash = fingerprint(candidates)
    report = ReviewReport()
    for page_id, candidate in candidates.items():
        for index, item in enumerate(candidate.get("issues", [])):
            report.issues.append(
                ReviewIssue(
                    issue_id=f"rule:{page_id}:{index}",
                    severity=item["severity"],
                    owner="content"
                    if item.get("code")
                    in {
                        "evidence_data_mismatch",
                        "thin_content",
                        "empty_phrase",
                        "travel_unverified_claim",
                    }
                    else "design",
                    page_id=page_id,
                    block_id=item.get("slot_id"),
                    message=item["message"],
                    evidence=item.get("code", ""),
                    acceptance="重新执行程序校验不再出现此问题",
                    rule_code=item.get("code", "validation"),
                    anchor_id=item.get("slot_id") or "page",
                )
            )
        for index, gap in enumerate(candidate.get("gaps", [])):
            if assess_legacy_gaps and candidate.get("gap_policy_version", 1) < 2:
                # Old drafts mix unsupported claims with optional background/metadata warnings.
                # The existing semantic audit must assess them against actual text and sources.
                continue
            report.issues.append(
                ReviewIssue(
                    issue_id=f"gap:{page_id}:{index}",
                    severity="error",
                    owner="researcher",
                    page_id=page_id,
                    message=gap,
                    acceptance="补充可定位证据或明确删去无法证实的结论",
                    rule_code="evidence_gap",
                    anchor_id="gaps",
                )
            )
        for index, warning in enumerate(candidate.get("warnings", [])):
            report.issues.append(
                ReviewIssue(
                    issue_id=f"warning:{page_id}:{index}",
                    severity="warning",
                    owner="researcher",
                    page_id=page_id,
                    message=warning,
                    acceptance="保持本页文案仅陈述已有来源支持的内容",
                )
            )
    if model_review:
        semantic = await chat.complete(
            ReviewReport,
            system=(
                "只读审核候选全稿的事实、引用、重复、完整性和可读性。只输出JSON issues。每"
                "项定位 page_id、owner、证据和验收条件。不得要求固定摘要页或决策页；不要"
                "报告主观风格偏好为error。page_id只能使用候选清单键。"
                "旧候选的gaps可能含非阻塞资料提示：只将当前文案无依据的事实、来源冲突或"
                "明确要求缺失的内容列为error。未被本页声称的其他章节、未要求实时核验时"
                "缺少官网更新时间等列为warning。不能把实际无依据的断言降为warning。"
                "本次独立依据当前文案和原始资料判断，不沿用历史审核状态。"
                "rule_code 用稳定的问题类别，anchor_id 用对应来源编号或文案字段，修复后保持锚点；"
                "不能用问题描述或任务ID作类别或锚点。"
                "message每项只用一句简短原因，指出哪句内容与哪项依据不符；"
                "不写负责人、验收条件、修改建议、流程说明或重复背景。"
                + (
                    "此审核只核对文案和讲稿的来源、关系、遗漏及重复，不检查图片或布局。"
                    "内部source_refs用于溯源，无需显示在文案中。"
                    "只返回owner为content或researcher的问题；警告不阻止生图。"
                    if content_only
                    else ""
                )
            ),
            user=json.dumps(
                {
                    "candidates": candidates,
                    "sources": sources,
                    **({"context": review_context} if review_context else {}),
                },
                ensure_ascii=False,
            ),
            purpose="核对文案与来源" if content_only else "审核候选整稿",
            max_tokens=6000,
        )
        if any(i.page_id not in candidates for i in semantic.issues):
            from app.infrastructure.llm.errors import ReviewScopeError

            raise ReviewScopeError(semantic.model_dump(mode="json"), candidates)
        report.issues.extend(semantic.issues)
    return {**report.model_dump(mode="json"), "reviewed_manifest_hash": manifest_hash}
