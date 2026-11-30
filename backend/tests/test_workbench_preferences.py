import uuid

import pytest
from httpx import ASGITransport, AsyncClient

from app.api.deps import get_queue
from app.infrastructure.database.session import async_session_factory
from app.main import app
from app.modules.documents.models import DocumentRun
from app.modules.outlines.inputs import project_input_signature
from app.modules.projects.models import Project
from app.modules.projects.titles import title_input_hash
from app.modules.workbench.models import WorkbenchConversation
from app.modules.workbench.naming import generate_conversation_title

BASE = "/api/v1/workbench"


@pytest.fixture
async def client():
    class Queue:
        async def enqueue_job(self, *args, **kwargs):
            return None

    app.dependency_overrides[get_queue] = lambda: Queue()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as value:
        yield value
    app.dependency_overrides.pop(get_queue, None)


async def user(client):
    response = await client.post(
        "/api/v1/auth/register",
        json={
            "email": f"preferences-{uuid.uuid4().hex}@example.com",
            "password": "test-password-123",
        },
    )
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


async def project_conversation(client, headers):
    response = await client.post(
        "/api/v1/projects",
        headers=headers,
        json={"title": "https://example.com/subagent 根据这个网址输出一个ppt", "auto_title": True},
    )
    assert response.status_code == 201, response.text
    project_id = response.json()["id"]
    async with async_session_factory() as session:
        row = await session.get(Project, uuid.UUID(project_id))
        row.title_state = {
            "automatic": True,
            "status": "ready",
            "title": "Subagent后台反向通知",
            "input_hash": title_input_hash(row),
        }
        await session.commit()
    history = (await client.get(BASE + "/conversations", headers=headers)).json()["items"]
    return project_id, history[0]


async def test_project_title_is_shared_and_manual_name_survives_automatic_updates(client):
    headers = await user(client)
    project_id, item = await project_conversation(client, headers)
    path = BASE + "/conversations/" + item["id"]
    assert item["display_title"] == "Subagent后台反向通知"
    detail = (await client.get(path, headers=headers)).json()
    assert detail["display_title"] == item["display_title"] == detail["tasks"][0]["data"]["title"]
    async with async_session_factory() as session:
        row = await session.get(Project, uuid.UUID(project_id))
        before, updated = project_input_signature(row), row.updated_at
    response = await client.patch(path, headers=headers, json={"title": "  子智能体研讨  "})
    assert response.json()["display_title"] == "子智能体研讨"
    async with async_session_factory() as session:
        row = await session.get(Project, uuid.UUID(project_id))
        assert project_input_signature(row) == before
        assert row.updated_at == updated
        row.title_state = {**row.title_state, "title": "新的自动标题"}
        await session.commit()
    for url in [path, path + "?offset=10"]:
        assert (await client.get(url, headers=headers)).json()["display_title"] == "子智能体研讨"
    assert (await client.get(BASE + "/conversations", headers=headers)).json()["items"][0][
        "display_title"
    ] == "子智能体研讨"


async def test_pin_unread_persist_and_only_owner_can_change_them(client):
    headers = await user(client)
    _, first = await project_conversation(client, headers)
    second = await client.post("/api/v1/projects", headers=headers, json={"title": "另一个项目"})
    assert second.status_code == 201
    path = BASE + "/conversations/" + first["id"]
    response = await client.patch(path, headers=headers, json={"pinned": True, "is_unread": True})
    assert response.status_code == 200
    pin = response.json()["pinned_at"]
    history = (await client.get(BASE + "/conversations?limit=1", headers=headers)).json()
    assert history["items"][0]["id"] == first["id"]
    assert history["items"][0]["is_unread"] is True
    assert (await client.get(path, headers=headers)).json()["is_unread"] is True
    assert (await client.patch(path, headers=headers, json={"pinned": True})).json()[
        "pinned_at"
    ] == pin
    intruder = await user(client)
    assert (await client.patch(path, headers=intruder, json={"title": "冒名"})).status_code == 404
    assert (await client.post(path + "/title", headers=intruder)).status_code == 404
    for patch in [
        {"title": "  "},
        {"title": "x" * 101},
        {"title": None},
        {"pinned": None},
        {"is_unread": "false"},
    ]:
        assert (await client.patch(path, headers=headers, json=patch)).status_code == 422
    await client.patch(path, headers=headers, json={"pinned": False, "is_unread": False})
    history = (await client.get(BASE + "/conversations", headers=headers)).json()["items"]
    assert history[0]["id"] != first["id"]
    assert history[1]["pinned_at"] is None and history[1]["is_unread"] is False


async def test_document_naming_reuses_constraints_and_freezes_first_task_subject(client):
    headers = await user(client)
    response = await client.post(
        "/api/v1/documents/runs",
        headers=headers,
        json={
            "request_key": uuid.uuid4().hex,
            "mode": "auto",
            "instruction": "请整理团队协作审批流程",
            "file_ids": [],
        },
    )
    assert response.status_code == 202, response.text
    run = response.json()
    identity = run["request"]["workbench_conversation_id"]
    path = BASE + "/conversations/" + identity
    async with async_session_factory() as session:
        row = await session.get(DocumentRun, uuid.UUID(run["id"]))
        row.status = "completed"
        row.result = {"message": "审批由负责人审核后归档"}
        await session.commit()
    assert (await client.get(path, headers=headers)).json()["needs_title_generation"] is True
    await client.post(path + "/title", headers=headers)
    async with async_session_factory() as session:
        row = await session.get(WorkbenchConversation, uuid.UUID(identity))
        job = row.title_state["job_id"]

    class Chat:
        async def complete(self, schema, **kwargs):
            return schema(subject="团队协作", focus="审批流程", title="团队协作审批流程")

    await generate_conversation_title({"title_chat": Chat()}, identity, job)
    assert (await client.get(path, headers=headers)).json()["display_title"] == "团队协作审批流程"
    response = await client.post(
        "/api/v1/documents/runs",
        headers=headers,
        json={
            "request_key": uuid.uuid4().hex,
            "mode": "auto",
            "instruction": "接下来转换为 Word",
            "file_ids": [],
            "workbench_conversation_id": identity,
        },
    )
    assert response.status_code == 202
    assert (await client.get(path, headers=headers)).json()["display_title"] == "团队协作审批流程"
    # A manual name written while another naming job is in flight always wins.
    async with async_session_factory() as session:
        row = await session.get(WorkbenchConversation, uuid.UUID(identity))
        row.title_state = {**row.title_state, "status": "queued"}
        await session.commit()

    class RenamingChat(Chat):
        async def complete(self, schema, **kwargs):
            await client.patch(path, headers=headers, json={"title": "我的团队流程"})
            return await super().complete(schema, **kwargs)

    await generate_conversation_title({"title_chat": RenamingChat()}, identity, job)
    assert (await client.get(path, headers=headers)).json()["display_title"] == "我的团队流程"
