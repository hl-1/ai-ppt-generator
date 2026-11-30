import asyncio
import copy
import hashlib
import uuid
from io import BytesIO

import pytest
from pptx import Presentation
from sqlalchemy import select

from app.infrastructure.database.session import async_session_factory
from app.infrastructure.storage import get_storage, media_cache
from app.infrastructure.storage.media import media_url, store_image
from app.modules.auth.models import User
from app.modules.image_decks.delivery import ensure_delivery, manifest
from app.modules.projects.artifact_backfill import backfill_project
from app.modules.projects.artifact_models import ProjectArtifact
from app.modules.projects.artifacts import publish_artifact
from app.modules.projects.models import Project
from app.modules.projects.schemas import ProjectCreate
from tests.test_image_decks import png


async def project(session):
    user = User(email=f"artifact-{uuid.uuid4()}@example.com", password_hash="unused")
    session.add(user)
    await session.flush()
    row = Project(
        user_id=user.id,
        **ProjectCreate(title="Archive").model_dump(
            exclude={"auto_title", "discuss_before_outline"}
        ),
    )
    session.add(row)
    await session.flush()
    return row


def pptx():
    deck = Presentation()
    deck.slides.add_slide(deck.slide_layouts[6])
    buffer = BytesIO()
    deck.save(buffer)
    return buffer.getvalue()


async def test_concurrent_publication_deduplicates_the_content_version():
    async with async_session_factory() as session:
        row = await project(session)
        identifier = row.id
        await session.commit()
    payload = pptx()

    async def publish():
        async with async_session_factory() as session:
            row = await session.get(Project, identifier)
            record = await publish_artifact(session, row, "same-content", payload, origin="manual")
            await session.commit()
            return record.id

    results = await asyncio.gather(publish(), publish())
    assert results[0] == results[1]
    async with async_session_factory() as session:
        assert (
            len(
                list(
                    await session.scalars(
                        select(ProjectArtifact).where(ProjectArtifact.project_id == identifier)
                    )
                )
            )
            == 1
        )


async def test_failed_persistence_never_publishes_even_with_warm_cache(monkeypatch):
    async with async_session_factory() as session:
        row = await project(session)
        payload = pptx()
        key = f"artifacts/{row.user_id}/{row.id}/bad.pptx"
        media_cache.write(key, payload)
        monkeypatch.setattr(get_storage(), "load", lambda _: b"corrupt origin")
        with pytest.raises(ValueError, match="存储回读"):
            await publish_artifact(
                session, row, "content", payload, origin="manual", storage_key=key
            )
        assert not list(
            await session.scalars(
                select(ProjectArtifact).where(ProjectArtifact.project_id == row.id)
            )
        )


async def test_image_versions_follow_originals_order_and_notes_not_display_assets(monkeypatch):
    async with async_session_factory() as session:
        row = await project(session)
        pages = []
        data = png()
        for position in (1, 2):
            key = store_image(user_id=row.user_id, project_id=row.id, data=data, extension=".png")
            version = {
                "id": str(position),
                "url": media_url(key),
                "sha256": hashlib.sha256(data).hexdigest(),
                "review": {"acceptable": True},
            }
            pages.append(
                {
                    "id": str(position),
                    "position": position,
                    "url": version["url"],
                    "status": "ready",
                    "selected_version": version["id"],
                    "versions": [version],
                }
            )
        state = {"pages": pages}
        automatic = await ensure_delivery(session, row, state)
        first = state["delivery"]["artifact_id"]
        pages[0]["display_assets"] = {"anything": "cache-only"}
        with monkeypatch.context() as patch:

            def forbidden_origin(_):
                raise AssertionError("A warm archived file must not fetch COS again")

            patch.setattr(get_storage(), "load", forbidden_origin)
            repeated = await ensure_delivery(
                session, row, state, require_review=False, origin="manual"
            )
        assert repeated == automatic and state["delivery"]["artifact_id"] == first
        assert len(Presentation(BytesIO(repeated)).slides) == 2
        pages[0]["speaker_notes"] = "Updated speaker notes"
        await ensure_delivery(session, row, state, require_review=False, origin="manual")
        assert state["delivery"]["artifact_id"] != first
        state["pages"] = list(reversed(pages))
        for position, page in enumerate(state["pages"], 1):
            page["position"] = position
        await ensure_delivery(session, row, state, require_review=False, origin="manual")
        assert (
            len(
                list(
                    await session.scalars(
                        select(ProjectArtifact).where(ProjectArtifact.project_id == row.id)
                    )
                )
            )
            == 3
        )


async def test_backfill_requires_real_owned_readable_file_and_is_idempotent():
    async with async_session_factory() as session:
        row = await project(session)
        state = {"pages": [], "revision": 4}
        payload = pptx()
        key = f"media/{row.user_id}/{row.id}/legacy.pptx"
        get_storage().save(key, payload)
        state["delivery"] = {
            "key": key,
            "manifest": manifest(state),
            "sha256": hashlib.sha256(payload).hexdigest(),
            "pages": 1,
        }
        row.image_deck = copy.deepcopy(state)
        await session.flush()
        assert (await backfill_project(session, row))["published"] == 1
        assert (await backfill_project(session, row))["published"] == 0
        assert row.image_deck == state
        broken = copy.deepcopy(state)
        broken["delivery"].update(key=key + "missing", manifest="missing")
        row.image_deck = broken
        assert (await backfill_project(session, row))["published"] == 0
        broken["delivery"].update(key="media/another-owner/private.pptx", manifest="foreign")
        row.image_deck = copy.deepcopy(broken)
        assert (await backfill_project(session, row))["published"] == 0
