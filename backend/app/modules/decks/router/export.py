import asyncio
import hashlib
import logging
from io import BytesIO
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, status
from fastapi.responses import StreamingResponse
from sqlalchemy import select

from app.core.config import get_settings
from app.engine.layout.theme import resolve_project_theme
from app.engine.pptx.pptx import PPTX_MEDIA_TYPE, render_deck_to_pptx
from app.engine.pptx.verify import verify_pptx
from app.engine.quality.export_check import ExportCheckReport
from app.infrastructure.storage import get_storage
from app.infrastructure.storage.media_cache import load_object
from app.modules.decks.preview import load_preview_status, preview_fingerprint, preview_key
from app.modules.decks.quality import build_quality_report, project_to_content_deck
from app.modules.decks.router._shared import SessionDep
from app.modules.decks.schemas import DeckPublic
from app.modules.decks.service import load_slides, to_deck_public
from app.modules.projects.artifact_models import ProjectArtifact
from app.modules.projects.artifacts import publish_artifact
from app.modules.projects.router import OwnedProject

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/projects/{project_id}/deck", tags=["deck"])


@router.get("", response_model=DeckPublic)
async def get_deck(project: OwnedProject, session: SessionDep) -> DeckPublic:
    slides = await load_slides(session, project.id)
    return to_deck_public(project, slides)


@router.get("/quality", response_model=ExportCheckReport)
async def get_deck_quality(project: OwnedProject, session: SessionDep) -> ExportCheckReport:
    """导出前质量报告：分级 issues 与是否允许导出。检查逻辑见 build_quality_report。"""
    slides = await load_slides(session, project.id)
    return build_quality_report(project, slides)


@router.get("/export")
async def export_deck(project: OwnedProject, session: SessionDep) -> StreamingResponse:
    """同步导出项目 PPTX：检查 → 渲染 → 回读验证 → 返回文件流。"""
    if project.generation_method != "native":
        from app.modules.image_decks.router import export_images

        return await export_images(project, "pptx", session)
    await session.refresh(project, with_for_update=True)
    slides = await load_slides(session, project.id)
    if not slides or any(slide.status != "ready" for slide in slides):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="页面尚未全部生成完成，无法导出",
        )

    quality = build_quality_report(project, slides)
    if not quality.export_allowed:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "message": "导出前检查未通过，存在必须修复的问题",
                "report": quality.model_dump(mode="json"),
            },
        )

    deck = project_to_content_deck(project, slides)
    theme = resolve_project_theme(project)
    content_hash = preview_fingerprint(deck, theme)
    cache_key = preview_key(project.user_id, project.id, content_hash)
    preview_ready = bool(get_settings().preview_soffice) and (
        load_preview_status(cache_key)["status"] == "ready"
    )
    if get_settings().export_require_preview and not preview_ready:
        raise HTTPException(status_code=409, detail="请先生成当前版本的实际 PPTX 预览")
    try:
        archived = await session.scalar(
            select(ProjectArtifact).where(
                ProjectArtifact.project_id == project.id,
                ProjectArtifact.format == "pptx",
                ProjectArtifact.content_fingerprint == content_hash,
            )
        )
        if archived:
            payload = await asyncio.to_thread(load_object, archived.storage_key)
            if hashlib.sha256(payload).hexdigest() != archived.sha256:
                raise ValueError("已归档 PPTX 校验失败")
        elif preview_ready:
            # 返回与实际预览一致的文件，避免预览后重新渲染造成偏差。
            payload = await asyncio.to_thread(get_storage().load, f"{cache_key}/deck.pptx")
        else:
            buffer = await asyncio.to_thread(render_deck_to_pptx, deck, theme=theme)
            payload = buffer.getvalue()
    except Exception as error:
        logger.exception("项目 %s 导出渲染失败", project.id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"PPTX 渲染失败：{error}",
        ) from error

    try:
        verified = verify_pptx(payload, deck)
    except Exception as error:
        logger.exception("项目 %s 导出回读验证异常", project.id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"导出回读验证失败：{error}",
        ) from error

    if not verified.passed:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={
                "message": "导出回读验证未通过，未返回文件",
                "issues": [issue.model_dump(mode="json") for issue in verified.issues],
            },
        )

    from app.modules.knowledge.capture import capture_ppt

    record = await publish_artifact(
        session,
        project,
        content_hash,
        payload,
        origin="native-export",
        storage_key=archived.storage_key
        if archived
        else f"{cache_key}/deck.pptx"
        if preview_ready
        else None,
        page_count=len(slides),
    )
    await session.run_sync(
        lambda sync: capture_ppt(
            sync.connection(),
            project.id,
            rendition={
                "storage_key": record.storage_key,
                "filename": f"{project.display_title}.pptx",
                "details": {
                    "kind": "native_pptx",
                    "verified": True,
                    "content_fingerprint": content_hash,
                },
            },
        )
    )
    await session.commit()
    filename = quote(f"{project.display_title}.pptx")
    return StreamingResponse(
        BytesIO(payload),
        media_type=PPTX_MEDIA_TYPE,
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}"},
    )
