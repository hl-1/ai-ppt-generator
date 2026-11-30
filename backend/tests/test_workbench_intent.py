import uuid
from datetime import UTC, datetime

import pytest
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.infrastructure.database.session import async_session_factory
from app.infrastructure.redis.queue import close_arq_pool
from app.main import app
from app.modules.auth.models import User
from app.modules.documents.models import DocumentFile, DocumentRun
from app.modules.documents.tasks import execute_document_run
from app.modules.knowledge.models import KnowledgeIngestEvent, KnowledgeSource
from app.modules.projects.models import Project
from app.modules.workbench.history import history_message, presentation_history
from app.modules.workbench.intent import (
    HistoryFilter,
    Intent,
    IntentRequest,
    read_ticket,
    resolve_intent,
    ticket,
)
from tests.test_document_workflow import signup


def test_route_ticket_is_bound_to_account_and_content():
    owner = uuid.uuid4()
    body = IntentRequest(instruction="列出我生成过的 PPT")
    value = ticket(body, Intent(action="history", history=HistoryFilter()), owner)
    assert read_ticket(value, owner)[0] == body
    with pytest.raises(HTTPException):
        read_ticket(value, uuid.uuid4())
    with pytest.raises(HTTPException):
        read_ticket(value[:-10] + "changed", owner)


@pytest.mark.parametrize("skill", [None, "codex-ppt", "document-workflow", "local-file-workflow"])
async def test_selected_skill_preserves_history_and_discussion_intents(monkeypatch, skill):
    async def complete(self, schema, **kwargs):
        assert "生成过哪些" in kwargs["system"]
        return Intent(action="history", history=HistoryFilter())

    monkeypatch.setattr("app.modules.workbench.intent.StructuredChatClient.complete", complete)
    result = await resolve_intent(
        IntentRequest(
            instruction="你能告诉我我生成过哪些ppt了吗？一共生成了多少个ppt文件",
            selected_skill=skill,
        ),
        [],
        [],
    )
    assert result.action == "history" and result.method is None


async def test_registered_method_preference_applies_only_to_creation(monkeypatch):
    async def complete(self, schema, **kwargs):
        return Intent(action="create-presentation")

    monkeypatch.setattr("app.modules.workbench.intent.StructuredChatClient.complete", complete)
    result = await resolve_intent(
        IntentRequest(
            instruction="制作一份季度报告",
            selected_skill="baoyu-slide-deck",
        ),
        [],
        [],
    )
    assert result.method == "baoyu-slide-deck"
    with pytest.raises(HTTPException):
        await resolve_intent(
            IntentRequest(instruction="写文案", selected_skill="slide-content"), [], []
        )


async def test_history_route_executes_without_generation_and_checks_ticket(monkeypatch):
    async def complete(self, schema, **kwargs):
        return Intent(action="history", history=HistoryFilter())

    monkeypatch.setattr("app.modules.workbench.intent.StructuredChatClient.complete", complete)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            owner, other = await signup(client), await signup(client)
            routed = await client.post(
                "/api/v1/workbench/route",
                headers=owner,
                json={
                    "instruction": "生成过哪些 PPT？",
                    "selected_skill": "codex-ppt",
                },
            )
            assert routed.status_code == 200
            token = routed.json()["route_token"]
            payload = {
                "request_key": str(uuid.uuid4()),
                "mode": "auto",
                "file_ids": [],
                "instruction": "生成过哪些 PPT？",
                "route_token": token,
            }
            denied = await client.post("/api/v1/documents/runs", headers=other, json=payload)
            assert denied.status_code == 409
            denied = await client.post(
                "/api/v1/documents/runs",
                headers=owner,
                json={
                    **payload,
                    "instruction": "生成一份 PPT",
                },
            )
            assert denied.status_code == 409
            submitted = await client.post("/api/v1/documents/runs", headers=owner, json=payload)
            assert submitted.status_code == 202
            identifier = submitted.json()["id"]
            await execute_document_run({}, identifier)
            done = await client.get(f"/api/v1/documents/runs/{identifier}", headers=owner)
            assert done.json()["status"] == "completed"
            assert done.json()["result"]["history"]["file_count"] == 0
            assert datetime.fromisoformat(
                done.json()["request"]["submitted_at"]
            ) == datetime.fromisoformat(routed.json()["submitted_at"])
            assert not done.json()["result"].get("files")
            retry = await client.post("/api/v1/documents/runs", headers=owner, json=payload)
            assert retry.json()["id"] == identifier
    finally:
        await close_arq_pool()


async def test_history_counts_only_owned_published_pptx_and_deduplicates_versions():
    async with async_session_factory() as session:
        owner, other = (
            User(email=f"inventory-{uuid.uuid4()}@example.com", password_hash="unused"),
            User(email=f"inventory-{uuid.uuid4()}@example.com", password_hash="unused"),
        )
        session.add_all([owner, other])
        await session.flush()
        from app.modules.projects.schemas import ProjectCreate

        projects = [
            Project(
                user_id=user.id,
                **ProjectCreate(title=title).model_dump(
                    exclude={"auto_title", "discuss_before_outline"}
                ),
            )
            for user, title in [(owner, "季度报告"), (owner, "草稿"), (other, "别人的报告")]
        ]
        session.add_all(projects)
        await session.flush()
        source = KnowledgeSource(
            user_id=owner.id, kind="ppt", key=str(projects[0].id), capture_hash="h", sequence=1
        )
        session.add(source)
        await session.flush()
        for index, key in enumerate(["same.pptx", "same.pptx", "revised.pptx"]):
            session.add(
                KnowledgeIngestEvent(
                    source_id=source.id,
                    sequence=index + 1,
                    payload={
                        "assets": [
                            {
                                "storage_key": key,
                                "filename": "季度报告.pptx",
                                "details": {"kind": "native_pptx"},
                            }
                        ]
                    },
                )
            )
        root = uuid.uuid4()
        for status, published, user, file_root in [
            ("completed", True, owner, root),
            ("completed", True, owner, root),
            ("failed", True, owner, uuid.uuid4()),
            ("completed", False, owner, uuid.uuid4()),
            ("completed", True, other, uuid.uuid4()),
        ]:
            run = DocumentRun(user_id=user.id, request_key=uuid.uuid4(), status=status, request={})
            session.add(run)
            await session.flush()
            file = DocumentFile(
                id=uuid.uuid4(),
                user_id=user.id,
                run_id=run.id,
                root_id=file_root,
                version=1,
                filename="工作流报告.pptx",
                format="pptx",
                size=10,
            )
            # Allocate a unique version inside the same file lineage.
            existing = list(
                await session.scalars(select(DocumentFile).where(DocumentFile.root_id == file_root))
            )
            file.version = len(existing) + 1
            run.result = {"files": [{"file_id": str(file.id)}]} if published else {}
            session.add(file)
            await session.flush()
        session.add(
            DocumentFile(
                user_id=owner.id,
                root_id=uuid.uuid4(),
                version=1,
                filename="上传.pptx",
                format="pptx",
                size=10,
            )
        )
        await session.commit()
        result = await presentation_history(session, owner.id, HistoryFilter(limit=1))
        assert (result["project_count"], result["file_count"], result["version_count"]) == (2, 2, 4)
        assert len(result["items"]) == 1 and result["next_offset"] == 1
        filtered = await presentation_history(session, owner.id, HistoryFilter(name="季度"))
        assert filtered["items"][0]["name"] == projects[0].display_title
        all_items = await presentation_history(session, owner.id, HistoryFilter())
        file_item = next(item for item in all_items["items"] if item["kind"] == "file")
        assert file_item["file_id"] and file_item["run_id"]
        assert f"artifact={file_item['run_id']}:{file_item['file_id']}" in file_item["href"]
        assert (filtered["project_count"], filtered["file_count"], filtered["version_count"]) == (
            1,
            1,
            2,
        )
        empty = await presentation_history(
            session, owner.id, HistoryFilter(end=datetime(2000, 1, 1, tzinfo=UTC))
        )
        assert empty["total"] == 0
        assert "重复下载不重复计数" in history_message(result)


@pytest.mark.parametrize("method", ["native", "codex-ppt", "baoyu-slide-deck"])
async def test_presentation_entry_is_owned_and_idempotent(monkeypatch, method):
    async def complete(self, schema, **kwargs):
        return Intent(action="create-presentation", method=method)

    monkeypatch.setattr("app.modules.workbench.intent.StructuredChatClient.complete", complete)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        owner = await signup(client)
        route = (
            await client.post(
                "/api/v1/workbench/route",
                headers=owner,
                json={
                    "instruction": "制作季度报告",
                },
            )
        ).json()
        key = str(uuid.uuid4())
        if method == "native":
            endpoint = "/api/v1/workbench/presentations"
            body = {"request_key": key, "route_token": route["route_token"], "method": method}
        else:
            endpoint = "/api/v1/skill-sessions"
            body = {
                "request_key": key,
                "route_token": route["route_token"],
                "skill": method,
                "instruction": "制作季度报告",
            }
        first = await client.post(endpoint, headers=owner, json=body)
        assert first.status_code == 201
        second = await client.post(endpoint, headers=owner, json=body)
        assert second.status_code == 201 and second.json()["id"] == first.json()["id"]
        assert first.json()["generation_method"] == method
        assert len(second.json()["sources"]) == 1
