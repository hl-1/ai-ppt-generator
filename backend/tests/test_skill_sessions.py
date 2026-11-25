"""Slash Skill choices persist; providers run only after explicit confirmation."""

import uuid

import pytest
from sqlalchemy import select

from app.core.config import get_settings
from app.infrastructure.database.session import async_session_factory
from app.modules.agents.models import AgentEvent, AgentRun
from app.modules.agents.multi_tasks import execute_multi_agent_run
from tests import test_outlines_api
from tests.test_multi_agents import drain
from tests.test_outline_proposal import ProposalChat
from tests.test_outlines_api import FakeGenerator, _sign_up

client = test_outlines_api.client
queue = test_outlines_api.queue


@pytest.fixture(autouse=True)
def preparation_settings(monkeypatch):
    monkeypatch.setattr(get_settings(), "image_content_pipeline_enabled", False)


async def start(client, method="baoyu-slide-deck", instruction="平台建设与团队协作"):
    headers = await _sign_up(client)
    body = {"skill": method, "instruction": instruction, "request_key": uuid.uuid4().hex}
    response = await client.post("/api/v1/skill-sessions", headers=headers, json=body)
    assert response.status_code == 201, response.text
    return headers, response.json(), body


async def answer(client, headers, project, value):
    response = await client.post(
        f"/api/v1/projects/{project['id']}/skill-session/reply",
        headers=headers,
        json={
            "request_key": uuid.uuid4().hex,
            "revision": project["skill_session"]["revision"],
            "value": value,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


async def confirm(client, headers, project):
    return await client.post(
        f"/api/v1/projects/{project['id']}/skill-session/continue",
        headers=headers,
        json={
            "request_key": uuid.uuid4().hex,
            "revision": project["skill_session"]["revision"],
            "value": "confirm",
        },
    )


async def root_run(project):
    async with async_session_factory() as session:
        return await session.scalar(
            select(AgentRun)
            .where(
                AgentRun.project_id == uuid.UUID(project["id"]), AgentRun.parent_run_id.is_(None)
            )
            .order_by(AgentRun.created_at.desc())
        )


@pytest.mark.parametrize("method", ["baoyu-slide-deck", "codex-ppt"])
async def test_choices_survive_refresh_and_do_not_start_generation(client, queue, method):
    headers, project, body = await start(client, method)
    again = await client.post("/api/v1/skill-sessions", headers=headers, json=body)
    assert again.json()["id"] == project["id"]
    assert project["skill_session"]["phase"] == "style"
    assert project["skill_session"]["messages"][0]["content"] == f"/{method} {body['instruction']}"
    assert len(project["sources"]) == 1
    assert (await confirm(client, headers, project)).status_code == 409
    style = "minimal" if method == "baoyu-slide-deck" else "清爽专业风"
    project = await answer(client, headers, project, style)
    stale = project["skill_session"]["revision"]
    project = await answer(client, headers, project, "12页")
    assert project["page_count"] == 12
    assert project["skill_session"]["phase"] == "ready"
    saved = (await client.get(f"/api/v1/projects/{project['id']}", headers=headers)).json()
    assert saved["skill_session"] == project["skill_session"]
    assert queue.calls == []
    assert await root_run(project) is None
    assert (
        await client.post(
            f"/api/v1/projects/{project['id']}/skill-session/reply",
            headers=headers,
            json={"request_key": uuid.uuid4().hex, "revision": stale, "value": "10"},
        )
    ).status_code == 409
    project = await answer(client, headers, project, "edit_pages")
    project = await answer(client, headers, project, "8")
    assert project["page_count"] == 8
    assert queue.calls == []


async def test_missing_material_validation_and_idempotent_answers(client, queue):
    headers, project, _ = await start(client, instruction="")
    assert project["skill_session"]["phase"] == "material"
    project = await answer(client, headers, project, "只分析这个真实材料，不扩写用户原话。")
    assert len(project["sources"]) == 1
    path = f"/api/v1/projects/{project['id']}/skill-session/reply"
    body = {"request_key": uuid.uuid4().hex, "revision": 2, "value": "minimal"}
    first = await client.post(path, headers=headers, json=body)
    repeated = await client.post(path, headers=headers, json=body)
    assert first.json()["skill_session"] == repeated.json()["skill_session"]
    invalid = await client.post(path, headers=headers, json={**body, "value": "corporate"})
    assert invalid.status_code == 409
    invalid = await client.post(
        path,
        headers=headers,
        json={
            "request_key": uuid.uuid4().hex,
            "revision": 3,
            "value": "31",
        },
    )
    assert invalid.status_code == 422
    other = await _sign_up(client)
    assert (await client.post(path, headers=other, json=body)).status_code in {403, 404}
    assert queue.calls == []


async def test_confirm_fixed_count_uses_real_coordinator_and_outline_tool(client, queue):
    headers, project, _ = await start(client)
    project = await answer(client, headers, project, "minimal")
    project = await answer(client, headers, project, "5")
    confirmed = await confirm(client, headers, project)
    assert confirmed.status_code == 200, confirmed.text
    assert (await confirm(client, headers, project)).status_code == 200
    root = await root_run(project)
    assert root.execution_mode == "multi" and root.agent_role == "coordinator"
    assert root.skill_name == "baoyu-slide-deck"
    assert root.input["workflow_phase"] == "outline_draft"
    dispatched = [call for call in queue.calls if call[0][1] == str(root.id)]
    assert len(dispatched) == 1
    assert dispatched[0][0][0] == "execute_multi_agent_run"
    root = await drain(str(root.id), {"skill_outline_generator": FakeGenerator()})
    assert root.status == "completed", root.error
    outline = (
        await client.get(f"/api/v1/projects/{project['id']}/outline", headers=headers)
    ).json()
    assert outline["status"] == "draft" and len(outline["pages"]) == 5
    async with async_session_factory() as session:
        child = await session.scalar(select(AgentRun).where(AgentRun.root_run_id == root.id))
        events = (
            await session.scalars(select(AgentEvent).where(AgentEvent.run_id == child.id))
        ).all()
        assert child.agent_role == "coordinator" and child.status == "completed"
        tools = [(event.kind, event.data.get("tool")) for event in events]
        assert ("tool_started", "generate_outline") in tools
        assert ("tool_completed", "generate_outline") in tools


async def test_auto_page_proposal_stops_for_user_before_outline(client, queue):
    headers, project, _ = await start(client, "codex-ppt")
    project = await answer(client, headers, project, "清爽专业风")
    project = await answer(client, headers, project, "auto")
    assert (await confirm(client, headers, project)).status_code == 200
    root = await root_run(project)
    assert root.input["workflow_phase"] == "outline_proposal"
    root = await drain(str(root.id), {"proposal_chat": ProposalChat()})
    assert root.status == "completed", root.error
    base = f"/api/v1/projects/{project['id']}"
    plan = (await client.get(base + "/outline/proposal", headers=headers)).json()
    assert plan["status"] == "draft" and len(plan["pages"]) == 6
    assert (await client.get(base + "/outline", headers=headers)).status_code == 404
    response = await client.post(
        base + "/outline/proposal/confirm", headers=headers, json={"revision": plan["revision"]}
    )
    assert response.status_code == 202, response.text
    next_root = await root_run(project)
    assert next_root.input["workflow_phase"] == "outline_draft"
    next_root = await drain(str(next_root.id), {"skill_outline_generator": FakeGenerator()})
    assert next_root.status == "completed", next_root.error


async def test_cancel_queued_preparation_prevents_provider_calls(client, queue):
    headers, project, _ = await start(client)
    project = await answer(client, headers, project, "minimal")
    project = await answer(client, headers, project, "5")
    await confirm(client, headers, project)
    root = await root_run(project)
    response = await client.post(
        f"/api/v1/projects/{project['id']}/outline/cancel", headers=headers
    )
    assert response.status_code == 200
    await execute_multi_agent_run({}, str(root.id))
    assert (await root_run(project)).status == "cancelled"
