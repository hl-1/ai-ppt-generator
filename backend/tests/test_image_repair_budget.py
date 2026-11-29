"""Explicit image allowance extensions keep visual repairs bounded and selective."""

import asyncio
import copy
import json
import uuid
from collections import Counter
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableLambda
from sqlalchemy import select

from app.core.config import get_settings
from app.infrastructure.database.session import async_session_factory
from app.modules.agents.models import AgentCall, AgentDecision, AgentEvent, AgentRun
from app.modules.agents.runtime import execution_context
from tests.test_fixed_image_delivery import FixedModel, start
from tests.test_image_decks import Images
from tests.test_multi_agents import drain

pytest_plugins = ["tests.test_multi_agents"]


class RepairCase(SimpleNamespace):
    def __repr__(self):
        return f"RepairCase(root_id={self.root.id})"


@pytest.fixture
async def exhausted(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "firecrawl_api_key", "")
    headers, base, root_id = await start(client, monkeypatch, pages=6)
    async with async_session_factory() as session:
        root = await session.get(AgentRun, uuid.UUID(root_id))
        root.input = {k: v for k, v in root.input.items() if k != "delivery_id"}
        await session.commit()

    attempts = Counter()
    keep_failing = set()

    class RepairImages(Images):
        async def generate(self, prompt, references=None):
            attempts[execution_context.get().durable_run.input["page_id"]] += 1
            return await super().generate(prompt, references)

    class Reviews(FixedModel):
        def with_structured_output(self, schema, **kwargs):
            if schema.__name__ != "SlideVisualReview":
                return super().with_structured_output(schema, **kwargs)

            async def invoke(inputs):
                sid = execution_context.get().durable_run.input["page_id"]
                bad = attempts[sid] == 1 or sid in keep_failing
                return {
                    "raw": AIMessage(
                        content=json.dumps(
                            {
                                "acceptable": not bad,
                                "issues": ["标识符拼写错误"] if bad else [],
                                "repair_instruction": "修正标识符，保留其他内容" if bad else "",
                            }
                        ),
                        usage_metadata={
                            "input_tokens": 100,
                            "output_tokens": 100,
                            "total_tokens": 200,
                        },
                    )
                }

            return RunnableLambda(invoke)

    model, images = Reviews(), RepairImages()
    worker = {"skill_chat_model": model, "skill_image_provider": images}
    root = await drain(root_id, worker)
    assert root.status == "failed", (root.error, root.state)
    assert len(root.state["fixed_failures"]) == 2
    assert (
        len(images.calls) == root.state["usage"]["images"] == root.state["limits"]["images"] == 10
    )
    pages = (await client.get(base + "/image-deck", headers=headers)).json()["pages"]
    return RepairCase(
        headers=headers,
        base=base,
        path=base + f"/agent-runs/{root_id}",
        root=root,
        worker=worker,
        model=model,
        images=images,
        attempts=attempts,
        keep_failing=keep_failing,
        failed=set(root.state["fixed_failures"]),
        ready={p["id"]: p["selected_version"] for p in pages if p["status"] == "ready"},
    )


async def test_explicit_extension_repairs_only_failed_pages_and_replays_once(client, exhausted):
    case = exhausted
    before = copy.deepcopy(case.root.state)
    recovery = (await client.get(case.path + "/recovery", headers=case.headers)).json()
    assert not recovery["eligible"] and recovery["code"] == "quota_exhausted", recovery
    assert recovery["failure"]["repairable_page_ids"] == []
    assert recovery["image_budget"] == {
        "used": 10,
        "limit": 10,
        "required_images": 2,
        "additional_images": 2,
        "page_ids": list(case.root.state["fixed_failures"]),
    }
    async with async_session_factory() as session:
        root = await session.get(AgentRun, case.root.id)
        assert root.state == before  # Discovery never grants allowance or resets usage.
    for amount, status in [(0, 409), (1, 409), (3, 409), (-1, 422)]:
        response = await client.post(
            case.path + "/retry",
            headers=case.headers,
            json={"request_key": f"invalid-{amount}", "additional_images": amount},
        )
        assert response.status_code == status, response.text
    body = {"request_key": "extend-two", "additional_images": 2}
    responses = await asyncio.gather(
        *(client.post(case.path + "/retry", headers=case.headers, json=body) for _ in range(2))
    )
    for response in responses:
        assert response.status_code == 202, response.text
        assert response.json()["limits"]["images"] == 12
        assert response.json()["usage"]["images"] == 10
    original_model_calls = list(case.model.calls)
    root = await drain(str(case.root.id), case.worker)
    assert root.status == "completed", (root.error, root.state)
    assert root.state["usage"]["images"] == len(case.images.calls) == 12
    assert root.state["usage"]["tokens"] >= before["usage"]["tokens"]
    assert case.model.calls == original_model_calls  # No content or design regeneration.
    assert all(case.attempts[sid] == 2 for sid in case.failed)
    pages = (await client.get(case.base + "/image-deck", headers=case.headers)).json()["pages"]
    assert all(p["status"] == "ready" for p in pages)
    assert all(p["selected_version"] == case.ready[p["id"]] for p in pages if p["id"] in case.ready)
    replay = await client.post(case.path + "/retry", headers=case.headers, json=body)
    assert replay.status_code == 202, replay.text
    assert replay.json()["attempt"] == root.attempt
    conflict = await client.post(
        case.path + "/retry", headers=case.headers, json={**body, "additional_images": 1}
    )
    assert conflict.status_code == 409
    async with async_session_factory() as session:
        decisions = list(
            await session.scalars(select(AgentDecision).where(AgentDecision.root_run_id == root.id))
        )
        events = list(
            await session.scalars(
                select(AgentEvent).where(
                    AgentEvent.run_id == root.id, AgentEvent.kind == "image_budget_extended"
                )
            )
        )
    assert len(decisions) == len(events) == 1
    assert decisions[0].decision == {"kind": "retry", "additional_images": 2}
    assert events[0].data["additional_images"] == 2
    assert set(events[0].data["page_ids"]) == case.failed
    assert (
        await client.get(case.base + "/image-deck/export", headers=case.headers)
    ).status_code == 200


async def test_one_page_extension_stops_after_one_failed_redraw(client, exhausted):
    case = exhausted
    first, second = sorted(case.failed)
    case.keep_failing.add(first)
    response = await client.post(
        case.path + "/retry",
        headers=case.headers,
        json={"request_key": "extend-one", "page_id": first, "additional_images": 1},
    )
    assert response.status_code == 202, response.text
    root = await drain(str(case.root.id), case.worker)
    assert root.status == "failed", (root.error, root.state)
    assert root.state["usage"]["images"] == root.state["limits"]["images"] == 11
    assert set(root.state["fixed_failures"]) == {first, second}
    assert case.attempts[first] == 2 and case.attempts[second] == 1
    recovery = (await client.get(case.path + "/recovery", headers=case.headers)).json()
    assert recovery["image_budget"]["additional_images"] == 2
    assert recovery["image_budget"]["required_images"] == 2
    assert not recovery["eligible"]


async def test_extension_uses_existing_remaining_allowance(client, exhausted):
    case = exhausted
    async with async_session_factory() as session:
        root = await session.get(AgentRun, case.root.id)
        root.state = {**root.state, "limits": {**root.state["limits"], "images": 11}}
        await session.commit()
    recovery = (await client.get(case.path + "/recovery", headers=case.headers)).json()
    assert recovery["image_budget"]["additional_images"] == 1
    assert len(recovery["failure"]["repairable_page_ids"]) == 2
    response = await client.post(
        case.path + "/retry",
        headers=case.headers,
        json={"request_key": "remaining-plus-one", "additional_images": 1},
    )
    assert response.status_code == 202, response.text
    root = await drain(str(case.root.id), case.worker)
    assert root.status == "completed" and root.state["limits"]["images"] == 12
    assert len(case.images.calls) == 12


@pytest.mark.parametrize("blocker", ["tokens", "content", "inputs", "delivery", "uncertain"])
async def test_extension_cannot_bypass_other_recovery_gates(client, exhausted, blocker):
    case = exhausted
    async with async_session_factory() as session:
        root = await session.get(AgentRun, case.root.id)
        state = copy.deepcopy(root.state)
        if blocker == "tokens":
            state["usage"]["tokens"] = state["limits"]["tokens"]
        elif blocker == "content":
            state["fixed_failures"][next(iter(case.failed))] = "文案审核未通过"
        elif blocker == "inputs":
            root.input = {**root.input, "signature": "outdated"}
        elif blocker == "delivery":
            root.input = {**root.input, "delivery_id": str(uuid.uuid4())}
        elif blocker == "uncertain":
            call = await session.scalar(
                select(AgentCall).where(AgentCall.root_run_id == root.id, AgentCall.kind == "image")
            )
            call.status = "external_outcome_unknown"
        root.state = state
        await session.commit()
    recovery = (await client.get(case.path + "/recovery", headers=case.headers)).json()
    assert not recovery["eligible"] and recovery["image_budget"] is None, recovery
    response = await client.post(
        case.path + "/retry",
        headers=case.headers,
        json={"request_key": "invalid-extension", "additional_images": 2},
    )
    assert response.status_code == 409, response.text
    async with async_session_factory() as session:
        root = await session.get(AgentRun, case.root.id)
        assert root.state["limits"]["images"] == 10
        assert not await session.scalar(
            select(AgentDecision).where(AgentDecision.root_run_id == root.id)
        )
    assert len(case.images.calls) == 10
