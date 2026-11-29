import uuid
from typing import Annotated

from arq.connections import ArqRedis
from fastapi import APIRouter, Depends, File, HTTPException, Path, UploadFile, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user, get_queue
from app.core.skill_catalog import page_limit
from app.engine.layout.theme import (
    Theme,
    dump_overrides,
    empty_overrides,
    fonts_are_whitelisted,
    load_themes,
    resolve_project_theme,
)
from app.engine.layout.theme_layout import theme_requires_reflow
from app.infrastructure.database.session import get_session
from app.modules.auth.models import User
from app.modules.decks.service import load_slides, refresh_slide_issues
from app.modules.decks.table_pagination import paginate_generated_slides
from app.modules.projects.ingest.base import UnsupportedDocument
from app.modules.projects.ingest.upload import UploadRejected
from app.modules.projects.models import Project, ProjectSource
from app.modules.projects.schemas import (
    MAX_PAGE_COUNT,
    ProjectCreate,
    ProjectDetail,
    ProjectPublic,
    ProjectThemeUpdate,
    ProjectUpdate,
    SourcePublic,
    TextSourceCreate,
)
from app.modules.projects.sources import add_document_source, add_text_source, delete_source
from app.modules.travel.research import invalidate_travel_research, is_travel

router = APIRouter(prefix="/projects", tags=["projects"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]
CurrentUser = Annotated[User, Depends(get_current_user)]
QueueDep = Annotated[ArqRedis, Depends(get_queue)]


def _ensure_known_theme(theme_id: str | None) -> None:
    if theme_id is not None and theme_id not in load_themes():
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"未知主题：{theme_id}",
        )


def _ensure_outline_unlocked(project: Project) -> None:
    if project.status == "generating":
        raise HTTPException(409, "项目正在生成，请等待完成或取消")
    # 已确认大纲对应一组确定的输入与参数；允许它们静默变化会让确认失去意义。
    if project.outline is not None and project.outline.status == "confirmed":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="请先取消确认大纲",
        )


async def get_owned_project(
    project_id: Annotated[uuid.UUID, Path()],
    session: SessionDep,
    current_user: CurrentUser,
) -> Project:
    """按用户隔离取项目。

    别人的项目一律返回 404 而非 403，否则响应码本身就泄露了
    "该 id 存在" 这一信息。
    """
    result = await session.execute(
        select(Project).where(Project.id == project_id, Project.user_id == current_user.id)
    )
    project = result.scalar_one_or_none()
    if project is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="项目不存在")
    return project


OwnedProject = Annotated[Project, Depends(get_owned_project)]


@router.post("", response_model=ProjectDetail, status_code=status.HTTP_201_CREATED)
async def create_project(
    body: ProjectCreate, session: SessionDep, current_user: CurrentUser
) -> Project:
    _ensure_known_theme(body.theme_id)
    from app.modules.image_decks.resources import selected_style

    if body.generation_method != "native":
        try:
            body.skill_style = selected_style(body.generation_method, body.skill_style)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        limit = page_limit(body.generation_method, MAX_PAGE_COUNT)
        if body.page_count > limit:
            raise HTTPException(422, f"当前生成方式最多支持 {limit} 页")
    else:
        body.skill_style = None

    data = body.model_dump(mode="json", exclude={"discuss_before_outline", "auto_title"})
    project = Project(
        user_id=current_user.id,
        title_state={"automatic": body.auto_title},
        outline_proposal={"required": True}
        if body.discuss_before_outline and body.page_count_mode == "auto"
        else {},
        **data,
    )
    session.add(project)
    await session.flush()
    from app.modules.workbench.service import bind_source

    await bind_source(session, current_user.id, "project", project)
    await session.commit()
    await session.refresh(project)
    return project


@router.get("", response_model=list[ProjectPublic])
async def list_projects(session: SessionDep, current_user: CurrentUser) -> list[Project]:
    result = await session.execute(
        select(Project)
        .where(Project.user_id == current_user.id)
        .order_by(Project.updated_at.desc())
    )
    return list(result.scalars())


@router.get("/{project_id}", response_model=ProjectDetail)
async def get_project(project: OwnedProject) -> Project:
    return project


@router.post("/{project_id}/conversation-title", response_model=ProjectDetail)
async def name_project(project: OwnedProject, session: SessionDep, queue: QueueDep) -> Project:
    from app.modules.projects.naming import enqueue_project_title

    return await enqueue_project_title(session, project, queue)


@router.patch("/{project_id}", response_model=ProjectDetail)
async def update_project(
    body: ProjectUpdate, project: OwnedProject, session: SessionDep
) -> Project:
    _ensure_outline_unlocked(project)
    _ensure_known_theme(body.theme_id)

    previous_theme = resolve_project_theme(project)
    data = body.model_dump(exclude_unset=True, mode="json")
    if "page_count_mode" in data and data["page_count_mode"] is None:
        raise HTTPException(422, "页数规划方式不能为空")
    method = data.get("generation_method", project.generation_method)
    if method is None:
        raise HTTPException(422, "生成方式不能为空")
    if method != "native":
        from app.modules.image_decks.resources import selected_style

        try:
            data["skill_style"] = selected_style(
                method,
                data.get(
                    "skill_style",
                    project.skill_style if method == project.generation_method else None,
                ),
            )
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        limit = page_limit(method, MAX_PAGE_COUNT)
        if (body.page_count or project.page_count) > limit:
            raise HTTPException(422, f"当前生成方式最多支持 {limit} 页")
    else:
        data["skill_style"] = None
    limit = max(MAX_PAGE_COUNT, project.page_count if is_travel(project) else 0)
    if body.page_count is not None and body.page_count > limit:
        raise HTTPException(422, f"页数不能超过 {limit} 页")
    travel_changed = any(
        field in data and data[field] != getattr(project, field)
        for field in ("travel_conditions", "title", "report_brief", "page_count", "page_count_mode")
    )
    if travel_changed:
        await invalidate_travel_research(session, project)
    if "travel_conditions" in data and data["travel_conditions"] != project.travel_conditions:
        project.travel_booking_states = {}
    if "theme_id" in data and data["theme_id"] != project.theme_id:
        project.theme_overrides = empty_overrides()
    for field, value in data.items():
        setattr(project, field, value)
    if "title" in data:
        project.title_state = {"automatic": False}

    if "theme_id" in data:
        await _refresh_theme_slides(session, project, previous_theme)

    await session.commit()
    await session.refresh(project)
    return project


@router.patch("/{project_id}/theme", response_model=ProjectDetail)
async def update_project_theme(
    body: ProjectThemeUpdate, project: OwnedProject, session: SessionDep
) -> Project:
    """更新主题预设或细粒度覆盖；大纲确认后仍可用。"""
    if project.generation_method != "native":
        raise HTTPException(409, "图片式页面通过修改风格要求重新生成")
    previous_theme = resolve_project_theme(project)
    fields = body.model_fields_set
    if not fields:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="请提供 theme_id 或 overrides",
        )

    if "theme_id" in fields and body.theme_id is not None:
        _ensure_known_theme(body.theme_id)
        if body.theme_id != project.theme_id:
            project.theme_id = body.theme_id
            project.theme_overrides = empty_overrides()

    if "overrides" in fields:
        if body.overrides is None:
            project.theme_overrides = empty_overrides()
        else:
            if body.overrides.fonts is not None and not fonts_are_whitelisted(body.overrides.fonts):
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail="字体须选自系统提供的字体对",
                )
            project.theme_overrides = dump_overrides(body.overrides)

    await _refresh_theme_slides(session, project, previous_theme)

    await session.commit()
    await session.refresh(project)
    return project


async def _refresh_theme_slides(
    session: AsyncSession, project: Project, previous_theme: Theme
) -> None:
    theme = resolve_project_theme(project)
    reflow = theme_requires_reflow(previous_theme, theme)
    page_roles = {
        str(page["id"]): page.get("page_role", "content")
        for page in (project.outline.pages if project.outline else [])
    }
    slides = await load_slides(session, project.id)
    if project.status == "generating" or any(slide.status == "generating" for slide in slides):
        await session.rollback()
        raise HTTPException(409, "页面正在生成中，请完成后再修改主题")
    try:
        for slide in slides:
            if slide.status == "ready" and slide.blocks:
                refresh_slide_issues(
                    slide,
                    theme=theme,
                    reflow=reflow,
                    page_role=page_roles.get(str(slide.outline_page_id)),
                )
        if reflow:
            # Existing continuations contain authored content too. Split each
            # independently; only regeneration may replace the whole family.
            slides = await paginate_generated_slides(
                session, project, slides, preserve_continuations=True, strict=True
            )
            errors = [
                issue["message"]
                for slide in slides
                if slide.status == "ready"
                for issue in slide.issues
                if issue.get("severity") == "error"
            ]
            if errors:
                raise ValueError("；".join(errors))
    except ValueError as error:
        await session.rollback()
        raise HTTPException(422, f"主题修改未保存：{error}") from error


@router.delete("/{project_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_project(project: OwnedProject, session: SessionDep) -> None:
    await session.delete(project)
    await session.commit()


@router.post(
    "/{project_id}/sources",
    response_model=SourcePublic,
    status_code=status.HTTP_201_CREATED,
)
async def create_text_source(
    body: TextSourceCreate, project: OwnedProject, session: SessionDep
) -> ProjectSource:
    _ensure_outline_unlocked(project)
    return await add_text_source(session, project, body)


@router.post(
    "/{project_id}/sources/upload",
    response_model=SourcePublic,
    status_code=status.HTTP_201_CREATED,
)
async def upload_source(
    project: OwnedProject,
    session: SessionDep,
    file: Annotated[UploadFile, File()],
) -> ProjectSource:
    _ensure_outline_unlocked(project)
    data = await file.read()
    try:
        return await add_document_source(
            session, project, file.filename or "", file.content_type, data
        )
    except (UploadRejected, UnsupportedDocument) as error:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(error)
        ) from error


@router.delete(
    "/{project_id}/sources/{source_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def remove_source(source_id: uuid.UUID, project: OwnedProject, session: SessionDep) -> None:
    _ensure_outline_unlocked(project)
    result = await session.execute(
        select(ProjectSource).where(
            ProjectSource.id == source_id, ProjectSource.project_id == project.id
        )
    )
    source = result.scalar_one_or_none()
    if source is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="输入材料不存在")

    await delete_source(session, source)
