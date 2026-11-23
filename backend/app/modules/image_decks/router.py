import copy
import uuid
from io import BytesIO
from typing import Literal
from urllib.parse import quote

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from PIL import Image
from pptx import Presentation
from pptx.util import Pt

from app.infrastructure.llm.skill import skill_api_key
from app.infrastructure.storage.media import load_image, media_key_from_url
from app.modules.agents.schemas import RunCreate
from app.modules.agents.service import create_run, dispatch, public_run
from app.modules.decks.router._shared import QueueDep, SessionDep
from app.modules.image_decks.provider import api_key, validate_image
from app.modules.image_decks.resources import INPUT_MODES, METHODS, styles
from app.modules.image_decks.schemas import (
    ApproveRequest,
    GenerateRequest,
    NotesRequest,
    SelectVersionRequest,
)
from app.modules.image_decks.service import invalidate_sample, public_deck, signature
from app.modules.projects.router import OwnedProject

router = APIRouter(tags=["image-decks"])


@router.get("/design/generation-methods")
def generation_methods():
    return [
        {
            "id": method,
            "name": "Baoyu 幻灯片" if method == METHODS[0] else "Codex 图片 PPT",
            "styles": styles(method),
            "input_modes": INPUT_MODES[method],
            "sample_required": method == "codex-ppt",
            "configured": bool(api_key()) and bool(skill_api_key()),
        }
        for method in METHODS
    ]


def ensure_image_project(project):
    if project.generation_method not in METHODS:
        raise HTTPException(409, "当前项目使用原生可编辑页面")


@router.get("/projects/{project_id}/image-deck")
async def get_image_deck(project: OwnedProject):
    ensure_image_project(project)
    return public_deck(project)


@router.post("/projects/{project_id}/image-deck/generate", status_code=202)
async def generate(
    body: GenerateRequest, project: OwnedProject, session: SessionDep, queue: QueueDep
):
    ensure_image_project(project)
    run = await create_run(
        session,
        project,
        RunCreate(
            skill=project.generation_method,
            request_key=body.request_key,
            image_action=body.action,
            slide_id=body.slide_id,
            revision=body.revision,
            instruction=body.instruction,
            regenerate_all=body.regenerate_all,
        ),
    )
    await dispatch(run, queue)
    return public_run(run)


async def editable_state(project, session, revision):
    await session.refresh(project, with_for_update=True)
    ensure_image_project(project)
    state = copy.deepcopy(project.image_deck or {})
    if state.get("active_run_id") or state.get("revision", 0) != revision:
        raise HTTPException(409, "任务正在执行或状态已变化，请刷新后重试")
    if state.get("signature") != signature(project):
        raise HTTPException(409, "大纲或风格已变化，请重新生成")
    state["revision"] += 1
    return state


@router.post("/projects/{project_id}/image-deck/approve-sample")
async def approve_sample(body: ApproveRequest, project: OwnedProject, session: SessionDep):
    if project.generation_method != "codex-ppt":
        raise HTTPException(409, "当前生成方式无需确认样张")
    state = await editable_state(project, session, body.revision)
    sample = next((p for p in state["pages"] if p["id"] == state.get("sample_id")), None)
    if (
        not sample
        or sample["status"] != "ready"
        or sample.get("selected_version") != body.version_id
    ):
        raise HTTPException(409, "样张已更新，请确认当前版本")
    state.update(sample_approved=True, phase="approved", approved_sample_version=body.version_id)
    project.image_deck = state
    await session.commit()
    return public_deck(project)


@router.post("/projects/{project_id}/image-deck/pages/{page_id}/version")
async def select_version(
    page_id: uuid.UUID, body: SelectVersionRequest, project: OwnedProject, session: SessionDep
):
    state = await editable_state(project, session, body.revision)
    page = next((p for p in state["pages"] if p["id"] == str(page_id)), None)
    version = next(
        (v for v in (page or {}).get("versions", []) if v["id"] == body.version_id), None
    )
    if not page or not version:
        raise HTTPException(404, "页面版本不存在")
    if version.get("review", {}).get("acceptable") is False:
        raise HTTPException(409, "该版本未通过图片检查，请调整要求后重新生成")
    page.update(
        url=version["url"],
        selected_version=version["id"],
        status="ready",
        error=None,
        prompt=version["prompt"],
        speaker_notes=version["speaker_notes"],
        visible_text=version.get("visible_text", []),
    )
    if str(page_id) == state.get("sample_id"):
        invalidate_sample(state)
        state["phase"] = "sample_ready"
    elif all(p["status"] == "ready" for p in state["pages"]):
        state["phase"] = "ready"
    project.image_deck = state
    project.status = (
        "ready" if all(p["status"] == "ready" for p in state["pages"]) else "outline_ready"
    )
    await session.commit()
    return public_deck(project)


@router.patch("/projects/{project_id}/image-deck/pages/{page_id}/notes")
async def update_notes(
    page_id: uuid.UUID, body: NotesRequest, project: OwnedProject, session: SessionDep
):
    state = await editable_state(project, session, body.revision)
    page = next((p for p in state["pages"] if p["id"] == str(page_id)), None)
    if not page:
        raise HTTPException(404, "页面不存在")
    page["speaker_notes"] = body.speaker_notes
    project.image_deck = state
    await session.commit()
    return public_deck(project)


def export_images(project, format):
    ensure_image_project(project)
    state = project.image_deck or {}
    if state.get("active_run_id") or state.get("signature") != signature(project):
        raise HTTPException(409, "页面正在生成或输入已变化")
    if state.get("workflow_review", {}).get("status") not in {None, "completed"}:
        raise HTTPException(409, "协作审核未完成，请先处理任务中的问题")
    pages = state.get("pages", [])
    if not pages or any(p["status"] != "ready" for p in pages):
        raise HTTPException(409, "请先完成所有页面，再导出")
    if project.generation_method == "codex-ppt" and not state.get("sample_approved"):
        raise HTTPException(409, "请先确认当前样张")
    images = []
    for page in pages:
        key = media_key_from_url(page.get("url", ""))
        if not key:
            raise HTTPException(422, "页面图片资源不存在")
        try:
            data = load_image(key)
            validate_image(data)
        except (FileNotFoundError, ValueError) as error:
            raise HTTPException(422, f"第 {page['position']} 页图片无效") from error
        images.append(data)
    buffer = BytesIO()
    if format == "pdf":
        converted = [Image.open(BytesIO(data)).convert("RGB") for data in images]
        try:
            converted[0].save(buffer, format="PDF", save_all=True, append_images=converted[1:])
        finally:
            for image in converted:
                image.close()
        media_type = "application/pdf"
    else:
        ppt = Presentation()
        ppt.slide_width, ppt.slide_height = Pt(960), Pt(540)
        for page, data in zip(pages, images, strict=True):
            slide = ppt.slides.add_slide(ppt.slide_layouts[6])
            slide.shapes.add_picture(
                BytesIO(data), 0, 0, width=ppt.slide_width, height=ppt.slide_height
            )
            if page.get("speaker_notes"):
                slide.notes_slide.notes_text_frame.text = page["speaker_notes"]
        ppt.save(buffer)
        reopened = Presentation(BytesIO(buffer.getvalue()))
        if len(reopened.slides) != len(pages) or any(len(s.shapes) != 1 for s in reopened.slides):
            raise HTTPException(422, "图片式 PPTX 回读检查失败")
        media_type = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
    buffer.seek(0)
    return StreamingResponse(
        buffer,
        media_type=media_type,
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(project.title)}.{format}"
        },
    )


@router.get("/projects/{project_id}/image-deck/export")
async def export(project: OwnedProject, format: Literal["pptx", "pdf"] = "pptx"):
    return export_images(project, format)
