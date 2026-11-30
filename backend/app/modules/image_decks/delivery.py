"""Build and read back an image PPTX before declaring the complete deck ready."""

import asyncio
import hashlib
from datetime import UTC, datetime
from io import BytesIO

from pptx import Presentation
from pptx.util import Pt

from app.infrastructure.storage.media import load_image, media_key_from_url, store_image
from app.modules.agents.contracts import fingerprint
from app.modules.image_decks.citations import without_internal_refs
from app.modules.image_decks.provider import validate_image


def manifest(state):
    return fingerprint(
        [
            {
                "id": p["id"],
                "position": p["position"],
                "url": p.get("url"),
                "version": p.get("selected_version"),
                "notes": p.get("speaker_notes", ""),
            }
            for p in state.get("pages", [])
        ]
    )


def cached_pptx(state):
    artifact = state.get("delivery", {})
    if artifact.get("manifest") != manifest(state):
        return None
    try:
        data = load_image(artifact["key"])
    except (KeyError, FileNotFoundError):
        return None
    if hashlib.sha256(data).hexdigest() != artifact.get("sha256"):
        return None
    return data


def prepare_delivery(project, state, *, require_review=True):
    if cached_pptx(state) is not None:
        return
    pages = state.get("pages", [])
    if not pages or any(p["status"] != "ready" for p in pages):
        raise ValueError("全部页面合格后才能装配交付文件")
    if [p["position"] for p in pages] != list(range(1, len(pages) + 1)):
        raise ValueError("页面顺序不完整，不能交付")
    if len({p["id"] for p in pages}) != len(pages):
        raise ValueError("页面标识重复，不能交付")
    ppt = Presentation()
    ppt.slide_width, ppt.slide_height = Pt(960), Pt(540)
    image_hashes = []
    for page in pages:
        key = media_key_from_url(page.get("url", ""))
        if not key:
            raise ValueError("页面图片不存在，不能交付")
        data = load_image(key)
        validate_image(data)
        version = next(
            (
                v
                for v in page.get("versions", [])
                if v["id"] == page.get("selected_version") and v["url"] == page["url"]
            ),
            None,
        )
        if require_review and (version is None or not version.get("review", {}).get("acceptable")):
            raise ValueError("图片缺少已通过的版本审核，不能交付")
        image_hashes.append(hashlib.sha256(data).hexdigest())
        if (
            version
            and version.get("sha256")
            and hashlib.sha256(data).hexdigest() != version["sha256"]
        ):
            raise ValueError("页面图片与已审核文件不一致")
        slide = ppt.slides.add_slide(ppt.slide_layouts[6])
        slide.shapes.add_picture(
            BytesIO(data), 0, 0, width=ppt.slide_width, height=ppt.slide_height
        )
        slide.notes_slide.notes_text_frame.text = without_internal_refs(
            page.get("speaker_notes", "")
        )
    buffer = BytesIO()
    ppt.save(buffer)
    data = buffer.getvalue()
    reopened = Presentation(BytesIO(data))
    if len(reopened.slides) != len(pages) or any(len(s.shapes) != 1 for s in reopened.slides):
        raise ValueError("PPTX装配回读检查失败")
    for slide, page, expected in zip(reopened.slides, pages, image_hashes, strict=True):
        if hashlib.sha256(slide.shapes[0].image.blob).hexdigest() != expected:
            raise ValueError("PPTX图片回读检查失败")
        if slide.notes_slide.notes_text_frame.text != without_internal_refs(
            page.get("speaker_notes", "")
        ):
            raise ValueError("PPTX讲稿回读检查失败")
    key = store_image(user_id=project.user_id, project_id=project.id, data=data, extension=".pptx")
    if hashlib.sha256(load_image(key)).hexdigest() != hashlib.sha256(data).hexdigest():
        raise ValueError("交付文件存储回读检查失败")
    state["delivery"] = {
        "key": key,
        "manifest": manifest(state),
        "sha256": hashlib.sha256(data).hexdigest(),
        "pages": len(pages),
        "available_at": datetime.now(UTC).isoformat(),
    }


async def ensure_delivery(session, project, state, *, require_review=True, origin="automatic"):
    from sqlalchemy import select

    from app.infrastructure.storage import get_storage
    from app.modules.projects.artifact_models import ProjectArtifact
    from app.modules.projects.artifacts import publish_artifact

    content = manifest(state)
    record = await session.scalar(
        select(ProjectArtifact).where(
            ProjectArtifact.project_id == project.id,
            ProjectArtifact.format == "pptx",
            ProjectArtifact.content_fingerprint == content,
        )
    )
    if record:
        payload = await asyncio.to_thread(get_storage().load, record.storage_key)
        if hashlib.sha256(payload).hexdigest() != record.sha256:
            raise ValueError("已归档 PPTX 校验失败")
    else:
        if require_review:
            await asyncio.to_thread(prepare_delivery, project, state)
        else:
            await asyncio.to_thread(prepare_delivery, project, state, require_review=False)
        payload = await asyncio.to_thread(cached_pptx, state)
        if payload is None:
            raise ValueError("PPTX 交付文件不存在")
        record = await publish_artifact(
            session,
            project,
            content,
            payload,
            origin=origin,
            storage_key=state["delivery"]["key"],
            page_count=len(state["pages"]),
        )
        if hashlib.sha256(payload).hexdigest() != record.sha256:
            payload = await asyncio.to_thread(get_storage().load, record.storage_key)
            if hashlib.sha256(payload).hexdigest() != record.sha256:
                raise ValueError("已归档 PPTX 校验失败")
    state["delivery"] = {
        "key": record.storage_key,
        "manifest": content,
        "sha256": record.sha256,
        "pages": record.page_count,
        "available_at": record.created_at.isoformat(),
        "artifact_id": str(record.id),
    }
    return payload
