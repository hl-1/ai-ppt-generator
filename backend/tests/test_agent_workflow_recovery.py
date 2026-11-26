"""Real scheduler and recovery API with deterministic text/image providers."""

import copy
import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableLambda
from sqlalchemy import select

from app.core.config import get_settings
from app.infrastructure.database.session import async_session_factory
from app.modules.agents import budgets
from app.modules.agents.models import AgentArtifact, AgentCall, AgentRun
from app.modules.agents.react_capabilities import CAPABILITIES
from app.modules.agents.runtime import BudgetExhausted, execution_context
from app.modules.projects.models import Project
from tests.test_content_pipeline import ContentModel
from tests.test_image_decks import Images, project
from tests.test_multi_agents import drain
from tests.test_slide_ai_edit_api import _sign_up

pytest_plugins = ["tests.test_multi_agents"]


async def test_terminal_timing_stops_workers_and_legacy_clock_uses_terminal_event(
    client, monkeypatch
):
    from app.modules.agents.leases import renew
    from app.modules.agents.orchestrator import finish_root, node
    from app.modules.agents.runtime import RunCancelled

    headers, base, run_id = await start_sample(client, monkeypatch)
    async with async_session_factory() as session:
        root = await session.get(AgentRun, uuid.UUID(run_id))
        child = await node(session, root, "live", "content", "content_batch", {})
        child.status = "running"
        child.lease_owner, child.fencing_token = "test-worker", 1
        child.lease_until = datetime.now(UTC) + timedelta(minutes=1)
        project_row = await session.get(Project, root.project_id)
        await finish_root(session, project_row, root, "failed", "阶段失败")
        await session.commit()
        assert child.status == "cancelled"
        assert child.finish_reason == "root_stopped"
        assert root.state["finished_at"]
        child_id = child.id
        # Simulate a historical root whose updated_at drifted after failure.
        root.state = {k: v for k, v in root.state.items() if k != "finished_at"}
        root.updated_at = datetime.now(UTC) + timedelta(hours=1)
        await session.commit()
    with pytest.raises(RunCancelled):
        await renew(child_id, "test-worker", 1)
    response = await client.get(base + f"/agent-runs/{run_id}", headers=headers)
    body = response.json()
    assert body["finished_at"] < body["updated_at"]
    listed = (await client.get(base + "/agent-runs", headers=headers)).json()
    assert listed[0]["finished_at"] == body["finished_at"]


class ReactModel(ContentModel):
    def __init__(self, *, interrupt=False):
        super().__init__()
        self.interrupt = interrupt
        self.corrected = False

    def bind_tools(self, tools):
        async def invoke(messages):
            context = execution_context.get()
            assert context.skill.instructions in messages[0].content
            stage = context.durable_run.stage
            initial = json.loads(messages[1].content)
            observations = [m for m in messages if m.type == "tool"]
            calls = []

            def call(name, **args):
                calls.append(
                    {"name": name, "args": args, "id": uuid.uuid4().hex, "type": "tool_call"}
                )

            def delegate(stage, key, pages):
                call("delegate_task", stage=stage, task_key=key, page_ids=pages)

            if stage == "react_coordinate":
                tasks = initial["tasks"]
                target = initial["targets"]
                stages = {t["stage"] for t in tasks}
                if not tasks:
                    delegate("content_baseline", "baseline", [])
                    delegate("visual_system", "visual", [])
                    call("submit_result", payload={"action": "wait", "message": "先准备共享基线"})
                elif "content_plan_review" not in stages and not observations:
                    # Reproduce the actual bug: invalid global review, independent batch succeeds.
                    delegate("content_plan_review", "plan-review", target)
                    delegate("content_batch", "batch", target)
                elif "content_plan_review" not in stages:
                    if self.interrupt:
                        self.interrupt = False
                        raise BudgetExhausted(
                            "Token 额度不足：本次需预留 8,000",
                            code="tokens",
                            used=10_000,
                            requested=8_000,
                            limit=12_000,
                        )
                    self.corrected = True
                    delegate("content_plan_review", "plan-review", [])
                    delegate("content_batch_review", "batch-review", target)
                    delegate("approved_content", "approved", target)
                    delegate("visual_plan", "visual-plan", target)
                    delegate("image", "image", target)
                    delegate("review_image", "image-review", target)
                    delegate("review", "delivery", [])
                    call("submit_result", payload={"action": "wait", "message": "等待审核与图片"})
                else:
                    call(
                        "submit_result", payload={"action": "complete", "message": "任务成果已通过"}
                    )
            elif not observations:
                call("read_task_artifact")
                call(CAPABILITIES[stage][1])
                call("submit_result", payload={})
            return AIMessage(
                content="",
                tool_calls=calls,
                usage_metadata={
                    "input_tokens": 100,
                    "output_tokens": 100,
                    "total_tokens": 200,
                },
            )

        return RunnableLambda(invoke)

    def with_structured_output(self, schema, **kwargs):
        if schema.__name__ == "ReviewReport":

            async def review(inputs):
                self.calls.append((schema.__name__, inputs))
                return {
                    "raw": AIMessage(
                        content='{"issues": []}',
                        usage_metadata={
                            "input_tokens": 100,
                            "output_tokens": 100,
                            "total_tokens": 200,
                        },
                    )
                }

            return RunnableLambda(review)
        return super().with_structured_output(schema, **kwargs)


async def start_sample(client, monkeypatch, *, sample_planning="standard", related_count=1):
    monkeypatch.setattr(get_settings(), "agent_react_enabled", True)
    monkeypatch.setattr(get_settings(), "skill_fixed_image_enabled", False)
    monkeypatch.setattr(get_settings(), "image_content_pipeline_enabled", True)
    headers = await _sign_up(client)
    base = await project(client, headers)
    async with async_session_factory() as session:
        row = await session.get(Project, uuid.UUID(base.rsplit("/", 1)[1]))
        row.page_count = 15
        row.outline.pages = [
            {
                **copy.deepcopy(row.outline.pages[i % 5]),
                "id": str(uuid.uuid4()),
                "title": f"验证第 {i + 1} 页",
            }
            for i in range(15)
        ]
        if related_count > 1:
            pages = copy.deepcopy(row.outline.pages)
            pages[1]["review_with"] = list(range(3, related_count + 2))
            row.outline.pages = pages
        await session.commit()
    response = await client.post(
        base + "/image-deck/generate",
        headers=headers,
        json={
            "request_key": "sample",
            "action": "sample",
            "revision": 0,
            "sample_planning": sample_planning,
        },
    )
    assert response.status_code == 202, response.text
    return headers, base, response.json()["id"]


async def test_fifteen_page_sample_corrects_scope_and_finishes_one_image(client, monkeypatch):
    headers, base, run_id = await start_sample(client, monkeypatch)
    model, images = ReactModel(), Images()
    done = await drain(run_id, {"skill_chat_model": model, "skill_image_provider": images})
    assert done.status == "completed", done.error
    assert model.corrected
    assert (
        done.state["limits"]["tokens"]
        == budgets.root_limits(1, react=True, shared_page_count=15)["tokens"]
    )
    assert done.state["limits"]["images"] == 6
    assert len(images.calls) == 1
    deck = (await client.get(base + "/image-deck", headers=headers)).json()
    assert sum(p["status"] == "ready" for p in deck["pages"]) == 1
    children = (await client.get(base + f"/agent-runs/{run_id}/children", headers=headers)).json()
    assert any(c["loaded_skills"] == ["slide-content"] for c in children)
    async with async_session_factory() as session:
        from app.modules.agents.models import AgentEvent

        event = await session.scalar(
            select(AgentEvent).where(
                AgentEvent.run_id.in_([uuid.UUID(c["id"]) for c in children]),
                AgentEvent.kind == "skill_loaded",
            )
        )
        assert event.data["skill"] and event.data["version"] and event.data["content_hash"]


async def test_retry_resumes_same_root_keeps_artifacts_usage_and_pending_child(client, monkeypatch):
    headers, base, run_id = await start_sample(client, monkeypatch)
    model, images = ReactModel(interrupt=True), Images()
    done = await drain(run_id, {"skill_chat_model": model, "skill_image_provider": images})
    assert done.status == "budget_exhausted", done.error
    assert done.state["failure"]["code"] == "tokens"
    assert "轮" not in done.error
    assert not images.calls
    async with async_session_factory() as session:
        artifacts = set(
            (
                await session.scalars(
                    select(AgentArtifact.id)
                    .join(AgentRun, AgentRun.id == AgentArtifact.run_id)
                    .where(AgentRun.root_run_id == done.id)
                )
            ).all()
        )
        batch = await session.scalar(
            select(AgentRun).where(AgentRun.root_run_id == done.id, AgentRun.task_key == "batch")
        )
        assert batch.status == "pending"
        batch_id = batch.id
    assessment = (await client.get(base + f"/agent-runs/{run_id}/recovery", headers=headers)).json()
    assert assessment["eligible"] and assessment["no_images_generated"]
    retry_body = {"request_key": "continue-sample"}
    retry = await client.post(
        base + f"/agent-runs/{run_id}/retry", headers=headers, json=retry_body
    )
    assert retry.status_code == 202, retry.text
    assert retry.json()["id"] == run_id
    assert retry.json()["usage"]["tokens"] >= done.state["usage"]["tokens"]
    assert (
        await client.post(base + f"/agent-runs/{run_id}/retry", headers=headers, json=retry_body)
    ).status_code == 202
    deck = (await client.get(base + "/image-deck", headers=headers)).json()
    assert all(p["status"] != "failed" for p in deck["pages"])
    recovered = await drain(run_id, {"skill_chat_model": model, "skill_image_provider": images})
    assert recovered.status == "completed", recovered.error
    assert recovered.deadline == done.deadline
    assert len(images.calls) == 1
    async with async_session_factory() as session:
        assert artifacts <= set(
            (
                await session.scalars(
                    select(AgentArtifact.id)
                    .join(AgentRun, AgentRun.id == AgentArtifact.run_id)
                    .where(AgentRun.root_run_id == done.id)
                )
            ).all()
        )
        assert (await session.get(AgentRun, batch_id)).status == "completed"


async def test_expired_retry_reuses_root_artifacts_and_excludes_stopped_time(client, monkeypatch):
    headers, base, run_id = await start_sample(client, monkeypatch)
    model, images = ReactModel(interrupt=True), Images()
    done = await drain(run_id, {"skill_chat_model": model, "skill_image_provider": images})
    assert done.status == "budget_exhausted"
    async with async_session_factory() as session:
        root = await session.get(AgentRun, done.id)
        root.deadline = datetime.now(UTC) - timedelta(minutes=1)
        root.state = {
            **root.state,
            "finished_at": (datetime.now(UTC) - timedelta(hours=1)).isoformat(),
        }
        failed = await session.scalar(
            select(AgentRun).where(
                AgentRun.root_run_id == root.id, AgentRun.status == "budget_exhausted"
            )
        )
        failed.status, failed.finish_reason = "cancelled", "root_timeout"
        failed.cancel_requested = True
        await session.commit()
    path = base + f"/agent-runs/{run_id}"
    assessment = (await client.get(path + "/recovery", headers=headers)).json()
    assert assessment["eligible"] and assessment["action"] == "resume"
    retry = await client.post(path + "/retry", headers=headers, json={"request_key": "expired"})
    assert retry.status_code == 202, retry.text
    assert retry.json()["id"] == run_id
    assert retry.json()["attempt"] == 2
    assert retry.json()["finished_at"] is None
    assert retry.json()["paused_seconds"] >= 3600
    recovered = await drain(run_id, {"skill_chat_model": model, "skill_image_provider": images})
    assert recovered.status == "completed", recovered.error
    assert recovered.deadline > done.deadline
    assert recovered.state["usage"]["tokens"] >= done.state["usage"]["tokens"]
    assert len(images.calls) == 1
    listed = (await client.get(base + "/agent-runs", headers=headers)).json()
    assert len([r for r in listed if r["input"].get("image_action") == "sample"]) == 1


async def test_repeated_candidates_stop_even_with_new_task_ids(client, monkeypatch):
    from app.modules.agents.multi_tasks import execute_multi_agent_run
    from app.modules.agents.orchestrator import advance, node

    headers, base, run_id = await start_sample(client, monkeypatch)
    await execute_multi_agent_run({}, run_id)
    for cycle in range(3):
        async with async_session_factory() as session:
            root = await session.get(AgentRun, uuid.UUID(run_id))
            coordinator = await session.get(AgentRun, uuid.UUID(root.state["coordinator_task"]))
            coordinator.status = "completed"
            coordinator.result = {"action": "wait", "message": "重复改写"}
            candidate = await node(
                session,
                root,
                f"draft-{cycle}",
                "content",
                "content_batch",
                {"page_ids": root.state["targets"]},
            )
            candidate.status = "completed"
            candidate.result = {
                "pages": {"p2": {"visible_text": ["同一份内容"]}},
                "key": uuid.uuid4().hex,
            }
            root.state = {**root.state, "drafts": {root.state["targets"][0]: str(candidate.id)}}
            await session.commit()
        await advance(uuid.UUID(run_id))
    async with async_session_factory() as session:
        root = await session.get(AgentRun, uuid.UUID(run_id))
        assert root.status == "failed"
        assert "未取得进展" in root.error
        assert root.state["react_cycle"] == 2
        assert root.state["usage"]["images"] == 0
    assessment = (await client.get(base + f"/agent-runs/{run_id}/recovery", headers=headers)).json()
    assert assessment["code"] == "needs_changes"
    assert assessment["action"] == "none"


async def test_recovery_rejects_input_changes_quota_and_uncertain_images(client, monkeypatch):
    headers, base, run_id = await start_sample(client, monkeypatch)
    done = await drain(
        run_id, {"skill_chat_model": ReactModel(interrupt=True), "skill_image_provider": Images()}
    )
    assert done.status == "budget_exhausted"
    path = base + f"/agent-runs/{run_id}"
    async with async_session_factory() as session:
        root = await session.get(AgentRun, done.id)
        root.deadline = datetime.now(UTC) - timedelta(seconds=1)
        await session.commit()
    assert (await client.get(path + "/recovery", headers=headers)).json()["eligible"]
    async with async_session_factory() as session:
        root = await session.get(AgentRun, done.id)
        root.deadline = datetime.now(UTC) + timedelta(minutes=10)
        project_row = await session.get(Project, root.project_id)
        original = project_row.skill_style
        project_row.skill_style = "changed"
        await session.commit()
    assert (await client.get(path + "/recovery", headers=headers)).json()[
        "code"
    ] == "inputs_changed"
    async with async_session_factory() as session:
        root = await session.get(AgentRun, done.id)
        project_row = await session.get(Project, root.project_id)
        project_row.skill_style = original
        usage = {**root.state["usage"], "tokens": budgets.workflow_limits(root)["tokens"]}
        root.state = {**root.state, "usage": usage}
        await session.commit()
    assert (await client.get(path + "/recovery", headers=headers)).json()[
        "code"
    ] == "quota_exhausted"
    assert (
        await client.post(path + "/retry", headers=headers, json={"request_key": "quota"})
    ).status_code == 409
    async with async_session_factory() as session:
        root = await session.get(AgentRun, done.id)
        session.add(
            AgentCall(
                root_run_id=root.id,
                run_id=root.id,
                kind="image",
                status="external_outcome_unknown",
                reserved_tokens=0,
                data={},
            )
        )
        await session.commit()
    assert (await client.get(path + "/recovery", headers=headers)).json()[
        "code"
    ] == "confirmation_required"
