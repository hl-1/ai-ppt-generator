from __future__ import annotations

import json
from typing import Any

import pytest

from app.core.config import Settings
from app.engine.content.outline import OutlineDraft, OutlinePage, OutlinePageDraft
from app.infrastructure.llm.base import OutlineGenerationInput, OutlineSourceSection
from app.infrastructure.llm.client import create_chat_model
from app.infrastructure.llm.deepseek import (
    DeepSeekOutlineGenerator,
    InvalidOutlineOutputError,
    LLMNotConfiguredError,
)
from app.modules.outlines.workflow import (
    MAX_SECTION_CHARS,
    MAX_TOTAL_SOURCE_CHARS,
    build_outline_workflow,
    prepare_outline_input,
    run_outline_workflow,
)


def _section(
    ref: str,
    text: str,
    *,
    heading: str | None = None,
    level: int = 1,
    locator: str = "p1",
) -> OutlineSourceSection:
    return OutlineSourceSection(
        ref=ref,
        heading=heading,
        level=level,
        text=text,
        locator=locator,
    )


def _input(
    *,
    page_count: int = 3,
    sections: list[OutlineSourceSection] | None = None,
) -> OutlineGenerationInput:
    return OutlineGenerationInput(
        title="季度业务复盘",
        audience="管理层",
        tone="professional",
        page_count=page_count,
        sections=sections
        or [
            _section("S1:1", "市场增长稳健", heading="市场", level=1),
            _section("S1:2", "成本控制见效", heading="成本", level=2),
        ],
    )


def _draft_pages(count: int, *, layout_id: str = "bullets", refs: list[str] | None = None):
    pages = []
    for index in range(count):
        pages.append(
            OutlinePageDraft(
                title=f"第 {index + 1} 页",
                objective="说明本页目标",
                key_points=["要点甲", "要点乙"],
                source_refs=refs or [],
                layout_id=layout_id,
            )
        )
    return pages


class FakeOutlineGenerator:
    def __init__(self, pages: list[OutlinePageDraft] | None = None) -> None:
        self.calls: list[OutlineGenerationInput] = []
        self._pages = pages

    async def generate(self, payload: OutlineGenerationInput) -> OutlineDraft:
        self.calls.append(payload)
        pages = self._pages or _draft_pages(payload.page_count, refs=["S1:1"])
        return OutlineDraft(pages=pages)


class FakeChat:
    def __init__(self, payload: str, api_key: str = "test-key") -> None:
        self.payload = payload
        self._api_key = api_key
        self.last_system: str | None = None
        self.last_user: str | None = None
        self.called = False

    async def complete(self, schema: Any, *, system: str, user: str, purpose: str) -> Any:
        if not self._api_key.strip():
            raise LLMNotConfiguredError(f"未配置 LLM API Key，无法{purpose}")
        self.called = True
        self.last_system = system
        self.last_user = user
        return schema.model_validate_json(self.payload)


class SequenceChat:
    def __init__(self, payloads: list[str]) -> None:
        self.payloads = payloads
        self.system_prompts: list[str] = []

    async def complete(self, schema: Any, *, system: str, user: str, purpose: str) -> Any:
        self.system_prompts.append(system)
        payload = self.payloads[min(len(self.system_prompts) - 1, len(self.payloads) - 1)]
        return schema.model_validate_json(payload)


def test_prepare_trims_long_section_without_breaking_ref() -> None:
    long_text = "甲" * (MAX_SECTION_CHARS + 500)
    payload = _input(sections=[_section("S1:1", long_text, heading="长节", level=2)])

    prepared = prepare_outline_input(payload)

    assert len(prepared.sections) == 1
    section = prepared.sections[0]
    assert section.ref == "S1:1"
    assert section.heading == "长节"
    assert section.level == 2
    assert len(section.text) == MAX_SECTION_CHARS


def test_prepare_respects_total_budget_and_keeps_earlier_refs() -> None:
    sections = [
        _section("S1:1", "A" * 100, heading="一"),
        _section("S1:2", "B" * 100, heading="二"),
        _section("S1:3", "C" * 100, heading="三"),
    ]
    payload = _input(sections=sections)

    prepared = prepare_outline_input(payload, max_total_chars=180, max_section_chars=100)

    assert [item.ref for item in prepared.sections] == ["S1:1", "S1:2"]
    total = sum(len(item.text) + len(item.heading or "") for item in prepared.sections)
    assert total <= 180
    # 第二节可能被部分截断，但 ref 仍完整对应同一节
    assert prepared.sections[1].ref == "S1:2"
    assert prepared.sections[1].text.startswith("B")


def test_prepare_skips_empty_sections() -> None:
    payload = _input(
        sections=[
            _section("S1:1", "  \n\t  ", heading=None),
            _section("S1:2", "有效内容", heading="保留"),
        ]
    )
    prepared = prepare_outline_input(payload)
    assert [item.ref for item in prepared.sections] == ["S1:2"]


@pytest.mark.parametrize("budget", [0, 180, MAX_TOTAL_SOURCE_CHARS])
def test_prepare_keeps_all_travel_refs_within_excerpt_budget(budget) -> None:
    sections = [
        *[_section(f"S1:{index}", "X" * 3_000) for index in range(1, 8)],
        _section("T:plan", "Travel plan", heading="Plan"),
        *[
            _section(f"T:R{index}", "Y" * 3_000, heading=f"Source {index}", locator=f"url{index}")
            for index in range(1, 27)
        ],
    ]
    payload = _input(sections=sections).model_copy(
        update={"travel_context": {"sources": [{"id": f"R{i}"} for i in range(1, 27)]}}
    )

    prepared = prepare_outline_input(payload, max_total_chars=budget)

    assert {section.ref for section in prepared.sections if section.ref.startswith("T:")} == {
        "T:plan",
        *(f"T:R{index}" for index in range(1, 27)),
    }
    assert sum(len(s.text) + len(s.heading or "") for s in prepared.sections) <= budget
    late_source = next(s for s in prepared.sections if s.ref == "T:R17")
    assert late_source.text == ""
    assert late_source.locator == "url17"
    assert payload.sections[-1].text == "Y" * 3_000


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "quote, valid", [("Advance booking is required.", True), ("Invented rule.", False)]
)
async def test_workflow_checks_trimmed_travel_evidence_against_original(monkeypatch, quote, valid):
    from app.modules.travel import outline as travel_outline

    page = OutlinePageDraft(
        title="Booking requirements",
        objective="Check the official booking rule",
        key_points=["Book ahead", "Check the official notice"],
        source_refs=["T:R17"],
        evidence=[{"source_ref": "T:R17", "quote": quote}],
        layout_id="bullets",
    )
    monkeypatch.setattr(
        travel_outline, "build_travel_outline", lambda _: OutlineDraft(pages=[page])
    )
    sections = [
        *[_section(f"S1:{index}", "X" * 3_000) for index in range(1, 8)],
        _section("T:plan", "Travel plan"),
        _section("T:R17", "Y" * 3_000 + "Advance booking is required."),
    ]
    payload = _input(page_count=1, sections=sections).model_copy(
        update={"travel_context": {"sources": [{"id": "R17"}]}}
    )
    generator = FakeOutlineGenerator()

    draft = await run_outline_workflow(build_outline_workflow(generator), payload)

    assert generator.calls == []
    assert draft.pages[0].source_refs == ["T:R17"]
    assert bool(draft.pages[0].evidence) is valid
    if valid:
        assert draft.pages[0].evidence[0].quote == quote
    else:
        assert draft.pages[0].planning_notes


@pytest.mark.asyncio
async def test_workflow_prepare_and_page_count_flow() -> None:
    generator = FakeOutlineGenerator()
    workflow = build_outline_workflow(generator)
    payload = _input(
        page_count=4,
        sections=[
            _section("S2:1", "产品进展", heading="产品", level=1, locator="第 2 页"),
            _section("S2:2", "风险清单", heading="风险", level=2, locator="第 5 页"),
        ],
    )

    draft = await run_outline_workflow(workflow, payload)

    assert len(draft.pages) == 4
    assert len(generator.calls) == 1
    prepared = generator.calls[0]
    assert prepared.page_count == 4
    assert prepared.title == payload.title
    assert [item.ref for item in prepared.sections] == ["S2:1", "S2:2"]
    assert prepared.sections[0].locator == "第 2 页"


@pytest.mark.asyncio
async def test_workflow_trims_long_input_before_generate() -> None:
    generator = FakeOutlineGenerator()
    workflow = build_outline_workflow(generator)
    oversized = [_section(f"S1:{index}", "X" * 3_000, heading=f"H{index}") for index in range(1, 8)]
    payload = _input(page_count=5, sections=oversized)

    await run_outline_workflow(workflow, payload)

    prepared = generator.calls[0]
    total = sum(len(item.text) + len(item.heading or "") for item in prepared.sections)
    assert total <= MAX_TOTAL_SOURCE_CHARS
    assert all(len(item.text) <= MAX_SECTION_CHARS for item in prepared.sections)
    assert prepared.sections[0].ref == "S1:1"


def _valid_outline_json(
    page_count: int = 2,
    *,
    layout_id: str = "bullets",
    ref: str = "S1:1",
) -> str:
    draft = OutlineDraft(pages=_draft_pages(page_count, layout_id=layout_id, refs=[ref]))
    return draft.model_dump_json()


def _valid_outline_page_json() -> str:
    response = json.loads(_valid_outline_json(page_count=1))
    response["pages"][0]["title"] = "补充说明"
    response["pages"][0]["layout_id"] = "unknown-layout"
    response["pages"][0]["source_refs"] = ["S9:9"]
    return json.dumps(response["pages"][0], ensure_ascii=False)


@pytest.mark.parametrize("method", ["native", "baoyu-slide-deck", "codex-ppt"])
async def test_auto_page_count_uses_model_proposal_without_padding(method):
    from app.infrastructure.llm.image_deck_outline import ImageDeckOutlineGenerator

    response = json.loads(_valid_outline_json(page_count=7))
    response["blueprint"]["page_count_reason"] = "建议7页，背景、核心能力和总结分别展开。"
    chat = FakeChat(json.dumps(response, ensure_ascii=False))
    generator = (
        DeepSeekOutlineGenerator(chat=chat, layout_ids=frozenset({"bullets"}))
        if method == "native"
        else ImageDeckOutlineGenerator(chat=chat)
    )
    payload = _input(page_count=10).model_copy(
        update={"page_count_mode": "auto", "generation_method": method}
    )

    draft = await generator.generate(payload)

    assert len(draft.pages) == 7
    assert draft.blueprint.page_count_reason == response["blueprint"]["page_count_reason"]
    assert '"page_count": null' in chat.last_user
    assert '"page_count_mode": "auto"' in chat.last_user
    assert "精确等于用户给定" not in chat.last_system
    assert "AI 自动规划" in chat.last_system
    assert f"5–{30 if method == 'baoyu-slide-deck' else 80} 页" in chat.last_system


@pytest.mark.parametrize("count, reason", [(4, "建议4页"), (31, "建议31页"), (7, "")])
async def test_auto_page_count_rejects_out_of_range_or_missing_reason(count, reason):
    from app.infrastructure.llm.image_deck_outline import ImageDeckOutlineGenerator

    response = json.loads(_valid_outline_json(page_count=count))
    response["blueprint"]["page_count_reason"] = reason
    chat = SequenceChat([json.dumps(response, ensure_ascii=False)])
    generator = ImageDeckOutlineGenerator(chat=chat)
    payload = _input(page_count=10).model_copy(
        update={"page_count_mode": "auto", "generation_method": "baoyu-slide-deck"}
    )
    with pytest.raises(InvalidOutlineOutputError):
        await generator.generate(payload)
    assert len(chat.system_prompts) == 2


@pytest.mark.parametrize("method", ["baoyu-slide-deck", "codex-ppt"])
async def test_skill_outline_uses_content_schema_and_preserves_visual_intent(method, monkeypatch):
    from app.infrastructure.llm.image_deck_outline import ImageDeckOutlineGenerator

    response = json.loads(_valid_outline_json(page_count=2))
    for page in response["pages"]:
        page.update(
            visual="以嵌套结构图表达上下文与状态的关系",
            layout_id="skill-free-composition",
            evidence_kind="chart",
            narrative_role="performance",
            planning_notes=["旧原生提示"],
        )
    chat = FakeChat(json.dumps(response, ensure_ascii=False))
    generator = ImageDeckOutlineGenerator(chat=chat)

    def native_planning_forbidden(*args, **kwargs):
        raise AssertionError("Skill must bypass native outline planning")

    for name in (
        "plan_page_image",
        "normalize_topic_pages",
        "prepare_page_plan",
        "plan_deck_images",
        "find_duplicate_topic_pages",
    ):
        monkeypatch.setattr(f"app.modules.outlines.workflow.{name}", native_planning_forbidden)
    monkeypatch.setattr(
        "app.modules.travel.outline.build_travel_outline", native_planning_forbidden
    )
    payload = _input(page_count=2).model_copy(
        update={
            "generation_method": method,
            "topic_mode": True,
            "travel_context": {"research_id": "fixture"},
            "presentation_rules": "所选 Skill 风格：测试蓝图",
            "instructions": ["保留架构层级"],
        }
    )
    draft = await run_outline_workflow(build_outline_workflow(generator), payload)
    assert draft.pages[0].visual == response["pages"][0]["visual"]
    assert draft.pages[0].planning_notes == []
    assert draft.pages[0].image_plan is None
    assert "所选 Skill 风格：测试蓝图" in chat.last_system
    assert "保留架构层级" in chat.last_user
    for field in ("layout_id", "narrative_role", "evidence_kind", "image_plan", "visual_type"):
        assert field not in chat.last_system
        assert field not in chat.last_user


@pytest.mark.parametrize("problem", ["count", "source"])
async def test_skill_outline_repairs_content_without_native_page_padding(problem):
    from app.infrastructure.llm.image_deck_outline import ImageDeckOutlineGenerator

    bad = _valid_outline_json(
        page_count=1 if problem == "count" else 2,
        ref="S1:1" if problem == "count" else "S9:9",
    )
    chat = SequenceChat([bad, _valid_outline_json(page_count=2)])
    draft = await ImageDeckOutlineGenerator(chat=chat).generate(_input(page_count=2))
    assert len(draft.pages) == 2
    assert len(chat.system_prompts) == 2
    assert all("narrative_role" not in prompt for prompt in chat.system_prompts)


@pytest.mark.asyncio
async def test_deepseek_parses_valid_outline() -> None:
    chat = FakeChat(_valid_outline_json())
    generator = DeepSeekOutlineGenerator(
        chat=chat,
        layout_ids=frozenset({"bullets", "cover"}),
    )

    draft = await generator.generate(_input(page_count=2))
    assert len(draft.pages) == 2
    assert chat.called


@pytest.mark.asyncio
@pytest.mark.parametrize("plan_field", ["image_plan", "imagePlan"])
@pytest.mark.parametrize("explicit_plan", [False, True])
async def test_deepseek_recovers_image_plan_from_visual(plan_field, explicit_plan) -> None:
    misplaced_plan = {
        "subject": "AI chip and datacenter servers",
        "queries": ["AI chip datacenter", "computer servers"],
        "source": "stock",
        "require_real": True,
        "purpose": "cover",
    }
    existing_plan = {
        "subject": "A developer using an AI coding assistant",
        "queries": ["developer AI coding assistant"],
        "source": "generated",
        "require_real": False,
        "purpose": "support",
    }
    response = json.loads(_valid_outline_json(page_count=1))
    response["pages"][0]["visual"] = misplaced_plan
    response["pages"][0].pop("image_plan", None)
    response["pages"][0][plan_field] = existing_plan if explicit_plan else None
    chat = SequenceChat([json.dumps(response)])
    generator = DeepSeekOutlineGenerator(chat=chat, layout_ids=frozenset({"bullets"}))

    draft = await generator.generate(_input(page_count=1))

    assert len(chat.system_prompts) == 1
    page = draft.pages[0]
    assert page.visual == misplaced_plan["subject"]
    assert page.image_plan.model_dump() == (existing_plan if explicit_plan else misplaced_plan)
    assert response["pages"][0]["visual"] == misplaced_plan


@pytest.mark.asyncio
async def test_workflow_preserves_recovered_image_plan() -> None:
    response = json.loads(_valid_outline_json(page_count=1))
    response["pages"][0].update(
        page_role="cover",
        visual_type="photo",
        visual={
            "subject": "AI chip and datacenter servers",
            "queries": ["AI chip datacenter"],
            "source": "stock",
            "require_real": True,
            "purpose": "cover",
        },
    )
    chat = SequenceChat([json.dumps(response)])
    generator = DeepSeekOutlineGenerator(chat=chat, layout_ids=frozenset({"bullets"}))
    payload = _input(page_count=1).model_copy(update={"topic_mode": True})

    draft = await run_outline_workflow(build_outline_workflow(generator), payload)

    page = draft.pages[0]
    assert len(chat.system_prompts) == 1
    assert page.visual == "AI chip and datacenter servers"
    assert page.image_plan.queries[0] == "server rack computer chip"
    assert "AI chip datacenter" in page.image_plan.queries
    assert page.image_plan.source == "stock"
    assert page.image_plan.require_real is True
    assert page.image_plan.purpose == "cover"


@pytest.mark.asyncio
@pytest.mark.parametrize("visual", [{"description": "unrecognized image plan"}, {"subject": 42}])
async def test_deepseek_rejects_unrecognized_visual_objects(visual, caplog) -> None:
    response = json.loads(_valid_outline_json(page_count=1))
    response["pages"][0]["visual"] = visual
    chat = SequenceChat([json.dumps(response)])
    generator = DeepSeekOutlineGenerator(chat=chat, layout_ids=frozenset({"bullets"}))

    with pytest.raises(InvalidOutlineOutputError):
        await generator.generate(_input(page_count=1))

    assert len(chat.system_prompts) == 2
    assert "pages.0.visual: string_type" in chat.system_prompts[1]
    assert "'path': ['pages', 0, 'visual']" in caplog.text
    assert "'type': 'string_type'" in caplog.text
    assert "unrecognized image plan" not in caplog.text


@pytest.mark.asyncio
async def test_deepseek_normalizes_evidence_kinds_mistaken_for_narrative_roles() -> None:
    response = json.loads(_valid_outline_json(page_count=2))
    response["pages"][0]["narrative_role"] = "composition"
    response["pages"][0]["evidence_kind"] = "composition"
    response["pages"][1]["narrative_role"] = "comparison"
    response["pages"][1]["evidence_kind"] = "comparison"
    chat = FakeChat(json.dumps(response, ensure_ascii=False))
    generator = DeepSeekOutlineGenerator(
        chat=chat,
        layout_ids=frozenset({"bullets"}),
    )

    draft = await generator.generate(_input(page_count=2))

    assert [page.narrative_role for page in draft.pages] == ["performance", "performance"]
    assert "严禁把 trend、comparison、composition" in (chat.last_system or "")


@pytest.mark.asyncio
async def test_deepseek_retries_once_when_model_returns_wrong_page_count() -> None:
    chat = SequenceChat([_valid_outline_json(page_count=1), _valid_outline_page_json()])
    generator = DeepSeekOutlineGenerator(
        chat=chat,
        layout_ids=frozenset({"bullets"}),
    )

    draft = await generator.generate(_input(page_count=2))

    assert len(draft.pages) == 2
    assert len(chat.system_prompts) == 2
    assert draft.pages[-1].title == "补充说明"
    assert draft.pages[-1].layout_id == "bullets"
    assert draft.pages[-1].source_refs == []


def test_create_chat_model_disables_thinking_by_default() -> None:
    model = create_chat_model(
        Settings(
            llm_api_key="k",
            llm_thinking_enabled=False,
            llm_model="deepseek-v4-flash",
            llm_base_url="https://api.deepseek.com",
        )
    )
    assert model.extra_body == {"thinking": {"type": "disabled"}}


def test_create_chat_model_enables_thinking() -> None:
    model = create_chat_model(
        Settings(
            llm_api_key="k",
            llm_thinking_enabled=True,
            llm_base_url="https://api.deepseek.com",
            llm_model="deepseek-v4-flash",
        )
    )
    assert model.extra_body == {"thinking": {"type": "enabled"}}


def test_tokenhub_flashx_uses_supported_thinking_default() -> None:
    model = create_chat_model(
        Settings(
            llm_api_key="k",
            llm_thinking_enabled=False,
            llm_model="glm-5.3-flashx",
            llm_base_url="https://tokenhub.tencentmaas.com/v1",
        )
    )
    assert model.extra_body is None
    assert model.reasoning_effort == "high"


@pytest.mark.parametrize(
    "base_url,model_name",
    [
        ("https://tokenhub.tencentmaas.com/v1", "glm-5.3-flash"),
        ("https://other.example/v1", "glm-5.3-flashx"),
    ],
)
def test_thinking_compatibility_keeps_other_models_and_providers(base_url, model_name) -> None:
    model = create_chat_model(
        Settings(
            llm_api_key="k",
            llm_thinking_enabled=False,
            llm_model=model_name,
            llm_base_url=base_url,
        )
    )
    assert model.extra_body == {"thinking": {"type": "disabled"}}


@pytest.mark.asyncio
async def test_deepseek_falls_back_from_illegal_layout_without_regenerating() -> None:
    chat = SequenceChat([_valid_outline_json(layout_id="not-a-layout")])
    generator = DeepSeekOutlineGenerator(
        chat=chat,
        layout_ids=frozenset({"bullets", "cover"}),
    )

    draft = await generator.generate(_input(page_count=2))

    assert len(chat.system_prompts) == 1
    assert [page.layout_id for page in draft.pages] == ["bullets", "bullets"]
    assert [page.model_dump(exclude={"layout_id"}) for page in draft.pages] == [
        page.model_dump(exclude={"layout_id"}) for page in _draft_pages(2, refs=["S1:1"])
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("layout_id", ["two_column", "TwoColumn", "TWO-COLUMN", " two columns "])
async def test_deepseek_normalizes_layout_names(layout_id: str) -> None:
    generator = DeepSeekOutlineGenerator(
        chat=FakeChat(_valid_outline_json(layout_id=layout_id)),
        layout_ids=frozenset({"bullets", "two-column"}),
    )

    draft = await generator.generate(_input(page_count=2))

    assert [page.layout_id for page in draft.pages] == ["two-column", "two-column"]


@pytest.mark.asyncio
@pytest.mark.parametrize("page_role", ["cover", "toc", "section", "summary"])
async def test_deepseek_layout_fallback_respects_page_role(page_role: str) -> None:
    response = json.loads(_valid_outline_json(page_count=1, layout_id="unknown"))
    response["pages"][0]["page_role"] = page_role
    generator = DeepSeekOutlineGenerator(
        chat=FakeChat(json.dumps(response)),
        layout_ids=frozenset({"bullets", page_role}),
    )

    draft = await generator.generate(_input(page_count=1))

    assert draft.pages[0].layout_id == page_role


@pytest.mark.asyncio
@pytest.mark.parametrize("layout_id", ["two_column", None])
async def test_deepseek_fallback_only_uses_installed_layouts(layout_id: str | None) -> None:
    response = json.loads(_valid_outline_json(page_count=1))
    response["pages"][0]["layout_id"] = layout_id
    generator = DeepSeekOutlineGenerator(
        chat=FakeChat(json.dumps(response)),
        layout_ids=frozenset({"bullets"}),
    )

    draft = await generator.generate(_input(page_count=1))

    assert draft.pages[0].layout_id == "bullets"


@pytest.mark.asyncio
async def test_deepseek_normalizes_model_field_types_and_names() -> None:
    response = {
        "blueprint": {"coreMessage": None, "narrative": "Overview\nConclusion"},
        "pages": [
            {
                "title": "Revenue",
                "objective": "Review growth",
                "keyPoints": "Revenue grew\nGrowth continued",
                "sourceRefs": "S1:1",
                "layoutId": "two_column",
                "pageRole": "BODY",
                "narrativeRole": "executive-summary",
                "evidenceKind": "TREND",
                "visualType": "line_chart",
                "keyMessage": None,
                "planningNotes": None,
                "evidence": [
                    {
                        "sourceRef": "S1:1",
                        "quote": "2024 revenue: 100",
                        "value": 100,
                        "period": 2024,
                        "metric": None,
                    }
                ],
            }
        ],
    }
    generator = DeepSeekOutlineGenerator(
        chat=FakeChat(json.dumps(response)),
        layout_ids=frozenset({"bullets", "two-column"}),
    )

    draft = await generator.generate(_input(page_count=1))

    assert draft.blueprint.core_message == ""
    assert draft.blueprint.narrative == ["Overview", "Conclusion"]
    page = draft.pages[0]
    assert page.key_points == ["Revenue grew", "Growth continued"]
    assert page.source_refs == ["S1:1"]
    assert page.page_role == "content"
    assert page.narrative_role == "executive_summary"
    assert page.evidence_kind == "trend"
    assert page.visual_type == "line"
    assert page.key_message == ""
    assert page.planning_notes == []
    assert page.evidence[0].value == "100"
    assert page.evidence[0].period == "2024"
    assert page.evidence[0].quote == "2024 revenue: 100"


@pytest.mark.asyncio
async def test_deepseek_accepts_pages_array_and_optional_nulls() -> None:
    pages = json.loads(_valid_outline_json(page_count=1))["pages"]
    pages[0].update(source_refs=None, evidence=None, visual_type=None)
    pages[0].pop("layout_id")
    generator = DeepSeekOutlineGenerator(
        chat=FakeChat(json.dumps(pages)),
        layout_ids=frozenset({"bullets"}),
    )

    draft = await generator.generate(_input(page_count=1))

    assert draft.pages[0].source_refs == []
    assert draft.pages[0].evidence == []
    assert draft.pages[0].visual_type == "auto"
    assert draft.pages[0].layout_id == "bullets"


@pytest.mark.asyncio
async def test_deepseek_repair_receives_specific_field_errors() -> None:
    response = json.loads(_valid_outline_json(page_count=1))
    response["pages"][0].pop("objective")
    chat = SequenceChat([json.dumps(response), _valid_outline_json(page_count=1)])
    generator = DeepSeekOutlineGenerator(chat=chat, layout_ids=frozenset({"bullets"}))

    draft = await generator.generate(_input(page_count=1))

    assert len(draft.pages) == 1
    assert len(chat.system_prompts) == 2
    assert "pages.0.objective: missing" in chat.system_prompts[1]


@pytest.mark.asyncio
async def test_deepseek_repair_receives_invalid_reference() -> None:
    chat = SequenceChat(
        [
            _valid_outline_json(page_count=1, ref="S9:9"),
            _valid_outline_json(page_count=1),
        ]
    )
    generator = DeepSeekOutlineGenerator(chat=chat, layout_ids=frozenset({"bullets"}))

    draft = await generator.generate(_input(page_count=1))

    assert draft.pages[0].source_refs == ["S1:1"]
    assert len(chat.system_prompts) == 2
    assert "S9:9" in chat.system_prompts[1]


@pytest.mark.asyncio
async def test_deepseek_does_not_invent_missing_content() -> None:
    response = json.loads(_valid_outline_json(page_count=1))
    response["pages"][0]["key_points"] = []
    generator = DeepSeekOutlineGenerator(
        chat=FakeChat(json.dumps(response)),
        layout_ids=frozenset({"bullets"}),
    )

    with pytest.raises(InvalidOutlineOutputError):
        await generator.generate(_input(page_count=1))


@pytest.mark.asyncio
async def test_deepseek_refit_uses_same_normalization_and_preserves_page_role() -> None:
    response = {
        "title": "Revenue trend",
        "objective": "Explain growth",
        "keyPoints": "Revenue grew\nGrowth continued",
        "sourceRefs": "S1:1",
        "layoutId": "line_chart",
        "pageRole": "BODY",
        "narrativeRole": "supporting",
        "evidenceKind": "TREND",
        "visualType": "line_chart",
        "evidence": [{"sourceRef": "S1:1", "quote": "Revenue: 100", "value": 100}],
    }
    generator = DeepSeekOutlineGenerator(
        chat=FakeChat(json.dumps(response)),
        layout_ids=frozenset({"bullets", "chart"}),
    )
    page = OutlinePageDraft(
        title="Revenue",
        objective="Explain growth",
        key_points=["Growth", "Next steps"],
        layout_id="bullets",
        page_role="summary",
        narrative_role="summary",
    )

    fitted = await generator.refit_page(page, "trend", [_section("S1:1", "Revenue: 100")])

    assert fitted.page_role == "summary"
    assert fitted.narrative_role == "summary"
    assert fitted.layout_id == "chart"
    assert fitted.evidence_kind == "trend"
    assert fitted.evidence[0].value == "100"
    assert fitted.evidence[0].source_ref == "S1:1"


@pytest.mark.asyncio
async def test_deepseek_rejects_illegal_ref() -> None:
    generator = DeepSeekOutlineGenerator(
        chat=FakeChat(_valid_outline_json(ref="S9:9")),
        layout_ids=frozenset({"bullets"}),
    )

    with pytest.raises(InvalidOutlineOutputError, match="未知来源引用"):
        await generator.generate(_input(page_count=2))


@pytest.mark.asyncio
@pytest.mark.parametrize("ref, valid", [("T:R17", True), ("T:R99", False)])
async def test_deepseek_validates_travel_refs_after_excerpts_are_trimmed(ref, valid) -> None:
    sections = [
        _section("S1:1", "X" * 3_000),
        *[_section(f"T:R{i}", "Y" * 3_000) for i in range(1, 27)],
    ]
    payload = _input(page_count=2, sections=sections).model_copy(
        update={"travel_context": {"sources": [{"id": f"R{i}"} for i in range(1, 27)]}}
    )
    prepared = prepare_outline_input(payload, max_total_chars=180)
    chat = FakeChat(_valid_outline_json(ref=ref))
    generator = DeepSeekOutlineGenerator(chat=chat, layout_ids=frozenset({"bullets"}))

    if valid:
        draft = await generator.generate(prepared)
        assert draft.pages[0].source_refs == [ref]
        prompt_body = json.loads(chat.last_user[chat.last_user.index("{") :])
        assert ref in {section["ref"] for section in prompt_body["sections"]}
    else:
        with pytest.raises(InvalidOutlineOutputError, match="未知来源引用"):
            await generator.generate(prepared)


@pytest.mark.asyncio
async def test_deepseek_missing_api_key() -> None:
    chat = FakeChat(_valid_outline_json(), api_key="   ")
    generator = DeepSeekOutlineGenerator(chat=chat, layout_ids=frozenset({"bullets"}))

    with pytest.raises(LLMNotConfiguredError, match="未配置 LLM API Key"):
        await generator.generate(_input(page_count=2))

    assert chat.called is False


def test_system_prompt_only_names_existing_layouts() -> None:
    """提示词里出现过的 layout_id 都必须能通过校验，否则等于诱导模型踩坑。"""
    layout_ids = frozenset({"bullets", "cover", "two-column"})
    generator = DeepSeekOutlineGenerator(
        chat=FakeChat(_valid_outline_json()),
        layout_ids=layout_ids,
    )

    prompt = generator._system_prompt()

    assert "two-column" in prompt
    for absent in ("image-text", "kpi", "chart", "table", "image-left"):
        assert f"layout_id={absent}" not in prompt
        assert f"layout_id 为 {absent}" not in prompt


def test_system_prompt_without_multi_slot_layouts() -> None:
    generator = DeepSeekOutlineGenerator(
        chat=FakeChat(_valid_outline_json()),
        layout_ids=frozenset({"bullets", "cover"}),
    )

    assert "多槽布局" not in generator._system_prompt()


def test_real_layouts_cover_the_preferred_multi_slot_hints() -> None:
    """提示里的推荐布局全部落空时只剩一句空话，等于悄悄退化。"""
    generator = DeepSeekOutlineGenerator(chat=FakeChat(_valid_outline_json()))

    assert "多槽布局" in generator._system_prompt()


def test_refit_user_prompt_serializes_outline_page_uuid() -> None:
    """重构页面提示词必须能序列化真实 OutlinePage 的 UUID。"""
    generator = DeepSeekOutlineGenerator(
        chat=FakeChat(_valid_outline_json()),
        layout_ids=frozenset({"bullets", "chart"}),
    )
    page = OutlinePage(
        title="收入趋势",
        objective="展示收入变化",
        key_points=["收入上升", "增长持续"],
        layout_id="bullets",
    )

    prompt = generator._refit_user_prompt(
        page,
        "trend",
        [_section("S1:1", "2023 年收入 100 万元。")],
    )

    body = json.loads(prompt.split("\n", 1)[1])
    assert body["current_page"]["id"] == str(page.id)
