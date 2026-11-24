"""Refresh edited outlines in the background, never issue paid image requests."""

import logging
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.infrastructure.database.session import async_session_factory
from app.modules.agents.contracts import fingerprint
from app.modules.agents.runtime import RunCancelled
from app.modules.image_decks import content_center
from app.modules.projects.models import Project

logger = logging.getLogger(__name__)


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
                    ProjectOutline.status.in_(["draft", "confirmed"]),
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
            or project.generation_method not in {"codex-ppt", "baoyu-slide-deck"}
            or project.outline.status not in {"draft", "confirmed"}
        ):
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
