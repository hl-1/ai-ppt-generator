import asyncio
import hashlib
import io
import uuid
from concurrent.futures import ThreadPoolExecutor

import httpx
from PIL import Image, ImageDraw

from app.core.config import get_settings
from app.infrastructure.storage import get_storage, media_cache
from app.infrastructure.storage.display_assets import prepare_assets
from app.infrastructure.storage.media import load_image, media_key_from_url, store_image
from app.main import app


def slide():
    image = Image.new("RGB", (1672, 941), "white")
    draw = ImageDraw.Draw(image)
    for y in range(0, 900, 20):
        draw.text((30, y), "A readable presentation with charts and small text", fill="black")
        draw.rectangle((900, y, 1600, y + 10), fill=(y % 256, 140, 220))
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()


def test_renditions_preserve_original_and_reuse_saved_assets(monkeypatch):
    data = slide()
    key = store_image(user_id=uuid.uuid4(), project_id=uuid.uuid4(), data=data, extension=".png")
    assets = prepare_assets(key)
    assert assets["thumbnail"]["width"] == 360
    assert assets["preview"]["width"] == 1600
    assert assets["thumbnail"]["bytes"] < len(data) * 0.2
    assert assets["original_sha256"] == hashlib.sha256(data).hexdigest()
    assert load_image(key) == data
    thumb = load_image(media_key_from_url(assets["thumbnail"]["url"]))
    with Image.open(io.BytesIO(thumb)) as image:
        assert abs(image.width / image.height - 1672 / 941) < 0.01
    monkeypatch.setattr(
        get_storage(), "load", lambda _: (_ for _ in ()).throw(AssertionError("origin read"))
    )
    assert prepare_assets(key) == assets
    assert load_image(key) == data


def test_cache_misses_are_coalesced_and_eviction_is_bounded(monkeypatch):
    key = "media/cache-test/" + uuid.uuid4().hex
    calls = []

    def origin(_):
        calls.append(1)
        return b"payload"

    monkeypatch.setattr(get_storage(), "load", origin)
    with ThreadPoolExecutor(max_workers=8) as pool:
        assert list(pool.map(load_image, [key] * 8)) == [b"payload"] * 8
    assert len(calls) == 1
    monkeypatch.setattr(get_settings(), "media_cache_max_mb", 1)
    for number in range(3):
        media_cache.write(f"eviction-{number}", b"x" * 600_000)
    assert sum(file.stat().st_size for file in media_cache.root().iterdir()) <= 1024 * 1024


async def test_media_conditional_requests_and_origin_io_do_not_block_loop(monkeypatch):
    import time

    def origin(_):
        time.sleep(0.08)
        return b"image"

    monkeypatch.setattr("app.modules.media.router.load_image", origin)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        request = asyncio.create_task(client.get("/api/v1/media/media/test.png"))
        await asyncio.sleep(0.01)
        assert not request.done()
        response = await request
        cached = await client.get(
            "/api/v1/media/media/test.png", headers={"If-None-Match": response.headers["etag"]}
        )
        assert cached.status_code == 304 and not cached.content
        weak = await client.get(
            "/api/v1/media/media/test.png",
            headers={"If-None-Match": '"older", W/' + response.headers["etag"]},
        )
        assert weak.status_code == 304
        head = await client.head("/api/v1/media/media/test.png")
        assert not head.content and head.headers["content-length"] == "5"


async def test_legacy_backfill_preserves_content_and_rejects_copied_assets(monkeypatch):
    import copy

    from app.infrastructure.database.session import async_session_factory
    from app.infrastructure.storage.display_assets import valid_assets
    from app.modules.auth.models import User
    from app.modules.image_decks.display_tasks import prepare_display_assets
    from app.modules.image_decks.service import public_deck
    from app.modules.projects.models import Project
    from app.modules.projects.schemas import ProjectCreate

    async with async_session_factory() as session:
        user = User(email=f"display-{uuid.uuid4()}@example.com", password_hash="unused")
        session.add(user)
        await session.flush()
        project = Project(
            user_id=user.id,
            **ProjectCreate(title="Display").model_dump(
                exclude={"auto_title", "discuss_before_outline"}
            ),
        )
        session.add(project)
        await session.flush()
        key = f"media/{user.id}/{project.id}/{uuid.uuid4().hex}.png"
        get_storage().save(key, slide())  # A legacy original with no rendition metadata.
        version = {"id": "v1", "url": "/api/v1/media/" + key}
        project.image_deck = {
            "revision": 7,
            "pages": [
                {
                    "id": "p1",
                    "position": 1,
                    "status": "ready",
                    "url": version["url"],
                    "selected_version": "v1",
                    "versions": [version],
                }
            ],
        }
        original = copy.deepcopy(project.image_deck)
        identifier = project.id
        await session.commit()
    await prepare_display_assets({}, str(identifier))
    async with async_session_factory() as session:
        project = await session.get(Project, identifier)
        state = copy.deepcopy(project.image_deck)
        assets = state["pages"][0]["versions"][0].pop("display_assets")
        assert state == original
        assert valid_assets(version, assets)
        assert not valid_assets({**version, "url": version["url"] + "-edited"}, assets)
        assert not valid_assets({**version, "sha256": "changed"}, assets)
        monkeypatch.setattr(get_settings(), "media_cdn_base_url", "https://cdn.example.com")
        assert public_deck(project)["pages"][0]["display_assets"]["thumbnail"]["url"].startswith(
            "https://cdn.example.com/api/v1/media/"
        )
