import uuid
from datetime import UTC, datetime

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.api.deps import get_queue
from app.infrastructure.database.session import async_session_factory
from app.main import app
from app.modules.documents.models import DocumentRun
from app.modules.knowledge.models import RagRun
from app.modules.knowledge.tasks import execute_knowledge_import
from app.modules.outlines.models import ProjectOutline
from app.modules.projects.models import Project, ProjectSource
from app.modules.workbench.service import context_text

BASE = "/api/v1"


class Queue:
    async def enqueue_job(self, *args, **kwargs):
        return None


@pytest.fixture
async def client():
    app.dependency_overrides[get_queue] = lambda: Queue()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as value:
        yield value
    app.dependency_overrides.pop(get_queue, None)


async def user(client):
    response = await client.post(
        BASE + "/auth/register",
        json={
            "email": f"workbench-{uuid.uuid4().hex}@example.com",
            "password": "test-password-123",
        },
    )
    assert response.status_code == 201, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


async def document(client, headers, **options):
    body = {
        "request_key": str(uuid.uuid4()),
        "mode": "auto",
        "instruction": "整理预算",
        "file_ids": [],
        **options,
    }
    response = await client.post(BASE + "/documents/runs", headers=headers, json=body)
    assert response.status_code == 202, response.text
    return response.json(), body


async def finish(identifier, **result):
    async with async_session_factory() as session:
        row = await session.get(DocumentRun, uuid.UUID(identifier))
        row.status = "completed"
        row.result = {"message": "年度预算为 380 万元。", **result}
        await session.commit()


async def timeline(client, headers, identifier, **params):
    response = await client.get(
        BASE + "/workbench/conversations/" + identifier, headers=headers, params=params
    )
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.asyncio
async def test_document_retry_continuation_and_cross_capability_share_one_conversation(client):
    headers = await user(client)
    first, body = await document(client, headers)
    conversation_id = first["request"]["workbench_conversation_id"]
    retry = await client.post(BASE + "/documents/runs", headers=headers, json=body)
    assert retry.json()["id"] == first["id"]
    await finish(first["id"])
    second, _ = await document(client, headers, parent_run_id=first["id"], plugin="spreadsheets")
    assert second["request"]["workbench_conversation_id"] == conversation_id
    assert second["request"]["conversation_id"] == first["request"]["conversation_id"]
    await finish(second["id"])
    data = await timeline(client, headers, conversation_id)
    third, _ = await document(
        client,
        headers,
        plugin="documents",
        workbench_conversation_id=conversation_id,
        context_task_ids=[data["tasks"][0]["id"]],
    )
    data = await timeline(client, headers, conversation_id)
    assert [task["source_id"] for task in data["tasks"]] == [first["id"], second["id"], third["id"]]
    history = (await client.get(BASE + "/workbench/conversations", headers=headers)).json()
    assert len(history["items"]) == 1
    assert history["items"][0]["running"] is True


@pytest.mark.asyncio
async def test_project_joins_conversation_and_receives_delivered_context(client):
    headers = await user(client)
    row, _ = await document(client, headers)
    await finish(row["id"])
    conversation_id = row["request"]["workbench_conversation_id"]
    task = (await timeline(client, headers, conversation_id))["tasks"][0]
    body = {
        "skill": "codex-ppt",
        "request_key": uuid.uuid4().hex,
        "instruction": "制作预算演示",
        "workbench_conversation_id": conversation_id,
        "context_task_ids": [task["id"]],
    }
    response = await client.post(BASE + "/skill-sessions", headers=headers, json=body)
    assert response.status_code == 201, response.text
    project = response.json()
    repeated = await client.post(BASE + "/skill-sessions", headers=headers, json=body)
    assert repeated.json()["id"] == project["id"]
    data = await timeline(client, headers, conversation_id)
    assert [item["kind"] for item in data["tasks"]] == ["document", "project"]
    async with async_session_factory() as session:
        sources = list(
            await session.scalars(
                select(ProjectSource).where(ProjectSource.project_id == uuid.UUID(project["id"]))
            )
        )
        assert "380" in str([source.sections for source in sources])
    resolved = await client.post(
        BASE + "/workbench/resolve",
        headers=headers,
        json={"kind": "project", "source_id": project["id"]},
    )
    assert resolved.json()["conversation_id"] == conversation_id
    async with async_session_factory() as session:
        model = await session.get(Project, uuid.UUID(project["id"]))
        model.status = "ready"
        model.skill_session = {}
        session.add(
            ProjectOutline(
                project_id=model.id,
                status="confirmed",
                pages=[
                    {
                        "title": "预算结论",
                        "key_points": ["公开关键点"],
                        "source_refs": ["S1:1"],
                        "planning_notes": ["内部编排记录"],
                    }
                ],
            )
        )
        await session.commit()
    async with async_session_factory() as session:
        model = await session.get(Project, uuid.UUID(project["id"]))
        reference = await context_text(
            session, model.user_id, uuid.UUID(conversation_id), [uuid.UUID(data["tasks"][-1]["id"])]
        )
        assert "公开关键点" in reference and "S1:1" in reference
        assert "内部编排记录" not in reference


@pytest.mark.asyncio
async def test_conversation_source_and_context_ownership_cannot_be_crossed(client):
    owner, other = await user(client), await user(client)
    first, _ = await document(client, owner)
    await finish(first["id"])
    conversation_id = first["request"]["workbench_conversation_id"]
    response = await client.get(BASE + "/workbench/conversations/" + conversation_id, headers=other)
    assert response.status_code == 404
    response = await client.post(
        BASE + "/workbench/resolve",
        headers=other,
        json={"kind": "document", "source_id": first["id"]},
    )
    assert response.status_code == 404
    body = {
        "mode": "auto",
        "instruction": "越权",
        "file_ids": [],
        "request_key": str(uuid.uuid4()),
        "workbench_conversation_id": conversation_id,
    }
    assert (
        await client.post(BASE + "/documents/runs", headers=other, json=body)
    ).status_code == 404
    own, _ = await document(client, other)
    await finish(own["id"])
    own_id = own["request"]["workbench_conversation_id"]
    foreign_task = (await timeline(client, owner, conversation_id))["tasks"][0]["id"]
    body.update(
        request_key=str(uuid.uuid4()),
        workbench_conversation_id=own_id,
        context_task_ids=[foreign_task],
    )
    assert (
        await client.post(BASE + "/documents/runs", headers=other, json=body)
    ).status_code == 404
    assert len((await timeline(client, other, own_id))["tasks"]) == 1
    body.update(
        request_key=str(uuid.uuid4()),
        context_task_ids=[],
        parent_run_id=own["id"],
        workbench_conversation_id=conversation_id,
    )
    assert (
        await client.post(BASE + "/documents/runs", headers=other, json=body)
    ).status_code == 409


@pytest.mark.asyncio
async def test_batch_and_pagination_preserve_one_history_entry(client):
    headers = await user(client)
    body = {
        "request_key": str(uuid.uuid4()),
        "items": [
            {"request_key": str(uuid.uuid4()), "mode": "auto", "instruction": title, "file_ids": []}
            for title in ["甲", "乙", "丙"]
        ],
    }
    response = await client.post(BASE + "/documents/batches", headers=headers, json=body)
    assert response.status_code == 202, response.text
    batch = response.json()
    ids = {row["request"]["workbench_conversation_id"] for row in batch["runs"]}
    assert len(ids) == 1
    retry = await client.post(BASE + "/documents/batches", headers=headers, json=body)
    assert retry.json()["id"] == batch["id"]
    identifier = ids.pop()
    first = await timeline(client, headers, identifier, limit=2)
    rest = await timeline(client, headers, identifier, offset=first["next_offset"], limit=2)
    assert len(first["tasks"]) == 2 and len(rest["tasks"]) == 1
    assert [item["instruction"] for item in [*first["tasks"], *rest["tasks"]]] == ["甲", "乙", "丙"]
    assert rest["next_offset"] is None


@pytest.mark.asyncio
async def test_knowledge_scope_revocation_hides_answer_and_prevents_reuse(client):
    headers = await user(client)
    row, _ = await document(client, headers)
    await finish(row["id"])
    conversation_id = row["request"]["workbench_conversation_id"]
    space = await client.post(
        BASE + "/knowledge/spaces", headers=headers, json={"name": "预算资料"}
    )
    imported = await client.post(
        BASE + "/knowledge/imports",
        headers=headers,
        json={
            "request_key": str(uuid.uuid4()),
            "space_id": space.json()["id"],
            "text": "年度预算 380 万元。",
            "title": "预算",
        },
    )
    assert imported.status_code == 202, imported.text
    await execute_knowledge_import({}, imported.json()["id"])
    body = {
        "request_key": str(uuid.uuid4()),
        "query": "预算多少？",
        "scope": {"space_ids": [space.json()["id"]]},
        "workbench_conversation_id": conversation_id,
    }
    response = await client.post(BASE + "/knowledge/queries", headers=headers, json=body)
    assert response.status_code == 202, response.text
    assert (await client.post(BASE + "/knowledge/queries", headers=headers, json=body)).json()[
        "id"
    ] == response.json()["id"]
    async with async_session_factory() as session:
        query = await session.get(RagRun, uuid.UUID(response.json()["id"]))
        query.status = "completed"
        query.result = {"claims": [{"text": "年度预算 380 万元。", "refs": []}]}
        await session.commit()
    data = await timeline(client, headers, conversation_id)
    assert data["tasks"][-1]["data"]["result"]["claims"]
    await client.delete(BASE + "/knowledge/items/" + imported.json()["item_id"], headers=headers)
    data = await timeline(client, headers, conversation_id)
    task = data["tasks"][-1]
    assert task["status"] == "unavailable" and not task["data"]["evidence"]
    assert "claims" not in task["data"]["result"]
    blocked = await client.post(
        BASE + "/documents/runs",
        headers=headers,
        json={
            "request_key": str(uuid.uuid4()),
            "mode": "auto",
            "instruction": "继续",
            "file_ids": [],
            "workbench_conversation_id": conversation_id,
            "context_task_ids": [task["id"]],
        },
    )
    assert blocked.status_code == 409, blocked.text


@pytest.mark.asyncio
async def test_legacy_chain_is_imported_once_and_keeps_original_ids(client):
    headers = await user(client)
    original, _ = await document(client, headers)
    await finish(original["id"])
    async with async_session_factory() as session:
        owner = (await session.get(DocumentRun, uuid.UUID(original["id"]))).user_id
        root_id, child_id = uuid.uuid4(), uuid.uuid4()
        historical = datetime(2025, 1, 1, tzinfo=UTC)
        session.add_all(
            [
                DocumentRun(
                    id=root_id,
                    created_at=historical,
                    updated_at=historical,
                    user_id=owner,
                    request_key=uuid.uuid4(),
                    status="completed",
                    request={
                        "mode": "auto",
                        "instruction": "旧任务",
                        "file_ids": [],
                        "conversation_id": str(root_id),
                    },
                    result={"message": "旧结果"},
                ),
                DocumentRun(
                    id=child_id,
                    created_at=historical,
                    updated_at=historical,
                    user_id=owner,
                    request_key=uuid.uuid4(),
                    status="completed",
                    request={
                        "mode": "auto",
                        "instruction": "旧后续",
                        "file_ids": [],
                        "conversation_id": str(root_id),
                        "parent_run_id": str(root_id),
                    },
                    result={"message": "旧后续结果"},
                ),
            ]
        )
        await session.commit()
    response = await client.post(
        BASE + "/workbench/resolve",
        headers=headers,
        json={"kind": "document", "source_id": str(child_id)},
    )
    assert response.status_code == 200, response.text
    identifier = response.json()["conversation_id"]
    again = await client.post(
        BASE + "/workbench/resolve",
        headers=headers,
        json={"kind": "document", "source_id": str(root_id)},
    )
    assert again.json()["conversation_id"] == identifier
    data = await timeline(client, headers, identifier)
    assert [item["source_id"] for item in data["tasks"]] == [str(root_id), str(child_id)]
    assert all(
        datetime.fromisoformat(item["data"]["updated_at"]) == historical for item in data["tasks"]
    )
