from io import BytesIO

import pytest
from pptx import Presentation

from app.engine.content.content import (
    Deck,
    DiagramBlock,
    DiagramEdge,
    DiagramNode,
    Slide,
    TextBlock,
)
from app.engine.layout.flex_layout import FlexContainer, FlexLeaf
from app.engine.pptx.pptx import render_deck_to_pptx
from app.infrastructure.llm.edit_tools import EditSession
from app.modules.agents.flowchart_tools import (
    FlowchartSpec,
    build_flowchart_tools,
    compile_flowchart,
)
from app.modules.agents.runtime import ExecutionContext, execution_context
from app.modules.agents.skills import load_skill, skill_instructions

AUTHORED = [
    "flowchart LR\n A[接收] --> B[处理] --> C[完成]",
    "flowchart TB\n A{核验} -->|是| B[执行]\n A -->|否| C[修改]",
    "flowchart TB\n A[输入] --> B[校验]\n A --> C[查询]\n B --> D[汇总]\n C --> D",
    "flowchart LR\n A[执行] --> B{检查}\n B -->|重试| A\n B -->|完成| C[结束]",
]


def spec(pairs=(("a", "b"), ("b", "c")), **updates):
    return FlowchartSpec(
        **{
            "nodes": [DiagramNode(id=n, title=f"步骤{n}") for n in "abc"],
            "edges": [DiagramEdge(source=s, target=t) for s, t in pairs],
            "source_refs": ["U1"],
            **updates,
        }
    )


def tools_for(*, sources=None, instruction="生成流程图：先a，再b，最后c", session=None):
    candidate = {}
    tools = build_flowchart_tools(
        sources=sources or [], instruction=instruction, current=lambda: candidate, session=session
    )
    return {t.name: t for t in tools}, candidate


@pytest.mark.parametrize("source", AUTHORED)
async def test_authored_mermaid_roundtrip_preserves_relations_and_geometry(source):
    sources = [{"ref": "S1:1", "text": "原始关系见图", "diagrams": [{"source": source}]}]
    tools, candidate = tools_for(sources=sources)
    # A caller changing its input after construction must not change the evidence snapshot.
    sources[0]["diagrams"].clear()
    parsed = await tools["parse_flowchart"].ainvoke({"source_ref": "S1:1"})
    assert parsed.ok, parsed
    generated = await tools["generate_flowchart"].ainvoke(parsed.data)
    assert generated.ok, generated
    candidate.update(generated.data)
    diagram = generated.data["diagram"]
    assert diagram["nodes"] == parsed.data["nodes"]
    assert diagram["edges"] == parsed.data["edges"]
    assert diagram["direction"] == parsed.data["direction"]
    assert len(diagram["geometry"]["nodes"]) == len(diagram["nodes"])
    checked = await tools["validate_flowchart"].ainvoke({})
    assert checked.ok and checked.data["valid"]
    assert checked.data["source_refs"] == ["S1:1"]


async def test_user_can_supply_fenced_mermaid_and_parse_errors_are_actionable():
    tools, _ = tools_for(instruction=f"按这张原图生成流程图：\n```mermaid\n{AUTHORED[3]}\n```")
    parsed = await tools["parse_flowchart"].ainvoke({"source_ref": "U1"})
    assert parsed.ok
    for args in [{"source_ref": "unknown"}, {"source_ref": "U1", "diagram_index": -1}]:
        error = await tools["parse_flowchart"].ainvoke(args)
        assert not error.ok and error.retryable and error.code == "flowchart_parse_failed"


@pytest.mark.parametrize(
    ("candidate", "text"),
    [
        (spec(nodes=[DiagramNode(id="a", title="一"), DiagramNode(id="a", title="二")]), ""),
        (spec(pairs=[("a", "b"), ("b", "missing")]), ""),
        (spec(pairs=[("a", "b"), ("a", "b"), ("b", "c")]), ""),
        (spec(pairs=[("a", "b")]), ""),
        (spec(source_refs=["S99:1"]), ""),
        (spec(pairs=[("a", "b"), ("a", "c")]), "只是列出三个独立事项"),
        (spec(pairs=[("a", "b"), ("b", "c"), ("c", "a")]), "只是列出三个独立事项"),
        # A branch condition does not authorize inventing a loop.
        (spec(pairs=[("a", "b"), ("b", "a"), ("b", "c")]), "如果通过则发布，否则结束"),
    ],
)
def test_invalid_graph_or_unsupported_relations_are_rejected(candidate, text):
    with pytest.raises(ValueError):
        compile_flowchart(candidate, [{"ref": "U1", "text": text}])


@pytest.mark.parametrize("locked", [False, True])
async def test_fixed_layout_and_locks_reject_conversion_without_mutation(locked):
    original = TextBlock(id="body", slot_id="body", text="原文", locked=locked)
    session = EditSession(blocks=[original], tree=None, layout_mode="fixed")
    tools, _ = tools_for(session=session)
    result = await tools["generate_flowchart"].ainvoke({**spec().model_dump(), "block_id": "body"})
    assert not result.ok and result.code == "flowchart_invalid"
    assert session.blocks == [original] and not session.flowchart_refs


async def test_flex_candidates_keep_identity_and_retain_selected_source_refs():
    session = EditSession(
        blocks=[TextBlock(id="body", slot_id="body", text="原文")],
        tree=FlexContainer(id="root", type="column", children=[FlexLeaf(id="b", block_id="body")]),
        layout_mode="flex",
    )
    tools, _ = tools_for(
        session=session,
        sources=[{"ref": "S1:1", "text": "先a，再b，最后c"}],
    )
    result = await tools["generate_flowchart"].ainvoke(
        {**spec(source_refs=["S1:1"]).model_dump(), "block_id": "body"}
    )
    assert result.ok, result
    assert session.blocks[0].id == "body" and session.blocks[0].slot_id == "body"
    assert session.blocks[0].type == "diagram"
    checked = await tools["validate_flowchart"].ainvoke({"block_id": "body"})
    assert checked.ok and checked.data["source_refs"] == ["S1:1"]
    added = await tools["generate_flowchart"].ainvoke(
        {**spec().model_dump(), "after_block_id": "body"}
    )
    assert added.ok and len(session.blocks) == 2
    assert added.data["diagram"]["id"] != "body"


async def test_original_diagram_can_be_reworded_but_cannot_become_its_own_evidence():
    tools, _ = tools_for(sources=[{"ref": "S1:1", "diagrams": [{"source": AUTHORED[3]}]}])
    parsed = await tools["parse_flowchart"].ainvoke({"source_ref": "S1:1"})
    original = DiagramBlock(
        id="g",
        slot_id="visual",
        diagram_type="flow",
        **{k: v for k, v in parsed.data.items() if k != "source_refs"},
    )
    session = EditSession(blocks=[original], tree=None, layout_mode="fixed")
    tools, _ = tools_for(session=session, instruction="精简节点标题，保留原图关系")
    changed = {**parsed.data, "source_refs": ["P1"], "block_id": "g"}
    changed["nodes"][0]["title"] = "运行"
    result = await tools["generate_flowchart"].ainvoke(changed)
    assert result.ok, result
    assert session.blocks[0].id == original.id and original.nodes[0].title != "运行"
    valid = session.blocks[0].model_dump()
    changed["edges"].append({"source": "C", "target": "A", "label": "额外重试"})
    rejected = await tools["generate_flowchart"].ainvoke(changed)
    assert not rejected.ok and session.blocks[0].model_dump() == valid
    session.blocks[0].locked = True
    locked = await tools["generate_flowchart"].ainvoke({**changed, "edges": parsed.data["edges"]})
    assert not locked.ok


def test_generated_flowchart_exports_editable_nodes_and_connectors():
    result = compile_flowchart(spec(), [{"ref": "U1", "text": "先a，再b，最后c"}])
    block = result.diagram
    slide = Slide(
        id="s",
        layout_id="bullets",
        layout_mode="flex",
        blocks=[block],
        layout_tree=FlexContainer(
            id="root", type="column", children=[FlexLeaf(id="g", block_id=block.id)]
        ),
    )
    data = render_deck_to_pptx(Deck(id="d", title="流程", theme_id="ivory", slides=[slide]))
    shapes = Presentation(BytesIO(data.getvalue())).slides[0].shapes
    assert len([s for s in shapes if "-node-" in s.name]) == 3
    assert len([s for s in shapes if s.name.startswith("diagram-edge-")]) == 2
    assert all(s.shape_type != 13 for s in shapes)  # MSO_SHAPE_TYPE.PICTURE


def test_dependent_skill_instructions_are_pinned_in_task_snapshot():
    skill = load_skill("slide-editing").model_copy(deep=True)
    skill.dependencies["flowchart-generation"].instructions = "任务固定版本的流程图规范"
    context = ExecutionContext(skill=skill)
    token = execution_context.set(context)
    try:
        assert "任务固定版本的流程图规范" in skill_instructions("flowchart-generation")
    finally:
        execution_context.reset(token)
    assert "任务固定版本的流程图规范" not in load_skill("flowchart-generation").instructions
