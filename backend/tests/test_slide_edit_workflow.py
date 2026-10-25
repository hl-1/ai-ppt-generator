import pytest

from app.engine.content.content import BulletsBlock, TextBlock
from app.engine.content.slide_patch import BulletsPatch, TextPatch
from app.engine.layout.flex_layout import FlexContainer, FlexLeaf
from app.infrastructure.llm.base import SlideEditInput
from app.modules.decks.edit_workflow import build_slide_edit_workflow, run_slide_edit_workflow


@pytest.mark.asyncio
@pytest.mark.parametrize("requested", [False, True])
async def test_ai_edit_respects_explicit_linear_flowchart_request(requested):
    from app.engine.content.content import DiagramBlock
    from app.infrastructure.llm.base import SlideEditResult
    from app.infrastructure.llm.errors import InvalidSlideEditOutputError

    diagram = DiagramBlock(
        id="b1",
        slot_id="body",
        diagram_type="flow",
        nodes=[
            {"id": "a", "title": "输入"},
            {"id": "b", "title": "处理"},
            {"id": "c", "title": "输出"},
        ],
        edges=[{"source": "a", "target": "b"}, {"source": "b", "target": "c"}],
    )
    result = SlideEditResult(operations=[], blocks=[_blocks()[0], diagram])
    generator = ScriptedEditGenerator([result])
    tree = FlexContainer(
        type="column",
        id="root",
        children=[
            FlexLeaf(id="title", block_id="t1", text_style="title", grow=0.5),
            FlexLeaf(id="body", block_id="b1", grow=3),
        ],
    )

    async def run():
        return await run_slide_edit_workflow(
            build_slide_edit_workflow(generator),
            payload=_payload(
                instruction="将输入、处理、输出做成流程图" if requested else "调整排版"
            ),
            slide_id="s",
            layout_id="bullets",
            blocks=_blocks(),
            layout_mode="flex",
            layout_tree=tree,
        )

    if requested:
        _, _, issues, blocks = await run()
        assert not [issue for issue in issues if issue.severity == "error"]
        assert blocks[-1].edges == diagram.edges
        assert len(generator.prompts) == 1
    else:
        with pytest.raises(InvalidSlideEditOutputError, match="流程图须保持有效连线"):
            await run()
        assert len(generator.prompts) == 2


def _blocks() -> list[TextBlock | BulletsBlock]:
    return [
        TextBlock(id="t1", slot_id="title", text="现状与问题", locked=False),
        BulletsBlock(
            id="b1",
            slot_id="body",
            items=["交付慢", "重复建设"],
            locked=False,
        ),
    ]


def _payload(**overrides) -> SlideEditInput:
    base = {
        "deck_title": "平台化复盘",
        "tone": "professional",
        "page_title": "现状与问题",
        "layout_id": "bullets",
        "instruction": "正文再短一点",
        "blocks": [
            {
                "block_id": "t1",
                "slot_id": "title",
                "type": "text",
                "text": "现状与问题",
            },
            {
                "block_id": "b1",
                "slot_id": "body",
                "type": "bullets",
                "items": ["交付慢", "重复建设"],
            },
        ],
    }
    return SlideEditInput(**{**base, **overrides})


class ScriptedEditGenerator:
    def __init__(self, batches: list[list]) -> None:
        self._batches = batches
        self.prompts: list[list[str]] = []

    async def generate(self, payload: SlideEditInput):
        self.prompts.append(list(payload.issues))
        return self._batches[min(len(self.prompts) - 1, len(self._batches) - 1)]


@pytest.mark.asyncio
async def test_workflow_repairs_capacity_overflow_once() -> None:
    too_long = ["超出容量的要点" * 12] * 9
    generator = ScriptedEditGenerator(
        [
            [BulletsPatch(block_id="b1", items=too_long)],
            [BulletsPatch(block_id="b1", items=["精简要点一", "精简要点二"])],
        ]
    )
    workflow = build_slide_edit_workflow(generator)

    operations, discarded, issues, patched = await run_slide_edit_workflow(
        workflow,
        payload=_payload(),
        slide_id="slide-1",
        layout_id="bullets",
        blocks=_blocks(),
    )

    assert generator.prompts[0] == []
    assert generator.prompts[1]
    assert discarded == []
    assert issues == []
    assert operations[0].after is not None
    assert operations[0].after["items"] == ["精简要点一", "精简要点二"]
    assert patched[1].items == ["精简要点一", "精简要点二"]


@pytest.mark.asyncio
async def test_workflow_rejects_unresolved_overflow_after_one_repair() -> None:
    from app.infrastructure.llm.errors import InvalidSlideEditOutputError

    too_long = ["超出容量的要点" * 12] * 9
    generator = ScriptedEditGenerator([[BulletsPatch(block_id="b1", items=too_long)]])
    workflow = build_slide_edit_workflow(generator)

    with pytest.raises(InvalidSlideEditOutputError, match="溢出"):
        await run_slide_edit_workflow(
            workflow,
            payload=_payload(),
            slide_id="slide-1",
            layout_id="bullets",
            blocks=_blocks(),
        )

    assert len(generator.prompts) == 2


@pytest.mark.asyncio
async def test_workflow_validates_flex_slide_against_tree() -> None:
    """flex 页的 slot_id 就是块自己的 id，拿固定布局槽位表比对会全判成非法槽位。"""
    blocks = [
        TextBlock(id="pg-title", slot_id="pg-title", text="云南七天深度游", locked=False),
        TextBlock(id="pg-lead", slot_id="pg-lead", text="七天行程参考", locked=False),
    ]
    tree = FlexContainer(
        type="column",
        id="root",
        children=[
            FlexLeaf(id="leaf-title", block_id="pg-title", grow=0.6, text_style="title"),
            FlexLeaf(id="leaf-lead", block_id="pg-lead", grow=1.4),
        ],
    )
    generator = ScriptedEditGenerator(
        [[TextPatch(block_id="pg-lead", text="七天行程、交通与预算参考")]]
    )
    workflow = build_slide_edit_workflow(generator)

    operations, _, issues, patched = await run_slide_edit_workflow(
        workflow,
        payload=_payload(
            layout_id="cover",
            layout_mode="flex",
            blocks=[
                {
                    "block_id": "pg-lead",
                    "slot_id": "pg-lead",
                    "type": "text",
                    "text": "七天行程参考",
                }
            ],
        ),
        slide_id="slide-1",
        layout_id="cover",
        layout_mode="flex",
        layout_tree=tree,
        blocks=blocks,
    )

    assert [op.block_id for op in operations] == ["pg-lead"]
    assert [issue for issue in issues if issue.severity == "error"] == []
    assert patched[1].text == "七天行程、交通与预算参考"


@pytest.mark.asyncio
async def test_workflow_filters_locked_ops() -> None:
    blocks = [
        TextBlock(id="t1", slot_id="title", text="标题", locked=True),
        BulletsBlock(id="b1", slot_id="body", items=["要点"], locked=False),
    ]
    generator = ScriptedEditGenerator(
        [
            [
                TextPatch(block_id="t1", text="不应生效"),
                BulletsPatch(block_id="b1", items=["新要点"]),
            ]
        ]
    )
    workflow = build_slide_edit_workflow(generator)

    operations, discarded, _, patched = await run_slide_edit_workflow(
        workflow,
        payload=_payload(
            blocks=[
                {
                    "block_id": "b1",
                    "slot_id": "body",
                    "type": "bullets",
                    "items": ["要点"],
                }
            ]
        ),
        slide_id="slide-1",
        layout_id="bullets",
        blocks=blocks,
    )

    assert [op.block_id for op in operations] == ["b1"]
    assert any("人工修改" in item.reason for item in discarded)
    assert patched[0].text == "标题"
    assert patched[1].items == ["新要点"]
