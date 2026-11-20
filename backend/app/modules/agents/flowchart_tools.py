"""Flowchart tools share the domain parser, evidence policy and ELK layout engine."""

from __future__ import annotations

import asyncio
import copy
import math
from collections.abc import Callable
from typing import Literal

from langchain_core.tools import tool
from pydantic import BaseModel, Field

from app.engine.content.content import DiagramBlock, DiagramEdge, DiagramNode
from app.engine.content.edit_ops import add_block, change_block_type
from app.engine.diagram.diagram_layout import layout_diagram, parse_mermaid
from app.engine.diagram.flow_policy import should_keep_flow_diagram
from app.engine.diagram.mermaid import mermaid_for_diagram
from app.infrastructure.llm.edit_tools import EditSession
from app.modules.agents.runtime import ToolResult


class FlowchartSpec(BaseModel):
    nodes: list[DiagramNode] = Field(min_length=2, max_length=32)
    edges: list[DiagramEdge] = Field(min_length=1, max_length=64)
    source_refs: list[str] = Field(min_length=1, max_length=16)
    direction: Literal["TB", "LR", "BT", "RL"] = "TB"


class FlowchartResult(BaseModel):
    diagram: DiagramBlock
    source_refs: list[str]
    valid: bool = True
    warnings: list[str] = Field(default_factory=list)


def flowchart_sources(sources: list[dict], instruction: str, session: EditSession | None = None):
    result = copy.deepcopy(sources)
    if instruction.strip():
        from app.modules.projects.ingest.markdown import MarkdownParser

        parsed = MarkdownParser().parse(instruction.encode())
        result.append(
            {
                "ref": "U1",
                "text": instruction,
                "diagrams": [d.model_dump() for s in parsed.sections for d in s.diagrams],
            }
        )
    if session:
        result.append(
            {
                "ref": "P1",
                "text": "\n".join(
                    str(b.model_dump(exclude={"geometry", "style"})) for b in session.blocks
                ),
                "diagrams": [
                    {
                        "nodes": [node.model_dump() for node in b.nodes],
                        "edges": [edge.model_dump() for edge in b.edges],
                        "direction": b.direction,
                        "source": b.mermaid
                        or mermaid_for_diagram(
                            b.diagram_type, b.nodes, b.edges, direction=b.direction
                        ),
                    }
                    for b in session.blocks
                    if isinstance(b, DiagramBlock)
                ],
            }
        )
    return result


def _selected(sources: list[dict], refs: list[str]) -> list[dict]:
    by_ref = {source["ref"]: source for source in sources}
    if not refs or any(ref not in by_ref for ref in refs):
        raise ValueError("source_refs 只能引用检索结果中的来源、U1（用户要求）或 P1（当前页面）")
    return [by_ref[ref] for ref in dict.fromkeys(refs)]


def _parse_source_diagram(diagram: dict):
    # Existing slide IDs differ from IDs in the derived Mermaid serialization.
    if "nodes" in diagram:
        return (
            [DiagramNode.model_validate(n) for n in diagram["nodes"]],
            [DiagramEdge.model_validate(e) for e in diagram["edges"]],
            diagram["direction"],
        )
    return parse_mermaid(diagram["source"])


def matches_source_flowchart(spec: FlowchartSpec | DiagramBlock, sources: list[dict]) -> bool:
    for source in sources:
        for diagram in source.get("diagrams", []):
            try:
                nodes, edges, direction = _parse_source_diagram(diagram)
            except (ValueError, KeyError):
                continue
            if (
                {(node.id, node.kind) for node in nodes}
                == {(node.id, node.kind) for node in spec.nodes}
                and {(e.source, e.target, e.label) for e in edges}
                == {(e.source, e.target, e.label) for e in spec.edges}
                and direction == spec.direction
            ):
                return True
    return False


def compile_flowchart(spec: FlowchartSpec, sources: list[dict]) -> FlowchartResult:
    """Build a derived diagram without silently discarding malformed graph data."""
    selected = _selected(sources, spec.source_refs)
    ids = {node.id for node in spec.nodes}
    if len(ids) != len(spec.nodes) or any(not node.id.strip() for node in spec.nodes):
        raise ValueError("流程图节点 id 必须唯一且非空")
    if any(
        not node.title.strip() or len(node.title) > 120 or len(node.desc) > 500
        for node in spec.nodes
    ):
        raise ValueError("节点须有非空标题（最多120字），说明最多500字；请精简重复内容或拆图")
    if any(edge.source not in ids or edge.target not in ids for edge in spec.edges):
        raise ValueError("连线引用了不存在的节点，请核对 source/target")
    signatures = {(e.source, e.target, e.label) for e in spec.edges}
    if len(signatures) != len(spec.edges):
        raise ValueError("流程图包含重复连线，请移除重复项")
    context = [str(source.get("text", "")) for source in selected]
    if not should_keep_flow_diagram(spec.nodes, spec.edges, allow_linear=True):
        raise ValueError("流程图必须连通，所有节点都须参与流程")
    if not matches_source_flowchart(spec, selected) and not should_keep_flow_diagram(
        spec.nodes, spec.edges, context=context or [""], allow_linear=True
    ):
        raise ValueError("材料未支持该分支、并行或循环；请保留原始拓扑或补充真实流程依据")
    block = DiagramBlock(
        id="flowchart",
        slot_id="flowchart",
        diagram_type="flow",
        nodes=spec.nodes,
        edges=spec.edges,
        direction=spec.direction,
        mermaid=mermaid_for_diagram("flow", spec.nodes, spec.edges, direction=spec.direction),
    )
    block.geometry = layout_diagram(block, 800, 400)
    geometry = block.geometry
    if not math.isfinite(geometry.font_size) or geometry.font_size < 8:
        raise ValueError("流程图缩放后字号小于8pt；请精简重复措辞、拆图或调整方向")
    warnings = ["节点较密，建议拆分以提高可读性"] if geometry.font_size < 10 else []
    return FlowchartResult(
        diagram=block, source_refs=list(dict.fromkeys(spec.source_refs)), warnings=warnings
    )


def build_flowchart_tools(
    *,
    sources: list[dict],
    instruction: str,
    current: Callable[[], dict],
    session: EditSession | None = None,
):
    # Sources are fixed for this task; generated nodes never become their own evidence.
    evidence = flowchart_sources(sources, instruction, session)

    @tool
    async def parse_flowchart(source_ref: str, diagram_index: int = 0) -> ToolResult:
        """解析指定来源中的原始 Mermaid，返回完整 nodes/edges/direction，供生成工具使用。"""
        try:
            source = _selected(evidence, [source_ref])[0]
            diagrams = source.get("diagrams", [])
            if diagram_index < 0 or diagram_index >= len(diagrams):
                raise ValueError("该来源没有对应的原始 Mermaid 图，请从材料提取 nodes/edges")
            nodes, edges, direction = await asyncio.to_thread(
                _parse_source_diagram, diagrams[diagram_index]
            )
            spec = FlowchartSpec(
                nodes=nodes, edges=edges, direction=direction, source_refs=[source_ref]
            )
            return ToolResult(ok=True, data=spec.model_dump(mode="json"))
        except ValueError as error:
            return ToolResult(
                ok=False, code="flowchart_parse_failed", retryable=True, message=str(error)[:500]
            )

    @tool
    async def generate_flowchart(
        nodes: list[DiagramNode],
        edges: list[DiagramEdge],
        source_refs: list[str],
        direction: Literal["TB", "LR", "BT", "RL"] = "TB",
        block_id: str | None = None,
        after_block_id: str | None = None,
    ) -> ToolResult:
        """根据有来源的节点和连线生成可编辑流程图及布局；页面编辑时指定替换块或新增锚点。"""
        try:
            spec = FlowchartSpec(
                nodes=nodes, edges=edges, source_refs=source_refs, direction=direction
            )
            result = await asyncio.to_thread(compile_flowchart, spec, evidence)
            if session:
                content = result.diagram.model_dump(exclude={"id", "slot_id", "locked"})
                if block_id:
                    original = session.by_id(block_id)
                    if original is None or original.locked:
                        raise ValueError("目标块不存在或已锁定，不能生成覆盖提案")
                    if isinstance(original, DiagramBlock):
                        block = result.diagram.model_copy(
                            update={
                                "id": original.id,
                                "slot_id": original.slot_id,
                                "style": original.style,
                            }
                        )
                        session.blocks = [block if b.id == block_id else b for b in session.blocks]
                    else:
                        if session.layout_mode != "flex":
                            raise ValueError("固定布局只允许修改原有流程图")
                        session.blocks, session.tree, _, block = change_block_type(
                            session.blocks,
                            session.tree,
                            block_id=block_id,
                            new_type="diagram",
                            content=content,
                        )
                elif after_block_id and session.layout_mode == "flex" and session.tree:
                    session.blocks, session.tree, block = add_block(
                        session.blocks,
                        session.tree,
                        block_type="diagram",
                        after_block_id=after_block_id,
                        content=content,
                    )
                else:
                    raise ValueError("页面编辑须传 block_id；灵活布局新增可传 after_block_id")
                result.diagram = block
                session.flowchart_refs[block.id] = result.source_refs
            elif block_id or after_block_id:
                raise ValueError("独立流程图任务不接受页面块参数")
            return ToolResult(ok=True, data=result.model_dump(mode="json"))
        except ValueError as error:
            return ToolResult(
                ok=False, code="flowchart_invalid", retryable=True, message=str(error)[:500]
            )

    @tool
    async def validate_flowchart(block_id: str | None = None) -> ToolResult:
        """复核已生成候选的拓扑、来源和布局；页面编辑时可指定流程图 block_id。"""
        value = current()
        if session:
            block = next(
                (
                    b
                    for b in reversed(session.blocks)
                    if isinstance(b, DiagramBlock) and (block_id is None or b.id == block_id)
                ),
                None,
            )
            if block is None:
                return ToolResult(ok=False, code="flowchart_missing", message="请先生成流程图")
            diagram = block.model_dump(mode="json")
            refs = session.flowchart_refs.get(block.id, ["P1"])
        else:
            diagram, refs = value.get("diagram"), value.get("source_refs", [])
        if not diagram:
            return ToolResult(
                ok=False,
                code="flowchart_missing",
                retryable=True,
                message="请先使用 generate_flowchart 生成候选",
            )
        try:
            spec = FlowchartSpec(**{**diagram, "source_refs": refs})
            result = await asyncio.to_thread(compile_flowchart, spec, evidence)
            return ToolResult(
                ok=True,
                data={
                    "valid": True,
                    "source_refs": refs,
                    "node_count": len(result.diagram.nodes),
                    "edge_count": len(result.diagram.edges),
                    "warnings": result.warnings,
                },
            )
        except ValueError as error:
            return ToolResult(
                ok=False, code="flowchart_invalid", retryable=True, message=str(error)[:500]
            )

    return [parse_flowchart, generate_flowchart, validate_flowchart]
