from __future__ import annotations

from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from app.core.skill_catalog import is_image_method
from app.engine.content.evidence import prepare_page_plan
from app.engine.content.outline import OutlineDraft
from app.engine.layout.deck_images import plan_deck_images
from app.engine.layout.image_planning import plan_page_image
from app.engine.layout.topic_visuals import normalize_topic_pages
from app.engine.quality.topic_uniqueness import find_duplicate_topic_pages
from app.infrastructure.llm.base import (
    OutlineGenerationInput,
    OutlineGenerator,
    OutlineSourceSection,
)
from app.infrastructure.llm.errors import InvalidOutlineOutputError
from app.modules.knowledge.retrieval import score, select_snapshot

# 总预算压住 prompt 体积，单节上限避免某一节吞掉全部配额；
# 按整节追加，超长只截断该节正文，保证 ref 与文本不会错位。
MAX_TOTAL_SOURCE_CHARS = 12_000
MAX_SECTION_CHARS = 2_000


class OutlineWorkflowState(TypedDict, total=False):
    input: OutlineGenerationInput
    prepared: OutlineGenerationInput
    draft: OutlineDraft


def prepare_outline_input(
    payload: OutlineGenerationInput,
    *,
    max_total_chars: int = MAX_TOTAL_SOURCE_CHARS,
    max_section_chars: int = MAX_SECTION_CHARS,
) -> OutlineGenerationInput:
    """清理并裁剪来源小节，供大纲准备流程与单测共用。"""
    retrieval_query = " ".join([payload.title, *payload.instructions])
    if not payload.travel_context and (
        any(s.tables or s.diagrams for s in payload.sections)
        or (
            len(payload.sections) >= 4
            and max_total_chars == MAX_TOTAL_SOURCE_CHARS
            and sum(len(s.text) for s in payload.sections) > max_total_chars
        )
        or (
            max_section_chars == MAX_SECTION_CHARS
            and max_total_chars == MAX_TOTAL_SOURCE_CHARS
            and any(
                len(s.text) > max_section_chars
                and score(retrieval_query + " 预算 成本 风险 结论 指标", "", s.text)
                for s in payload.sections
            )
        )
    ):
        sources = [s.model_dump(mode="json") for s in payload.sections]
        selected = select_snapshot(
            sources,
            retrieval_query,
            max_total_chars,
            max_section_chars,
        )
        issues = list(payload.issues)
        if selected != sources:
            issues.append("长资料已按主题选取原文；未选入的段落和结构不在本次上下文范围内")
        return payload.model_copy(
            update={
                "sections": [OutlineSourceSection.model_validate(s) for s in selected],
                "issues": issues,
            }
        )
    prepared_sections: list[OutlineSourceSection] = []
    used_chars = 0

    for section in payload.sections:
        preserve_ref = bool(payload.travel_context) and section.ref.startswith("T:")
        heading = section.heading.strip() if section.heading else None
        text = " ".join(section.text.split())
        locator = section.locator.strip()

        if not text and not heading and not preserve_ref:
            continue

        if len(text) > max_section_chars:
            text = text[:max_section_chars]

        remaining = max(0, max_total_chars - used_chars)
        heading_len = len(heading or "")
        # Keep headings intact; retain travel refs even when their excerpt cannot fit.
        if remaining == 0 or heading_len > remaining:
            if not preserve_ref:
                if payload.travel_context:
                    continue
                break
            # Travel context can still cite this source after its excerpt is omitted.
            heading = None
            heading_len = 0
            text = ""

        text_budget = min(len(text), remaining - heading_len)
        text = text[:text_budget]
        section_cost = len(text) + heading_len
        if section_cost <= 0 and not preserve_ref:
            break

        prepared_sections.append(
            OutlineSourceSection(
                ref=section.ref,
                heading=heading,
                level=section.level,
                text=text,
                locator=locator,
                diagrams=section.diagrams,
                tables=section.tables,
            )
        )
        used_chars += section_cost
        if used_chars >= max_total_chars and not payload.travel_context:
            break

    return payload.model_copy(update={"sections": prepared_sections})


def build_outline_workflow(generator: OutlineGenerator):
    """编译「准备输入 → 调用生成器」的大纲工作流。

    一次结构化生成走 LCEL json_mode；本 Graph 只负责裁剪来源后再调用。
    """

    async def prepare(state: OutlineWorkflowState) -> dict[str, OutlineGenerationInput]:
        return {"prepared": prepare_outline_input(state["input"])}

    async def generate(state: OutlineWorkflowState) -> dict[str, OutlineDraft]:
        payload = state["prepared"]
        if is_image_method(payload.generation_method):
            return {"draft": await generator.generate(payload)}
        # Validate travel evidence against the saved source, not a prompt excerpt.
        source_sections = state["input"].sections if payload.travel_context else payload.sections
        sources = {section.ref: section.text for section in source_sections}
        if payload.travel_context:
            from app.modules.travel.outline import build_travel_outline

            draft = build_travel_outline(payload)
        else:
            draft = await generator.generate(payload)
        for repair_round in range(3):
            pages = [plan_page_image(page, deck_title=payload.title) for page in draft.pages]
            if payload.travel_context:
                from app.engine.content.outline import ImagePlan

                pages = [
                    page.model_copy(
                        update={
                            "visual_type": "photo",
                            "image_plan": ImagePlan(
                                subject=page.image_plan.subject,
                                queries=page.image_plan.queries,
                                source="stock",
                                require_real=True,
                                purpose=page.image_plan.purpose,
                            ),
                        }
                    )
                    if page.image_plan
                    else page
                    for page in pages
                ]
            if payload.topic_mode:
                pages = normalize_topic_pages(pages, sources)
            pages = [
                prepare_page_plan(page, sources, topic_mode=payload.topic_mode) for page in pages
            ]
            if not payload.travel_context:
                pages = plan_deck_images(
                    pages, deck_title=payload.title, scenario=payload.report_brief.scenario
                )
            draft = draft.model_copy(update={"pages": pages})
            duplicates = (
                find_duplicate_topic_pages(pages, travel_mode=bool(payload.travel_context))
                if payload.topic_mode
                else []
            )
            if payload.travel_context:
                from app.modules.travel.planning import travel_claim_issues

                for page in pages:
                    text = " ".join(
                        [page.title, page.objective, page.key_message, *page.key_points]
                    )
                    duplicates.extend(travel_claim_issues(text, payload.travel_context))
            if not duplicates:
                return {"draft": draft}
            if repair_round == 2:
                if payload.travel_context:
                    raise InvalidOutlineOutputError("旅游大纲仍包含无依据的价格、时间或重复页面")
                raise InvalidOutlineOutputError("主题大纲经两轮修复后仍有重复页面，未保存重复内容")
            payload = payload.model_copy(
                update={
                    "issues": duplicates,
                    "previous_draft": draft.model_dump(mode="json"),
                }
            )
            draft = await generator.generate(payload)
        raise InvalidOutlineOutputError("主题大纲重复校验未通过")

    graph = StateGraph(OutlineWorkflowState)
    graph.add_node("prepare", prepare)
    graph.add_node("generate", generate)
    graph.add_edge(START, "prepare")
    graph.add_edge("prepare", "generate")
    graph.add_edge("generate", END)
    return graph.compile()


async def run_outline_workflow(
    workflow,
    payload: OutlineGenerationInput,
) -> OutlineDraft:
    """异步调用封装：输入生成参数，返回校验后的大纲草稿。"""
    result = await workflow.ainvoke({"input": payload})
    draft = result.get("draft")
    if not isinstance(draft, OutlineDraft):
        raise RuntimeError("大纲工作流未产出 OutlineDraft")
    return draft
