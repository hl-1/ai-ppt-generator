import logging
import uuid
from typing import Annotated

from arq.connections import ArqRedis
from arq.jobs import Job
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_queue
from app.api.sse import event_stream_response
from app.core.skill_catalog import is_image_method, page_limit
from app.engine.content.evidence import evidence_problem, prepare_page_plan
from app.engine.content.image_outline import image_outline_page
from app.engine.content.outline import OutlinePage
from app.engine.layout.layout import load_layouts
from app.engine.quality.topic_uniqueness import find_duplicate_topic_pages
from app.infrastructure.database.session import get_session
from app.modules.decks.service import invalidate_outline_slides
from app.modules.outlines.errors import outline_failure
from app.modules.outlines.inputs import migrate_outline_signature, outline_input_matches
from app.modules.outlines.models import ProjectOutline
from app.modules.outlines.progress import (
    apply_event,
    new_execution,
    outline_events,
    publish_outline_event,
)
from app.modules.outlines.schemas import (
    OutlineEvent,
    OutlineExecution,
    OutlineGenerateAccepted,
    OutlinePublic,
    OutlineRevisionRequest,
    OutlineUpdate,
)
from app.modules.projects.models import Project
from app.modules.projects.router import OwnedProject
from app.modules.projects.schemas import MAX_PAGE_COUNT
from app.modules.projects.sources import prepare_outline_sources
from app.modules.travel.planning import travel_context, travel_sections
from app.modules.travel.research import current_research, is_travel
from app.modules.travel.schemas import TravelConditions
from app.worker.retry import MAX_TRIES

router = APIRouter(prefix="/projects/{project_id}/outline", tags=["outline"])
logger = logging.getLogger(__name__)
SessionDep = Annotated[AsyncSession, Depends(get_session)]
QueueDep = Annotated[ArqRedis, Depends(get_queue)]


def _outline_or_404(project: Project) -> ProjectOutline:
    if project.outline is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="尚未生成大纲")
    return project.outline


def _ensure_revision(outline: ProjectOutline, revision: int) -> None:
    if outline.revision != revision:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="大纲已被其他操作更新，请刷新后重试",
        )


def _ensure_draft(outline: ProjectOutline) -> None:
    if outline.status != "draft":
        detail = "请先取消确认" if outline.status == "confirmed" else "当前大纲不可编辑"
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=detail)


async def _validate_pages(project: Project, pages: list, session: AsyncSession) -> None:
    skill_mode = is_image_method(project.generation_method)
    limit = page_limit(
        project.generation_method,
        max(MAX_PAGE_COUNT, project.page_count if is_travel(project) else 0),
    )
    if len(pages) > limit:
        raise HTTPException(422, f"大纲页数不能超过 {limit} 页")
    sources = {
        f"S{i}:{j}": section.get("text", "")
        for i, source in enumerate(project.sources, 1)
        for j, section in enumerate(source.sections, 1)
    }
    if is_travel(project):
        research = await current_research(session, project)
        if (
            not research
            or research.stale
            or not project.outline
            or research.id != project.outline.travel_research_id
        ):
            raise HTTPException(409, "旅行资料已更新或失效，请重新生成大纲")
        sources.update({section.ref: section.text for section in travel_sections(research)})
        if not skill_mode:
            from app.modules.travel.outline import travel_coverage_issues

            problems = travel_coverage_issues(pages, travel_context(research))
            if problems:
                raise HTTPException(422, "；".join(problems))
    for page in pages:
        if skill_mode and any(i < 1 or i > len(pages) for i in page.review_with):
            raise HTTPException(422, f"{page.title}：审核依赖指向不存在的页面")
        if any(ref not in sources for ref in page.source_refs):
            raise HTTPException(status_code=422, detail=f"{page.title}：引用的来源不存在")
        for item in page.evidence if not skill_mode else []:
            problem = evidence_problem(item, sources)
            if problem:
                raise HTTPException(status_code=422, detail=f"{page.title}：{problem}")
    if not skill_mode:
        valid_layouts = load_layouts()
        invalid = sorted({page.layout_id for page in pages if page.layout_id not in valid_layouts})
        if invalid:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"大纲包含未知布局：{'、'.join(invalid)}",
            )
    if len(pages) != project.page_count:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"大纲必须包含 {project.page_count} 页",
        )


@router.get("", response_model=OutlinePublic)
async def get_outline(project: OwnedProject) -> ProjectOutline:
    return _outline_or_404(project)


@router.post(
    "/generate",
    response_model=OutlineGenerateAccepted,
    status_code=status.HTTP_202_ACCEPTED,
)
async def generate_outline(
    project: OwnedProject,
    session: SessionDep,
    queue: QueueDep,
) -> OutlineGenerateAccepted:
    await session.execute(select(Project.id).where(Project.id == project.id).with_for_update())
    from app.modules.agents.delivery_policy import automatic
    from app.modules.agents.orchestrator import assert_admission

    if automatic(project) and project.skill_session.get("phase") == "receiving":
        raise HTTPException(409, "请先提交材料并完成自动整稿容量检查")
    await assert_admission(session, project, multi_only=True)
    await session.refresh(project, ["outline"])
    if project.page_count_mode == "auto" and project.outline is None and project.outline_proposal:
        from app.modules.outlines.proposal import approved_proposal

        if not approved_proposal(project):
            raise HTTPException(409, "请先在对话中确认制作方案，再生成大纲")
    if is_travel(project):
        conditions = TravelConditions.model_validate(project.travel_conditions or {})
        if not conditions.confirmed or not conditions.destination:
            raise HTTPException(422, "请先确认旅行条件及目的地；日期不明时可生成建议草案")
        research = await current_research(session, project)
        if research and not research.stale and research.status in {"queued", "researching"}:
            raise HTTPException(409, "旅行资料正在查询，请完成后生成大纲")
    if not project.sources or not any(source.char_count > 0 for source in project.sources):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="请先添加可用于生成大纲的输入材料",
        )
    if project.outline is not None and project.outline.status == "confirmed":
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="请先取消确认")
    if project.outline is not None and project.outline.status == "generating":
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="大纲正在生成")

    from app.modules.outlines.proposal import approved_proposal

    if not approved_proposal(project):
        await prepare_outline_sources(project)
    job_id = f"outline-{project.id}-{uuid.uuid4().hex}"
    outline = project.outline
    if outline is None:
        outline = ProjectOutline(project_id=project.id)
        session.add(outline)
    outline.status = "generating"
    outline.error_code = None
    outline.error = None
    outline.job_id = job_id
    outline.execution = new_execution(
        job_id,
        travel=is_travel(project),
        max_attempts=MAX_TRIES,
    ).model_dump(mode="json")
    from app.core.config import get_settings

    if project.skill_session or get_settings().agent_runs_enabled:
        from app.modules.agents.service import dispatch, track_domain_run

        if project.skill_session:
            from app.modules.agents.presentation_workflow import create_preparation_run

            run = await create_preparation_run(session, project, "outline_draft", job_id)
        else:
            run = await track_domain_run(
                session, project, "outline-planning", {"kind": "outline", "job_id": job_id}, job_id
            )
        await dispatch(run, queue)
        return OutlineGenerateAccepted(job_id=job_id)
    await session.commit()

    try:
        job = await queue.enqueue_job(
            "generate_outline",
            str(project.id),
            job_id,
            _job_id=job_id,
        )
        if job is None:
            raise RedisError("Queue rejected a unique outline job")
    except RedisError as error:
        outline = await session.scalar(
            select(ProjectOutline)
            .where(
                ProjectOutline.project_id == project.id,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if outline is None:
            raise HTTPException(503, "任务队列暂时不可用") from error
        if outline.job_id == job_id and outline.status == "generating":
            outline.status = "failed"
            outline.error_code = "queue_unavailable"
            outline.error = outline_failure("queue_unavailable", "queue").message
            if outline.execution:
                outline.execution = apply_event(
                    OutlineExecution.model_validate(outline.execution),
                    OutlineEvent(
                        type="failed",
                        status="failed",
                        progress=0,
                        stage="queue",
                        stage_status="failed",
                        job_id=job_id,
                        error_code="queue_unavailable",
                        message=outline.error,
                    ),
                ).model_dump(mode="json")
        await session.commit()
        logger.exception(
            "outline stage failed project_id=%s stage=queue error_code=queue_unavailable",
            project.id,
        )
        await publish_outline_event(
            project.id,
            OutlineEvent(
                type="failed",
                status="failed",
                progress=100,
                message="大纲生成失败",
                revision=outline.revision,
                stage="queue",
                stage_status="failed",
                error_code="queue_unavailable",
                job_id=job_id,
            ),
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="任务队列暂时不可用",
        ) from error

    await publish_outline_event(
        project.id,
        OutlineEvent(
            type="progress",
            status="generating",
            progress=0,
            message="任务已进入队列",
            revision=outline.revision,
            stage="queue",
            stage_status="succeeded",
            job_id=job_id,
        ),
    )
    logger.info(
        "outline stage succeeded project_id=%s job_id=%s stage=queue",
        project.id,
        job_id,
    )
    return OutlineGenerateAccepted(job_id=job_id)


@router.post("/cancel", response_model=OutlinePublic)
async def cancel_outline(
    project: OwnedProject,
    session: SessionDep,
    queue: QueueDep,
) -> ProjectOutline:
    await session.refresh(project, with_for_update=True)
    outline = await session.scalar(
        select(ProjectOutline)
        .where(
            ProjectOutline.project_id == project.id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if outline is None or outline.status != "generating":
        raise HTTPException(409, "当前没有正在生成的大纲任务，请刷新状态")
    execution = OutlineExecution.model_validate(outline.execution) if outline.execution else None
    event = OutlineEvent(
        type="cancelled",
        status="cancelled",
        progress=0,
        message="本次大纲生成已取消，输入材料与已有资料仍然保留",
        job_id=outline.job_id,
        stage=execution.stage if execution else "queue",
        stage_status="cancelled",
        attempt=execution.attempt if execution else 1,
    )
    outline.status, outline.error, outline.error_code = "cancelled", None, None
    from app.modules.agents.service import request_domain_cancel

    await request_domain_cancel(session, project.id, "outline-planning", job_id=outline.job_id)
    if execution:
        event.execution = apply_event(execution, event)
        event.timestamp = event.execution.updated_at
        outline.execution = event.execution.model_dump(mode="json")
    await session.commit()
    try:
        await outline_events.publish(project.id, event)
        if outline.job_id:
            await Job(outline.job_id, queue).abort(timeout=0)
    except TimeoutError:
        pass  # Abort was requested; the worker acknowledges it asynchronously.
    except RedisError:
        logger.warning("outline abort transport unavailable project_id=%s", project.id)
    except Exception as error:
        logger.warning(
            "outline abort acknowledgement failed project_id=%s error_type=%s",
            project.id,
            type(error).__name__,
        )
    await session.refresh(outline)
    return outline


@router.patch("", response_model=OutlinePublic)
async def update_outline(
    body: OutlineUpdate,
    project: OwnedProject,
    session: SessionDep,
    queue: QueueDep,
) -> ProjectOutline:
    outline = _outline_or_404(project)
    _ensure_draft(outline)
    _ensure_revision(outline, body.revision)
    if is_image_method(project.generation_method):
        old_pages = {str(page["id"]): page for page in outline.pages}
        positions = {str(page.id): i for i, page in enumerate(body.pages, 1)}
        for page in body.pages:
            old = old_pages.get(str(page.id))
            if old and page.review_with == old.get("review_with", []):
                page.review_with = [
                    positions[str(outline.pages[i - 1]["id"])]
                    for i in page.review_with
                    if 1 <= i <= len(outline.pages) and str(outline.pages[i - 1]["id"]) in positions
                ]
    await _validate_pages(project, body.pages, session)

    sources = {
        f"S{i}:{j}": section.get("text", "")
        for i, source in enumerate(project.sources, 1)
        for j, section in enumerate(source.sections, 1)
    }
    topic_mode = any(source.kind == "topic" for source in project.sources)
    prepared_pages = (
        [
            OutlinePage(**image_outline_page(page.model_dump()), layout_id="bullets")
            for page in body.pages
        ]
        if is_image_method(project.generation_method)
        else [prepare_page_plan(page, sources, topic_mode=topic_mode) for page in body.pages]
    )
    await invalidate_outline_slides(
        session,
        project,
        prepared_pages,
        blueprint=body.blueprint.model_dump(mode="json") if body.blueprint is not None else None,
    )
    outline.pages = [page.model_dump(mode="json") for page in prepared_pages]
    if body.blueprint is not None:
        outline.blueprint = body.blueprint.model_dump(mode="json")
    outline.revision += 1
    from app.core.config import get_settings

    prepare = (
        is_image_method(project.generation_method) and get_settings().image_content_pipeline_enabled
    )
    if prepare:
        outline.content_preparation = {"status": "preparing", "prepared_pages": 0}
    from app.modules.image_decks.preparation_jobs import react_preparation_enabled

    if prepare and react_preparation_enabled():
        prepare = False
        outline.content_preparation = {"status": "stale", "prepared_pages": 0}
    await session.commit()
    if prepare:
        try:
            job = await queue.enqueue_job(
                "prepare_outline_content",
                str(project.id),
                outline.revision,
                _job_id=f"content-prepare-{project.id}-{outline.revision}",
            )
            if job is None:
                raise RuntimeError("content preparation was not queued")
        except Exception:
            outline.content_preparation = {"status": "stale", "prepared_pages": 0}
            await session.commit()
    await session.refresh(outline)
    return outline


@router.post("/confirm", response_model=OutlinePublic)
async def confirm_outline(
    body: OutlineRevisionRequest,
    project: OwnedProject,
    session: SessionDep,
    queue: QueueDep,
) -> ProjectOutline:
    outline = _outline_or_404(project)
    limit = page_limit(project.generation_method, MAX_PAGE_COUNT)
    if is_image_method(project.generation_method) and len(outline.pages) > limit:
        raise HTTPException(422, f"当前生成方式最多支持 {limit} 页")
    _ensure_draft(outline)
    _ensure_revision(outline, body.revision)
    if not outline_input_matches(project, outline.input_signature):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="生成大纲后输入材料或设置已变化，请重新生成",
        )
    # 匹配到 legacy 签名时升级为当前指纹
    migrated = migrate_outline_signature(project, outline.input_signature)
    if migrated is not None:
        outline.input_signature = migrated
    pages = [*map(_page_from_dict, outline.pages)]
    await _validate_pages(project, pages, session)
    if not is_image_method(project.generation_method) and any(
        source.kind == "topic" for source in project.sources
    ):
        duplicates = find_duplicate_topic_pages(pages, travel_mode=is_travel(project))
        if duplicates:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail={
                    "message": "主题大纲包含重复页面，请修改后再确认",
                    "issues": duplicates,
                },
            )

    outline.status = "confirmed"
    outline.revision += 1
    project.status = "outline_ready"
    from app.modules.image_decks.preparation_jobs import react_preparation_enabled

    if is_image_method(project.generation_method) and react_preparation_enabled():
        from app.modules.image_decks.preparation_jobs import start_react_preparation

        await start_react_preparation(session, project)
    await session.commit()
    from app.modules.agents.outbox import flush

    await flush(queue)
    await session.refresh(outline)
    return outline


@router.post("/unconfirm", response_model=OutlinePublic)
async def unconfirm_outline(
    body: OutlineRevisionRequest,
    project: OwnedProject,
    session: SessionDep,
) -> ProjectOutline:
    await session.refresh(project, with_for_update=True)
    if project.status == "generating":
        raise HTTPException(409, "项目正在生成，请等待完成或取消")
    outline = _outline_or_404(project)
    if outline.status != "confirmed":
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="大纲尚未确认")
    _ensure_revision(outline, body.revision)

    outline.status = "draft"
    outline.revision += 1
    project.status = "draft"
    from app.modules.image_decks.preparation_jobs import stop_react_preparation

    await stop_react_preparation(session, project, "用户取消大纲确认，已完成内容保留")
    await session.commit()
    await session.refresh(outline)
    return outline


def _page_from_dict(data: dict):
    from app.engine.content.outline import OutlinePage

    return OutlinePage.model_validate(data)


@router.get("/events")
async def stream_outline_events(
    request: Request,
    project: OwnedProject,
) -> StreamingResponse:
    outline = _outline_or_404(project)
    settled = outline.status in {"draft", "confirmed"}
    execution = OutlineExecution.model_validate(outline.execution) if outline.execution else None
    return event_stream_response(
        request,
        stream=outline_events,
        key=project.id,
        fallback=OutlineEvent(
            type="completed"
            if settled
            else outline.status
            if outline.status in {"failed", "cancelled"}
            else "snapshot",
            status=outline.status,
            progress=100 if settled or outline.status == "failed" else 0,
            message=(
                "大纲已就绪"
                if settled
                else "大纲生成失败"
                if outline.status == "failed"
                else "任务已取消"
                if outline.status == "cancelled"
                else "等待任务进度"
            ),
            revision=outline.revision,
            stage=execution.stage if execution else "save" if settled else None,
            stage_status=(
                "succeeded" if settled else "failed" if outline.status == "failed" else None
            ),
            error_code=outline.error_code,
            job_id=outline.job_id,
            execution=execution,
            timestamp=execution.updated_at if execution else outline.updated_at,
        ),
        terminal_types={"completed", "failed", "cancelled"},
        event_filter=lambda event: event.job_id == outline.job_id,
        initial_filter=lambda event: (
            event.job_id == outline.job_id
            and event.status == outline.status
            and (
                not execution
                or bool(event.execution and event.execution.updated_at >= execution.updated_at)
            )
        ),
    )
