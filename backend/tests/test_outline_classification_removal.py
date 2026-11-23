"""Legacy classification metadata must not control current generation or export."""

import uuid

import pytest

from app.engine.content.content import ChartBlock, Slide, TextBlock
from app.engine.content.evidence import prepare_page_plan
from app.engine.content.outline import OutlinePage
from app.engine.layout.enterprise_layout import bind_planned_evidence, compose_report_slide
from app.engine.layout.page_rhythm import assign_fixed_layouts, assign_layout_templates
from app.infrastructure.llm.base import SlideGenerationInput
from app.main import app


def page(**extra):
    return OutlinePage.model_validate(
        {
            "id": str(uuid.UUID(int=1)),
            "title": "资料与现状",
            "objective": "说明材料中的事实与尚缺信息",
            "key_points": ["已完成资料整理", "统计口径有待补充"],
            "layout_id": "bullets",
            **extra,
        }
    )


@pytest.mark.parametrize(
    ("role", "kind"),
    [("decision", "kpi"), ("risk", "flow"), ("performance", "trend"), ("unknown", "unknown")],
)
def test_legacy_metadata_cannot_inject_or_replace_blocks_or_choose_layouts(role, kind):
    plain = page()
    legacy = page(narrative_role=role, evidence_kind=kind)
    assert legacy.model_dump() == plain.model_dump()
    assert assign_fixed_layouts([legacy], seed="compat") == assign_fixed_layouts(
        [plain], seed="compat"
    )
    assert assign_layout_templates([legacy], seed="compat") == assign_layout_templates(
        [plain], seed="compat"
    )
    # A chart authored by the model is not replaced by legacy KPI/summary rules.
    chart = ChartBlock(
        id="chart",
        slot_id="visual",
        chart_type="column",
        categories=["A", "B"],
        series=[{"name": "收入", "values": [10, 20]}],
        unit="万元",
    )
    source = Slide(
        id="page",
        layout_id="bullets",
        layout_mode="flex",
        blocks=[TextBlock(id="title", slot_id="title", text=plain.title), chart],
    )
    assert bind_planned_evidence(source, legacy).blocks == source.blocks
    result = compose_report_slide(source, legacy, decision_request="不能被自动添加的决策要求")
    assert result.blocks == source.blocks


@pytest.mark.parametrize("visual_type", ["line", "pie", "combo_chart", "flow", "timeline"])
def test_missing_evidence_preserves_title_content_layout_and_visual_intent(visual_type):
    planned = page(
        layout_id="chart",
        visual_type=visual_type,
        visual="保留原有视觉意图",
        narrative_role="performance",
        evidence_kind="trend",
        evidence=[{"source_ref": "S1:1", "quote": "不存在的原句"}],
    )
    prepared = prepare_page_plan(planned, {"S1:1": "真实来源"}, topic_mode=True)
    assert prepared.title == planned.title
    assert prepared.key_points == planned.key_points
    assert prepared.visual == planned.visual
    assert prepared.visual_type == visual_type
    assert prepared.layout_id == "chart"
    assert prepared.evidence == []
    assert any("引用原句" in note for note in prepared.planning_notes)


def test_active_api_and_generation_contracts_do_not_expose_classifications():
    schema = app.openapi()
    for name in ("OutlinePage", "OutlinePageDraft"):
        if name in schema["components"]["schemas"]:
            properties = schema["components"]["schemas"][name]["properties"]
            assert "narrative_role" not in properties
            assert "evidence_kind" not in properties
    assert not any("fit-evidence" in path for path in schema["paths"])
    assert "narrative_role" not in SlideGenerationInput.model_fields
    assert "evidence_kind" not in SlideGenerationInput.model_fields
