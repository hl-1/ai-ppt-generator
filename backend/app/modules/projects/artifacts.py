"""Publish only persisted, read-back verified PPTX files, once per content version."""

import asyncio
import hashlib
import uuid
from datetime import UTC, datetime
from io import BytesIO

from pptx import Presentation
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app.infrastructure.storage import get_storage, media_cache
from app.modules.projects.artifact_models import ProjectArtifact


def verified_blob(payload, pages=None):
    deck = Presentation(BytesIO(payload))
    count = len(deck.slides)
    if not count or (pages is not None and count != pages):
        raise ValueError("PPTX 页数回读检查失败")
    # Force reading embedded image parts too, so corrupt ZIP entries fail before publication.
    for slide in deck.slides:
        for shape in slide.shapes:
            if shape.shape_type == 13:
                _ = shape.image.blob
    return hashlib.sha256(payload).hexdigest(), count


def persist_blob(project, payload, key, expected_pages):
    digest, pages = verified_blob(payload, expected_pages)
    storage = get_storage()
    if key is None:
        key = f"artifacts/{project.user_id}/{project.id}/{digest}.pptx"
        storage.save(key, payload)
    # Read the durable store directly. A warm disposable cache is not storage verification.
    saved = storage.load(key)
    if hashlib.sha256(saved).hexdigest() != digest:
        raise ValueError("PPTX 存储回读校验失败")
    media_cache.write(key, saved)
    return key, digest, pages


async def publish_artifact(
    session,
    project,
    content_fingerprint,
    payload,
    *,
    origin,
    storage_key=None,
    page_count=None,
    created_at=None,
):
    key, digest, pages = await asyncio.to_thread(
        persist_blob, project, payload, storage_key, page_count
    )
    values = dict(
        id=uuid.uuid4(),
        project_id=project.id,
        user_id=project.user_id,
        format="pptx",
        content_fingerprint=content_fingerprint,
        storage_key=key,
        sha256=digest,
        size_bytes=len(payload),
        page_count=pages,
        origin=origin,
        created_at=created_at or datetime.now(UTC),
    )
    await session.execute(
        insert(ProjectArtifact)
        .values(**values)
        .on_conflict_do_nothing(constraint="uq_project_artifact_content")
    )
    return await session.scalar(
        select(ProjectArtifact).where(
            ProjectArtifact.project_id == project.id,
            ProjectArtifact.format == "pptx",
            ProjectArtifact.content_fingerprint == content_fingerprint,
        )
    )
