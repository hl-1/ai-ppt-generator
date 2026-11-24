import asyncio
import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from redis.exceptions import RedisError

from app.core.config import get_settings
from app.infrastructure.database.session import async_session_factory
from app.modules.outlines.proposal import ProposalDraft, generate_outline_proposal
from app.modules.outlines.tasks import _load_generation_input, generate_outline
from app.modules.projects.models import Project
from tests import test_outlines_api
from tests.test_outlines_api import FakeGenerator, _sign_up

client = test_outlines_api.client
queue = test_outlines_api.queue


@pytest.fixture(autouse=True)
def legacy_outline_preparation(monkeypatch):
    # This module tests proposal admission; v5 preparation is covered separately.
    monkeypatch.setattr(get_settings(), "image_content_pipeline_enabled", False)


class ProposalChat:
    def __init__(self, count=6):
        self.count = count

    async def complete(self, schema, **kwargs):
        assert schema is ProposalDraft
        payload = json.loads(kwargs["user"])
        if self.count == 5:
            assert len(payload["previous_proposal"]["pages"]) == 6
        return schema(
            reason=f"建议 {self.count} 页，覆盖背景、架构与实践。",
            approach="从全景到机制，最后给出实践建议。使用清晰的架构图。",
            pages=[
                {"title": f"主题 {index + 1}", "purpose": "解释架构与职责"}
                for index in range(self.count)
            ],
        )


async def _discussion(client, method="native", mode="auto"):
    headers = await _sign_up(client)
    response = await client.post(
        "/api/v1/projects",
        headers=headers,
        json={
            "title": "Harness 架构",
            "generation_method": method,
            "page_count_mode": mode,
            "page_count": 6,
            "discuss_before_outline": True,
        },
    )
    assert response.status_code == 201
    root = f"/api/v1/projects/{response.json()['id']}"
    await client.post(
        root + "/sources",
        headers=headers,
        json={
            "kind": "text",
            "content": "Harness 管理上下文、工具执行和持久化，面向 Java 开发者。",
        },
    )
    return response.json()["id"], root, headers


@pytest.mark.parametrize("method", ["native", "baoyu-slide-deck", "codex-ppt"])
async def test_discussion_precedes_full_outline(client, queue, method):
    identity, root, headers = await _discussion(client, method)
    assert (await client.get(root + "/outline/proposal", headers=headers)).json() is None
    blocked = await client.post(root + "/outline/generate", headers=headers)
    assert blocked.status_code == 409
    assert queue.calls == []
    request = {"request_key": uuid.uuid4().hex}
    proposed = await client.post(root + "/outline/proposal", headers=headers, json=request)
    assert proposed.status_code == 202
    job = proposed.json()["job_id"]
    repeated = await client.post(root + "/outline/proposal", headers=headers, json=request)
    assert repeated.json()["job_id"] == job
    assert len(queue.calls) == 1
    assert queue.calls[0][0][0] == "generate_outline_proposal"
    assert (await client.get(root + "/outline", headers=headers)).status_code == 404
    await generate_outline_proposal({"proposal_chat": ProposalChat()}, identity, job)
    plan = (await client.get(root + "/outline/proposal", headers=headers)).json()
    assert plan["status"] == "draft"
    assert len(plan["pages"]) == 6
    assert not plan["stale"]
    assert len(queue.calls) == 1
    assert (await client.get(root + "/outline", headers=headers)).status_code == 404

    # User adjusts the brief, with idempotent instruction storage and revision checks.
    adjustment = {
        "request_key": uuid.uuid4().hex,
        "revision": plan["revision"],
        "instruction": "改为5页，合并实践与总结",
    }
    adjusted = (
        await client.post(root + "/outline/proposal", headers=headers, json=adjustment)
    ).json()
    await client.post(root + "/outline/proposal", headers=headers, json=adjustment)
    assert len(queue.calls) == 2
    assert (
        await client.post(
            root + "/outline/proposal/confirm", headers=headers, json={"revision": plan["revision"]}
        )
    ).status_code == 409
    await generate_outline_proposal(
        {"proposal_chat": ProposalChat(5)}, identity, adjusted["job_id"]
    )
    plan = (await client.get(root + "/outline/proposal", headers=headers)).json()
    instructions = (await client.get(root + "/instructions", headers=headers)).json()
    assert len(instructions) == 1
    assert len(queue.calls) == 2
    confirmed = await client.post(
        root + "/outline/proposal/confirm", headers=headers, json={"revision": plan["revision"]}
    )
    assert confirmed.status_code == 202, confirmed.text
    assert len(queue.calls) == 3
    assert queue.calls[-1][0][0] == "generate_outline"
    repeated = await client.post(
        root + "/outline/proposal/confirm", headers=headers, json={"revision": plan["revision"]}
    )
    assert repeated.status_code == 202
    assert repeated.json()["job_id"] == confirmed.json()["job_id"]
    assert len(queue.calls) == 3
    loaded = await _load_generation_input(uuid.UUID(identity), confirmed.json()["job_id"])
    assert loaded[0].page_count == 5
    assert loaded[0].page_count_mode == "fixed"
    assert "用户已确认" in loaded[0].instructions[-1]
    assert "主题 5" in loaded[0].instructions[-1]
    await generate_outline(
        {"outline_generator": FakeGenerator(), "skill_outline_generator": FakeGenerator()},
        identity,
        confirmed.json()["job_id"],
    )
    full = (await client.get(root + "/outline", headers=headers)).json()
    assert full["status"] == "draft"
    assert len(full["pages"]) == 5
    # Confirming the proposal never starts PPT/image generation.
    assert len(queue.calls) == 3


@pytest.mark.parametrize("method", ["native", "baoyu-slide-deck", "codex-ppt"])
async def test_fixed_page_count_generates_outline_without_discussion(client, queue, method):
    _, root, headers = await _discussion(client, method, "fixed")
    assert (await client.get(root + "/outline/proposal", headers=headers)).json() is None
    rejected = await client.post(
        root + "/outline/proposal", headers=headers, json={"request_key": uuid.uuid4().hex}
    )
    assert rejected.status_code == 409
    accepted = await client.post(root + "/outline/generate", headers=headers)
    assert accepted.status_code == 202
    assert len(queue.calls) == 1
    assert queue.calls[0][0][0] == "generate_outline"


@pytest.mark.parametrize("action", ["cancel", "change"])
async def test_cancel_or_changed_input_discards_late_proposal(client, queue, action):
    identity, root, headers = await _discussion(client)
    proposal = (
        await client.post(
            root + "/outline/proposal", headers=headers, json={"request_key": uuid.uuid4().hex}
        )
    ).json()
    started, release = asyncio.Event(), asyncio.Event()

    class DelayedChat(ProposalChat):
        async def complete(self, schema, **kwargs):
            started.set()
            await release.wait()
            return await super().complete(schema, **kwargs)

    task = asyncio.create_task(
        generate_outline_proposal({"proposal_chat": DelayedChat()}, identity, proposal["job_id"])
    )
    await asyncio.wait_for(started.wait(), 5)
    if action == "cancel":
        cancelled = await client.post(root + "/outline/proposal/cancel", headers=headers)
        assert cancelled.json()["status"] == "cancelled"
    else:
        await client.patch(root, headers=headers, json={"audience": "初学者"})
    release.set()
    await task
    result = (await client.get(root + "/outline/proposal", headers=headers)).json()
    assert result["status"] == ("cancelled" if action == "cancel" else "failed")
    assert len(queue.calls) == 1
    assert (await client.get(root + "/outline", headers=headers)).status_code == 404


async def test_failed_proposal_retains_materials_and_can_retry(client, queue, monkeypatch):
    identity, root, headers = await _discussion(client)
    original = queue.enqueue_job

    async def broken(*args, **kwargs):
        raise RedisError("unavailable")

    monkeypatch.setattr(queue, "enqueue_job", broken)
    request = {"request_key": uuid.uuid4().hex, "instruction": "重点介绍上下文管理"}
    failed = await client.post(root + "/outline/proposal", headers=headers, json=request)
    assert failed.status_code == 503
    assert (await client.get(root + "/outline/proposal", headers=headers)).json()[
        "status"
    ] == "failed"
    assert (await client.get(root, headers=headers)).json()["sources"]
    monkeypatch.setattr(queue, "enqueue_job", original)
    retry = await client.post(root + "/outline/proposal", headers=headers, json=request)
    assert retry.status_code == 202
    assert len((await client.get(root + "/instructions", headers=headers)).json()) == 1

    class TimeoutChat:
        async def complete(self, *args, **kwargs):
            raise TimeoutError()

    await generate_outline_proposal(
        {"proposal_chat": TimeoutChat()}, identity, retry.json()["job_id"]
    )
    assert (await client.get(root + "/outline/proposal", headers=headers)).json()[
        "status"
    ] == "failed"
    assert (await client.get(root + "/outline", headers=headers)).status_code == 404


async def test_expired_job_can_retry_after_worker_restart(client, queue):
    identity, root, headers = await _discussion(client)
    await client.post(
        root + "/outline/proposal", headers=headers, json={"request_key": uuid.uuid4().hex}
    )
    async with async_session_factory() as session:
        project = await session.get(Project, uuid.UUID(identity))
        project.outline_proposal = {
            **project.outline_proposal,
            "started_at": (datetime.now(UTC) - timedelta(minutes=3)).isoformat(),
        }
        await session.commit()
    result = (await client.get(root + "/outline/proposal", headers=headers)).json()
    assert result["status"] == "failed"
    assert "中断" in result["error"]
    other = await _sign_up(client)
    assert (await client.get(root + "/outline/proposal", headers=other)).status_code == 404


async def test_agent_entry_respects_proposal_gate_and_concurrent_confirmation(
    client, queue, monkeypatch
):
    monkeypatch.setattr(get_settings(), "agent_runs_enabled", True)
    identity, root, headers = await _discussion(client)
    blocked = await client.post(
        root + "/agent-runs",
        headers=headers,
        json={
            "skill": "outline-planning",
            "request_key": uuid.uuid4().hex,
        },
    )
    assert blocked.status_code == 409
    assert queue.calls == []
    plan = (
        await client.post(
            root + "/outline/proposal", headers=headers, json={"request_key": uuid.uuid4().hex}
        )
    ).json()
    await generate_outline_proposal({"proposal_chat": ProposalChat()}, identity, plan["job_id"])
    results = await asyncio.gather(
        *[
            client.post(
                root + "/outline/proposal/confirm",
                headers=headers,
                json={"revision": plan["revision"]},
            )
            for _ in range(2)
        ]
    )
    assert [result.status_code for result in results] == [202, 202]
    assert results[0].json()["job_id"] == results[1].json()["job_id"]
    assert len(queue.calls) == 2
    assert queue.calls[-1][0][0] == "execute_agent_run"
