"""Durable role workflows on an isolated PostgreSQL DB; all providers are scripted."""

import asyncio
import json
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableLambda
from sqlalchemy import select

from app.api.deps import get_queue
from app.core.config import get_settings
from app.infrastructure.database.session import async_session_factory
from app.infrastructure.llm.errors import LLMTimeoutError, LLMUnavailableError
from app.main import app
from app.modules.agents import budgets
from app.modules.agents.contracts import fingerprint
from app.modules.agents.leases import claim, fenced
from app.modules.agents.models import (
    AgentArtifact,
    AgentCall,
    AgentEvent,
    AgentRun,
)
from app.modules.agents.multi_tasks import execute_multi_agent_run, reconcile_multi_agent_runs
from app.modules.agents.registry import load_agent
from app.modules.agents.runtime import BudgetExhausted, RunCancelled
from app.modules.projects.models import Project
from tests.test_agents import BrokenQueue
from tests.test_image_decks import Images, design_plan
from tests.test_image_decks import project as image_project
from tests.test_slide_ai_edit_api import _project_with_slide, _sign_up


class Model:
    def __init__(
        self, *, repair=False, image_bad_once=False, repair_owner="content", plan_bad_outputs=0
    ):
        self.calls = []
        self.repair = repair
        self.image_bad_once = image_bad_once
        self.repair_owner = repair_owner
        self.review_calls = 0
        self.visual_reviews = 0
        self.plan_bad_outputs = plan_bad_outputs
        self.plan_calls = 0

    def model_copy(self, **kwargs):
        return self

    def with_structured_output(self, schema, **kwargs):
        async def invoke(inputs):
            messages = inputs.to_messages() if hasattr(inputs, "to_messages") else inputs
            self.calls.append((schema.__name__, messages))
            user = messages[-1].content
            if isinstance(user, list):
                user = user[0]["text"]
            payload = json.loads(user)
            name = schema.__name__
            if name == "DeckPlanSummary":
                self.plan_calls += 1
                value = {"goal": "说明项目工作", "audience_summary": "项目团队", "terminology": []}
                if self.plan_calls <= self.plan_bad_outputs:
                    # Reproduce the missing audience and non-string terminology.
                    value = {"goal": "说明项目工作", "terminology": [{"term": "工作区"}] * 4}
            elif name == "EvidenceAssessment":
                value = {"gaps": [], "conflicts": []}
            elif name == "PageContentDraft":
                value = {
                    "blocks": [
                        {"id": "title", "type": "text", "text": "要点页"},
                        {
                            "id": "body",
                            "type": "bullets",
                            "items": [
                                "收集需求和明确验收口径以保持团队的一致理解",
                                "按阶段落实项目负责人并持续记录执行进度",
                                "根据实际检查结果完善交付文档和后续计划",
                            ],
                        },
                    ],
                    "claims": [],
                    "speaker_notes": "解释项目执行顺序和团队职责。",
                    "gaps": [],
                }
            elif name == "DesignLayout":
                value = {
                    "layout_tree": {
                        "type": "column",
                        "id": "root",
                        "children": [
                            {"type": "block", "id": "a", "block_id": "title"},
                            {"type": "block", "id": "b", "block_id": "body"},
                        ],
                    }
                }
            elif name == "ReviewReport":
                self.review_calls += 1
                page_id = next(iter(payload["candidates"]))
                value = {
                    "issues": [
                        {
                            "issue_id": "clarity",
                            "severity": "error",
                    "owner": self.repair_owner,
                            "page_id": page_id,
                            "message": "说明验收范围",
                            "evidence": "缺少范围说明",
                            "acceptance": "补齐验收说明",
                        }
                    ]
                    if self.repair and self.review_calls == 1
                    else []
                }
            elif name == "DeckDesignPlan":
                value = design_plan(payload["pages"]).model_dump()
            elif name == "ImageContentDraft":
                value = {
                    "visible_text": [payload["page"]["title"], "提高效率"],
                    "speaker_notes": "解释依据和后续安排",
                    "gaps": [],
                }
            elif name == "VisualSlidePlan":
                value = {
                    "prompt": "Create a readable slide with ample margins and Chinese typography.",
                    "visible_text": payload["approved_content"]["visible_text"],
                    "speaker_notes": payload["approved_content"]["speaker_notes"],
                }
            elif name == "SlideVisualReview":
                self.visual_reviews += 1
                bad = self.image_bad_once and self.visual_reviews == 1
                value = {
                    "acceptable": not bad,
                    "issues": ["标题裁切"] if bad else [],
                    "repair_instruction": "增加标题边距" if bad else "",
                }
            else:
                raise AssertionError(name)
            return {
                "raw": AIMessage(
                    content=json.dumps(value, ensure_ascii=False),
                    usage_metadata={"input_tokens": 100, "output_tokens": 100, "total_tokens": 200},
                )
            }

        return RunnableLambda(invoke)


@pytest.fixture
async def client(monkeypatch):
    cfg = get_settings()
    for key, value in {
        "agent_runs_enabled": True,
        "multi_agent_enabled": True,
        "llm_api_key": "test",
        "skill_llm_api_key": "test",
        "skill_image_api_key": "test",
    }.items():
        monkeypatch.setattr(cfg, key, value)
    app.dependency_overrides[get_queue] = lambda: BrokenQueue()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client
    app.dependency_overrides.pop(get_queue, None)


async def start_native(client, *, mode="fixed"):
    headers = await _sign_up(client)
    project, slide = await _project_with_slide(client, headers, layout_mode=mode)
    async with async_session_factory() as session:
        row = await session.get(Project, uuid.UUID(project["id"]))
        row.layout_mode = mode
        row.outline.pages = [
            {**page, "key_points": ["执行流程", "验收范围"]} for page in row.outline.pages
        ]
        await session.commit()
    base = f"/api/v1/projects/{project['id']}"
    body = {"skill": "slide-writing", "regenerate_all": True, "request_key": uuid.uuid4().hex}
    response = await client.post(base + "/agent-runs", json=body, headers=headers)
    assert response.status_code == 202, response.text
    return headers, project, slide, base, response.json(), body


async def drain(root_id, worker, limit=70):
    for _ in range(limit):
        async with async_session_factory() as session:
            rows = (
                await session.scalars(
                    select(AgentRun).where(
                        (AgentRun.id == uuid.UUID(root_id))
                        | (AgentRun.root_run_id == uuid.UUID(root_id)),
                        AgentRun.status == "queued",
                    )
                )
            ).all()
        if not rows:
            break
        await asyncio.gather(*(execute_multi_agent_run(worker, str(r.id)) for r in rows))
    async with async_session_factory() as session:
        return await session.get(AgentRun, uuid.UUID(root_id))


async def test_native_roles_repair_artifacts_atomic_publish_and_replay(client):
    headers, project, slide, base, run, body = await start_native(client)
    assert run["execution_mode"] == "multi"
    assert (await client.post(base + "/agent-runs", json=body, headers=headers)).json()[
        "id"
    ] == run["id"]
    await execute_multi_agent_run({}, run["id"])
    model = Model(repair=True)
    done = await drain(run["id"], {"chat_model": model})
    if done.status != "completed":
        async with async_session_factory() as session:
            reports = (
                await session.scalars(
                    select(AgentArtifact)
                    .join(AgentRun, AgentRun.id == AgentArtifact.run_id)
                    .where(AgentRun.root_run_id == done.id, AgentArtifact.kind == "review")
                )
            ).all()
            print("REVIEW_REPORTS", [a.data["payload"] for a in reports])
    assert done.status == "completed", (done.error, done.state, done.result)
    assert done.state["repair_round"] == 1
    assert done.state["usage"]["model_calls"] >= 5
    children = (
        await client.get(base + f"/agent-runs/{run['id']}/children", headers=headers)
    ).json()
    assert {r["agent_role"] for r in children} >= {"coordinator", "content", "design", "reviewer"}
    page_task = next(r for r in children if r["stage"] == "content")
    assert page_task["input"]["page_position"] == 1 and page_task["input"]["page_title"]
    artifacts = (
        await client.get(base + f"/agent-runs/{run['id']}/artifacts", headers=headers)
    ).json()
    assert all(a["data"]["content_hash"] == fingerprint(a["data"]["payload"]) for a in artifacts)
    assert all(a["data"]["artifact_refs"] for a in artifacts if a["kind"] == "design")
    async with async_session_factory() as session:
        from app.modules.decks.models import Slide

        current = await session.get(Slide, slide.id)
        assert current.revision == slide.revision + 1 and current.status == "ready"
        before = current.blocks
    await execute_multi_agent_run({"chat_model": model}, run["id"])
    async with async_session_factory() as session:
        current = await session.get(Slide, slide.id)
        assert current.blocks == before and current.revision == slide.revision + 1
        events = (
            await session.scalars(
                select(AgentEvent)
                .where(AgentEvent.run_id == uuid.UUID(run["id"]))
                .order_by(AgentEvent.seq)
            )
        ).all()
        assert [e.seq for e in events] == list(range(1, len(events) + 1))
    other = await _sign_up(client)
    for path in ["children", "artifacts"]:
        assert (
            await client.get(base + f"/agent-runs/{run['id']}/{path}", headers=other)
        ).status_code == 404
    assert len((await client.get(base + "/agent-runs", headers=headers)).json()) == 1


async def test_revision_conflict_preserves_manual_content(client):
    headers, project, slide, base, run, _ = await start_native(client)
    await execute_multi_agent_run({}, run["id"])
    async with async_session_factory() as session:
        from app.modules.decks.models import Slide

        row = await session.get(Slide, slide.id)
        row.revision += 1
        row.blocks = [{**b, "text": "manual"} if b["type"] == "text" else b for b in row.blocks]
        await session.commit()
    done = await drain(run["id"], {"chat_model": Model()})
    assert done.status == "failed" and "人工修改" in done.error
    async with async_session_factory() as session:
        row = await session.get(Slide, slide.id)
        assert row.blocks[0]["text"] == "manual"


async def test_lease_budget_race_cancel_and_fencing(client):
    headers, project, slide, base, run, _ = await start_native(client)
    await execute_multi_agent_run({}, run["id"])
    async with async_session_factory() as session:
        root = await session.get(AgentRun, uuid.UUID(run["id"]))
        child = await session.scalar(
            select(AgentRun).where(AgentRun.root_run_id == root.id, AgentRun.status == "queued")
        )
        root.state = {**root.state, "limits": {**root.state["limits"], "model_calls": 1}}
        await session.commit()
    a, b = await asyncio.gather(claim(child.id), claim(child.id))
    assert (a is None) != (b is None)
    leased = a or b
    results = await asyncio.gather(
        budgets.reserve(leased, "model", 100),
        budgets.reserve(leased, "model", 100),
        return_exceptions=True,
    )
    assert sum(isinstance(r, BudgetExhausted) for r in results) == 1
    assert (
        await client.post(base + f"/agent-runs/{run['id']}/cancel", headers=headers)
    ).status_code == 200
    async with async_session_factory() as session:
        with pytest.raises(RunCancelled):
            await fenced(session, leased.id, leased.lease_owner, leased.fencing_token)
        remaining = (
            await session.scalars(
                select(AgentRun).where(
                    AgentRun.root_run_id == uuid.UUID(run["id"]),
                    AgentRun.status.not_in(["cancelled", "completed"]),
                )
            )
        ).all()
        assert not remaining


async def test_expired_lease_recovery_does_not_restart_successes(client):
    headers, project, slide, base, run, _ = await start_native(client)
    await execute_multi_agent_run({}, run["id"])
    async with async_session_factory() as session:
        child = await session.scalar(
            select(AgentRun).where(
                AgentRun.root_run_id == uuid.UUID(run["id"]), AgentRun.status == "queued"
            )
        )
    leased = await claim(child.id)
    async with async_session_factory() as session:
        row = await session.get(AgentRun, child.id)
        row.lease_until = datetime.now(UTC) - timedelta(seconds=1)
        await session.commit()
    await reconcile_multi_agent_runs({})
    async with async_session_factory() as session:
        row = await session.get(AgentRun, child.id)
        assert row.status == "queued" and row.attempt == 2
        with pytest.raises(RunCancelled):
            await fenced(session, leased.id, leased.lease_owner, leased.fencing_token)
    done = await drain(run["id"], {"chat_model": Model()})
    assert done.status == "completed", done.error


def test_reviewer_permissions_cannot_expand_through_skills():
    reviewer = load_agent("reviewer")
    from app.modules.agents.skills import load_skill

    assert not reviewer.tools_for(load_skill("slide-design")) - {"validate_slide"}
    assert "generate_slide_image" not in reviewer.tools_for(load_skill("codex-ppt"))


async def test_image_roles_pipeline_and_one_local_repair(client, monkeypatch):
    headers = await _sign_up(client)
    data = await image_project(client, headers, method="baoyu-slide-deck")
    base = data
    response = await client.post(
        base + "/image-deck/generate",
        json={"request_key": "multi-images", "action": "all", "revision": 0},
        headers=headers,
    )
    assert response.status_code == 202, response.text
    run = response.json()
    model = Model(image_bad_once=True)
    images = Images()
    done = await drain(run["id"], {"skill_chat_model": model, "skill_image_provider": images})
    assert done.status == "completed", (done.error, done.state)
    deck = (await client.get(base + "/image-deck", headers=headers)).json()
    assert all(p["status"] == "ready" for p in deck["pages"])
    assert len(images.calls) == len(deck["pages"]) + 1
    assert sum(len(p["versions"]) for p in deck["pages"]) == len(images.calls)
    assert done.state["usage"]["images"] == len(images.calls)


async def test_unknown_image_requires_versioned_decision_before_resend(client):
    headers = await _sign_up(client)
    base = await image_project(client, headers, method="baoyu-slide-deck")
    # Limit the paid-operation simulation to the same one-page sample scope as the UI.
    response = await client.post(
        base + "/image-deck/generate",
        headers=headers,
        json={"request_key": "uncertain", "action": "sample", "revision": 0},
    )
    assert response.status_code == 202, response.text
    run = response.json()

    class Uncertain(Images):
        async def generate(self, prompt, references=None):
            self.calls.append((prompt, references))
            raise TimeoutError("lost response")

    model = Model()
    images = Uncertain()
    done = await drain(run["id"], {"skill_chat_model": model, "skill_image_provider": images})
    assert done.status == "waiting_user"
    assert len(images.calls) == 1
    async with async_session_factory() as session:
        root = await session.get(AgentRun, done.id)
        root.deadline = datetime.now(UTC) - timedelta(seconds=5)
        root.state = {
            **root.state,
            "paused_at": (datetime.now(UTC) - timedelta(seconds=60)).isoformat(),
        }
        await session.commit()
    await reconcile_multi_agent_runs({})
    assert len(images.calls) == 1
    children = (
        await client.get(base + f"/agent-runs/{run['id']}/children", headers=headers)
    ).json()
    child = next(c for c in children if c["status"] == "waiting_user")
    decision = {
        "child_run_id": child["id"],
        "expected_hash": done.input_hash,
        "request_key": "resend-one",
    }
    stale = await client.post(
        base + f"/agent-runs/{run['id']}/decisions",
        headers=headers,
        json={**decision, "expected_hash": "0" * 64},
    )
    assert stale.status_code == 409
    approved = await client.post(
        base + f"/agent-runs/{run['id']}/decisions", headers=headers, json=decision
    )
    assert approved.status_code == 200, approved.text
    assert (
        await asyncio.wait_for(
            client.post(
                base + f"/agent-runs/{run['id']}/decisions", headers=headers, json=decision
            ),
            timeout=5,
        )
    ).status_code == 200
    recovered = await drain(
        run["id"], {"skill_chat_model": model, "skill_image_provider": Images()}
    )
    assert recovered.status == "completed", recovered.error
    assert recovered.state["usage"]["images"] == 2
    async with async_session_factory() as session:
        calls = (
            await session.scalars(
                select(AgentCall).where(AgentCall.root_run_id == done.id, AgentCall.kind == "image")
            )
        ).all()
        assert sorted(c.status for c in calls) == ["completed", "resend_authorized"]


async def test_selective_retry_keeps_completed_plan_and_budget(client):
    headers, project, slide, base, run, _ = await start_native(client)
    model = Model()
    original = model.with_structured_output
    failed = False

    def scripted(schema, **kwargs):
        nonlocal failed
        if schema.__name__ == "PageContentDraft" and not failed:
            failed = True

            async def fail(inputs):
                raise ValueError("invalid provider output")

            return RunnableLambda(fail)
        return original(schema, **kwargs)

    model.with_structured_output = scripted
    first = await drain(run["id"], {"chat_model": model})
    assert first.status == "failed"
    async with async_session_factory() as session:
        children = (
            await session.scalars(select(AgentRun).where(AgentRun.root_run_id == first.id))
        ).all()
        assert any(c.status == "blocked" and c.finish_reason == "upstream_failed" for c in children)
        assert not any(c.status == "pending" for c in children)
        plans = (
            await session.scalars(
                select(AgentArtifact)
                .join(AgentRun, AgentRun.id == AgentArtifact.run_id)
                .where(AgentRun.root_run_id == first.id, AgentArtifact.kind == "deck_plan")
            )
        ).all()
        plan_id = plans[0].id
    used = first.state["usage"]["model_calls"]
    response = await client.post(
        base + f"/agent-runs/{run['id']}/retry",
        headers=headers,
        json={"request_key": "retry-content"},
    )
    assert response.status_code == 202, response.text
    replay = await asyncio.wait_for(
        client.post(
            base + f"/agent-runs/{run['id']}/retry",
            headers=headers,
            json={"request_key": "retry-content"},
        ),
        timeout=5,
    )
    assert replay.status_code == 202 and replay.json()["id"] == response.json()["id"]
    done = await drain(run["id"], {"chat_model": model})
    assert done.status == "completed", done.error
    assert done.state["usage"]["model_calls"] > used
    async with async_session_factory() as session:
        plans = (
            await session.scalars(
                select(AgentArtifact)
                .join(AgentRun, AgentRun.id == AgentArtifact.run_id)
                .where(AgentRun.root_run_id == first.id, AgentArtifact.kind == "deck_plan")
            )
        ).all()
        assert [p.id for p in plans] == [plan_id]


async def test_two_roots_finish_on_three_slot_real_arq_worker(client):
    from arq.connections import RedisSettings, create_pool
    from arq.worker import Worker, func

    from app.modules.agents.outbox import flush

    first = await start_native(client)
    second = await start_native(client)
    pool = await create_pool(RedisSettings.from_dsn(get_settings().redis_url))
    worker = Worker(
        [func(execute_multi_agent_run, timeout=30)],
        redis_pool=pool,
        burst=True,
        poll_delay=0.01,
        handle_signals=False,
        max_jobs=3,
        ctx={"chat_model": Model()},
        log_results=False,
    )
    try:
        await flush(pool)
        await asyncio.wait_for(worker.async_run(), timeout=30)
        async with async_session_factory() as session:
            for item in [first, second]:
                row = await session.get(AgentRun, uuid.UUID(item[4]["id"]))
                assert row.status == "completed", (row.error, row.state)
    finally:
        await worker.close()
        await pool.aclose()


async def test_flex_design_uses_an_independent_context_and_keeps_content_identity(client):
    headers, project, slide, base, run, _ = await start_native(client, mode="flex")
    model = Model()
    done = await drain(run["id"], {"chat_model": model})
    assert done.status == "completed", (done.error, done.result)
    schemas = [name for name, _ in model.calls]
    assert "PageContentDraft" in schemas and "DesignLayout" in schemas and "ReviewReport" in schemas
    for schema, messages in model.calls:
        assert len(messages) == 2
        system = messages[0].content
        if schema == "ReviewReport":
            assert "只读审核" in system
        elif schema == "DesignLayout":
            assert "保留内容块身份和事实" in system
    async with async_session_factory() as session:
        from app.modules.decks.models import Slide

        row = await session.get(Slide, slide.id)
        assert row.layout_mode == "flex" and row.layout_tree
        assert {b["id"].split(str(slide.id) + "-")[-1] for b in row.blocks} == {"title", "body"}


async def test_completed_manifest_rejects_empty_work_without_model_calls(client):
    headers, _, _, base, run, _ = await start_native(client)
    assert (await drain(run["id"], {"chat_model": Model()})).status == "completed"
    response = await client.post(
        base + "/agent-runs",
        headers=headers,
        json={"skill": "slide-writing", "request_key": "nothing-pending"},
    )
    assert response.status_code == 202, response.text
    model = Model()
    done = await drain(response.json()["id"], {"chat_model": model})
    assert done.status == "failed" and "所有页面均已生成" in done.error
    assert not model.calls
    assert not done.state.get("graph_initialized")


@pytest.mark.parametrize("agent_runs", [True, False])
async def test_legacy_routes_cannot_bypass_active_workflow_when_disabled(
    client, monkeypatch, agent_runs
):
    headers, _, slide, base, run, _ = await start_native(client)
    monkeypatch.setattr(get_settings(), "multi_agent_enabled", False)
    monkeypatch.setattr(get_settings(), "agent_runs_enabled", agent_runs)
    for path, body in [
        ("/deck/generate", {"regenerate_all": True}),
        (f"/deck/slides/{slide.id}/retry", {}),
        ("/outline/generate", {}),
    ]:
        response = await client.post(base + path, headers=headers, json=body)
        assert response.status_code == 409, (path, response.text)
    if agent_runs:
        response = await client.post(
            base + "/agent-runs",
            headers=headers,
            json={"skill": "deck-review", "request_key": "conflicting-single"},
        )
        assert response.status_code == 409, response.text
    async with async_session_factory() as session:
        root = await session.get(AgentRun, uuid.UUID(run["id"]))
        assert root.status == "queued"
        assert root.attempt == 1


async def test_research_repair_hands_web_evidence_to_design_and_reviewer(client, monkeypatch):
    from app.infrastructure.providers.travel import TravelProviders
    from app.modules.travel.schemas import TravelSource

    monkeypatch.setattr(get_settings(), "firecrawl_api_key", "test")

    async def search(provider, query):
        provider.data.sources.append(
            TravelSource(
                id="web-source",
                service="firecrawl",
                title="项目验收范围",
                url="https://example.com/acceptance",
                retrieved_at=datetime.now(UTC),
                text="项目验收范围包括需求核对、实施记录和最终交付检查。",
            )
        )

    monkeypatch.setattr(TravelProviders, "search", search)
    _, _, _, _, run, _ = await start_native(client)
    model = Model(repair=True, repair_owner="researcher")
    done = await drain(run["id"], {"chat_model": model})
    assert done.status == "completed", (done.error, done.result)
    assert done.state["repair_round"] == 1
    async with async_session_factory() as session:
        design_id = next(iter(done.state["design"].values()))
        design = await session.get(AgentRun, uuid.UUID(design_id))
        assert design.result["source_entries"][0]["ref"].startswith("R:")
    reviews = [
        json.loads(messages[-1].content)
        for name, messages in model.calls
        if name == "ReviewReport"
    ]
    assert any(s["ref"].startswith("R:") for s in reviews[-1]["sources"])


async def test_multiple_unknown_images_resume_only_after_all_decisions(client):
    headers = await _sign_up(client)
    base = await image_project(client, headers, method="baoyu-slide-deck")
    response = await client.post(
        base + "/image-deck/generate",
        headers=headers,
        json={"request_key": "multiple-uncertain", "action": "all", "revision": 0},
    )
    assert response.status_code == 202, response.text
    run = response.json()

    class Uncertain(Images):
        async def generate(self, prompt, references=None):
            self.calls.append((prompt, references))
            raise TimeoutError("lost response")

    images, model = Uncertain(), Model()
    done = await drain(run["id"], {"skill_chat_model": model, "skill_image_provider": images})
    assert done.status == "waiting_user"
    children = (
        await client.get(base + f"/agent-runs/{run['id']}/children", headers=headers)
    ).json()
    uncertain = [c for c in children if c["status"] == "waiting_user"]
    assert len(uncertain) == 2 and len(images.calls) == 2
    for index, child in enumerate(uncertain):
        decision = await client.post(
            base + f"/agent-runs/{run['id']}/decisions",
            headers=headers,
            json={
                "child_run_id": child["id"],
                "expected_hash": done.input_hash,
                "request_key": f"authorize-{index}",
            },
        )
        assert decision.status_code == 200, decision.text
        if index == 0:
            assert decision.json()["status"] == "waiting_user"
            async with async_session_factory() as session:
                root = await session.get(AgentRun, done.id)
                assert root.state.get("paused_at")
                assert root.deadline == done.deadline
    recovered = await drain(
        run["id"], {"skill_chat_model": model, "skill_image_provider": Images()}
    )
    assert recovered.status == "completed", recovered.error
    assert recovered.state["usage"]["images"] == 7


async def test_failed_branch_keeps_independent_capacity_deferred_task_alive(client):
    from app.modules.agents.orchestrator import advance, node

    _, _, _, _, run, _ = await start_native(client)
    await execute_multi_agent_run({}, run["id"])
    async with async_session_factory() as session:
        root = await session.get(AgentRun, uuid.UUID(run["id"]))
        children = (
            await session.scalars(select(AgentRun).where(AgentRun.root_run_id == root.id))
        ).all()
        plan = next(c for c in children if c.stage == "plan")
        plan.status = "completed"
        content = next(c for c in children if c.stage == "content")
        content.status, content.error = "failed", "模拟独立分支失败"
        deferred = await node(
            session, root, "deferred-evidence", "researcher", "evidence", {}, [plan.id]
        )
        deferred.state = {"not_before": (datetime.now(UTC) + timedelta(seconds=30)).isoformat()}
        await session.commit()
    await advance(uuid.UUID(run["id"]))
    async with async_session_factory() as session:
        root = await session.get(AgentRun, uuid.UUID(run["id"]))
        assert root.status == "waiting_dependencies"
        current = await session.get(AgentRun, deferred.id)
        assert current.status == "pending"
        blocked = (
            await session.scalars(
                select(AgentRun).where(
                    AgentRun.root_run_id == root.id, AgentRun.status == "blocked"
                )
            )
        ).all()
        assert blocked and all(c.finish_reason == "upstream_failed" for c in blocked)


@pytest.mark.parametrize("bad_outputs", [1, 2])
async def test_sample_plan_format_repair_is_bounded_and_blocked_tasks_can_resume(
    client, bad_outputs
):
    headers = await _sign_up(client)
    base = await image_project(client, headers)
    response = await client.post(
        base + "/image-deck/generate",
        json={"request_key": "sample-plan-format", "action": "sample", "revision": 0},
        headers=headers,
    )
    assert response.status_code == 202, response.text
    run = response.json()
    model, images = Model(plan_bad_outputs=bad_outputs), Images()
    worker = {"skill_chat_model": model, "skill_image_provider": images}
    done = await drain(run["id"], worker)
    assert model.plan_calls == 2
    plan_messages = [messages for name, messages in model.calls if name == "DeckPlanSummary"]
    correction = json.loads(plan_messages[1][-1].content)["format_feedback"]
    assert "audience_summary: missing" in correction
    assert "terminology.0: string_type" in correction

    if bad_outputs == 2:
        assert done.status == "failed" and "audience_summary" in done.error
        assert done.state["usage"] == {
            "model_calls": 2, "tool_calls": 0, "tokens": 400, "images": 0
        }
        assert not images.calls
        children = (
            await client.get(base + f"/agent-runs/{run['id']}/children", headers=headers)
        ).json()
        assert {c["status"] for c in children} == {"failed", "blocked"}
        assert all(
            c["finish_reason"] == "upstream_failed" for c in children if c["status"] == "blocked"
        )
        assert sum(p["blocked"] for p in done.state["role_progress"].values()) == len(children) - 1
        model.plan_bad_outputs = 0
        retry = await client.post(
            base + f"/agent-runs/{run['id']}/retry",
            json={"request_key": "retry-sample-plan"},
            headers=headers,
        )
        assert retry.status_code == 202, retry.text
        done = await drain(run["id"], worker)
        assert model.plan_calls == 3

    assert done.status == "completed", (done.error, done.state)
    assert len(images.calls) == 1
    assert done.state["usage"]["images"] == 1
    children = (
        await client.get(base + f"/agent-runs/{run['id']}/children", headers=headers)
    ).json()
    assert all(c["status"] == "completed" for c in children)


@pytest.mark.parametrize(
    "error",
    [
        BudgetExhausted("budget"),
        RunCancelled(),
        LLMTimeoutError("timeout"),
        LLMUnavailableError("unavailable"),
    ],
)
async def test_plan_format_repair_does_not_retry_execution_or_provider_failures(monkeypatch, error):
    from app.modules.agents import multi_tasks

    calls = []

    class Chat:
        async def complete(self, *args, **kwargs):
            calls.append(kwargs)
            raise error

    monkeypatch.setattr(multi_tasks, "chat_for", lambda *args: Chat())
    root = SimpleNamespace(
        skill_name="codex-ppt", instruction="保持要求", input={"title": "项目", "outline_pages": []}
    )
    run = SimpleNamespace(stage="plan", input={})
    with pytest.raises(type(error)):
        await multi_tasks.perform(run, root, [], {})
    assert len(calls) == 1
