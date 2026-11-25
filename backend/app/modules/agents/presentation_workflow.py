"""Preparation phases use the same leased Agent DAG as presentation generation."""

import copy
import uuid

from sqlalchemy import select

from app.infrastructure.database.session import async_session_factory
from app.modules.agents.models import AgentRun
from app.modules.agents.service import add_event, conversation, source_snapshot
from app.modules.agents.skills import load_skill
from app.modules.projects.models import Project


async def create_preparation_run(session, project, phase, job_id):
    from app.modules.agents import outbox
    from app.modules.agents.orchestrator import configure
    from app.modules.outlines.inputs import project_input_signature

    thread = await conversation(session, project)
    skill = load_skill(project.generation_method)
    run = AgentRun(
        id=uuid.uuid4(),
        project_id=project.id,
        conversation_id=thread.id,
        request_key=job_id[:100],
        skill_name=skill.name,
        skill=skill.model_dump(),
        instruction="",
        input={
            "workflow_phase": phase,
            "skill_session_id": project.skill_session["id"],
            "title": project.title,
            "sources": source_snapshot(project),
            "input_version": project_input_signature(project),
            "page_count": project.page_count,
            "page_count_mode": project.page_count_mode,
            "generation_method": project.generation_method,
            "job_id": job_id,
        },
        state={"prepared": {"kind": "outline", "job_id": job_id}},
        event_seq=0,
    )
    configure(run, project)
    session.add(run)
    await session.flush()
    await add_event(session, run, "queued", {"message": "已交给协调 Agent 整理制作方案"})
    await outbox.enqueue(session, run)
    await session.commit()
    return run


async def initialize_preparation(run):
    from app.modules.agents.leases import fenced
    from app.modules.agents.orchestrator import node

    async with async_session_factory() as session:
        await session.get(Project, run.project_id, with_for_update=True)
        root = await fenced(session, run.id, run.lease_owner, run.fencing_token)
        if root.state.get("graph_initialized"):
            return
        from app.modules.agents.orchestrator import REACT_VERSION

        if root.executor_version == REACT_VERSION:
            from app.modules.agents.react_scheduler import initialize_react_graph

            await initialize_react_graph(session, root)
            await session.commit()
            return
        child = await node(
            session, root, "preparation", "coordinator", root.input["workflow_phase"], root.input
        )
        child.state = {"prepared": copy.deepcopy(root.state["prepared"])}
        root.status = "waiting_dependencies"
        root.lease_owner, root.lease_until = None, None
        root.state = {**root.state, "graph_initialized": True}
        await session.commit()


async def advance_preparation(session, project, root):
    from app.modules.agents import outbox
    from app.modules.agents.orchestrator import finish_root, role_progress

    children = (
        await session.scalars(select(AgentRun).where(AgentRun.root_run_id == root.id))
    ).all()
    root.state = {**root.state, "role_progress": role_progress(children)}
    child = children[0]
    root.stage = child.stage
    if child.status == "pending":
        child.status = "queued"
        await outbox.enqueue(session, child)
    elif child.status == "completed":
        root.result = child.result
        await finish_root(session, project, root, "completed")
    elif child.status in {"failed", "budget_exhausted", "cancelled", "blocked"}:
        await finish_root(session, project, root, child.status, child.error)
    else:
        root.status = "waiting_dependencies"
    await session.commit()


async def perform_preparation(run, root, worker):
    from app.modules.agents.multi_tasks import require_tool
    from app.modules.agents.runtime import execution_context

    context = execution_context.get()
    if run.stage == "outline_proposal":
        from app.modules.outlines.proposal import generate_outline_proposal

        await require_tool(run, "generate_outline_proposal")
        context.usage["tool_calls"] += 1
        await context.emit(
            "tool_started", {"tool": "generate_outline_proposal", "message": "正在建议页数与结构"}
        )
        await generate_outline_proposal(worker, str(root.project_id), root.input["job_id"])
        async with async_session_factory() as session:
            project = await session.get(Project, root.project_id)
            state = project.outline_proposal
            if state.get("status") != "draft":
                raise ValueError(state.get("error") or "方案未能完成，请重试")
            await context.emit(
                "tool_completed",
                {
                    "tool": "generate_outline_proposal",
                    "ok": True,
                    "message": "制作方案已保存，等待用户确认",
                },
            )
            return "outline_proposal", copy.deepcopy(state)
    from app.modules.agents.adapters import build_tools
    from app.modules.agents.runtime import invoke_direct_tool

    await require_tool(run, "generate_outline")
    tool = next(t for t in build_tools(run, worker) if t.name == "generate_outline")
    return "outline_draft", await invoke_direct_tool(context, tool)
