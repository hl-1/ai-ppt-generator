"""Scoped, version-bound review inputs and durable, bounded contract correction."""

import asyncio
import copy
import json
import uuid
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableLambda
from sqlalchemy import select

from app.infrastructure.database.session import async_session_factory
from app.modules.agents.models import AgentArtifact, AgentRun
from app.modules.agents.multi_tasks import execute_multi_agent_run
from app.modules.agents.react_execution import RoleTools, bound_page_payload
from app.modules.agents.runtime import execution_context
from app.modules.projects.models import Project
from tests.test_fixed_image_delivery import FixedModel, start
from tests.test_image_decks import Images
from tests.test_multi_agents import drain

pytest_plugins = ["tests.test_multi_agents"]


def issue(page_id, *, severity="error"):
    return {
        "issue_id": "finding-" + page_id,
        "severity": severity,
        "owner": "content",
        "page_id": page_id,
        "message": "按原文核对候选说法",
        "evidence": "S1:1",
        "acceptance": "与原文一致",
    }


@pytest.mark.parametrize("reverse", [False, True])
def test_page_binding_ignores_artifact_order_and_excludes_old_findings(reverse):
    refs = [
        {
            "kind": "content_batch_review",
            "producer_run_id": "old",
            "payload": {
                "pages": {"a": {"text": "a1"}, "b": {"text": "b1"}, "outside": {}},
                "issues": [issue("b"), issue("outside")],
            },
        },
        {
            "kind": "content_batch_review",
            "producer_run_id": "new",
            "payload": {"pages": {"b": {"text": "b2"}}, "issues": []},
        },
    ]
    result = bound_page_payload(
        refs[::-1] if reverse else refs, "content_batch_review", {"a": "old", "b": "new"}
    )
    assert result["pages"] == {"a": {"text": "a1"}, "b": {"text": "b2"}}
    assert not result["issues"]
    with pytest.raises(ValueError, match="准确候选版本"):
        bound_page_payload(refs, "content_batch_review", {"b": "missing"})


async def test_scope_correction_keeps_valid_errors_and_survives_capacity_deferral():
    from app.modules.agents.budgets import CapacityDeferred
    from app.modules.agents.contracts import ReviewReport

    role = object.__new__(RoleTools)
    role.run = SimpleNamespace(stage="content_plan_review", input={"page_ids": ["a"]})
    role.root = SimpleNamespace(input={"execution_policy": "fixed-image-v1"})
    role.candidate = {"read_current": True}
    role.coordinator = False
    checkpoints = []

    async def record(kind, data):
        checkpoints.append(copy.deepcopy(role.candidate))

    role.context = SimpleNamespace(emit=record, state={})
    produced = calls = 0

    async def produce():
        nonlocal produced
        produced += 1
        return {"issues": [issue("a"), issue("outside")]}

    class Chat:
        async def complete(self, schema, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise CapacityDeferred()
            return ReviewReport(issues=[])

    chat = Chat()
    with pytest.raises(CapacityDeferred):
        await role.validated_review(chat, {"allowed_page_ids": ["a"]}, produce)
    assert checkpoints[-1]["review_draft"]["repair_attempt"] == 0
    _, result = await role.validated_review(chat, {"allowed_page_ids": ["a"]}, produce)
    assert produced == 1 and calls == 2
    assert not result["acceptable"]
    assert result["issues"][0]["page_id"] == "a"
    assert result["issues"][0]["severity"] == "error"
    assert role.candidate["review_draft"]["initial_payload"]["issues"][1]["page_id"] == "outside"


async def test_cross_review_gets_only_scoped_pages_from_exact_approvals(client, monkeypatch):
    _, _, root_id = await start(client, monkeypatch, pages=5)
    async with async_session_factory() as session:
        row = await session.get(AgentRun, uuid.UUID(root_id))
        pages = copy.deepcopy(row.input["pages"])
        pages[0]["review_with"] = [4]
        row.input = {**row.input, "pages": pages}
        repaired_id, outside_id = pages[3]["id"], pages[1]["id"]
        await session.commit()

    class Model(FixedModel):
        repaired = False
        cross_inputs = []

        def with_structured_output(self, schema, **kwargs):
            normal = super().with_structured_output(schema, **kwargs)

            async def invoke(inputs):
                run = execution_context.get().durable_run
                if schema.__name__ == "ReviewReport":
                    payload = json.loads(inputs.to_messages()[-1].content)
                    if run.stage == "content_plan_review":
                        return {
                            "raw": AIMessage(
                                content=json.dumps(
                                    {"issues": [issue(outside_id, severity="warning")]}
                                )
                            )
                        }
                    if (
                        run.stage == "content_batch_review"
                        and repaired_id in run.input["page_ids"]
                        and not self.repaired
                    ):
                        self.repaired = True
                        return {
                            "raw": AIMessage(content=json.dumps({"issues": [issue(repaired_id)]}))
                        }
                    if run.stage == "dependency_review":
                        self.cross_inputs.append((run.input["approval_runs"], payload))
                result = await normal.ainvoke(inputs)
                if schema.__name__ == "SelectedContentBatch" and run.input.get("feedback"):
                    value = json.loads(result["raw"].content)
                    for page in value["pages"]:
                        page["speaker_notes"] += "已按原文修订。"
                    result["raw"].content = json.dumps(value)
                return result

            return RunnableLambda(invoke)

    model = Model()
    root = await drain(root_id, {"skill_chat_model": model, "skill_image_provider": Images()})
    assert root.status == "completed", root.error
    assert model.cross_inputs
    async with async_session_factory() as session:
        for bindings, payload in model.cross_inputs:
            scope = set(bindings)
            assert set(payload["allowed_page_ids"]) == scope
            assert {p["id"] for p in payload["pages"]} == scope
            for value in payload["inputs"].values():
                assert set(value.get("pages", {})) <= scope
                assert all(i["page_id"] in scope for i in value.get("issues", []))
            review = payload["inputs"]["content_batch_review"]
            assert not review["issues"]
            assert "已按原文修订" in review["pages"][repaired_id]["speaker_notes"]
            for sid, producer in bindings.items():
                approval = await session.get(AgentRun, uuid.UUID(producer))
                assert review["pages"][sid] == approval.result["pages"][sid]


@pytest.mark.parametrize(
    "stage", ["content_plan_review", "content_batch_review", "dependency_review"]
)
@pytest.mark.parametrize("persistent", [False, True])
async def test_outside_page_is_corrected_once_or_stops_without_publishing(
    client, monkeypatch, stage, persistent
):
    _, _, root_id = await start(client, monkeypatch, pages=2)
    if stage == "dependency_review":
        async with async_session_factory() as session:
            row = await session.get(AgentRun, uuid.UUID(root_id))
            pages = copy.deepcopy(row.input["pages"])
            pages[0]["review_with"] = [2]
            row.input = {**row.input, "pages": pages}
            await session.commit()

    class Model(FixedModel):
        requests = []

        def with_structured_output(self, schema, **kwargs):
            normal = super().with_structured_output(schema, **kwargs)

            async def invoke(inputs):
                run = execution_context.get().durable_run
                if schema.__name__ == "ReviewReport" and run.stage == stage:
                    payload = json.loads(inputs.to_messages()[-1].content)
                    self.requests.append(payload)
                    bad = persistent or "rejected_report" not in payload
                    return {
                        "raw": AIMessage(
                            content=json.dumps({"issues": [issue("outside")] if bad else []})
                        )
                    }
                return await normal.ainvoke(inputs)

            return RunnableLambda(invoke)

    model, images = Model(), Images()
    root = await drain(root_id, {"skill_chat_model": model, "skill_image_provider": images})
    assert len(model.requests) == 2
    assert "rejected_report" in model.requests[1]
    async with async_session_factory() as session:
        child = await session.scalar(
            select(AgentRun).where(AgentRun.root_run_id == root.id, AgentRun.stage == stage)
        )
        saved = child.state["react_candidate"]["review_draft"]
        assert saved["repair_attempt"] == 1
        assert saved["initial_payload"]["issues"][0]["page_id"] == "outside"
        if persistent:
            assert root.status == "failed"
            assert child.state["failure"]["code"] == "invalid_output"
            assert child.state["failure"]["reason"] == "review_page_scope"
            assert child.state["failure"]["invalid_page_ids"] == ["outside"]
            assert not images.calls
            assert not await session.scalar(
                select(AgentArtifact.id).where(AgentArtifact.run_id == child.id)
            )
            assert child.attempt == 1
        else:
            assert root.status == "completed", root.error
            assert len(images.calls) == 2
            assert not saved["corrected_payload"]["issues"]


@pytest.mark.parametrize("legacy", [False, True])
async def test_failed_cross_review_resumes_without_regenerating_three_saved_images(
    client, monkeypatch, legacy
):
    from app.modules.agents.orchestrator import finish_root

    headers, base, root_id = await start(client, monkeypatch, pages=5)
    async with async_session_factory() as session:
        row = await session.get(AgentRun, uuid.UUID(root_id))
        pages = copy.deepcopy(row.input["pages"])
        pages[0]["review_with"] = [4]
        row.input = {**row.input, "pages": pages}
        await session.commit()
    images = Images()
    worker = {"skill_chat_model": FixedModel(), "skill_image_provider": images}
    # Let unrelated pages finish while the relation component remains queued.
    for _ in range(30):
        async with async_session_factory() as session:
            ready = list(
                await session.scalars(
                    select(AgentRun).where(
                        (AgentRun.id == uuid.UUID(root_id))
                        | (AgentRun.root_run_id == uuid.UUID(root_id)),
                        AgentRun.status == "queued",
                        AgentRun.stage != "dependency_review",
                    )
                )
            )
        if not ready:
            break
        await asyncio.gather(*(execute_multi_agent_run(worker, str(r.id)) for r in ready))
    assert len(images.calls) == 3
    async with async_session_factory() as session:
        root = await session.get(AgentRun, uuid.UUID(root_id))
        cross = await session.scalar(
            select(AgentRun).where(
                AgentRun.root_run_id == root.id, AgentRun.stage == "dependency_review"
            )
        )
        saved_images = list(
            await session.scalars(
                select(AgentRun).where(AgentRun.root_run_id == root.id, AgentRun.stage == "image")
            )
        )
        assert all(r.status == "completed" for r in saved_images)
        saved_ids = {r.id for r in saved_images}
        cross_id = cross.id
        if legacy:
            cross.status, cross.error = "failed", "审核引用了任务范围以外的页面"
            cross.state = {
                "react_candidate": {"read_current": True},
                "failure": {"code": "internal_error"},
            }
            project = await session.get(Project, root.project_id)
            await finish_root(session, project, root, "failed", cross.error)
            await session.commit()
    if not legacy:

        class Broken(FixedModel):
            def with_structured_output(self, schema, **kwargs):
                if schema.__name__ != "ReviewReport":
                    return super().with_structured_output(schema, **kwargs)

                async def invoke(inputs):
                    return {"raw": AIMessage(content=json.dumps({"issues": [issue("outside")]}))}

                return RunnableLambda(invoke)

        await execute_multi_agent_run({**worker, "skill_chat_model": Broken()}, str(cross_id))
    response = await client.post(
        base + f"/agent-runs/{root_id}/retry",
        headers=headers,
        json={"request_key": "resume-scoped-review"},
    )
    assert response.status_code == 202, response.text
    assert response.json()["id"] == root_id
    done = await drain(root_id, worker)
    assert done.status == "completed", done.error
    assert len(images.calls) == 5
    async with async_session_factory() as session:
        preserved = list(await session.scalars(select(AgentRun).where(AgentRun.id.in_(saved_ids))))
        assert all(r.status == "completed" and r.attempt == 1 for r in preserved)
