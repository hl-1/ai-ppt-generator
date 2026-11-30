"""Archive boundaries, durable delivery, version identity and deletion behavior."""

import uuid

import pytest
from sqlalchemy import func, insert, select

from app.infrastructure.database.session import async_session_factory
from app.infrastructure.storage import get_storage
from app.modules.decks.models import Slide
from app.modules.documents.models import DocumentFile, DocumentRun
from app.modules.documents.storage import file_key
from app.modules.knowledge.archive import backfill_batch, drain_events, start_backfill
from app.modules.knowledge.models import (
    KnowledgeIngestEvent,
    KnowledgeItem,
    KnowledgeJob,
    KnowledgeSource,
    KnowledgeVersion,
)
from app.modules.knowledge.tasks import execute_knowledge_import, reconcile_knowledge_jobs
from app.modules.outlines.models import ProjectOutline
from app.modules.projects.models import Project, ProjectSource
from tests.test_knowledge import BASE, Queue, space, user


@pytest.fixture
async def client():
    from httpx import ASGITransport, AsyncClient

    from app.api.deps import get_queue
    from app.main import app

    app.dependency_overrides[get_queue] = lambda: Queue()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as value:
        yield value
    app.dependency_overrides.pop(get_queue, None)


async def owner_id(client, headers):
    return uuid.UUID((await client.get("/api/v1/auth/me", headers=headers)).json()["id"])


async def finish(user_id):
    jobs = await drain_events(user_id=user_id, limit=100)
    for job in jobs:
        await execute_knowledge_import({}, str(job))
    return jobs


async def project(session, user_id, method="native"):
    row = Project(
        id=uuid.uuid4(),
        user_id=user_id,
        title="自动归档示例",
        tone="professional",
        page_count=2,
        theme_id="default",
        generation_method=method,
    )
    session.add(row)
    await session.flush()
    return row


@pytest.mark.asyncio
async def test_upload_manual_import_adoption_queue_loss_and_owner_scope(client):
    headers = await user(client)
    uid = await owner_id(client, headers)
    uploaded = (
        await client.post(
            BASE + "/files",
            headers=headers,
            files={"file": ("原始预算.txt", "项目预算 583 万元".encode())},
        )
    ).json()

    class BrokenQueue:
        async def enqueue_job(self, *args, **kwargs):
            raise ConnectionError("queue offline")

    await reconcile_knowledge_jobs({"redis": BrokenQueue()})
    async with async_session_factory() as session:
        jobs = list(await session.scalars(select(KnowledgeJob).where(KnowledgeJob.user_id == uid)))
        assert len(jobs) == 1 and jobs[0].status == "queued"
    await execute_knowledge_import({}, str(jobs[0].id))
    library = await space(client, headers)
    result = await client.post(
        BASE + "/imports",
        headers=headers,
        json={"request_key": str(uuid.uuid4()), "space_id": library, "file_id": uploaded["id"]},
    )
    assert result.status_code == 202, result.text
    assert result.json()["version_id"] == str(jobs[0].version_id)
    await finish(uid)
    listing = (await client.get(BASE + "/items", headers=headers)).json()["items"]
    assert len(listing) == 1 and listing[0]["automatic"]
    assert listing[0]["source_kind"] == "user_document"
    found = await client.post(
        BASE + "/search", headers=headers, json={"query": "583", "scope": {"space_ids": [library]}}
    )
    assert "583" in str(found.json()["matches"])
    other = await user(client)
    denied = await client.get(BASE + f"/versions/{jobs[0].version_id}/download", headers=other)
    assert denied.status_code == 404
    async with async_session_factory() as session:
        assert (
            await session.scalar(
                select(func.count())
                .select_from(KnowledgeVersion)
                .where(KnowledgeVersion.item_id == jobs[0].item_id)
            )
            == 1
        )


@pytest.mark.asyncio
async def test_formal_outputs_versions_and_local_reads_are_not_indiscriminately_archived(client):
    headers = await user(client)
    uid = await owner_id(client, headers)
    async with async_session_factory() as session:
        run = DocumentRun(
            id=uuid.uuid4(),
            user_id=uid,
            request_key=uuid.uuid4(),
            status="completed",
            request={"file_ids": []},
            result={},
        )
        session.add(run)
        await session.flush()
        root = uuid.uuid4()
        candidate = DocumentFile(
            id=root,
            root_id=root,
            user_id=uid,
            run_id=run.id,
            version=1,
            filename="候选.txt",
            format="txt",
            size=1,
        )
        final = DocumentFile(
            id=uuid.uuid4(),
            root_id=root,
            parent_id=root,
            user_id=uid,
            run_id=run.id,
            version=2,
            filename="最终.txt",
            format="txt",
            size=20,
        )
        get_storage().save(file_key(uid, final.id), "最终预算 590 万元".encode())
        session.add_all([candidate, final])
        run.result = {"files": [{"id": str(final.id)}], "issues": []}
        await session.commit()
        local = DocumentRun(
            id=uuid.uuid4(),
            user_id=uid,
            request_key=uuid.uuid4(),
            status="completed",
            request={"plugin": "local-files"},
            result={},
        )
        session.add(local)
        await session.flush()
        file = DocumentFile(
            id=uuid.uuid4(),
            root_id=uuid.uuid4(),
            user_id=uid,
            run_id=local.id,
            version=1,
            filename="本地读取.txt",
            format="txt",
            size=1,
        )
        session.add(file)
        local.result = {"files": [{"id": str(file.id)}]}
        await session.commit()
    await finish(uid)
    listing = (await client.get(BASE + "/items", headers=headers)).json()["items"]
    assert [v["title"] for v in listing] == ["最终.txt"]
    assert listing[0]["source_kind"] == "derived_document"
    assert listing[0]["lineage"][0]["key"] == str(root)


@pytest.mark.asyncio
async def test_native_ppt_text_revision_style_dedup_and_rollback(client):
    uid = await owner_id(client, await user(client))
    async with async_session_factory() as session:
        p = await project(session, uid)
        slide = Slide(
            id=uuid.uuid4(),
            project_id=p.id,
            outline_page_id=uuid.uuid4(),
            position=1,
            layout_id="title",
            title="预算",
            status="ready",
            blocks=[{"type": "text", "text": "预算为 681 万元", "style": {"color": "red"}}],
            speaker_notes="包含讲稿解释",
        )
        session.add(slide)
        await session.commit()
        sid = slide.id
    await finish(uid)
    async with async_session_factory() as session:
        binding = await session.scalar(
            select(KnowledgeSource).where(
                KnowledgeSource.user_id == uid, KnowledgeSource.kind == "ppt"
            )
        )
        item = await session.get(KnowledgeItem, binding.item_id)
        first = item.latest_version_id
        slide = await session.get(Slide, sid)
        slide.blocks = [{"type": "text", "text": "预算为 681 万元", "style": {"color": "blue"}}]
        await session.commit()
    await finish(uid)
    async with async_session_factory() as session:
        assert (await session.get(KnowledgeItem, binding.item_id)).latest_version_id == first
        slide = await session.get(Slide, sid)
        slide.speaker_notes = "讲稿调整：预算 700 万元"
        await session.commit()
    await finish(uid)
    async with async_session_factory() as session:
        item = await session.get(KnowledgeItem, binding.item_id)
        assert item.latest_version_id != first
        assert (await session.get(KnowledgeVersion, item.latest_version_id)).version == 2
        before = await session.scalar(
            select(func.count())
            .select_from(KnowledgeIngestEvent)
            .where(KnowledgeIngestEvent.source_id == binding.id)
        )
        slide = await session.get(Slide, sid)
        slide.speaker_notes = "未提交，不应归档"
        await session.flush()
        await session.rollback()
    async with async_session_factory() as session:
        assert (
            await session.scalar(
                select(func.count())
                .select_from(KnowledgeIngestEvent)
                .where(KnowledgeIngestEvent.source_id == binding.id)
            )
            == before
        )


@pytest.mark.asyncio
async def test_image_approved_text_survives_failed_image_and_renditions_do_not_duplicate(client):
    from app.modules.image_decks.content_center import save

    headers = await user(client)
    uid = await owner_id(client, headers)
    page_id = str(uuid.uuid4())
    async with async_session_factory() as session:
        p = await project(session, uid, "baoyu-slide-deck")
        session.add(
            ProjectOutline(
                project_id=p.id,
                status="confirmed",
                pages=[
                    {"id": page_id, "title": "预算"},
                    {"id": str(uuid.uuid4()), "title": "未定稿"},
                ],
            )
        )
        await session.commit()
        pid = p.id
    await save(
        pid,
        "approved_group",
        "a" * 64,
        {
            "acceptable": True,
            "pages": {
                page_id: {
                    "visible_text": ["年度预算 729 万元"],
                    "speaker_notes": "批准文字，图片尚未生成",
                }
            },
            "issues": [],
        },
    )
    await finish(uid)
    listing = (await client.get(BASE + "/items", headers=headers)).json()["items"]
    assert (
        len(listing) == 1
        and listing[0]["quality"] == "planned_text"
        and listing[0]["status"] == "partial"
    )
    version = listing[0]["latest_version_id"]
    async with async_session_factory() as session:
        p = await session.get(Project, pid)
        p.image_deck = {
            "phase": "partial",
            "pages": [
                {
                    "id": page_id,
                    "position": 1,
                    "status": "failed",
                    "visible_text": ["年度预算 729 万元"],
                    "speaker_notes": "批准文字，图片尚未生成",
                }
            ],
        }
        await session.commit()
    await finish(uid)
    listing = (await client.get(BASE + "/items", headers=headers)).json()["items"]
    assert listing[0]["latest_version_id"] == version
    download = await client.get(BASE + f"/versions/{version}/download", headers=headers)
    assert "729" in download.text
    async with async_session_factory() as session:
        p = await session.get(Project, pid)
        key = f"media/{uid}/{pid}/test.pptx"
        get_storage().save(key, b"archived rendition")
        p.image_deck = {**p.image_deck, "delivery": {"key": key, "sha256": "example"}}
        await session.commit()
    await finish(uid)
    linked = (await client.get(BASE + f"/versions/{version}/renditions", headers=headers)).json()
    assert not linked  # Stale delivery from an earlier selection must not bind to current text.
    from app.modules.image_decks.delivery import manifest

    async with async_session_factory() as session:
        p = await session.get(Project, pid)
        outline = await session.scalar(
            select(ProjectOutline).where(ProjectOutline.project_id == pid)
        )
        pages = [
            {
                **p.image_deck["pages"][0],
                "status": "ready",
                "url": "verified-image",
                "selected_version": 1,
            },
            {
                "id": outline.pages[1]["id"],
                "position": 2,
                "status": "ready",
                "url": "verified-image-2",
                "selected_version": 1,
                "visible_text": ["第二页已定稿"],
                "speaker_notes": "第二页讲稿",
            },
        ]
        p.image_deck = {**p.image_deck, "pages": pages}
        await session.commit()
    await finish(uid)
    current = (await client.get(BASE + "/items", headers=headers)).json()["items"][0]
    assert current["latest_version"] == 2
    async with async_session_factory() as session:
        p = await session.get(Project, pid)
        p.image_deck = {
            **p.image_deck,
            "delivery": {"key": key, "manifest": manifest(p.image_deck)},
        }
        await session.commit()
    await finish(uid)
    linked = (
        await client.get(
            BASE + f"/versions/{current['latest_version_id']}/renditions", headers=headers
        )
    ).json()
    assert len(linked) == 1
    assert "storage_key" not in linked[0]


@pytest.mark.asyncio
async def test_resumable_backfill_removal_and_retained_original(client, monkeypatch):
    from app.modules.projects.sources import delete_source

    headers = await user(client)
    uid = await owner_id(client, headers)
    async with async_session_factory() as session:
        p = await project(session, uid)
        # Core insert represents history created before the automatic capture hook existed.
        key = f"uploads/{uid}/{p.id}/old.txt"
        get_storage().save(key, b"Historical budget 839")
        source_id = uuid.uuid4()
        await session.execute(
            insert(ProjectSource).values(
                id=source_id,
                project_id=p.id,
                kind="document",
                filename="history.txt",
                storage_key=key,
                sections=[{"text": "Historical budget 839", "locator": "第 1 节"}],
                warnings=[],
                char_count=21,
            )
        )
        await session.commit()
    library = await space(client, headers)
    manual = await client.post(
        BASE + "/imports",
        headers=headers,
        json={
            "request_key": str(uuid.uuid4()),
            "space_id": library,
            "source_id": str(source_id),
        },
    )
    assert manual.status_code == 202, manual.text
    await execute_knowledge_import({}, manual.json()["id"])
    async with async_session_factory() as session:
        await start_backfill(session, uid)
    from app.modules.knowledge import archive

    original_capture = archive.capture_source

    def unavailable_capture(*args):
        raise ConnectionError("simulated interruption")

    monkeypatch.setattr(archive, "capture_source", unavailable_capture)
    await backfill_batch(user_id=uid, limit=1)
    progress = (await client.get(BASE + "/archive", headers=headers)).json()
    assert progress["backfill"]["status"] == "failed"
    assert progress["backfill"]["error"]
    monkeypatch.setattr(archive, "capture_source", original_capture)
    assert (await client.post(BASE + "/archive/backfill", headers=headers)).status_code == 202
    for _ in range(8):
        await backfill_batch(user_id=uid, limit=1)
    await finish(uid)
    records = (await client.get(BASE + "/items", headers=headers)).json()["items"]
    assert len(records) == 1
    item = records[0]
    assert item["latest_version"] == 1
    original = await client.get(
        BASE + f"/versions/{item['latest_version_id']}/download", headers=headers
    )
    assert original.content == b"Historical budget 839"
    spaces = (await client.get(BASE + "/spaces", headers=headers)).json()
    space_id = next(s["id"] for s in spaces if s.get("system_key") == "inputs")
    await client.delete(BASE + f"/spaces/{space_id}/items/{item['id']}", headers=headers)
    async with async_session_factory() as session:
        source = await session.get(ProjectSource, source_id)
        source.sections = [{"text": "Historical budget 840", "locator": "第 1 节"}]
        await session.commit()
    await finish(uid)
    assert not (await client.get(BASE + f"/items?space_id={space_id}", headers=headers)).json()[
        "items"
    ]
    await client.delete(BASE + f"/items/{item['id']}", headers=headers)
    async with async_session_factory() as session:
        await start_backfill(session, uid)
    for _ in range(4):
        await backfill_batch(user_id=uid)
    await finish(uid)
    assert not (await client.get(BASE + "/items", headers=headers)).json()["items"]
    async with async_session_factory() as session:
        source = await session.get(ProjectSource, source_id)
        await delete_source(session, source)
    assert get_storage().load(key) == b"Historical budget 839"


@pytest.mark.asyncio
async def test_unsupported_file_archived_and_missing_blob_retry(client):
    headers = await user(client)
    uid = await owner_id(client, headers)
    async with async_session_factory() as session:
        file_id = uuid.uuid4()
        session.add(
            DocumentFile(
                id=file_id,
                user_id=uid,
                root_id=file_id,
                version=1,
                filename="图片.png",
                format="png",
                size=5,
            )
        )
        await session.commit()
    await drain_events(user_id=uid)
    async with async_session_factory() as session:
        event = await session.scalar(
            select(KnowledgeIngestEvent).join(KnowledgeSource).where(KnowledgeSource.user_id == uid)
        )
        assert event.status == "failed" and event.attempts == 1
    get_storage().save(file_key(uid, file_id), b"image")
    await finish(uid)
    listing = (await client.get(BASE + "/items", headers=headers)).json()["items"]
    assert listing[0]["status"] == "archived" and not listing[0]["published_version_id"]
    response = await client.get(
        BASE + f"/versions/{listing[0]['latest_version_id']}/download", headers=headers
    )
    assert response.content == b"image"


@pytest.mark.asyncio
async def test_content_parse_reuse_is_scoped_to_owner(client, monkeypatch):
    headers = await user(client)
    uid = await owner_id(client, headers)
    for name in ("第一份.txt", "相同内容副本.txt"):
        await client.post(BASE + "/files", headers=headers, files={"file": (name, b"Budget 987")})
        await finish(uid)

        def unexpected_parser(*args):
            raise AssertionError("same-owner identical bytes should reuse the completed extraction")

        monkeypatch.setattr("app.modules.knowledge.tasks.parse_document", unexpected_parser)
    listing = (await client.get(BASE + "/items", headers=headers)).json()["items"]
    assert len(listing) == 2 and all(row["status"] == "ready" for row in listing)
    # A different owner cannot reuse private parsed nodes from the first owner.
    other = await user(client)
    other_id = await owner_id(client, other)
    await client.post(
        BASE + "/files", headers=other, files={"file": ("另一用户.txt", b"Budget 987")}
    )
    await finish(other_id)
    assert (await client.get(BASE + "/items", headers=other)).json()["items"][0][
        "status"
    ] == "failed"
    status = await client.get(BASE + "/archive", headers=headers)
    assert status.status_code == 200, status.text
    assert not status.json()["processing"] and status.json()["events"]["completed"] == 2


@pytest.mark.asyncio
async def test_late_archive_retry_cannot_replace_newer_file_content(client):
    headers = await user(client)
    uid = await owner_id(client, headers)
    root = uuid.uuid4()
    second = uuid.uuid4()
    async with async_session_factory() as session:
        session.add(
            DocumentFile(
                id=root,
                user_id=uid,
                root_id=root,
                version=1,
                filename="旧版.txt",
                format="txt",
                size=20,
            )
        )
        await session.commit()
        session.add(
            DocumentFile(
                id=second,
                user_id=uid,
                root_id=root,
                parent_id=root,
                version=2,
                filename="新版.txt",
                format="txt",
                size=20,
            )
        )
        get_storage().save(file_key(uid, second), b"New budget 900")
        await session.commit()
    await finish(uid)
    first_listing = (await client.get(BASE + "/items", headers=headers)).json()["items"][0]
    assert first_listing["title"] == "新版.txt"
    get_storage().save(file_key(uid, root), b"Old budget 800")
    await finish(uid)
    listing = (await client.get(BASE + "/items", headers=headers)).json()["items"][0]
    assert listing["latest_version_id"] == first_listing["latest_version_id"]
    assert listing["published_version_id"] == first_listing["published_version_id"]
    assert listing["title"] == "新版.txt"
    source_filter = await client.get(
        BASE + "/items?source_kind=user_document&status=ready", headers=headers
    )
    assert len(source_filter.json()["items"]) == 1


@pytest.mark.asyncio
async def test_repeated_latest_bytes_keep_cursor_ahead_of_delayed_different_content(client):
    headers = await user(client)
    uid = await owner_id(client, headers)
    root, failed, repeated = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    for number, identifier, raw in (
        (1, root, b"Approved A"),
        (2, failed, None),
        (3, repeated, b"Approved A"),
    ):
        async with async_session_factory() as session:
            session.add(
                DocumentFile(
                    id=identifier,
                    user_id=uid,
                    root_id=root,
                    version=number,
                    filename=f"文件{number}.txt",
                    format="txt",
                    size=10,
                )
            )
            if raw is not None:
                get_storage().save(file_key(uid, identifier), raw)
            await session.commit()
        await finish(uid)
    before = (await client.get(BASE + "/items", headers=headers)).json()["items"][0]
    assert before["latest_version"] == 1
    get_storage().save(file_key(uid, failed), b"Delayed B")
    await finish(uid)
    after = (await client.get(BASE + "/items", headers=headers)).json()["items"][0]
    assert after["latest_version_id"] == before["latest_version_id"]
    assert after["published_version_id"] == before["published_version_id"]


@pytest.mark.asyncio
async def test_history_file_order_preserves_business_latest_and_repeated_scan_is_idempotent(client):
    headers = await user(client)
    uid = await owner_id(client, headers)
    root = uuid.UUID(int=2)
    async with async_session_factory() as session:
        for identifier, number, raw in ((1, 3, b"Newest"), (2, 1, b"First"), (3, 2, b"Middle")):
            file_id = uuid.UUID(int=identifier)
            await session.execute(
                insert(DocumentFile).values(
                    id=file_id,
                    user_id=uid,
                    root_id=root,
                    version=number,
                    filename=f"历史{number}.txt",
                    format="txt",
                    size=len(raw),
                )
            )
            get_storage().save(file_key(uid, file_id), raw)
        await session.commit()
        await start_backfill(session, uid)
    for _ in range(6):
        await backfill_batch(user_id=uid, limit=1)
        await finish(uid)
    before = (await client.get(BASE + "/items", headers=headers)).json()["items"][0]
    async with async_session_factory() as session:
        latest = await session.get(KnowledgeVersion, uuid.UUID(before["latest_version_id"]))
        assert latest.source["business_version"] == 3
        assert before["published_version_id"] == before["latest_version_id"]
        await start_backfill(session, uid)
    for _ in range(6):
        await backfill_batch(user_id=uid, limit=1)
        await finish(uid)
    after = (await client.get(BASE + "/items", headers=headers)).json()["items"][0]
    assert after["latest_version_id"] == before["latest_version_id"]
    assert after["published_version_id"] == before["published_version_id"]
    async with async_session_factory() as session:
        assert (
            await session.scalar(
                select(func.count())
                .select_from(KnowledgeIngestEvent)
                .join(KnowledgeSource)
                .where(KnowledgeSource.user_id == uid)
            )
            == 3
        )
        assert (
            await session.scalar(
                select(func.count())
                .select_from(KnowledgeVersion)
                .where(KnowledgeVersion.item_id == uuid.UUID(before["id"]))
            )
            == 3
        )


@pytest.mark.asyncio
async def test_same_bytes_with_new_input_basis_preserve_fixed_lineage(client):
    headers = await user(client)
    uid = await owner_id(client, headers)
    root, edited = uuid.uuid4(), uuid.uuid4()
    async with async_session_factory() as session:
        session.add(
            DocumentFile(
                id=root,
                user_id=uid,
                root_id=root,
                version=1,
                filename="原稿.txt",
                format="txt",
                size=10,
            )
        )
        get_storage().save(file_key(uid, root), b"Same content")
        await session.commit()
    await finish(uid)
    before = (await client.get(BASE + "/items", headers=headers)).json()["items"][0]
    async with async_session_factory() as session:
        run = DocumentRun(
            id=uuid.uuid4(),
            user_id=uid,
            request_key=uuid.uuid4(),
            status="completed",
            request={},
            result={"files": [{"file_id": str(edited)}]},
        )
        session.add(run)
        await session.flush()
        session.add(
            DocumentFile(
                id=edited,
                user_id=uid,
                root_id=root,
                parent_id=root,
                run_id=run.id,
                version=2,
                filename="采用原稿.txt",
                format="txt",
                size=10,
            )
        )
        get_storage().save(file_key(uid, edited), b"Same content")
        await session.commit()
    await finish(uid)
    after = (await client.get(BASE + "/items", headers=headers)).json()["items"][0]
    assert after["latest_version_id"] != before["latest_version_id"]
    lineage = (
        await client.get(BASE + f"/versions/{after['latest_version_id']}/lineage", headers=headers)
    ).json()
    assert lineage[0]["version_id"] == before["latest_version_id"]
