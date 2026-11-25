"""A sample reaches its image provider without redundant orchestration model calls."""

import uuid

import pytest
from sqlalchemy import select

from app.infrastructure.database.session import async_session_factory
from app.modules.agents.models import AgentEvent, AgentRun
from tests.test_agent_workflow_recovery import ReactModel, start_sample
from tests.test_image_decks import Images
from tests.test_multi_agents import drain

pytest_plugins = ["tests.test_multi_agents"]


class DirectSampleModel(ReactModel):
    def bind_tools(self, tools):
        raise AssertionError("A valid sample must not wait on orchestration model calls")


@pytest.mark.parametrize("related_count", [1, 4])
async def test_sample_queues_only_needed_copy_and_keeps_all_image_gates(
    client, monkeypatch, related_count
):
    headers, base, run_id = await start_sample(
        client, monkeypatch, sample_planning="combined", related_count=related_count
    )
    model = DirectSampleModel()

    class CheckedImages(Images):
        async def generate(self, prompt, references=None):
            async with async_session_factory() as session:
                rows = list(
                    await session.scalars(
                        select(AgentRun).where(AgentRun.root_run_id == uuid.UUID(run_id))
                    )
                )
                approvals = [r for r in rows if r.stage == "content_batch_review"]
                assert approvals and all(
                    r.status == "completed" and r.result["acceptable"] for r in approvals
                )
                cross = [r for r in rows if r.stage == "dependency_review"]
                if related_count > 1:
                    assert len(cross) == 1 and cross[0].result["acceptable"]
                    assert len(cross[0].result["pages"]) == related_count
            return await super().generate(prompt, references)

    images = CheckedImages()
    done = await drain(run_id, {"skill_chat_model": model, "skill_image_provider": images})
    assert done.status == "completed", (done.error, done.state)
    assert done.state["react_cycle"] == 0
    assert len(images.calls) == 1
    assert done.state["usage"]["model_calls"] <= (6 if related_count == 1 else 9)
    children = (await client.get(base + f"/agent-runs/{run_id}/children", headers=headers)).json()
    assert all(c["loaded_skills"] for c in children)
    async with async_session_factory() as session:
        drafted = list(
            await session.scalars(
                select(AgentRun).where(
                    AgentRun.root_run_id == uuid.UUID(run_id), AgentRun.stage == "content_batch"
                )
            )
        )
        assert sum(len(c.input["page_ids"]) for c in drafted) == related_count
        assert all(len(c.input["page_ids"]) <= 3 for c in drafted)
        calls = list(
            await session.scalars(
                select(AgentEvent).where(
                    AgentEvent.run_id.in_([uuid.UUID(c["id"]) for c in children]),
                    AgentEvent.kind == "tool_completed",
                )
            )
        )
        assert any(c.data.get("tool") == "generate_slide_image" for c in calls)
    print(
        f"Sample scope={related_count}, model_calls={done.state['usage']['model_calls']}, "
        "coordination_rounds=0"
    )


@pytest.mark.parametrize("change_input", [False, True])
async def test_new_sample_reuses_preparation_after_interruption(client, monkeypatch, change_input):
    from app.modules.agents import image_workflow, react_scheduler
    from app.modules.agents.runtime import BudgetExhausted
    from app.modules.projects.models import Project

    headers, base, run_id = await start_sample(client, monkeypatch, sample_planning="combined")
    model, images = DirectSampleModel(), Images()

    async def interrupt_before_sending(*args, **kwargs):
        raise BudgetExhausted("模拟生图前的执行时段中断")

    original = react_scheduler.delegate

    async def legacy_hint(run, stage, key, pages, deps, instruction, feedback):
        return await original(
            run,
            stage,
            key,
            pages,
            deps,
            "建立共享事实与统一视觉" if stage == "content_baseline" else instruction,
            feedback,
        )

    with monkeypatch.context() as interrupted:
        interrupted.setattr(image_workflow, "generate_image", interrupt_before_sending)
        interrupted.setattr(react_scheduler, "delegate", legacy_hint)
        stopped = await drain(run_id, {"skill_chat_model": model, "skill_image_provider": images})
    assert stopped.status in {"failed", "budget_exhausted"}
    assert not images.calls
    before = [name for name, _ in model.calls]
    assert before.count("ContentBaseline") == before.count("PreparedContentBatch") == 1
    if change_input:
        async with async_session_factory() as session:
            row = await session.get(Project, uuid.UUID(base.rsplit("/", 1)[1]))
            row.audience = "调整后的目标受众"
            await session.commit()
    deck = (await client.get(base + "/image-deck", headers=headers)).json()
    response = await client.post(
        base + "/image-deck/generate",
        headers=headers,
        json={
            "request_key": "fresh-sample-retry",
            "action": "sample",
            "sample_planning": "combined",
            "revision": deck["revision"],
        },
    )
    assert response.status_code == 202, response.text
    assert response.json()["id"] != run_id
    done = await drain(
        response.json()["id"], {"skill_chat_model": model, "skill_image_provider": images}
    )
    assert done.status == "completed", done.error
    names = [name for name, _ in model.calls]
    expected = 2 if change_input else 1
    assert names.count("ContentBaseline") == names.count("PreparedContentBatch") == expected


async def test_rejected_sample_copy_never_reaches_image_provider(client, monkeypatch):
    _, _, run_id = await start_sample(client, monkeypatch, sample_planning="combined")
    model, images = DirectSampleModel(), Images()
    model.gap, model.persistent = True, True
    done = await drain(run_id, {"skill_chat_model": model, "skill_image_provider": images})
    assert done.status == "failed"
    assert images.calls == []
