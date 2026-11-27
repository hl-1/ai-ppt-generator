"""Quota contention, conservative unknown usage, and recovery of legacy budgets."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.core.config import get_settings
from app.infrastructure.database.session import async_session_factory
from app.modules.agents import budgets
from app.modules.agents.delivery_policy import limits
from app.modules.agents.models import AgentCall, AgentDelivery, AgentRun
from app.modules.agents.orchestrator import node
from app.modules.agents.runtime import BudgetExhausted
from tests.test_fixed_image_delivery import start

pytest_plugins = ["tests.test_multi_agents"]


async def seed(client, monkeypatch, *, delivery, pages=1):
    headers, base, root_id = await start(client, monkeypatch, pages=pages)
    async with async_session_factory() as session:
        root = await session.get(AgentRun, uuid.UUID(root_id))
        if not delivery:
            root.input = {k: v for k, v in root.input.items() if k != "delivery_id"}
        root.status = "waiting_dependencies"
        root.state = {
            **root.state,
            "limits": {**root.state["limits"], "tokens": 100_000},
        }
        if delivery:
            shared = await session.get(AgentDelivery, uuid.UUID(root.input["delivery_id"]))
            shared.state = {**shared.state, "limits": {**shared.state["limits"], "tokens": 100_000}}
        workers = []
        for i in range(2):
            worker = await node(
                session,
                root,
                f"budget:{i}",
                "content",
                "content_batch",
                {"page_ids": [root.input["pages"][i % pages]["id"]]},
            )
            worker.status = "running"
            worker.lease_owner, worker.fencing_token = f"budget-worker-{i}", 1
            worker.lease_until = datetime.now(UTC) + timedelta(seconds=30)
            workers.append(worker)
        await session.commit()
    return headers, base, root_id, workers


@pytest.mark.parametrize("delivery", [False, True])
async def test_live_reservations_defer_new_call_until_settlement(client, monkeypatch, delivery):
    _, _, root_id, (first, second) = await seed(client, monkeypatch, delivery=delivery)
    call_id = await budgets.reserve(first, "model", 60_000)
    with pytest.raises(budgets.TokenSettlementDeferred):
        await budgets.reserve(second, "model", 50_000)
    async with async_session_factory() as session:
        root = await session.get(AgentRun, uuid.UUID(root_id))
        assert root.status == "waiting_dependencies"
        assert root.state["usage"]["tokens"] == 60_000
        calls = list(
            await session.scalars(select(AgentCall).where(AgentCall.root_run_id == root.id))
        )
        assert len(calls) == 1 and calls[0].status == "reserved"
    await budgets.settle(first, call_id, 10_000)
    second_call = await budgets.reserve(second, "model", 50_000)
    await budgets.settle(second, second_call, 5_000)
    async with async_session_factory() as session:
        root = await session.get(AgentRun, uuid.UUID(root_id))
        assert root.state["usage"]["model_calls"] == 2
        assert root.state["usage"]["tokens"] == root.state["usage"]["actual_tokens"] == 15_000
        assert (
            root.state["usage"]["reserved_tokens"] == root.state["usage"]["uncertain_tokens"] == 0
        )
        assert root.state["limits"]["tokens"] == 100_000
        if delivery:
            shared = await session.get(AgentDelivery, uuid.UUID(root.input["delivery_id"]))
            assert shared.state["usage"]["tokens"] == 15_000


@pytest.mark.parametrize("ended", ["unknown", "lease_expired", "fenced", "completed_without_usage"])
async def test_unknown_or_stale_reservations_never_grant_temporary_quota(
    client, monkeypatch, ended
):
    _, _, root_id, (first, second) = await seed(client, monkeypatch, delivery=False)
    call_id = await budgets.reserve(first, "model", 60_000)
    if ended in {"unknown", "completed_without_usage"}:
        await budgets.settle(
            first, call_id, status="outcome_unknown" if ended == "unknown" else "completed"
        )
    else:
        async with async_session_factory() as session:
            run = await session.get(AgentRun, first.id)
            if ended == "lease_expired":
                run.lease_until = datetime.now(UTC) - timedelta(seconds=1)
            else:
                run.fencing_token += 1
            await session.commit()
    with pytest.raises(BudgetExhausted) as caught:
        await budgets.reserve(second, "model", 50_000)
    assert caught.value.details["code"] == "tokens"
    async with async_session_factory() as session:
        root = await session.get(AgentRun, uuid.UUID(root_id), with_for_update=True)
        await budgets.refresh_token_accounting(session, root, close_stale=True)
        assert root.state["usage"]["tokens"] == 60_000
        assert root.state["usage"]["reserved_tokens"] == 0
        assert root.state["usage"]["uncertain_tokens"] == 60_000


def test_fixed_budget_uses_configured_response_sizes_and_keeps_a_hard_cap(monkeypatch):
    cfg = get_settings()
    initial = limits(11)["tokens"]
    assert initial > 696_000
    assert initial >= cfg.agent_budget_base_tokens + 11 * (
        2 * cfg.skill_review_max_output_tokens + cfg.skill_content_max_output_tokens
    )
    monkeypatch.setattr(cfg, "skill_review_max_output_tokens", 131_072)
    assert limits(11)["tokens"] > initial
    monkeypatch.setattr(cfg, "agent_budget_max_tokens", 700_000)
    assert limits(11)["tokens"] == 700_000
    assert limits(20)["tokens"] == 700_000


@pytest.mark.parametrize("delivery", [False, True])
async def test_legacy_quota_failure_can_resume_without_clearing_consumed_or_unknown_tokens(
    client, monkeypatch, delivery
):
    headers, base, root_id, workers = await seed(client, monkeypatch, delivery=delivery, pages=11)
    async with async_session_factory() as session:
        root = await session.get(AgentRun, uuid.UUID(root_id))
        frozen_workers = [await session.get(AgentRun, w.id) for w in workers]
        review = await node(
            session,
            root,
            "budget:review",
            "reviewer",
            "content_batch_review",
            {"page_ids": [root.input["pages"][0]["id"]]},
        )
        review.status = "budget_exhausted"
        review.state = {"failure": {"code": "tokens", "requested": 82_029}}
        for w in frozen_workers:
            w.status, w.finish_reason = "cancelled", "root_stopped"
        root.status = "failed"
        root.state = {
            **root.state,
            "limits": {**root.state["limits"], "tokens": 696_000},
            "usage": {
                **root.state["usage"],
                "tokens": 639_700,
                "model_calls": 24,
                "reserved_tokens": 214_662,
            },
            "preflight_tasks": {root.input["pages"][0]["id"]: str(review.id)},
            "drafts": {root.input["pages"][i]["id"]: str(w.id) for i, w in enumerate(workers)},
        }
        for status, reserved, actual in [
            ("completed", 0, 425_038),
            ("outcome_unknown", 154_324, None),
            ("reserved", 60_338, None),
        ]:
            session.add(
                AgentCall(
                    root_run_id=root.id,
                    run_id=workers[0].id,
                    kind="model",
                    status=status,
                    reserved_tokens=reserved,
                    actual_tokens=actual,
                    data={"fencing_token": 1, "delivery_id": root.input.get("delivery_id")},
                )
            )
        if delivery:
            shared = await session.get(AgentDelivery, uuid.UUID(root.input["delivery_id"]))
            shared.state = {
                **shared.state,
                "usage": root.state["usage"],
                "limits": root.state["limits"],
            }
        await session.commit()
    path = base + f"/agent-runs/{root_id}"
    recovery = (await client.get(path + "/recovery", headers=headers)).json()
    assert recovery["eligible"] and recovery["action"] == "resume"
    response = await client.post(
        path + "/retry", headers=headers, json={"request_key": "continue-with-correct-budget"}
    )
    assert response.status_code == 202, response.text
    assert response.json()["id"] == root_id
    assert response.json()["usage"]["tokens"] == 639_700
    assert response.json()["usage"]["actual_tokens"] == 425_038
    assert response.json()["usage"]["reserved_tokens"] == 0
    assert response.json()["usage"]["uncertain_tokens"] == 214_662
    assert response.json()["limits"]["tokens"] == limits(11)["tokens"]
    async with async_session_factory() as session:
        root = await session.get(AgentRun, uuid.UUID(root_id))
        calls = list(
            await session.scalars(select(AgentCall).where(AgentCall.root_run_id == root.id))
        )
        assert len(calls) == 3 and not any(c.status == "reserved" for c in calls)
        if delivery:
            shared = await session.get(AgentDelivery, uuid.UUID(root.input["delivery_id"]))
            assert shared.state["usage"]["tokens"] == 639_700
            assert shared.state["limits"]["tokens"] == limits(11)["tokens"]


@pytest.mark.parametrize("delivery", [False, True])
async def test_image_quota_waits_for_live_slots_and_releases_failed_attempts(
    client, monkeypatch, delivery
):
    _, _, root_id, (first, second) = await seed(client, monkeypatch, delivery=delivery)
    async with async_session_factory() as session:
        root = await session.get(AgentRun, uuid.UUID(root_id))
        root.state = {**root.state, "limits": {**root.state["limits"], "images": 1}}
        if delivery:
            shared = await session.get(AgentDelivery, uuid.UUID(root.input["delivery_id"]))
            shared.state = {**shared.state, "limits": {**shared.state["limits"], "images": 1}}
        await session.commit()
    call = await budgets.reserve(first, "image")
    with pytest.raises(budgets.ImageSettlementDeferred):
        await budgets.reserve(second, "image")
    await budgets.settle(first, call, status="failed")
    for _ in range(3):
        call = await budgets.reserve(second, "image")
        await budgets.settle(second, call, status="failed")
    call = await budgets.reserve(second, "image")
    await budgets.settle(second, call)
    with pytest.raises(BudgetExhausted):
        await budgets.reserve(first, "image")
    async with async_session_factory() as session:
        root = await session.get(AgentRun, uuid.UUID(root_id))
        usage = root.state["usage"]
        assert usage["images"] == usage["image_completed"] == 1
        assert usage["image_attempts"] == 5
        assert usage["image_failed"] == 4
        assert usage["image_reserved"] == 0
        if delivery:
            shared = await session.get(AgentDelivery, uuid.UUID(root.input["delivery_id"]))
            assert shared.state["usage"]["images"] == 1
            assert shared.state["usage"]["image_failed"] == 4


async def test_legacy_image_quota_failure_can_resume_into_confirmation(client, monkeypatch):
    headers, base, root_id, (first, second) = await seed(client, monkeypatch, delivery=False)
    async with async_session_factory() as session:
        root = await session.get(AgentRun, uuid.UUID(root_id))
        first = await session.get(AgentRun, first.id)
        second = await session.get(AgentRun, second.id)
        first.stage = second.stage = "image"
        first.status, first.finish_reason = "cancelled", "root_stopped"
        second.status, second.finish_reason = "budget_exhausted", "budget_exhausted"
        root.status = "failed"
        root.state = {
            **root.state,
            "usage": {**root.state["usage"], "images": 16},
            "image": {root.input["pages"][0]["id"]: str(first.id)},
            "reviews": {root.input["pages"][0]["id"]: str(second.id)},
        }
        for status in ["resend_authorized"] * 15 + ["reserved"]:
            session.add(
                AgentCall(
                    root_run_id=root.id,
                    run_id=first.id,
                    kind="image",
                    status=status,
                    reserved_tokens=0,
                    data={"fencing_token": 1},
                )
            )
        await session.commit()
    path = base + f"/agent-runs/{root_id}"
    public = (await client.get(path, headers=headers)).json()
    assert public["usage"]["images"] == 0
    assert public["usage"]["image_uncertain"] == 1
    assert public["usage"]["image_resends"] == 15
    assessment = (await client.get(path + "/recovery", headers=headers)).json()
    assert assessment["eligible"], assessment
    retry = await client.post(
        path + "/retry", headers=headers, json={"request_key": "repair-image-quota"}
    )
    assert retry.status_code == 202, retry.text
    assert retry.json()["status"] == "waiting_user"
    assert retry.json()["pending_image_decisions"] == 1
    async with async_session_factory() as session:
        child = await session.get(AgentRun, first.id)
        assert child.status == "waiting_user"
        calls = list(await session.scalars(select(AgentCall).where(AgentCall.run_id == first.id)))
        assert len(calls) == 16
        assert sum(c.status == "external_outcome_unknown" for c in calls) == 1
