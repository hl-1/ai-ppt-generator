"""Refresh edited outlines in the background, never issue paid image requests."""

import logging
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.core.skill_catalog import is_image_method
from app.infrastructure.database.session import async_session_factory
from app.modules.agents.contracts import fingerprint
from app.modules.agents.runtime import RunCancelled
from app.modules.image_decks import content_center
from app.modules.projects.models import Project

logger = logging.getLogger(__name__)


def react_preparation_enabled():
    from app.core.config import get_settings

    cfg = get_settings()
    return (
        cfg.agent_runs_enabled
        and cfg.multi_agent_enabled
        and cfg.agent_react_enabled
        and cfg.image_content_pipeline_enabled
    )


async def start_react_preparation(session, project):
    """Persist preparation and its outbox atomically with outline confirmation."""
    from app.core.config import get_settings
    from app.modules.agents.models import AgentRun
    from app.modules.agents.orchestrator import configure
    from app.modules.agents.outbox import enqueue
    from app.modules.agents.service import conversation, source_snapshot
    from app.modules.agents.skills import load_skill

    if get_settings().skill_fixed_image_enabled:
        # The fixed producer starts content on demand. Avoid a preparation root
        # that the sample request would immediately cancel and rebuild.
        project.outline.content_preparation = {"status": "stale", "prepared_pages": 0}
        return None

    await session.execute(select(Project.id).where(Project.id == project.id).with_for_update())
    context = content_center.project_context(project)
    key = fingerprint(context)
    request_key = f"prepare:{project.id}:{project.outline.revision}:{key[:16]}"
    existing = await session.scalar(
        select(AgentRun).where(
            AgentRun.project_id == project.id, AgentRun.request_key == request_key
        )
    )
    if existing:
        return existing
    from app.modules.agents.orchestrator import ACTIVE

    active = await session.scalar(
        select(AgentRun.id).where(
            AgentRun.project_id == project.id,
            AgentRun.parent_run_id.is_(None),
            AgentRun.status.in_(ACTIVE),
        )
    )
    if active:
        return None
    thread = await conversation(session, project)
    skill = load_skill(project.generation_method)
    run = AgentRun(
        id=uuid.uuid4(),
        project_id=project.id,
        conversation_id=thread.id,
        request_key=request_key,
        skill_name=skill.name,
        skill=skill.model_dump(),
        instruction="",
        input={
            "title": project.title,
            "sources": source_snapshot(project),
            "pages": context["pages"],
            "targets": [p["id"] for p in context["pages"]],
            "image_action": "prepare",
            "preparation_only": True,
            "preparation_hash": key,
            "page_count": len(context["pages"]),
            "generation_method": project.generation_method,
        },
        state={},
        event_seq=0,
    )
    configure(run, project)
    session.add(run)
    await session.flush()
    await enqueue(session, run)
    project.outline.content_preparation = {
        "status": "preparing",
        "prepared_pages": 0,
        "total_pages": len(context["pages"]),
        "context_hash": key,
        "run_id": str(run.id),
        "message": "协调 Agent 正在安排文案与独立审核",
    }
    return run


async def stop_react_preparation(session, project, message):
    """Transfer unfinished preparation to a user-requested generation or outline edit."""
    from app.modules.agents.models import AgentRun
    from app.modules.agents.orchestrator import ACTIVE, cancel_tree, finish_root

    runs = (
        await session.scalars(
            select(AgentRun)
            .where(
                AgentRun.project_id == project.id,
                AgentRun.parent_run_id.is_(None),
                AgentRun.status.in_(ACTIVE),
                AgentRun.input["preparation_only"].astext == "true",
            )
            .with_for_update()
        )
    ).all()
    for run in runs:
        await cancel_tree(session, run)
        run.cancel_requested = False
        await finish_root(session, project, run, "cancelled", message)


async def reconcile_content_preparation(worker):
    """Recover a lost enqueue or interrupted worker using the persisted preparation status."""
    from app.core.config import get_settings
    from app.modules.outlines.models import ProjectOutline

    if not get_settings().image_content_pipeline_enabled:
        return
    async with async_session_factory() as session:
        rows = (
            await session.scalars(
                select(ProjectOutline)
                .where(
                    ProjectOutline.status.in_(
                        ["confirmed"] if react_preparation_enabled() else ["draft", "confirmed"]
                    ),
                    ProjectOutline.content_preparation["status"].astext.in_(["preparing", "stale"]),
                    ProjectOutline.updated_at < datetime.now(UTC) - timedelta(seconds=30),
                )
                .limit(20)
            )
        ).all()
        identities = [(str(row.project_id), row.revision) for row in rows]
    for project_id, revision in identities:
        try:
            await worker["redis"].enqueue_job(
                "prepare_outline_content",
                project_id,
                revision,
                _job_id=f"content-prepare-{project_id}-{revision}",
            )
        except Exception:
            logger.warning("content preparation enqueue deferred project=%s", project_id)


async def prepare_outline_content(worker, project_id, revision):
    project_id = uuid.UUID(project_id)
    async with async_session_factory() as session:
        project = await session.scalar(
            select(Project)
            .where(Project.id == project_id)
            .options(selectinload(Project.sources), selectinload(Project.outline))
        )
        if (
            not project
            or not project.outline
            or project.outline.revision != revision
            or not is_image_method(project.generation_method)
            or project.outline.status not in {"draft", "confirmed"}
        ):
            return
        if react_preparation_enabled():
            if project.outline.status == "confirmed":
                await start_react_preparation(session, project)
                await session.commit()
            return
        context = content_center.project_context(project)
        source_key = fingerprint(context)

    async def checkpoint():
        async with async_session_factory() as session:
            row = await session.scalar(
                select(Project)
                .where(Project.id == project_id)
                .options(selectinload(Project.sources), selectinload(Project.outline))
            )
            if (
                not row
                or not row.outline
                or row.outline.status not in {"draft", "confirmed"}
                or fingerprint(content_center.project_context(row)) != source_key
            ):
                raise RunCancelled()

    try:
        result = await content_center.prepare_outline(
            project_id, context, content_center.chat(worker.get("skill_chat_model")), checkpoint
        )
    except RunCancelled:
        return
    except Exception:
        logger.exception("content preparation failed project=%s revision=%s", project_id, revision)
        result = {
            "status": "failed",
            "prepared_pages": 0,
            "message": "内容准备未完成，生成前将继续审核，已完成内容已保存",
        }
    async with async_session_factory() as session:
        row = await session.scalar(
            select(Project)
            .where(Project.id == project_id)
            .options(selectinload(Project.sources), selectinload(Project.outline))
            .with_for_update()
        )
        if row and row.outline and fingerprint(content_center.project_context(row)) == source_key:
            row.outline.content_preparation = result
            await session.commit()
