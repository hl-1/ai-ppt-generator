import uuid

import httpx
import pytest
from pydantic import ValidationError

from app.api.deps import get_queue
from app.infrastructure.database.session import async_session_factory
from app.infrastructure.llm.errors import LLMNotConfiguredError, LLMUnavailableError
from app.main import app
from app.modules.outlines.inputs import project_input_signature
from app.modules.outlines.models import ProjectOutline
from app.modules.projects.models import Project
from app.modules.projects.naming import ConversationTitle, generate_project_title


def test_generated_titles_require_a_specific_subject_and_focus_and_no_symbols():
    title = ConversationTitle(
        subject="Workspace",
        focus="两层读取",
        title="Workspace：两层读取",
    )
    assert title.title == "Workspace 两层读取"
    assert all(char.isalnum() or char.isspace() for char in title.title)
    for focus, text in [("内容解读", "Workspace 内容解读"), ("分层加载", "Workspace 入门")]:
        with pytest.raises(ValidationError):
            ConversationTitle(subject="Workspace", focus=focus, title=text)


def test_names_that_do_not_fit_sidebar_are_rejected_for_semantic_rewrite():
    with pytest.raises(ValidationError, match="侧栏宽度"):
        ConversationTitle(
            subject="AgentScope Workspace",
            focus="两层读取和持久化",
            title="AgentScope Workspace 两层读取和持久化",
        )


@pytest.fixture
async def naming_client():
    class Queue:
        calls = []

        async def enqueue_job(self, *args, **kwargs):
            self.calls.append(args)
            return object()

    queue = Queue()
    app.dependency_overrides[get_queue] = lambda: queue
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        yield client, queue
    app.dependency_overrides.pop(get_queue, None)


async def create(client):
    response = await client.post(
        "/api/v1/auth/register",
        json={"email": f"name_{uuid.uuid4().hex}@example.com", "password": "test-password-123"},
    )
    headers = {"Authorization": f"Bearer {response.json()['access_token']}"}
    response = await client.post(
        "/api/v1/projects", headers=headers, json={"title": "新建 PPT", "auto_title": True}
    )
    identity = response.json()["id"]
    await client.post(
        f"/api/v1/projects/{identity}/sources",
        headers=headers,
        json={
            "kind": "text",
            "content": (
                "AgentScope Workspace 用分层加载组织技能和知识，"
                "工作区文件保存长期记忆，AgentState 保存会话状态。"
            ),
        },
    )
    return identity, headers


async def test_naming_is_idempotent_and_preserves_confirmed_inputs_and_recents(naming_client):
    client, queue = naming_client
    identity, headers = await create(client)
    async with async_session_factory() as session:
        project = await session.get(Project, uuid.UUID(identity))
        project.outline = ProjectOutline(
            project_id=project.id,
            status="confirmed",
            pages=[{"title": "理解 Workspace", "page_role": "cover"}],
        )
        await session.commit()
        before = project_input_signature(project)
        updated = project.updated_at

    for _ in range(2):
        response = await client.post(
            f"/api/v1/projects/{identity}/conversation-title", headers=headers
        )
        assert response.status_code == 200, response.text
        assert response.json()["title_status"] == "queued"
    assert len(queue.calls) == 1

    class Chat:
        async def complete(self, schema, **kwargs):
            assert "最有区分度" in kwargs["system"]
            assert "分层加载" in kwargs["user"]
            return schema(
                subject="Workspace",
                focus="两层读取",
                title="Workspace 两层读取",
            )

    _, project_id, job_id = queue.calls[0]
    await generate_project_title({"title_chat": Chat()}, project_id, job_id)
    response = await client.get(f"/api/v1/projects/{identity}", headers=headers)
    assert response.json()["display_title"] == "Workspace 两层读取"
    assert response.json()["title_status"] == "ready"
    async with async_session_factory() as session:
        project = await session.get(Project, uuid.UUID(identity))
        assert project.title == "新建 PPT"
        assert project_input_signature(project) == before
        assert project.updated_at == updated


async def test_changed_material_discards_a_stale_name(naming_client):
    client, queue = naming_client
    identity, headers = await create(client)
    await client.post(f"/api/v1/projects/{identity}/conversation-title", headers=headers)

    class Chat:
        async def complete(self, schema, **kwargs):
            async with async_session_factory() as session:
                project = await session.get(Project, uuid.UUID(identity))
                project.sources[0].sections = [
                    {
                        "text": "Compaction 通过上下文压缩释放模型窗口。",
                        "level": 0,
                        "locator": "第1段",
                    }
                ]
                await session.commit()
            return schema(subject="Workspace", focus="分层加载", title="Workspace 分层加载")

    _, project_id, job_id = queue.calls[0]
    await generate_project_title({"title_chat": Chat()}, project_id, job_id)
    response = await client.get(f"/api/v1/projects/{identity}", headers=headers)
    assert response.json()["title_status"] == "idle"
    assert response.json()["needs_title_generation"] is True
    assert response.json()["display_title"] != "Workspace 分层加载"


async def test_manual_names_and_other_users_cannot_be_renamed(naming_client):
    client, queue = naming_client
    identity, owner = await create(client)
    _, intruder = await create(client)
    response = await client.post(
        f"/api/v1/projects/{identity}/conversation-title", headers=intruder
    )
    assert response.status_code == 404
    await client.patch(
        f"/api/v1/projects/{identity}", headers=owner, json={"title": "团队内部培训"}
    )
    response = await client.post(f"/api/v1/projects/{identity}/conversation-title", headers=owner)
    assert response.json()["display_title"] == "团队内部培训"
    assert queue.calls == []


async def test_model_failure_leaves_a_usable_name_and_never_starts_slide_generation(naming_client):
    client, queue = naming_client
    identity, headers = await create(client)
    await client.post(f"/api/v1/projects/{identity}/conversation-title", headers=headers)

    class Chat:
        async def complete(self, *args, **kwargs):
            raise TimeoutError

    _, project_id, job_id = queue.calls[0]
    await generate_project_title({"title_chat": Chat()}, project_id, job_id)
    response = await client.get(f"/api/v1/projects/{identity}", headers=headers)
    assert response.json()["title_status"] == "failed"
    assert response.json()["display_title"]
    assert response.json()["status"] == "draft"
    assert len(queue.calls) == 1


@pytest.mark.parametrize("error", [LLMUnavailableError, LLMNotConfiguredError, TimeoutError])
async def test_native_naming_uses_available_text_model_when_primary_fails(
    naming_client, monkeypatch, error
):
    from app.modules.projects import naming

    client, queue = naming_client
    identity, headers = await create(client)
    await client.post(f"/api/v1/projects/{identity}/conversation-title", headers=headers)
    models_used = []

    class Chat:
        def __init__(self, use_skill):
            self.use_skill = use_skill

        async def complete(self, schema, **kwargs):
            if not self.use_skill:
                raise error("primary unavailable")
            return schema(subject="Workspace", focus="分层加载", title="Workspace 分层加载")

    def chat(ctx, *, use_skill):
        models_used.append(use_skill)
        return Chat(use_skill)

    monkeypatch.setattr(naming, "_title_chat", chat)
    monkeypatch.setattr(naming, "skill_api_key", lambda: "configured-test-key")
    _, project_id, job_id = queue.calls[0]
    await generate_project_title({}, project_id, job_id)
    response = await client.get(f"/api/v1/projects/{identity}", headers=headers)
    assert models_used == [False, True]
    assert response.json()["title_status"] == "ready"
    assert response.json()["display_title"] == "Workspace 分层加载"
    assert response.json()["status"] == "draft"
    assert len(queue.calls) == 1


async def test_old_failed_names_retry_provider_policy_only_once(naming_client):
    client, queue = naming_client
    identity, headers = await create(client)
    await client.post(f"/api/v1/projects/{identity}/conversation-title", headers=headers)
    async with async_session_factory() as session:
        project = await session.get(Project, uuid.UUID(identity))
        state = {**project.title_state, "status": "failed"}
        state.pop("provider_policy")
        project.title_state = state
        await session.commit()
    response = await client.get(f"/api/v1/projects/{identity}", headers=headers)
    assert response.json()["needs_title_generation"] is True
    await client.post(f"/api/v1/projects/{identity}/conversation-title", headers=headers)

    class Chat:
        async def complete(self, *args, **kwargs):
            raise LLMUnavailableError("both providers unavailable")

    _, project_id, job_id = queue.calls[-1]
    await generate_project_title({"title_chat": Chat()}, project_id, job_id)
    response = await client.get(f"/api/v1/projects/{identity}", headers=headers)
    assert response.json()["title_status"] == "failed"
    assert response.json()["needs_title_generation"] is False
    assert len(queue.calls) == 2
