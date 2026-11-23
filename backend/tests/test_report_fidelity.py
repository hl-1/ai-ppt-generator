"""Regression cases for the reviewed technical deck's actual failure modes."""

import uuid

import pytest

from app.engine.content.content import (
    BulletsBlock,
    CardsBlock,
    DiagramEdge,
    DiagramNode,
    ImageBlock,
    Slide,
    TableBlock,
    TextBlock,
)
from app.engine.content.content_pagination import split_generated_slide
from app.engine.content.outline import OutlinePageDraft
from app.engine.content.slide_draft import DiagramNodeContent, FlexSlideDraft
from app.engine.diagram.flow_policy import should_keep_flow_diagram
from app.engine.layout.enterprise_layout import compose_report_slide
from app.engine.layout.generated_layout import safe_layout
from app.engine.layout.image_planning import plan_page_image
from app.engine.layout.theme import get_theme
from app.engine.quality.validation import validate_slide
from app.infrastructure.llm.base import OutlineSourceSection, SlideGenerationInput
from app.modules.decks.workflow import build_slide_workflow, run_slide_workflow


def plan(**changes):
    return OutlinePageDraft.model_validate(
        {
            "title": "候选参数与模型预算",
            "objective": "呈现参数、约束和预算",
            "key_points": ["候选池上限 300 首", "两条预算独立记账"],
            "layout_id": "table",
            "evidence_kind": "table",
            **changes,
        }
    )


def test_explicit_picture_intent_is_not_overridden_by_legacy_category():
    result = plan_page_image(plan(visual_type="illustration", visual="桌面与绿植"))
    assert result.layout_id == "table"
    assert result.visual_type == "illustration"
    assert result.image_plan.subject == "桌面与绿植"


def test_budget_table_and_complete_cards_survive_curation_with_picture():
    long_title = "网络额度用于约束失败重试、检索、歌词获取和音源校验的累积请求" * 2
    body = [
        TextBlock(id="title", slot_id="title", text="预算规则"),
        ImageBlock(id="picture", slot_id="image", alt="山水风景", source="placeholder"),
        TableBlock(
            id="budget",
            slot_id="body",
            header=["限制", "候选", "画像"],
            rows=[["每日 token", "60,000", "24,000"]],
        ),
        CardsBlock(
            id="rules",
            slot_id="body",
            items=[
                {
                    "title": long_title,
                    "desc": "未经过真实全天运行验证，不能保证来源故障时补齐歌曲。",
                }
            ],
        ),
    ]
    slide = safe_layout(Slide(id="budget", layout_id="bullets", layout_mode="flex", blocks=body))
    result = compose_report_slide(slide, plan(narrative_role="risk"))
    assert [b.id for b in result.blocks] == ["title", "budget", "rules"]
    assert result.blocks[-1].items[0].title == long_title
    assert result.blocks[1].rows == body[2].rows


def test_summary_does_not_duplicate_existing_bullets_as_synthetic_findings():
    items = ["网络额度已确认", "全天真实运行尚待验证"]
    source = safe_layout(
        Slide(
            id="summary",
            layout_id="bullets",
            layout_mode="flex",
            blocks=[
                TextBlock(id="title", slot_id="title", text="当前状态"),
                BulletsBlock(id="findings", slot_id="body", items=items),
            ],
        )
    )
    result = compose_report_slide(
        source,
        plan(
            page_role="summary",
            narrative_role="summary",
            key_points=items,
        ),
    )
    assert [item for b in result.blocks if b.type == "bullets" for item in b.items] == items


def test_table_continuations_preserve_rows_without_repeating_support():
    rows = [[f"参数 {i}", "完整约束与证据" * 8] for i in range(18)]
    blocks = [
        TextBlock(id="title", slot_id="title", text="行为计分与明确规则"),
        TextBlock(id="intro", slot_id="intro", text="正向、弱负向及不计信号分别处理。"),
        TableBlock(id="scores", slot_id="body", header=["参数", "说明"], rows=rows),
        CardsBlock(
            id="boundary",
            slot_id="body",
            items=[{"title": "预算边界", "desc": "同录音每日隐式正向封顶，异常播放不计负向。"}],
        ),
    ]
    source = safe_layout(Slide(id="scores", layout_id="table", layout_mode="flex", blocks=blocks))
    theme = get_theme("financial-tech")
    chunks = split_generated_slide(source, theme)
    assert len(chunks) > 1
    assert [r for c in chunks for b in c.blocks if b.type == "table" for r in b.rows] == rows
    assert sum(b.id == "intro" for c in chunks for b in c.blocks) == 1
    assert sum(b.id == "boundary" for c in chunks for b in c.blocks) == 1
    assert all(
        not [i for i in validate_slide(c, theme=theme) if i.severity == "error"] for c in chunks
    )


@pytest.mark.parametrize(
    "value,expected",
    [
        ("completed", "done"),
        ("failed", "risk"),
        ("in_progress", "active"),
        (None, "default"),
        ("unexpected", "default"),
    ],
)
def test_model_node_status_does_not_discard_graph(value, expected):
    assert DiagramNodeContent(id="node", title="候选校验", status=value).status == expected


def test_source_shortage_condition_supports_real_branch():
    nodes = [DiagramNode(id=n, title=n) for n in "abcd"]
    edges = [DiagramEdge(source=s, target=t) for s, t in [("a", "b"), ("b", "c"), ("b", "d")]]
    assert should_keep_flow_diagram(
        nodes, edges, context=["候选不足时保留当前列表并等待后台补充。"]
    )


async def test_full_generation_keeps_source_branch_and_normalizes_node_status():
    pairs = [("read", "check"), ("check", "publish"), ("check", "wait")]
    draft = FlexSlideDraft.model_validate(
        {
            "blocks": [
                {"id": "title", "type": "text", "text": "候选不足交给后台"},
                {
                    "id": "flow",
                    "type": "diagram",
                    "diagram_type": "flow",
                    "nodes": [
                        {"id": "read", "title": "读取候选池"},
                        {"id": "check", "title": "可组成六首？", "kind": "decision"},
                        {"id": "publish", "title": "发布新列表", "status": "completed"},
                        {"id": "wait", "title": "保留并等待后台"},
                    ],
                    "edges": [{"source": s, "target": t} for s, t in pairs],
                },
            ],
            "layout_tree": {
                "type": "column",
                "id": "root",
                "children": [
                    {"type": "block", "id": "heading", "block_id": "title", "text_style": "title"},
                    {"type": "block", "id": "diagram", "block_id": "flow"},
                ],
            },
        }
    )

    class Generator:
        async def generate(self, payload):
            return draft

    payload = SlideGenerationInput(
        deck_title="今日推荐",
        tone="professional",
        position=4,
        total_pages=14,
        page_title="候选不足交给后台",
        objective="展示候选是否充足的真实分支",
        key_points=["完整六首才发布", "候选不足保留当前列表并等待后台补充"],
        evidence_kind="flow",
        visual_type="flow",
        layout_mode="flex",
        layout_id="bullets",
        sections=[
            OutlineSourceSection(
                ref="S1:3",
                level=1,
                locator="2.统一流程",
                text="登录不等待模型。候选充足则发布完整六首；候选不足时保留当前列表并等待后台补充。",
            )
        ],
    )
    result, _ = await run_slide_workflow(
        build_slide_workflow(Generator()), payload, uuid.uuid4(), theme_id="financial-tech"
    )
    diagram = next(b for b in result.blocks if b.type == "diagram")
    assert [(e.source, e.target) for e in diagram.edges] == pairs
    assert next(n for n in diagram.nodes if n.id == "publish").status == "done"
    assert diagram.geometry is not None
