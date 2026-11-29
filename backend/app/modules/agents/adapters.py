"""Skill tools reuse the existing validated domain workflows."""

from __future__ import annotations

import asyncio
import uuid

import httpx
from arq import Retry
from langchain_core.tools import tool
from sqlalchemy import select

from app.core.config import get_settings
from app.engine.layout.flex_layout import FlexContainer
from app.infrastructure.database.session import async_session_factory
from app.infrastructure.llm.base import SlideEditInput
from app.infrastructure.llm.factory import create_slide_edit_generator
from app.infrastructure.llm.slide_edit import block_to_edit_input
from app.modules.agents.models import AgentRun
from app.modules.agents.runtime import execution_context
from app.modules.decks.edit_workflow import (
    build_slide_edit_workflow,
    parse_slide_blocks,
    run_slide_edit_workflow,
)
from app.modules.decks.schemas import AiEditProposalPublic
from app.modules.projects.models import Project


async def edit_proposal(run: AgentRun, model) -> dict:
    snap = run.input
    slide = snap["slide"]
    blocks = parse_slide_blocks(slide["blocks"])
    from app.engine.content.slide_patch import unlocked_editable_blocks

    tree = FlexContainer.model_validate(slide["layout_tree"]) if slide["layout_tree"] else None
    payload = SlideEditInput(
        deck_title=snap["title"],
        audience=snap["audience"],
        tone=snap["tone"],
        page_title=slide["title"],
        layout_id=slide["layout_id"],
        layout_mode=slide["layout_mode"],
        instruction=run.instruction,
        history=snap.get("history", []),
        blocks=[block_to_edit_input(b) for b in unlocked_editable_blocks(blocks)],
        original_blocks=blocks,
        layout_tree=tree,
    )
    generator = create_slide_edit_generator(model)
    operations, discarded, issues, _ = await run_slide_edit_workflow(
        build_slide_edit_workflow(generator),
        payload=payload,
        slide_id=snap["slide_id"],
        layout_id=slide["layout_id"],
        layout_mode=slide["layout_mode"],
        layout_tree=tree,
        blocks=blocks,
        theme_id=snap["theme_id"],
        theme_overrides=snap["theme_overrides"],
    )
    return AiEditProposalPublic(
        revision=snap["revision"],
        operations=[o.model_dump(mode="json") for o in operations],
        discarded=[{"block_id": d.block_id, "reason": d.reason} for d in discarded],
        warnings=[i for i in issues if i.severity == "warning"],
    ).model_dump(mode="json")


async def prepare_domain(run: AgentRun, kind: str):
    """Commit domain job identity and its run checkpoint in one DB transaction."""
    context = execution_context.get()
    if context.state.get("prepared"):
        return context.state["prepared"]
    async with async_session_factory() as session:
        project = await session.get(Project, run.project_id, with_for_update=True)
        if run.execution_mode == "multi":
            from app.modules.agents.leases import fenced

            await fenced(session, run.id, run.lease_owner, run.fencing_token)
        from app.modules.outlines.inputs import project_input_signature

        if project_input_signature(project) != run.input["input_version"]:
            raise ValueError("项目输入已变化，请重新发起任务")
        state = {"kind": kind}
        if kind == "outline":
            from app.modules.outlines.models import ProjectOutline
            from app.modules.outlines.progress import new_execution
            from app.modules.projects.sources import refresh_topic_sources
            from app.modules.travel.research import is_travel
            from app.modules.travel.schemas import TravelConditions

            if project.outline and project.outline.status == "confirmed":
                raise ValueError("请先取消大纲确认")
            if is_travel(project):
                conditions = TravelConditions.model_validate(project.travel_conditions or {})
                if not conditions.confirmed or not conditions.destination:
                    raise ValueError("请先确认旅行条件和目的地")
            refresh_topic_sources(project)
            outline = project.outline
            if outline is None:
                outline = ProjectOutline(project_id=project.id)
                session.add(outline)
            elif outline.status == "generating":
                raise ValueError("已有大纲任务正在执行")
            job_id = f"outline-agent-{run.id}"
            outline.status, outline.error, outline.error_code, outline.job_id = (
                "generating",
                None,
                None,
                job_id,
            )
            outline.execution = new_execution(
                job_id, travel=is_travel(project), max_attempts=3
            ).model_dump(mode="json")
            state["job_id"] = job_id
        elif kind == "deck":
            from app.modules.decks.service import clear_cancel, load_slides, sync_slides

            if (
                not project.outline
                or project.outline.status != "confirmed"
                or project.outline.revision != run.input["outline_revision"]
            ):
                raise ValueError("已确认大纲版本已变化")
            if any(s.status == "generating" for s in await load_slides(session, project.id)):
                raise ValueError("页面正在生成")
            pending = await sync_slides(
                session,
                project,
                regenerate_all=run.input["regenerate_all"],
                preserve_content=run.execution_mode == "multi",
            )
            state["slide_ids"] = [str(s.id) for s in pending]
            await clear_cancel(project.id)
            project.status = "generating" if pending else project.status
        else:
            from app.modules.travel.research import create_research, is_travel
            from app.modules.travel.schemas import TravelConditions

            if not is_travel(project):
                raise ValueError("此项目不是旅行规划")
            conditions = TravelConditions.model_validate(project.travel_conditions or {})
            if not conditions.confirmed or not conditions.destination:
                raise ValueError("请先确认旅行条件和目的地")
            research = await create_research(session, project, commit=False)
            state["research_id"] = str(research.id)
        context.state["prepared"] = state
        row = await session.get(AgentRun, run.id, with_for_update=True)
        row.state = dict(context.state)
        await session.commit()
    return state


def build_tools(run: AgentRun, worker: dict):
    if run.input.get("image_action") == "edit":
        from app.modules.image_decks.edit_tools import build_image_edit_tools

        return build_image_edit_tools(run)
    if run.input.get("image_action") == "repair":
        from app.modules.image_decks.repair_tools import build_local_repair_tool

        return [build_local_repair_tool(run)]
    context = execution_context.get()
    from app.modules.agents.flowchart_tools import build_flowchart_tools

    flowchart_tools = build_flowchart_tools(
        sources=run.input["sources"],
        instruction=run.instruction,
        current=lambda: context.state.get("candidate", {}).get("generate_flowchart", {}),
    )

    async def cached(name, fn):
        outputs = context.state.setdefault("outputs", {})
        if name not in outputs:
            value = await fn()
            outputs[name] = value
            await context.emit("artifact_ready", {"message": "已保存阶段结果", "tool": name})
        return outputs[name]

    @tool
    def search_project_sources(query: str = "") -> dict:
        """检索项目输入快照中的材料，返回来源编号及原文。"""
        from app.modules.knowledge.retrieval import rank_snapshot

        return {
            "matches": rank_snapshot(run.input["sources"], query, limit=12)
            if query.strip()
            else run.input["sources"][:12]
        }

    @tool
    async def generate_outline() -> dict:
        """按项目设置生成大纲并执行领域校验，结果作为草稿等待用户确认。"""

        async def execute():
            from app.modules.outlines.models import ProjectOutline
            from app.modules.outlines.tasks import generate_outline as generate
            from app.worker.retry import MAX_TRIES

            state = await prepare_domain(run, "outline")
            # This domain workflow runs inside an agent job, so its ARQ retry
            # must be handled here rather than failing the enclosing executor.
            for attempt in range(1, MAX_TRIES + 1):
                context.check_budget()
                try:
                    await generate(
                        {**worker, "job_try": attempt}, str(run.project_id), state["job_id"]
                    )
                    break
                except Retry as retry:
                    if attempt == MAX_TRIES:
                        raise
                    await asyncio.sleep((retry.defer_score or 0) / 1000)
            async with async_session_factory() as session:
                row = await session.scalar(
                    select(ProjectOutline).where(ProjectOutline.project_id == run.project_id)
                )
                if row.status not in {"draft", "confirmed"}:
                    raise ValueError(row.error or "大纲未通过生成验收")
                return {"revision": row.revision, "pages": row.pages, "status": row.status}

        return await cached("generate_outline", execute)

    @tool
    async def generate_deck() -> dict:
        """使用已确认大纲并行生成页面，保留既有格式和证据验收。"""

        async def execute():
            from app.modules.decks.service import load_slides
            from app.modules.decks.tasks import generate_deck as generate

            state = await prepare_domain(run, "deck")
            await generate(worker, str(run.project_id), state["slide_ids"])
            async with async_session_factory() as session:
                slides = await load_slides(session, run.project_id)
                return {
                    "ready": sum(s.status == "ready" for s in slides),
                    "total": len(slides),
                    "failed": [
                        {"slide_id": str(s.id), "message": s.error}
                        for s in slides
                        if s.status == "failed"
                    ],
                }

        return await cached("generate_deck", execute)

    @tool
    async def review_deck() -> dict:
        """检查整份稿件的结构、排版、证据和导出条件，返回逐页问题。"""
        from app.modules.decks.quality import build_quality_report
        from app.modules.decks.service import load_slides

        async with async_session_factory() as session:
            project = await session.get(Project, run.project_id)
            return build_quality_report(
                project, await load_slides(session, run.project_id)
            ).model_dump(mode="json")

    @tool
    async def validate_outline() -> dict:
        """检查大纲是否已生成且页数符合项目目标。"""
        async with async_session_factory() as session:
            p = await session.get(Project, run.project_id)
            return {
                "valid": bool(p.outline and len(p.outline.pages) == p.page_count),
                "status": p.outline.status if p.outline else "missing",
            }

    @tool
    async def validate_slide() -> dict:
        """检查已有页面和导出门禁。"""
        return await review_deck.ainvoke({})

    @tool
    async def search_web(query: str) -> dict:
        """按用户要求检索网页资料，保留来源链接；服务未配置时明确返回。"""
        from app.infrastructure.providers.travel import TravelProviders
        from app.modules.travel.schemas import ResearchData

        if not get_settings().firecrawl_api_key:
            return {"available": False, "message": "网页检索尚未配置", "sources": []}
        async with httpx.AsyncClient() as client:
            provider = TravelProviders(client, get_settings(), ResearchData())
            await provider.search(query[:300])
            return {"sources": [s.model_dump(mode="json") for s in provider.data.sources]}

    @tool
    async def plan_visual_assets() -> dict:
        """读取大纲配图计划，返回主体、真实场景要求和页面对应关系。"""
        async with async_session_factory() as session:
            p = await session.get(Project, run.project_id)
            return {
                "pages": [
                    {"title": page.get("title"), "image_plan": page.get("image_plan")}
                    for page in (p.outline.pages if p.outline else [])
                ]
            }

    @tool
    async def search_images(query: str) -> dict:
        """检索真实图库素材候选，供用户选择后应用。"""
        from app.infrastructure.providers.images.base import ImageRequest
        from app.modules.media.candidates import search_candidates

        return (
            await search_candidates(
                run.project_id,
                ImageRequest(
                    query=query[:300], prompt=query[:300], aspect_ratio=16 / 9, require_real=True
                ),
            )
        ).model_dump(mode="json")

    @tool
    async def research_travel() -> dict:
        """按已确认旅行条件查询天气、交通和官方资料，保存规划结果。"""

        async def execute():
            from app.modules.travel.models import TravelResearch
            from app.modules.travel.research import execute_research

            state = await prepare_domain(run, "travel")
            async with async_session_factory() as session:
                pending = await session.get(
                    TravelResearch, uuid.UUID(state["research_id"]), with_for_update=True
                )
                if pending and pending.status == "researching":
                    pending.status = "queued"
                    await session.commit()
            await execute_research(uuid.UUID(state["research_id"]), model=worker.get("chat_model"))
            async with async_session_factory() as session:
                r = await session.get(TravelResearch, uuid.UUID(state["research_id"]))
                if r.status not in {"ready", "partial"}:
                    raise ValueError("旅行资料查询未完成")
                return {"research_id": str(r.id), "status": r.status, "data": r.data}

        return await cached("research_travel", execute)

    return [
        *flowchart_tools,
        search_project_sources,
        generate_outline,
        generate_deck,
        review_deck,
        validate_outline,
        validate_slide,
        search_web,
        plan_visual_assets,
        search_images,
        research_travel,
    ]
