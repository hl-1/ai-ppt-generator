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
from pydantic import BaseModel
from sqlalchemy import select

from app.core.skill_catalog import (
    PresentationCapabilities,
    is_image_method,
    presentation_catalog,
    requires_sample,
    skill_catalog,
)
from app.infrastructure.llm.skill import skill_api_key
from app.infrastructure.storage.media import load_image, media_key_from_url
from app.modules.agents.schemas import RunCreate
from app.modules.agents.service import create_run, dispatch, public_run
from app.modules.decks.router._shared import QueueDep, SessionDep
from app.modules.image_decks.citations import (
    image_has_internal_refs,
    page_has_internal_refs,
    without_internal_refs,
)
from app.modules.image_decks.provider import api_key, validate_image
from app.modules.image_decks.resources import styles
from app.modules.image_decks.schemas import (
    ApplyImageEditRequest,
    ApproveRequest,
    GenerateRequest,
    NotesRequest,
    SelectVersionRequest,
)
from app.modules.image_decks.service import invalidate_sample, public_deck, signature
from app.modules.projects.router import OwnedProject

router = APIRouter(tags=["image-decks"])


class StyleOption(BaseModel):
    id: str
    name: str


class GenerationOption(PresentationCapabilities):
    id: str
    description: str
    default_style: str
    styles: list[StyleOption]
    input_modes: list[Literal["text", "document"]]
    configured: bool


@router.get("/design/generation-methods", response_model=list[GenerationOption])
def generation_methods():
    configured = bool(api_key()) and bool(skill_api_key())
    return [
        {
            "id": method,
            "name": profile.name,
            "description": skill_catalog()[method]["description"],
            "styles": styles(method),
            "default_style": profile.default_style,
            "input_modes": ["text", "document"],
            "sample_required": profile.sample_required,
            "max_pages": profile.max_pages,
            "configured": configured,
        }
        for method, profile in presentation_catalog().items()
    ]


def ensure_image_project(project):
    if not is_image_method(project.generation_method):
        raise HTTPException(409, "当前项目使用原生可编辑页面")


@router.get("/projects/{project_id}/image-deck")
async def get_image_deck(project: OwnedProject, session: SessionDep, queue: QueueDep):
    ensure_image_project(project)
    state = public_deck(project)
    from redis.exceptions import RedisError

    from app.infrastructure.redis.namespace import redis_key
    from app.infrastructure.storage.display_assets import needs_assets

    missing = [
        version.get("url")
        for page in (project.image_deck or {}).get("pages", [])
        for version in page.get("versions", [])
        if needs_assets(version)
    ]
    if missing:
        import hashlib

        token = hashlib.sha256("|".join(sorted(missing)).encode()).hexdigest()[:20]
        try:
            await queue.enqueue_job(
                "prepare_display_assets",
                str(project.id),
                _job_id=redis_key(f"display:{project.id}:{token}"),
            )
        except (RedisError, ConnectionError, OSError):
            pass  # Original images remain usable while the worker is unavailable.
    # Legacy review runs stopped at the sample gate and copied its error to untouched pages.
    workflow = state.get("workflow_review", {})
    if workflow.get("status") == "failed" and workflow.get("run_id"):
        from app.modules.agents.models import AgentRun

        try:
            previous_id = uuid.UUID(workflow["run_id"])
        except ValueError:
            previous_id = None
        previous = await session.get(AgentRun, previous_id) if previous_id else None
        if (
            previous
            and previous.project_id == project.id
            and previous.input.get("image_action") == "review"
            and previous.state.get("review_pipeline_version") != 2
        ):
            for page in state["pages"]:
                if (
                    page["id"] in previous.input.get("targets", [])
                    and page.get("url")
                    and page.get("completed_run_id") != str(previous.id)
                    and page.get("error") == previous.error
                ):
                    page.update(status="awaiting_review", stage="awaiting_review", error=None)
        elif (
            previous
            and previous.project_id == project.id
            and previous.input.get("image_action") == "review"
        ):
            from app.modules.image_decks.review_jobs import project_review_failures

            children = (
                await session.scalars(
                    select(AgentRun).where(
                        AgentRun.root_run_id == previous.id, AgentRun.stage == "saved_review"
                    )
                )
            ).all()
            project_review_failures(state, previous, children)
    state["resume_page_count"] = 0
    state["review_page_count"] = 0
    state["review_all_page_count"] = 0
    if (
        state["fast_sample_available"]
        and state.get("signature")
        and state["pages"]
        and not state["stale"]
        and not state.get("active_run_id")
    ):
        from app.modules.image_decks.recovery import saved_candidates

        review_pending = state.get("workflow_review", {}).get("status") not in {None, "completed"}
        targets = [p["id"] for p in state["pages"] if p["status"] != "ready"]
        if not targets and review_pending:
            targets = [p["id"] for p in state["pages"]]
        if requires_sample(project.generation_method):
            targets = [sid for sid in targets if sid != state.get("sample_id")]
        saved = await saved_candidates(
            session,
            project,
            state,
            targets,
            state.get("approved_sample_version") or state.get("sample_candidate_version_id"),
        )
        state["resume_page_count"] = len(saved)
        review_targets = [p["id"] for p in state["pages"] if p.get("url")]
        reviewable = await saved_candidates(
            session,
            project,
            state,
            review_targets,
            state.get("approved_sample_version") or state.get("sample_candidate_version_id"),
            review_only=True,
        )
        state["review_all_page_count"] = len(reviewable)
        state["review_page_count"] = sum(
            p["id"] in reviewable and p["status"] != "ready" for p in state["pages"]
        )
    return state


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
            sample_planning=body.sample_planning,
            sample_version_id=body.sample_version_id,
            slide_id=body.slide_id,
            revision=body.revision,
            instruction=body.instruction,
            regenerate_all=body.regenerate_all,
            review_all=body.review_all,
            selection=body.selection,
            edit_targets=body.edit_targets,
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


@router.post("/projects/{project_id}/image-deck/pages/{page_id}/apply-edit")
async def apply_image_edit(
    page_id: uuid.UUID, body: ApplyImageEditRequest, project: OwnedProject, session: SessionDep
):
    from app.modules.image_decks.edit_apply import apply_edit

    return await apply_edit(project, session, page_id, body)


@router.post("/projects/{project_id}/image-deck/apply-edits")
async def apply_image_edits(
    body: ApplyImageEditRequest, project: OwnedProject, session: SessionDep
):
    from app.modules.image_decks.edit_apply import apply_edit

    return await apply_edit(project, session, None, body)


@router.post("/projects/{project_id}/image-deck/approve-sample")
async def approve_sample(body: ApproveRequest, project: OwnedProject, session: SessionDep):
    if not requires_sample(project.generation_method):
        raise HTTPException(409, "当前生成方式无需确认样张")
    state = await editable_state(project, session, body.revision)
    if state.get("workflow_review") and state["workflow_review"].get("status") != "completed":
        raise HTTPException(409, "样张的独立审核尚未完成或未通过，请先处理审核结果")
    sample = next((p for p in state["pages"] if p["id"] == state.get("sample_id")), None)
    if sample and page_has_internal_refs(sample):
        raise HTTPException(409, "样张含内部来源编号，请重新生成样张")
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
    if image_has_internal_refs(version):
        raise HTTPException(409, "该版本含内部来源编号，请重新生成本页")
    if version.get("review", {}).get("acceptable") is False:
        raise HTTPException(409, "该版本未通过图片检查，请调整要求后重新生成")
    relation_pending = (version.get("source_review") or {}).get("relation_pending", False)
    page.update(
        url=version["url"],
        selected_version=version["id"],
        status="awaiting_review" if relation_pending else "ready",
        stage="awaiting_review" if relation_pending else "ready",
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
    page["speaker_notes"] = without_internal_refs(body.speaker_notes)
    project.image_deck = state
    await session.commit()
    return public_deck(project)


def export_images(project, format):
    ensure_image_project(project)
    state = project.image_deck or {}
    if state.get("active_run_id") or state.get("signature") != signature(project):
        raise HTTPException(409, "页面正在生成或输入已变化")
    affected = [str(p["position"]) for p in state.get("pages", []) if page_has_internal_refs(p)]
    if affected:
        raise HTTPException(409, f"第 {'、'.join(affected)} 页含内部来源编号，请重新生成后导出")
    if state.get("workflow_review", {}).get("status") not in {None, "completed"}:
        raise HTTPException(409, "协作审核未完成，请先处理任务中的问题")
    pages = state.get("pages", [])
    if not pages or any(p["status"] != "ready" for p in pages):
        raise HTTPException(409, "请先完成所有页面，再导出")
    from app.modules.agents.delivery_policy import automatic

    if (
        requires_sample(project.generation_method)
        and not state.get("sample_approved")
        and not automatic(project)
    ):
        raise HTTPException(409, "请先确认当前样张")
    if format == "pptx":
        from app.modules.image_decks.delivery import cached_pptx

        cached = cached_pptx(state)
        if cached is not None:
            return StreamingResponse(
                BytesIO(cached),
                media_type="application/vnd.openxmlformats-officedocument.presentationml.presentation",
                headers={
                    "Content-Disposition": (
                        f"attachment; filename*=UTF-8''{quote(project.display_title)}.pptx"
                    )
                },
            )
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
                slide.notes_slide.notes_text_frame.text = without_internal_refs(
                    page["speaker_notes"]
                )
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
            "Content-Disposition": (
                f"attachment; filename*=UTF-8''{quote(project.display_title)}.{format}"
            )
        },
    )


@router.get("/projects/{project_id}/image-deck/export")
async def export(project: OwnedProject, format: Literal["pptx", "pdf"] = "pptx"):
    return export_images(project, format)
