from __future__ import annotations

import copy
import uuid
from datetime import UTC, datetime

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.skill_catalog import is_image_method
from app.infrastructure.database.session import async_session_factory
from app.modules.agents.contracts import fingerprint
from app.modules.agents.models import AgentConversation, AgentEvent, AgentMessage, AgentRun
from app.modules.agents.schemas import RunCreate, RunPublic
from app.modules.agents.skills import load_skill
from app.modules.decks.models import Slide
from app.modules.projects.models import Project

TERMINAL = {"completed", "failed", "cancelled", "budget_exhausted", "superseded", "blocked"}


def public_run(run: AgentRun) -> RunPublic:
    result = RunPublic.model_validate(run)
    # The detailed source snapshot belongs to execution, not list responses.
    result.input = {
        k: v
        for k, v in run.input.items()
        if k
        in {
            "slide_id",
            "revision",
            "slide_title",
            "regenerate_all",
            "input_version",
            "image_action",
            "selection",
            "edit_targets",
            "sample_planning",
            "sample_version_id",
            "page_count",
            "reuse_page_count",
            "page_id",
            "page_title",
            "page_position",
            "round",
            "local_round",
            "workflow_phase",
            "preparation_only",
            "skill_session_id",
            "job_id",
        }
    }
    result.role_progress = run.state.get("role_progress", {})
    result.repair_round = run.state.get("repair_round", 0)
    result.usage = run.state.get("usage", {})
    result.limits = run.state.get("limits", {})
    result.progress = run.state.get("progress", "")
    result.loaded_skills = run.state.get("loaded_skills", [])
    result.execution_started = (
        run.status == "running"
        or "elapsed_seconds" in run.state
        or run.result is not None
        or bool(result.loaded_skills)
        or any(result.usage.get(kind, 0) > 0 for kind in ("model_calls", "tool_calls", "images"))
    )
    result.failure = run.state.get("failure", {})
    if run.input.get("image_action") == "review" and run.status == "failed":
        from app.modules.image_decks.review_jobs import saved_review_failure

        result.failure = saved_review_failure(run)
    result.paused_at = (
        datetime.fromisoformat(run.state["paused_at"]) if run.state.get("paused_at") else None
    )
    result.paused_seconds = run.state.get("paused_seconds", 0)
    result.pending_image_decisions = (
        run.state.get("pending_image_decisions", 0) if run.status not in TERMINAL else 0
    )
    result.finished_at = (
        datetime.fromisoformat(run.state["finished_at"]) if run.state.get("finished_at") else None
    )
    return result


async def add_event(session: AsyncSession, run: AgentRun, kind: str, data: dict):
    if kind in TERMINAL:
        run.state = {**run.state, "finished_at": datetime.now(UTC).isoformat()}
    run.event_seq += 1
    session.add(AgentEvent(run_id=run.id, seq=run.event_seq, kind=kind, data=copy.deepcopy(data)))


async def public_runs(session, rows):
    rows = list(rows)
    legacy = [r.id for r in rows if r.status in TERMINAL and not r.state.get("finished_at")]
    ends = {}
    if legacy:
        events = await session.execute(
            select(AgentEvent.run_id, AgentEvent.created_at)
            .where(AgentEvent.run_id.in_(legacy), AgentEvent.kind.in_(TERMINAL))
            .distinct(AgentEvent.run_id)
            .order_by(AgentEvent.run_id, AgentEvent.seq.desc())
        )
        ends = dict(events.all())
    result = [public_run(row) for row in rows]
    from app.modules.agents.budgets import image_accounting, tracks_image_results

    for row, item in zip(rows, result, strict=True):
        if (
            not row.root_run_id
            and tracks_image_results(row)
            and "image_completed" not in item.usage
        ):
            item.usage = {**item.usage, **await image_accounting(session, row)}
    # Historical runs can have execution events without the newer state snapshots.
    unknown = [run.id for run in result if not run.execution_started]
    starts = set()
    if unknown:
        starts = set(
            await session.scalars(
                select(AgentEvent.run_id)
                .where(
                    AgentEvent.run_id.in_(unknown),
                    AgentEvent.kind.in_(
                        ["running", "skill_loaded", "model_started", "tool_started", "cache_hit"]
                    ),
                )
                .distinct()
            )
        )
    for run in result:
        if run.id in ends:
            run.finished_at = ends[run.id]
        if run.id in starts:
            run.execution_started = True
    return result


async def conversation(session: AsyncSession, project: Project) -> AgentConversation:
    # All callers lock the project first, so creation is unique without a race.
    row = await session.scalar(
        select(AgentConversation).where(AgentConversation.project_id == project.id)
    )
    if row is None:
        row = AgentConversation(project_id=project.id)
        session.add(row)
        await session.flush()
    return row


def source_snapshot(project: Project) -> list[dict]:
    return [
        {
            "ref": f"S{i}:{j}",
            **section,
            "source_id": str(source.id),
            "source_version": fingerprint(source.sections),
            "section_id": fingerprint(
                {"source": str(source.id), "position": j, "locator": section.get("locator", "")}
            ),
            "content_hash": fingerprint(section),
        }
        for i, source in enumerate(project.sources, 1)
        for j, section in enumerate(source.sections, 1)
    ]


async def create_run(
    session: AsyncSession, project: Project, body: RunCreate, *, retry_of: AgentRun | None = None
) -> AgentRun:
    image_skill = is_image_method(body.skill)
    if project.skill_session and image_skill:
        body = body.model_copy(update={"execution_mode": "multi"})
    if not get_settings().agent_runs_enabled:
        raise HTTPException(503, "任务服务尚未启用")
    if body.edit_targets and (body.image_action != "edit" or not image_skill):
        raise HTTPException(422, "批量选区仅用于图片页面的局部编辑")
    if body.execution_mode == "multi" and body.skill != "slide-writing" and not image_skill:
        raise HTTPException(422, "此任务使用独立技能执行；多角色协作适用于原生或图片式生成")
    await session.refresh(project, with_for_update=True)
    old = await session.scalar(
        select(AgentRun).where(
            AgentRun.project_id == project.id, AgentRun.request_key == body.request_key
        )
    )
    if old:
        if (
            old.skill_name != body.skill
            or old.instruction != body.instruction.strip()
            or old.input.get("slide_id") != (str(body.slide_id) if body.slide_id else None)
            or old.input.get("revision") != body.revision
            or old.input.get("regenerate_all") != body.regenerate_all
            or old.input.get("review_all", False) != body.review_all
            or old.input.get("image_action", "all") != body.image_action
            or old.input.get("sample_planning", "standard") != body.sample_planning
            or old.input.get("sample_version_id") != body.sample_version_id
            or old.input.get("selection")
            != (body.selection.model_dump() if body.selection else None)
            or old.input.get("edit_targets", [])
            != [target.model_dump(mode="json") for target in body.edit_targets]
            or (
                body.image_action not in {"repair", "edit"}
                and body.execution_mode is not None
                and old.execution_mode != body.execution_mode
            )
        ):
            raise HTTPException(409, "请求标识已用于其他内容")
        return old
    from app.modules.agents.orchestrator import assert_admission, enabled

    if image_skill:
        from app.modules.image_decks.preparation_jobs import stop_react_preparation

        await stop_react_preparation(session, project, "已转入用户发起的图片任务，沿用已准备内容")
    if enabled(body) and (body.skill == "slide-writing" or image_skill):
        await assert_admission(session, project)
    else:
        await assert_admission(session, project, multi_only=True)
    if image_skill:
        from app.modules.image_decks.service import create_image_run

        return await create_image_run(session, project, body, retry_of=retry_of)
    if project.generation_method != "native" and body.skill in {
        "slide-writing",
        "slide-editing",
        "deck-review",
        "visual-assets",
    }:
        raise HTTPException(409, "图片式项目请使用图片工作台生成、修改和导出")
    from app.modules.outlines.inputs import project_input_signature

    if body.skill == "outline-planning":
        from app.modules.agents.delivery_policy import automatic

        if automatic(project) and project.skill_session.get("phase") == "receiving":
            raise HTTPException(409, "请先提交材料并完成自动整稿容量检查")
        if (
            project.page_count_mode == "auto"
            and project.outline is None
            and project.outline_proposal
        ):
            from app.modules.outlines.proposal import approved_proposal

            if not approved_proposal(project):
                raise HTTPException(409, "请先在对话中确认制作方案，再生成大纲")
        if project.outline and project.outline.status in {"generating", "confirmed"}:
            raise HTTPException(409, "请等待当前大纲完成或先取消确认")
        if not any(source.char_count for source in project.sources):
            raise HTTPException(422, "请先添加输入材料")
        from app.modules.outlines.proposal import approved_proposal
        from app.modules.projects.sources import prepare_outline_sources

        if not approved_proposal(project):
            await prepare_outline_sources(project)

    snapshot = {
        "generation_method": project.generation_method,
        "presentation_rules": _presentation_rules(project),
        "sources": source_snapshot(project),
        "input_version": project_input_signature(project),
        "outline_revision": project.outline.revision if project.outline else None,
        "title": project.title,
        "audience": project.audience,
        "tone": project.tone,
        "page_count": project.page_count,
        "page_count_mode": project.page_count_mode,
        "theme_id": project.theme_id,
        "theme_overrides": project.theme_overrides,
        "instructions": project.instructions,
        **body.model_dump(mode="json", exclude={"instruction", "skill", "request_key"}),
    }
    if body.skill == "slide-editing":
        if not body.slide_id or not body.instruction.strip() or len(body.instruction.strip()) > 500:
            raise HTTPException(422, "页面修改需要页面、版本和 1–500 字指令")
        slide = await session.scalar(
            select(Slide).where(Slide.id == body.slide_id, Slide.project_id == project.id)
        )
        if slide is None:
            raise HTTPException(404, "页面不存在")
        from app.modules.decks.router._shared import _ensure_editable

        _ensure_editable(slide, body.revision)
        snapshot["slide"] = {
            key: copy.deepcopy(getattr(slide, key))
            for key in ("blocks", "layout_tree", "layout_mode", "layout_id", "title", "revision")
        }
        snapshot["slide_title"] = slide.title
    if body.skill == "slide-writing" and (
        not project.outline or project.outline.status != "confirmed"
    ):
        raise HTTPException(409, "请先确认大纲")
    skill = load_skill(body.skill)
    thread = await conversation(session, project)
    if body.skill == "slide-editing":
        previous = (
            await session.scalars(
                select(AgentMessage)
                .where(
                    AgentMessage.conversation_id == thread.id,
                    AgentMessage.role == "user",
                    AgentMessage.details["slide_id"].astext == str(body.slide_id),
                )
                .order_by(AgentMessage.created_at.desc())
                .limit(5)
            )
        ).all()
        snapshot["history"] = [
            {"instruction": m.content[:500], "note": None} for m in reversed(previous)
        ]
    run = AgentRun(
        id=uuid.uuid4(),
        project_id=project.id,
        conversation_id=thread.id,
        request_key=body.request_key,
        skill_name=skill.name,
        skill=skill.model_dump(),
        instruction=body.instruction.strip(),
        input=copy.deepcopy(snapshot),
        state={},
        event_seq=0,
    )
    if enabled(body) and (
        body.skill == "slide-writing"
        or (
            body.skill == "outline-planning"
            and is_image_method(project.generation_method)
            and get_settings().agent_react_enabled
        )
    ):
        from app.modules.agents.orchestrator import configure

        if body.skill == "outline-planning":
            run.input = {**run.input, "workflow_phase": "outline_draft"}
        configure(run, project)
    session.add(run)
    await session.flush()
    if run.execution_mode == "multi":
        from app.modules.agents.outbox import enqueue

        await enqueue(session, run)
    session.add(
        AgentMessage(
            conversation_id=thread.id,
            run_id=run.id,
            role="user",
            content=run.instruction or skill.description,
            details={
                "skill": skill.name,
                "slide_id": snapshot.get("slide_id"),
                "slide_title": snapshot.get("slide_title"),
            },
        )
    )
    await add_event(session, run, "queued", {"message": "任务已保存，等待执行"})
    await session.commit()
    return run


async def dispatch(run: AgentRun, queue) -> None:
    if run.execution_mode == "multi":
        from app.modules.agents import outbox

        async with async_session_factory() as db:
            current = await db.get(AgentRun, run.id)
            if current.status == "queued":
                await outbox.enqueue(db, current)
                await db.commit()
        await outbox.flush(queue)
        return
    # The durable queued row is the outbox. Reconciliation retries any enqueue gap.
    try:
        await queue.enqueue_job(
            "execute_agent_run", str(run.id), _job_id=f"agent-{run.id}-{run.attempt}"
        )
    except Exception:
        pass


async def request_domain_cancel(session, project_id, skill_name, *, job_id=None):
    rows = (
        await session.scalars(
            select(AgentRun)
            .where(
                AgentRun.project_id == project_id,
                (AgentRun.skill_name == skill_name)
                | (AgentRun.request_key == job_id if job_id else False),
                AgentRun.status.in_(["queued", "running", "waiting_dependencies", "waiting_user"]),
            )
            .with_for_update()
        )
    ).all()
    for row in rows:
        if row.execution_mode == "multi" and not row.parent_run_id:
            from app.modules.agents.orchestrator import cancel_tree, finish_root

            project = await session.get(Project, project_id)
            await cancel_tree(session, row)
            await finish_root(session, project, row, "cancelled")
            continue
        row.cancel_requested = True
        await add_event(session, row, "cancel_requested", {"message": "已请求取消"})


async def track_domain_run(session, project, skill_name, prepared, request_key):
    """Compatibility routes commit their domain state and outbox together."""
    from app.modules.outlines.inputs import project_input_signature

    await session.execute(select(Project.id).where(Project.id == project.id).with_for_update())
    from app.modules.agents.orchestrator import assert_admission, enabled

    await assert_admission(
        session, project, multi_only=not (enabled() and skill_name == "slide-writing")
    )
    thread = await conversation(session, project)
    skill = load_skill(skill_name)
    run = AgentRun(
        id=uuid.uuid4(),
        project_id=project.id,
        conversation_id=thread.id,
        request_key=request_key,
        skill_name=skill_name,
        skill=skill.model_dump(),
        instruction="",
        input={
            "generation_method": project.generation_method,
            "presentation_rules": _presentation_rules(project),
            "sources": source_snapshot(project),
            "input_version": project_input_signature(project),
            "title": project.title,
            "page_count": project.page_count,
            "page_count_mode": project.page_count_mode,
            "regenerate_all": False,
            "outline_revision": project.outline.revision if project.outline else None,
        },
        state={"prepared": prepared, "legacy_domain": True},
        event_seq=0,
    )
    if enabled() and (
        skill_name == "slide-writing"
        or (
            skill_name == "outline-planning"
            and is_image_method(project.generation_method)
            and get_settings().agent_react_enabled
        )
    ):
        from app.modules.agents.orchestrator import configure

        if skill_name == "outline-planning":
            run.input = {
                **run.input,
                "workflow_phase": "outline_draft",
                "job_id": prepared["job_id"],
            }
        configure(run, project)
    session.add(run)
    await session.flush()
    if run.execution_mode == "multi":
        from app.modules.agents.outbox import enqueue

        await enqueue(session, run)
    session.add(
        AgentMessage(
            conversation_id=thread.id,
            run_id=run.id,
            role="user",
            content=skill.description,
            details={"skill": skill.name},
        )
    )
    await add_event(session, run, "queued", {"message": "任务已保存，等待执行"})
    await session.commit()
    return run


def _presentation_rules(project):
    from app.modules.image_decks.resources import outline_rules

    return outline_rules(project.generation_method, project.skill_style)
