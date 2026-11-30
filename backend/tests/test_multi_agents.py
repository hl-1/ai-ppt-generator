"""Durable role workflows on an isolated PostgreSQL DB; all providers are scripted."""

import asyncio
import copy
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
        self,
        *,
        repair=False,
        image_bad_once=False,
        repair_owner="content",
        plan_bad_outputs=0,
        sample_gap_blocking=False,
        content_gap=False,
        content_warning=False,
        persistent_gap=False,
        internal_refs=False,
    ):
        self.calls = []
        self.repair = repair
        self.image_bad_once = image_bad_once
        self.repair_owner = repair_owner
        self.review_calls = 0
        self.visual_reviews = 0
        self.plan_bad_outputs = plan_bad_outputs
        self.plan_calls = 0
        self.sample_gap_blocking = sample_gap_blocking
        self.content_gap = content_gap
        self.content_warning = content_warning
        self.persistent_gap = persistent_gap
        self.internal_refs = internal_refs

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
            elif name == "DeckVisualSystem":
                value = design_plan(payload["deck_outline"]).model_dump(exclude={"slides"})
            elif name == "SlideDirectionBatch":
                value = {"slides": design_plan(payload["pages"]).model_dump()["slides"]}
            elif name == "SampleVisualStyle":
                value = {"visual_system": payload["planned_visual_system"]}
            elif name == "SampleGapAssessment":
                value = {
                    "blocking_gaps": payload["previous_gaps"] if self.sample_gap_blocking else [],
                    "warnings": [] if self.sample_gap_blocking else payload["previous_gaps"],
                }
            elif name == "VisualPromptPlan":
                value = {
                    "prompt": "Create a readable slide with ample margins and Chinese typography."
                }
            elif name == "VisualPagePlan":
                value = {
                    "direction": design_plan([payload["page"]]).model_dump()["slides"][0],
                    "prompt": "Create a readable slide with ample margins and Chinese typography.",
                }
            elif name == "SampleSlidePlan":
                design = design_plan([payload["page"]]).model_dump()
                value = {
                    **{k: design[k] for k in ("core_message", "visual_system", "speaking_style")},
                    "direction": design["slides"][0],
                    "visible_text": [payload["page"]["title"], "提高效率"],
                    "speaker_notes": "解释依据和后续安排",
                    "prompt": "Create a readable slide with ample margins and Chinese typography.",
                    "gaps": [],
                    "conflicts": [],
                }
            elif name == "ImageContentDraft":
                value = {
                    "visible_text": [
                        payload["page"]["title"],
                        "提高效率 [S1:3]" if self.internal_refs else "提高效率",
                    ],
                    "speaker_notes": "解释依据和后续安排 [S1:3]"
                    if self.internal_refs
                    else "解释依据和后续安排",
                    "gaps": ["当前文案声称的指标缺少证据"]
                    if self.content_gap
                    and (self.persistent_gap or not payload["feedback"]["issues"])
                    else [],
                    "warnings": ["未提供官网更新时间；本页只引用已有材料"]
                    if self.content_warning
                    else [],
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
        "agent_react_enabled": False,
        "image_content_pipeline_enabled": False,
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

    assert not reviewer.tools_for(load_skill("slide-design")) - {
        "validate_slide",
        "list_capabilities",
        "load_skill",
        "read_task_artifact",
        "submit_result",
    }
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


@pytest.mark.parametrize("blocking", [False, True])
async def test_evidence_warnings_do_not_redraw_and_real_gaps_repair_content(client, blocking):
    headers = await _sign_up(client)
    base = await image_project(client, headers)
    response = await client.post(
        base + "/image-deck/generate",
        headers=headers,
        json={"request_key": "evidence-routing", "action": "sample", "revision": 0},
    )
    assert response.status_code == 202, response.text
    model, images = Model(content_gap=blocking, content_warning=True), Images()
    done = await drain(
        response.json()["id"], {"skill_chat_model": model, "skill_image_provider": images}
    )
    assert done.status == "completed", done.error
    assert done.state.get("preflight_round", 0) == int(blocking)
    assert len(images.calls) == 1
    async with async_session_factory() as session:
        rows = (
            await session.scalars(select(AgentRun).where(AgentRun.root_run_id == done.id))
        ).all()
        assert not any(r.input.get("local_round") == 1 for r in rows)
        if blocking:
            assert any(r.stage == "content" and r.input.get("round") == 1 for r in rows)
    assert any(i["severity"] == "warning" for i in done.result["review"]["issues"])


async def test_unresolved_source_errors_never_send_an_image_request(client):
    headers = await _sign_up(client)
    base = await image_project(client, headers)
    response = await client.post(
        base + "/image-deck/generate",
        headers=headers,
        json={"request_key": "unresolved-facts", "action": "sample", "revision": 0},
    )
    images = Images()
    done = await drain(
        response.json()["id"],
        {
            "skill_chat_model": Model(content_gap=True, persistent_gap=True),
            "skill_image_provider": images,
        },
    )
    assert done.status == "failed" and "来源校验未通过" in done.error
    assert not images.calls
    assert done.state["usage"]["images"] == 0


async def test_source_review_precedes_images_and_internal_refs_stay_off_canvas(client):
    import re

    headers = await _sign_up(client)
    base = await image_project(client, headers)
    response = await client.post(
        base + "/image-deck/generate",
        headers=headers,
        json={"request_key": "source-gate-before-image", "action": "sample", "revision": 0},
    )
    root_id = uuid.UUID(response.json()["id"])

    class CheckedImages(Images):
        async def generate(self, prompt, references=None):
            async with async_session_factory() as session:
                root = await session.get(AgentRun, root_id)
                preflight = await session.get(AgentRun, uuid.UUID(root.state["preflight_task"]))
            assert preflight.status == "completed"
            assert not any(i["severity"] == "error" for i in preflight.result["issues"])
            assert not re.search(r"S\d+:\d+|R:[0-9a-f]{6,64}", prompt)
            return await super().generate(prompt, references)

    model, images = Model(internal_refs=True), CheckedImages()
    done = await drain(str(root_id), {"skill_chat_model": model, "skill_image_provider": images})
    assert done.status == "completed", done.error
    deck = (await client.get(base + "/image-deck", headers=headers)).json()
    sample = next(p for p in deck["pages"] if p["id"] == deck["sample_id"])
    assert all("S1:3" not in text for text in sample["visible_text"])
    assert "S1:3" not in sample["speaker_notes"]
    assert sample["source_review"]["acceptable"]
    names = [name for name, _ in model.calls]
    assert (
        names.index("ReviewReport")
        < names.index("VisualPagePlan")
        < names.index("SlideVisualReview")
    )
    assert names.count("ReviewReport") == 1


async def test_image_and_text_overlap_on_configured_real_worker(client):
    from arq.connections import RedisSettings, create_pool
    from arq.worker import Worker, func

    from app.modules.agents.outbox import flush
    from app.worker.settings import WorkerSettings

    headers = await _sign_up(client)
    base = await image_project(client, headers, method="baoyu-slide-deck")
    response = await client.post(
        base + "/image-deck/generate",
        headers=headers,
        json={"request_key": "overlap-image-text", "action": "all", "revision": 0},
    )
    assert response.status_code == 202, response.text
    counts = {"text": 0, "image": 0, "max_text": 0, "max_image": 0, "overlap": False}

    async def track(kind, invoke):
        counts[kind] += 1
        counts["max_" + kind] = max(counts["max_" + kind], counts[kind])
        counts["overlap"] |= counts["text"] > 0 and counts["image"] > 0
        try:
            await asyncio.sleep(0.05)
            return await invoke()
        finally:
            counts[kind] -= 1

    class SlowModel(Model):
        def with_structured_output(self, schema, **kwargs):
            runnable = super().with_structured_output(schema, **kwargs)

            async def invoke(inputs):
                return await track("text", lambda: runnable.ainvoke(inputs))

            return RunnableLambda(invoke)

    class SlowImages(Images):
        async def generate(self, prompt, references=None):
            return await track(
                "image", lambda: super(SlowImages, self).generate(prompt, references)
            )

    pool = await create_pool(RedisSettings.from_dsn(get_settings().redis_url))
    worker = Worker(
        [func(execute_multi_agent_run, timeout=30)],
        redis_pool=pool,
        burst=True,
        poll_delay=0.01,
        handle_signals=False,
        max_jobs=WorkerSettings.max_jobs,
        ctx={"skill_chat_model": SlowModel(), "skill_image_provider": SlowImages()},
        log_results=False,
    )
    try:
        await flush(pool)
        await asyncio.wait_for(worker.async_run(), timeout=30)
        async with async_session_factory() as session:
            done = await session.get(AgentRun, uuid.UUID(response.json()["id"]))
        assert done.status == "completed", (done.error, done.state)
        assert counts["overlap"], counts
        cfg = get_settings()
        assert counts["max_text"] <= min(cfg.slide_concurrency, cfg.skill_llm_concurrency)
        assert counts["max_image"] <= cfg.skill_image_concurrency
    finally:
        await worker.close()
        await pool.aclose()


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
        json.loads(messages[-1].content) for name, messages in model.calls if name == "ReviewReport"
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
    assert 1 <= len(uncertain) <= get_settings().skill_image_concurrency
    assert len(images.calls) == len(uncertain)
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
        if index < len(uncertain) - 1:
            assert decision.json()["status"] == "waiting_user"
            async with async_session_factory() as session:
                root = await session.get(AgentRun, done.id)
                assert root.state.get("paused_at")
                assert root.deadline == done.deadline
    recovered = await drain(
        run["id"], {"skill_chat_model": model, "skill_image_provider": Images()}
    )
    assert recovered.status == "completed", recovered.error
    assert recovered.state["usage"]["images"] == 5 + len(uncertain)


async def test_failed_branch_keeps_independent_capacity_deferred_task_alive(client):
    from app.modules.agents.orchestrator import advance, node

    headers, _, _, base, run, _ = await start_native(client)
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
    # This synthetic graph deliberately completes a node without an artifact.
    # Retire it before later reconciler tests scan all unfinished roots.
    cancelled = await client.post(base + f"/agent-runs/{run['id']}/cancel", headers=headers)
    assert cancelled.json()["status"] == "cancelled"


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
    # Existing frozen roots retain the bounded coordinator correction path.
    async with async_session_factory() as session:
        row = await session.get(AgentRun, uuid.UUID(run["id"]))
        row.input = {**row.input, "image_pipeline_version": 1}
        await session.commit()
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
            "model_calls": 2,
            "tool_calls": 0,
            "tokens": 400,
            "images": 0,
            "reserved_tokens": 0,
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
    run = SimpleNamespace(stage="plan", input={}, executor_version="multi-v1")
    with pytest.raises(type(error)):
        await multi_tasks.perform(run, root, [], {})
    assert len(calls) == 1


def test_shared_budget_covers_base_work_and_identifies_reservation_failure(monkeypatch):
    limits = budgets.root_limits(1)
    assert limits["tokens"] == 384_000
    usage = {"model_calls": 7, "tokens": 100_302}
    with pytest.raises(BudgetExhausted, match="100,302.*40,000.*128,000"):
        budgets.check_limits(usage, {**limits, "tokens": 128_000}, "model", 40_000)
    budgets.check_limits(usage, limits, "model", 40_000)
    monkeypatch.setattr(get_settings(), "agent_budget_base_tokens", 512_000)
    assert budgets.root_limits(1)["tokens"] == 640_000
    assert budgets.root_limits(100)["tokens"] == 6_000_000
    with pytest.raises(BudgetExhausted, match="图片次数"):
        budgets.check_limits({"images": 6}, limits, "image", 0)


async def test_standard_sample_plans_only_target_and_reuses_versioned_copy(client):
    headers = await _sign_up(client)
    base = await image_project(client, headers)
    model, images = Model(), Images()
    worker = {"skill_chat_model": model, "skill_image_provider": images}
    response = await client.post(
        base + "/image-deck/generate",
        headers=headers,
        json={"request_key": "target-only-sample", "action": "sample", "revision": 0},
    )
    assert response.status_code == 202, response.text
    done = await drain(response.json()["id"], worker)
    assert done.status == "completed", done.error
    assert not model.plan_calls
    design_input = next(
        messages[-1].content for name, messages in model.calls if name == "DeckVisualSystem"
    )
    assert "pages" not in json.loads(design_input)
    assert len(json.loads(design_input)["deck_outline"]) == 5
    prompt_input = next(
        messages[-1].content for name, messages in model.calls if name == "VisualPagePlan"
    )
    assert set(json.loads(prompt_input)) == {
        "visual_system",
        "core_message",
        "page",
        "deck_outline",
        "approved_visible_text",
        "user_instruction",
    }
    deck = (await client.get(base + "/image-deck", headers=headers)).json()
    sample = next(p for p in deck["pages"] if p["id"] == deck["sample_id"])
    assert sample["speaker_notes"] == "解释依据和后续安排"
    assert all(text in images.calls[0][0] for text in sample["visible_text"])
    model.calls.clear()
    response = await client.post(
        base + "/image-deck/generate",
        headers=headers,
        json={"request_key": "repeat-sample", "action": "sample", "revision": deck["revision"]},
    )
    assert response.status_code == 202, response.text
    repeated = await drain(response.json()["id"], worker)
    assert repeated.status == "completed", repeated.error
    assert {name for name, _ in model.calls} == {"SlideVisualReview", "ReviewReport"}
    async with async_session_factory() as session:
        cached = (
            await session.scalars(
                select(AgentArtifact)
                .join(AgentRun, AgentRun.id == AgentArtifact.run_id)
                .where(
                    AgentRun.root_run_id == repeated.id,
                    AgentArtifact.data["reused_artifact_id"].astext.is_not(None),
                )
            )
        ).all()
        assert {a.kind for a in cached} == {"evidence", "content", "visual_plan"}
        assert all(a.data["artifact_refs"] for a in cached)


async def test_combined_sample_one_planning_call_and_followup_directions(client):
    headers = await _sign_up(client)
    base = await image_project(client, headers)
    model = Model()

    class SampleImages(Images):
        async def generate(self, prompt, references=None):
            assert [name for name, _ in model.calls] == ["SampleSlidePlan", "ReviewReport"]
            return await super().generate(prompt, references)

    images = SampleImages()
    body = {
        "request_key": "combined-sample",
        "action": "sample",
        "revision": 0,
        "sample_planning": "combined",
    }
    response = await client.post(base + "/image-deck/generate", headers=headers, json=body)
    assert response.status_code == 202, response.text
    changed = await client.post(
        base + "/image-deck/generate", headers=headers, json={**body, "sample_planning": "standard"}
    )
    assert changed.status_code == 409
    done = await drain(
        response.json()["id"], {"skill_chat_model": model, "skill_image_provider": images}
    )
    assert done.status == "completed", done.error
    assert done.state["usage"]["model_calls"] == 3  # plan + preflight content audit + visual audit
    deck = (await client.get(base + "/image-deck", headers=headers)).json()
    sample = next(p for p in deck["pages"] if p["id"] == deck["sample_id"])
    assert deck["sample_candidate_version_id"] == sample["selected_version"]
    model.calls.clear()
    response = await client.post(
        base + "/image-deck/generate",
        headers=headers,
        json={
            "request_key": "complete-from-sample",
            "action": "all",
            "revision": deck["revision"],
            "sample_version_id": sample["selected_version"],
        },
    )
    assert response.status_code == 202, response.text
    done = await drain(
        response.json()["id"], {"skill_chat_model": model, "skill_image_provider": Images()}
    )
    assert done.status == "completed", done.error
    names = [name for name, _ in model.calls]
    children = (await client.get(base + f"/agent-runs/{done.id}/children", headers=headers)).json()
    assert not any(c["stage"] == "sample_review" for c in children)
    assert "DeckDesignPlan" not in names
    assert names.count("SampleVisualStyle") == 1
    assert "SlideDirectionBatch" not in names
    planned = [
        json.loads(messages[-1].content)["page"]
        for name, messages in model.calls
        if name == "VisualPagePlan"
    ]
    assert len(planned) == 4
    assert sample["id"] not in {p["id"] for p in planned}
    deck = (await client.get(base + "/image-deck", headers=headers)).json()
    assert all(p["status"] == "ready" for p in deck["pages"])


async def test_budget_retry_adopts_configured_limits_without_regenerating_images(client):
    headers = await _sign_up(client)
    base = await image_project(client, headers)
    response = await client.post(
        base + "/image-deck/generate",
        headers=headers,
        json={
            "request_key": "review-budget",
            "action": "sample",
            "revision": 0,
            "sample_planning": "combined",
        },
    )
    run_id = response.json()["id"]
    model, images = Model(), Images()

    class BudgetAtReview(Model):
        def with_structured_output(self, schema, **kwargs):
            if schema.__name__ == "SlideVisualReview":

                async def fail(inputs):
                    raise BudgetExhausted("Token 审核额度不足")

                return RunnableLambda(fail)
            return super().with_structured_output(schema, **kwargs)

    done = await drain(
        run_id, {"skill_chat_model": BudgetAtReview(), "skill_image_provider": images}
    )
    assert done.status == "budget_exhausted", done.error
    assert len(images.calls) == 1
    deck = (await client.get(base + "/image-deck", headers=headers)).json()
    sample = next(p for p in deck["pages"] if p["id"] == deck["sample_id"])
    blocked = await client.post(
        base + "/image-deck/approve-sample",
        headers=headers,
        json={
            "revision": deck["revision"],
            "version_id": sample.get("selected_version") or sample["versions"][-1]["id"],
        },
    )
    assert blocked.status_code == 409
    async with async_session_factory() as session:
        row = await session.get(AgentRun, done.id)
        row.state = {**row.state, "limits": {**row.state["limits"], "tokens": 128_000}}
        await session.commit()
    retry = await client.post(
        base + f"/agent-runs/{run_id}/retry",
        headers=headers,
        json={"request_key": "review-with-budget"},
    )
    assert retry.status_code == 202, retry.text
    assert retry.json()["limits"]["tokens"] == 384_000
    recovered = await drain(run_id, {"skill_chat_model": model, "skill_image_provider": images})
    assert recovered.status == "completed", recovered.error
    assert recovered.deadline == done.deadline
    assert len(images.calls) == 1
    assert [name for name, _ in model.calls] == ["SlideVisualReview"]


def test_planning_cache_invalidates_source_model_skill_and_sample():
    import copy

    from app.modules.agents.planning_cache import cache_key

    run = SimpleNamespace(
        stage="visual_plan",
        skill={"version": "1"},
        agent_spec={"role": "design"},
        input={"page_id": "p"},
    )
    root = SimpleNamespace(
        instruction="",
        input={
            "image_pipeline_version": 2,
            "pages": [{"id": "p", "title": "标题"}],
            "title": "项目",
            "sources": [{"ref": "S1:1", "content_hash": "v1"}],
            "text_model_config": {"model": "gpt", "reasoning_effort": "xhigh"},
            "bundle": {"hash": "style-v1"},
            "model_config": {"model": "image"},
            "sample_version": "sample1",
        },
    )
    refs = [{"kind": "content", "payload": {"visible_text": ["已定稿"]}}]
    expected = cache_key(run, root, refs)
    for key, value in [
        ("sources", [{"ref": "S1:1", "content_hash": "v2"}]),
        ("text_model_config", {"model": "gpt-v2", "reasoning_effort": "xhigh"}),
        ("sample_version", "sample2"),
        ("bundle", {"hash": "style-v2"}),
    ]:
        changed = copy.deepcopy(root)
        changed.input[key] = value
        assert cache_key(run, changed, refs) != expected
    changed_run = copy.deepcopy(run)
    changed_run.skill["version"] = "2"
    assert cache_key(changed_run, root, refs) != expected
    changed_run.input["feedback"] = ["修复问题"]
    assert cache_key(changed_run, root, refs) is None
    changed_refs = [{"kind": "content", "payload": {"visible_text": ["新文案"]}}]
    assert cache_key(run, root, changed_refs) != expected


def test_internal_source_locators_removed_without_damaging_product_names():
    from app.modules.image_decks.citations import visible_copy, without_internal_refs

    assert visible_copy(["结论 [S1:3][S2:11]", "【S1】", "来源：S1:3", "使用 S3 存储"]) == [
        "结论",
        "使用 S3 存储",
    ]
    assert without_internal_refs("事实 [S1:3, S2:4]；见 R:abcdef123456") == "事实 ；见"
    assert without_internal_refs("来源:S1:3") == ""
    assert without_internal_refs("根据S1:3说明") == "根据说明"
    assert without_internal_refs("结论【S1：3】 [S2 : 4–S2:6]") == "结论"


async def test_tainted_ready_image_is_regenerated_instead_of_recovered(client):
    import copy

    headers = await _sign_up(client)
    base = await image_project(client, headers, "baoyu-slide-deck")
    response = await client.post(
        base + "/image-deck/generate",
        headers=headers,
        json={"request_key": "original-deck", "action": "all", "revision": 0},
    )
    model, images = Model(), Images()
    done = await drain(
        response.json()["id"], {"skill_chat_model": model, "skill_image_provider": images}
    )
    assert done.status == "completed", done.error
    async with async_session_factory() as session:
        project = await session.get(Project, uuid.UUID(base.split("/")[-1]))
        state = copy.deepcopy(project.image_deck)
        first = state["pages"][0]
        first["versions"][0]["visible_text"].append("[S1:3]")
        first_id, old_url = first["id"], first["url"]
        clean_urls = [p["url"] for p in state["pages"][1:]]
        project.image_deck = state
        await session.commit()
    state = (await client.get(base + "/image-deck", headers=headers)).json()
    response = await client.post(
        base + "/image-deck/generate",
        headers=headers,
        json={"request_key": "repair-tainted", "action": "all", "revision": state["revision"]},
    )
    assert response.status_code == 202, response.text
    async with async_session_factory() as session:
        root = await session.get(AgentRun, uuid.UUID(response.json()["id"]))
        assert root.input["targets"] == [first_id]
        assert not root.input["saved_candidates"]
    repaired_images = Images()
    done = await drain(
        response.json()["id"], {"skill_chat_model": model, "skill_image_provider": repaired_images}
    )
    assert done.status == "completed", done.error
    state = (await client.get(base + "/image-deck", headers=headers)).json()
    assert state["repair_page_ids"] == []
    assert len(repaired_images.calls) == 1
    assert state["pages"][0]["url"] != old_url
    assert state["pages"][0]["versions"][0]["url"] == old_url
    assert [p["url"] for p in state["pages"][1:]] == clean_urls


@pytest.mark.parametrize("sample_bad,blocking_gap", [(False, False), (True, False), (False, True)])
async def test_continue_saved_sample_after_cancel_reviews_without_regenerating_it(
    client, sample_bad, blocking_gap
):
    import copy

    headers = await _sign_up(client)
    base = await image_project(client, headers)
    first = await client.post(
        base + "/image-deck/generate",
        headers=headers,
        json={
            "request_key": "saved-sample",
            "action": "sample",
            "revision": 0,
            "sample_planning": "combined",
        },
    )
    first_images = Images()
    done = await drain(
        first.json()["id"], {"skill_chat_model": Model(), "skill_image_provider": first_images}
    )
    assert done.status == "completed", done.error
    project_id = uuid.UUID(base.split("/")[-1])
    # Reproduce the screenshot: a saved image remains visible after a later task was cancelled.
    async with async_session_factory() as session:
        project = await session.get(Project, project_id)
        state = copy.deepcopy(project.image_deck)
        sample = next(p for p in state["pages"] if p["id"] == state["sample_id"])
        sample.update(status="failed", stage="failed", selected_version=None, error="任务已取消")
        sample["versions"][0]["gaps"] = ["未提供本页没有引用的其他章节与官网更新时间"]
        sample_version = sample["versions"][0]["id"]
        sample_url = sample["url"]
        state["sample_approved"] = False
        state["workflow_review"] = {"status": "cancelled"}
        project.image_deck = state
        await session.commit()
    deck = (await client.get(base + "/image-deck", headers=headers)).json()
    assert deck["sample_candidate_version_id"] == sample_version
    stale = await client.post(
        base + "/image-deck/generate",
        headers=headers,
        json={
            "request_key": "wrong-sample",
            "action": "all",
            "revision": deck["revision"],
            "sample_version_id": "wrong-version",
        },
    )
    assert stale.status_code == 409
    response = await client.post(
        base + "/image-deck/generate",
        headers=headers,
        json={
            "request_key": "continue-sample",
            "action": "all",
            "revision": deck["revision"],
            "sample_version_id": sample_version,
        },
    )
    assert response.status_code == 202, response.text
    assert response.json()["input"]["page_count"] == 4
    model, remaining_images = (
        Model(image_bad_once=sample_bad, sample_gap_blocking=blocking_gap),
        Images(),
    )
    done = await drain(
        response.json()["id"],
        {
            "skill_chat_model": model,
            "skill_image_provider": remaining_images,
        },
    )
    deck = (await client.get(base + "/image-deck", headers=headers)).json()
    current = next(p for p in deck["pages"] if p["id"] == deck["sample_id"])
    assert len(current["versions"]) == 1 and current["url"] == sample_url
    if sample_bad or blocking_gap:
        assert done.status == "failed" and "已有样张" in done.error
        assert not remaining_images.calls and not deck["sample_approved"]
    else:
        assert done.status == "completed", done.error
        assert len(remaining_images.calls) == 4
        assert deck["sample_approved"] and all(p["status"] == "ready" for p in deck["pages"])
        assert current["selected_version"] == sample_version
        assert [name for name, _ in model.calls][:3] == [
            "SampleGapAssessment",
            "SlideVisualReview",
            "ReviewReport",
        ]
        assert current["versions"][0]["gaps"] == []
        assert current["versions"][0]["original_gaps"]
        assert current["versions"][0]["gap_assessment"]["warnings"]


async def completed_image_deck(client):
    headers = await _sign_up(client)
    base = await image_project(client, headers)
    worker = {"skill_chat_model": Model(), "skill_image_provider": Images()}
    response = await client.post(
        base + "/image-deck/generate",
        headers=headers,
        json={"request_key": "recovery-sample", "action": "sample", "revision": 0},
    )
    done = await drain(response.json()["id"], worker)
    assert done.status == "completed", done.error
    deck = (await client.get(base + "/image-deck", headers=headers)).json()
    response = await client.post(
        base + "/image-deck/generate",
        headers=headers,
        json={
            "request_key": "recovery-all",
            "action": "all",
            "revision": deck["revision"],
            "sample_version_id": deck["sample_candidate_version_id"],
        },
    )
    done = await drain(response.json()["id"], worker)
    assert done.status == "completed", done.error
    return headers, base, done


@pytest.mark.parametrize(
    "mode", ["clean", "legacy_chain", "sample_erased", "replaced", "checksum", "text", "signature"]
)
async def test_cleaned_images_continue_through_review_without_new_images(client, monkeypatch, mode):
    from app.modules.agents.tasks import execute_agent_run
    from tests.test_image_deck_local_repair import local_only
    from tests.test_local_citation_repair import citation_png

    async def with_citations(self, prompt, references=None):
        self.calls.append((prompt, references))
        return citation_png()

    monkeypatch.setattr(Images, "generate", with_citations)
    headers, base, _ = await completed_image_deck(client)
    project_id = uuid.UUID(base.split("/")[-1])
    async with async_session_factory() as session:
        project = await session.get(Project, project_id)
        state = copy.deepcopy(project.image_deck)
        artifacts = (
            await session.scalars(
                select(AgentArtifact)
                .join(AgentRun, AgentRun.id == AgentArtifact.run_id)
                .where(AgentRun.project_id == project_id, AgentArtifact.kind == "image")
            )
        ).all()
        for artifact in artifacts:
            data = copy.deepcopy(artifact.data)
            original = data["payload"]
            original["prompt"] += " Footer: [S1:3]"
            original["visible_text"].append("[S1:3]")
            data["content_hash"] = fingerprint(original)
            artifact.data = data
            for page in state["pages"]:
                for version in page["versions"]:
                    if version["id"] == original["id"]:
                        version.update(
                            prompt=original["prompt"],
                            visible_text=original["visible_text"],
                            review={"acceptable": False, "issues": ["图片检查尚未完成"]},
                        )
        for page in state["pages"]:
            page.update(status="failed", stage="failed", error="已取消")
        state.update(sample_approved=False, workflow_review={"status": "cancelled"})
        state.pop("approved_sample_version", None)
        project.image_deck = state
        await session.commit()
    # Exercise real local repair and persistence, with all model calls forbidden.
    for attempt in range(2 if mode == "legacy_chain" else 1):
        before = (await client.get(base + "/image-deck", headers=headers)).json()
        with monkeypatch.context() as local:
            local_only(local)
            response = await client.post(
                base + "/image-deck/generate",
                headers=headers,
                json={
                    "request_key": f"cleanup-{attempt}",
                    "action": "repair",
                    "revision": before["revision"],
                },
            )
            assert response.status_code == 202, response.text
            await execute_agent_run({}, response.json()["id"])
        if mode == "legacy_chain" and attempt == 0:
            async with async_session_factory() as session:
                project = await session.get(Project, project_id)
                state = copy.deepcopy(project.image_deck)
                for page in state["pages"]:
                    page["versions"][-1]["repair"]["method"] = "local-citation-removal-v1"
                project.image_deck = state
                await session.commit()
    if mode in {"sample_erased", "replaced"}:
        from tests.test_image_deck_chat_edit import apply, local_edit_only, model
        from tests.test_image_decks import launch
        from tests.test_local_citation_repair import BOX

        before = (await client.get(base + "/image-deck", headers=headers)).json()
        sample = next(
            p
            for p in before["pages"]
            if (p["id"] == before["sample_id"]) == (mode == "sample_erased")
        )
        async with async_session_factory() as session:
            project = await session.get(Project, project_id)
            state = copy.deepcopy(project.image_deck)
            if mode == "sample_erased":
                next(p for p in state["pages"] if p["id"] == sample["id"])["versions"][-1][
                    "repair"
                ]["method"] = "local-citation-removal-v1"
            project.image_deck = state
            await session.commit()
        with monkeypatch.context() as local:
            local_edit_only(local)
            run, _ = await launch(
                client,
                base,
                headers,
                "edit",
                slide_id=sample["id"],
                instruction="删除所选内容",
                selection={
                    "x": BOX[0] / 1280,
                    "y": BOX[1] / 720,
                    "width": (BOX[2] - BOX[0]) / 1280,
                    "height": (BOX[3] - BOX[1]) / 720,
                },
            )
            await execute_agent_run(
                {
                    "skill_chat_model": model(
                        selection=True, replacement="新文字" if mode == "replaced" else None
                    )
                },
                run["id"],
            )
            saved = await apply(client, base, headers, run)
            assert saved.status_code == 200, saved.text
        # Existing single-page edit receipts predate the batch originals mapping.
        async with async_session_factory() as session:
            job = await session.get(AgentRun, uuid.UUID(run["id"]))
            legacy_input = copy.deepcopy(job.input)
            legacy_input.pop("originals", None)
            job.input = legacy_input
            await session.commit()
    if mode not in {"clean", "sample_erased", "replaced"}:
        async with async_session_factory() as session:
            project = await session.get(Project, project_id)
            state = copy.deepcopy(project.image_deck)
            affected = next(p for p in state["pages"] if p["id"] != state["sample_id"])
            if mode == "checksum":
                affected["versions"][-1]["sha256"] = "0" * 64
            elif mode == "text":
                affected["versions"][-1]["visible_text"] = ["unverified changed content"]
            elif mode == "signature":
                job = await session.get(
                    AgentRun, uuid.UUID(affected["local_repair_result"]["run_id"])
                )
                job.input = {**job.input, "signature": "different-inputs"}
            elif mode == "legacy_chain":
                for page in state["pages"]:
                    page.update(
                        status="failed",
                        stage="failed",
                        error="编号已清除，原页面仍需完成图片或来源审核",
                    )
            project.image_deck = state
            await session.commit()
    before = (await client.get(base + "/image-deck", headers=headers)).json()
    assert all(p["status"] == "awaiting_review" and p["error"] is None for p in before["pages"])
    expected = 0 if mode == "signature" else 3 if mode in {"checksum", "text", "replaced"} else 4
    assert before["resume_page_count"] == expected
    assert before["review_page_count"] == (
        0 if mode == "signature" else 4 if mode in {"checksum", "text"} else 5
    )
    assert (await client.get(base + "/image-deck/export", headers=headers)).status_code == 409
    if mode in {"checksum", "text", "signature"}:
        return
    response = await client.post(
        base + "/image-deck/generate",
        headers=headers,
        json={
            "request_key": "review-cleaned",
            "action": "review" if mode in {"sample_erased", "replaced"} else "all",
            "revision": before["revision"],
            "sample_version_id": before["sample_candidate_version_id"],
        },
    )
    assert response.status_code == 202, response.text
    review_only = mode in {"sample_erased", "replaced"}
    assert response.json()["input"]["reuse_page_count"] == (5 if review_only else 4)
    images = Images()
    done = await drain(
        response.json()["id"], {"skill_chat_model": Model(), "skill_image_provider": images}
    )
    assert done.status == "completed", done.error
    assert images.calls == []
    async with async_session_factory() as session:
        events = (
            await session.scalars(
                select(AgentEvent)
                .join(AgentRun, AgentRun.id == AgentEvent.run_id)
                .where(AgentRun.root_run_id == done.id, AgentEvent.kind == "tool_completed")
            )
        ).all()
        reviews = [e.data for e in events if e.data.get("tool") == "review_saved_slide"]
        assert len(reviews) == (5 if review_only else 0)
    after = (await client.get(base + "/image-deck", headers=headers)).json()
    for old, page in zip(before["pages"], after["pages"], strict=True):
        assert page["status"] == "ready"
        assert page["url"] == old["url"]
        assert page["selected_version"] == old["selected_version"]
        assert len(page["versions"]) == len(old["versions"])
        assert page["versions"][-1]["review"]["acceptable"] is True
    if review_only:
        assert after["sample_approved"] is False
        sample = next(p for p in after["pages"] if p["id"] == after["sample_id"])
        response = await client.post(
            base + "/image-deck/approve-sample",
            headers=headers,
            json={"revision": after["revision"], "version_id": sample["selected_version"]},
        )
        assert response.status_code == 200, response.text
    assert (await client.get(base + "/image-deck/export", headers=headers)).status_code == 200


@pytest.mark.parametrize("mode", ["accepted", "source_error", "visual_error", "missing"])
async def test_review_action_preserves_images_even_when_review_fails(client, monkeypatch, mode):
    headers, base, _ = await completed_image_deck(client)
    async with async_session_factory() as session:
        project = await session.get(Project, uuid.UUID(base.split("/")[-1]))
        state = copy.deepcopy(project.image_deck)
        pages = [p for p in state["pages"] if p["id"] != state["sample_id"]]
        for page in pages:
            page.update(status="failed", stage="failed", error="之前的审核未完成")
            page["versions"][-1].update(
                gaps=["历史意见不能直接用作当前失败原因"],
                review={"acceptable": False, "issues": ["历史视觉意见"]},
                source_review={"acceptable": False, "issues": []},
            )
        if mode == "missing":
            pages[-1].pop("url", None)
            pages[-1]["versions"] = []
        state["workflow_review"] = {"status": "cancelled"}
        project.image_deck = state
        await session.commit()
    before = (await client.get(base + "/image-deck", headers=headers)).json()
    # Review needs text/image understanding credentials, never image-generation credentials.
    monkeypatch.setattr(get_settings(), "skill_image_api_key", "")
    response = await client.post(
        base + "/image-deck/generate",
        headers=headers,
        json={
            "request_key": "review-only",
            "action": "review",
            "review_all": True,
            "revision": before["revision"],
        },
    )
    assert response.status_code == 202, response.text
    target_count = 4 if mode == "missing" else 5
    assert response.json()["input"]["page_count"] == target_count
    images = Images()
    model = Model(repair=mode == "source_error", image_bad_once=mode == "visual_error")
    done = await drain(
        response.json()["id"], {"skill_chat_model": model, "skill_image_provider": images}
    )
    assert done.status == ("failed" if mode.endswith("error") else "completed"), done.error
    assert images.calls == []
    async with async_session_factory() as session:
        events = (
            await session.scalars(
                select(AgentEvent)
                .join(AgentRun, AgentRun.id == AgentEvent.run_id)
                .where(AgentRun.root_run_id == done.id, AgentEvent.kind == "tool_completed")
            )
        ).all()
        reviews = [e.data for e in events if e.data.get("tool") == "review_saved_slide"]
        assert len(reviews) == target_count
        children = (
            await session.scalars(select(AgentRun).where(AgentRun.root_run_id == done.id))
        ).all()
        assert len(children) == target_count + (1 if mode == "visual_error" else 0)
        assert all(
            child.stage in {"saved_review", "auto_text_repair"} and child.status == "completed"
            for child in children
        )
    source_checks = []
    for name, messages in model.calls:
        content = messages[-1].content
        payload = json.loads(content[0]["text"] if isinstance(content, list) else content)
        if name == "ReviewReport":
            source_checks.append(payload)
            assert all(
                set(c) <= {"visible_text", "speaker_notes"} for c in payload["candidates"].values()
            )
        elif name == "SlideVisualReview":
            assert payload["design_prompt"] == ""
    assert len(source_checks) == target_count
    after = (await client.get(base + "/image-deck", headers=headers)).json()
    for old, page in zip(before["pages"], after["pages"], strict=True):
        assert page.get("url") == old.get("url")
        assert page.get("selected_version") == old.get("selected_version")
        assert page.get("visible_text") == old.get("visible_text")
        assert len(page["versions"]) == len(old["versions"])
    if mode.endswith("error"):
        assert "复核结果：4 页通过" in done.error
        assert "审核不通过" in done.error
        assert sum(p["status"] == "ready" for p in after["pages"]) == 4
        failed = [p for p in after["pages"] if p["status"] == "failed"]
        assert len(failed) == 1
        assert failed[0]["error"] == "本页有待处理的审核意见"
        if mode == "source_error":
            assert failed[0]["source_review"]["issues"][0]["message"] == "说明验收范围"
        assert (await client.get(base + "/image-deck/export", headers=headers)).status_code == 409
    elif mode == "missing":
        assert (await client.get(base + "/image-deck/export", headers=headers)).status_code == 409
    else:
        assert all(p["status"] == "ready" for p in after["pages"])
        assert (await client.get(base + "/image-deck/export", headers=headers)).status_code == 200


async def test_review_execution_failure_is_separate_from_rejection_and_old_opinions(
    client, monkeypatch
):
    from app.modules.image_decks import review_tools

    headers, base, _ = await completed_image_deck(client)
    async with async_session_factory() as session:
        project = await session.get(Project, uuid.UUID(base.split("/")[-1]))
        state = copy.deepcopy(project.image_deck)
        failed_id = state["pages"][0]["id"]
        state["pages"][0]["versions"][-1]["review"] = {
            "acceptable": False,
            "issues": ["旧意见：缺少官网更新时间"],
        }
        project.image_deck = state
        await session.commit()
    original_review = review_tools.review_candidates

    async def check(chat, candidates, *args, **kwargs):
        if failed_id in candidates:
            raise ValueError("模型未返回有效内容，请重试")
        return await original_review(chat, candidates, *args, **kwargs)

    monkeypatch.setattr(review_tools, "review_candidates", check)
    before = (await client.get(base + "/image-deck", headers=headers)).json()
    response = await client.post(
        base + "/image-deck/generate",
        headers=headers,
        json={
            "request_key": "mixed-review",
            "action": "review",
            "review_all": True,
            "revision": before["revision"],
        },
    )
    assert response.status_code == 202, response.text
    done = await drain(response.json()["id"], {"skill_chat_model": Model(image_bad_once=True)})
    assert done.status == "failed"
    assert done.result["attempted"] == 5
    assert done.result["reviewed"] == 4
    assert done.result["passed"] == 3
    assert done.result["rejected"] == 1
    assert len(done.result["execution_failures"]) == 1
    assert "审核不通过" in done.error and "执行失败，请重试" in done.error
    after = (await client.get(base + "/image-deck", headers=headers)).json()
    failed = next(p for p in after["pages"] if p["id"] == failed_id)
    assert failed["status"] == "awaiting_review" and failed["error"] is None
    assert failed["review_attempt"]["status"] == "error"
    assert failed["review_attempt"]["error"] == "模型未返回有效内容，请重试"
    assert failed["versions"][-1]["review"]["issues"] == ["旧意见：缺少官网更新时间"]
    assert after["review_page_count"] == 2 and after["review_all_page_count"] == 5
    # Old failed runs without the new checkpoint get the same honest projection.
    async with async_session_factory() as session:
        project = await session.get(Project, uuid.UUID(base.split("/")[-1]))
        state = copy.deepcopy(project.image_deck)
        next(p for p in state["pages"] if p["id"] == failed_id).pop("review_attempt")
        project.image_deck = state
        await session.commit()
    legacy = (await client.get(base + "/image-deck", headers=headers)).json()
    assert (
        next(p for p in legacy["pages"] if p["id"] == failed_id)["review_attempt"]
        == failed["review_attempt"]
    )


async def test_default_review_only_retries_pending_pages_and_full_review_is_explicit(client):
    headers, base, _ = await completed_image_deck(client)
    async with async_session_factory() as session:
        project = await session.get(Project, uuid.UUID(base.split("/")[-1]))
        state = copy.deepcopy(project.image_deck)
        state["pages"][0].update(status="awaiting_review", stage="awaiting_review")
        pending_id = state["pages"][0]["id"]
        project.image_deck = state
        await session.commit()
    before = (await client.get(base + "/image-deck", headers=headers)).json()
    assert before["review_page_count"] == 1 and before["review_all_page_count"] == 5
    response = await client.post(
        base + "/image-deck/generate",
        headers=headers,
        json={"request_key": "review-pending", "action": "review", "revision": before["revision"]},
    )
    assert response.status_code == 202, response.text
    assert response.json()["input"]["page_count"] == 1
    async with async_session_factory() as session:
        job = await session.get(AgentRun, uuid.UUID(response.json()["id"]))
        assert job.input["targets"] == [pending_id]
    done = await drain(response.json()["id"], {"skill_chat_model": Model()})
    assert done.status == "completed", done.error
    after = (await client.get(base + "/image-deck", headers=headers)).json()
    assert after["review_page_count"] == 0 and after["review_all_page_count"] == 5
    body = {"request_key": "full-review", "action": "review", "revision": after["revision"]}
    assert (
        await client.post(base + "/image-deck/generate", headers=headers, json=body)
    ).status_code == 409
    response = await client.post(
        base + "/image-deck/generate", headers=headers, json={**body, "review_all": True}
    )
    assert response.status_code == 202, response.text
    assert response.json()["input"]["page_count"] == 5
    assert (
        await client.post(base + "/image-deck/generate", headers=headers, json=body)
    ).status_code == 409
    done = await drain(response.json()["id"], {"skill_chat_model": Model()})
    assert done.status == "completed", done.error


async def test_saved_review_tool_rejects_other_versions_and_roles_before_model_calls():
    from app.modules.image_decks.review_tools import build_saved_review_tool

    spec = load_agent("reviewer")
    run = SimpleNamespace(
        agent_role="reviewer",
        stage="review_image",
        agent_spec=spec.model_dump(mode="json"),
        skill=spec.skills["deck-review"].model_dump(mode="json"),
        input={"page_id": "one"},
    )
    image = {
        "id": "saved-version",
        "url": "/api/v1/media/media/saved.png",
        "sha256": "sha",
        "prompt": "saved prompt",
        "visible_text": ["saved text"],
    }
    root = SimpleNamespace(
        input={"image_action": "review", "saved_candidates": {"one": {"version": image}}}
    )
    review = build_saved_review_tool(run, root, None, image, {})
    with pytest.raises(ValueError, match="授权范围"):
        await review.ainvoke({"page_id": "another", "version_id": image["id"]})
    with pytest.raises(ValueError, match="授权范围"):
        await review.ainvoke({"page_id": "one", "version_id": "different-version"})
    run.agent_role = "design"
    with pytest.raises(ValueError, match="审核 Agent"):
        build_saved_review_tool(run, root, None, image, {})


@pytest.mark.parametrize(
    "mode,expected_images",
    [
        ("review_only", 0),
        ("missing", 1),
        ("visual_error", 1),
        ("content_error", 1),
        ("unresolved_facts", 0),
        ("explicit_redraw", 4),
        ("final_review_only", 0),
    ],
)
async def test_continue_saved_deck_reuses_images_and_repairs_only_affected_pages(
    client, mode, expected_images
):
    headers, base, producer = await completed_image_deck(client)
    async with async_session_factory() as session:
        project = await session.get(Project, uuid.UUID(base.split("/")[-1]))
        state = copy.deepcopy(project.image_deck)
        affected = [p for p in state["pages"] if p["id"] != state["sample_id"]][:3]
        missing_id = affected[-1]["id"] if mode == "missing" else None
        for page in affected:
            page.update(status="ready" if mode == "final_review_only" else "failed", error="已取消")
            page["speaker_notes"] = "用户修改后保留的讲稿"
            if page["id"] == missing_id:
                page.pop("url", None)
                page["versions"] = []
        # Legacy images are bound to v2 inputs; their metadata warnings must be reassessed.
        root = await session.get(AgentRun, producer.id)
        root.input = {**root.input, "image_pipeline_version": 2}
        artifacts = (
            await session.scalars(
                select(AgentArtifact)
                .join(AgentRun, AgentRun.id == AgentArtifact.run_id)
                .where(AgentRun.root_run_id == producer.id, AgentArtifact.kind == "image")
            )
        ).all()
        for artifact in artifacts:
            data = copy.deepcopy(artifact.data)
            data["payload"].update(
                gaps=["未提供官网更新时间和本页没有引用的其他章节"], gap_policy_version=1
            )
            data["content_hash"] = fingerprint(data["payload"])
            artifact.data = data
        state["workflow_review"] = {"status": "cancelled"}
        project.image_deck = state
        await session.commit()
    before = (await client.get(base + "/image-deck", headers=headers)).json()
    assert before["resume_page_count"] == (4 if mode == "final_review_only" else 3) - int(
        mode == "missing"
    )
    assert (await client.get(base + "/image-deck/export", headers=headers)).status_code == 409
    body = {
        "request_key": "recover-deck",
        "action": "all",
        "revision": before["revision"],
        "regenerate_all": mode == "explicit_redraw",
    }
    response = await client.post(base + "/image-deck/generate", headers=headers, json=body)
    assert response.status_code == 202, response.text
    reused = (
        0
        if mode == "explicit_redraw"
        else (4 if mode == "final_review_only" else 3) - int(mode == "missing")
    )
    assert response.json()["input"]["reuse_page_count"] == reused
    replay = await client.post(base + "/image-deck/generate", headers=headers, json=body)
    assert replay.json()["id"] == response.json()["id"]
    stale = await client.post(
        base + "/image-deck/generate", headers=headers, json={**body, "request_key": "stale"}
    )
    assert stale.status_code == 409
    model = Model(
        image_bad_once=mode == "visual_error",
        repair=mode in {"content_error", "unresolved_facts"},
        content_gap=mode == "unresolved_facts",
        persistent_gap=mode == "unresolved_facts",
    )
    images = Images()
    done = await drain(
        response.json()["id"], {"skill_chat_model": model, "skill_image_provider": images}
    )
    assert done.status == ("failed" if mode == "unresolved_facts" else "completed"), done.error
    assert len(images.calls) == expected_images
    after = (await client.get(base + "/image-deck", headers=headers)).json()
    assert not after.get("active_run_id")
    old = {p["id"]: p for p in before["pages"]}
    assert (
        sum(len(p["versions"]) for p in after["pages"])
        == sum(len(p["versions"]) for p in before["pages"]) + expected_images
    )
    for page in after["pages"]:
        previous = old[page["id"]]
        assert {v["id"] for v in previous["versions"]} <= {v["id"] for v in page["versions"]}
        if len(page["versions"]) == len(previous["versions"]) and page.get("url"):
            assert page["url"] == previous["url"]
            assert page["speaker_notes"] == previous["speaker_notes"]
    if mode in {"review_only", "final_review_only", "visual_error"}:
        assert {name for name, _ in model.calls} == {"ReviewReport", "SlideVisualReview"}
    if mode == "unresolved_facts":
        assert (await client.get(base + "/image-deck/export", headers=headers)).status_code == 409
    else:
        assert all(p["status"] == "ready" for p in after["pages"])
        assert (await client.get(base + "/image-deck/export", headers=headers)).status_code == 200


async def test_changed_sample_invalidates_saved_page_recovery(client):
    headers, base, _ = await completed_image_deck(client)
    deck = (await client.get(base + "/image-deck", headers=headers)).json()
    response = await client.post(
        base + "/image-deck/generate",
        headers=headers,
        json={"request_key": "new-sample", "action": "sample", "revision": deck["revision"]},
    )
    done = await drain(
        response.json()["id"], {"skill_chat_model": Model(), "skill_image_provider": Images()}
    )
    assert done.status == "completed", done.error
    deck = (await client.get(base + "/image-deck", headers=headers)).json()
    response = await client.post(
        base + "/image-deck/generate",
        headers=headers,
        json={
            "request_key": "new-style-pages",
            "action": "all",
            "revision": deck["revision"],
            "sample_version_id": deck["sample_candidate_version_id"],
        },
    )
    assert response.status_code == 202, response.text
    assert response.json()["input"]["reuse_page_count"] == 0
    images = Images()
    done = await drain(
        response.json()["id"], {"skill_chat_model": Model(), "skill_image_provider": images}
    )
    assert done.status == "completed", done.error
    assert len(images.calls) == 4


async def test_continue_after_cancel_never_resends_an_uncertain_image(client):
    headers = await _sign_up(client)
    base = await image_project(client, headers, method="baoyu-slide-deck")
    response = await client.post(
        base + "/image-deck/generate",
        headers=headers,
        json={"request_key": "lost-image", "action": "sample", "revision": 0},
    )

    class Uncertain(Images):
        async def generate(self, prompt, references=None):
            self.calls.append((prompt, references))
            raise TimeoutError("lost response")

    images = Uncertain()
    done = await drain(
        response.json()["id"], {"skill_chat_model": Model(), "skill_image_provider": images}
    )
    assert done.status == "waiting_user" and len(images.calls) == 1
    cancelled = await client.post(base + f"/agent-runs/{done.id}/cancel", headers=headers)
    assert cancelled.json()["status"] == "cancelled"
    deck = (await client.get(base + "/image-deck", headers=headers)).json()
    body = {"request_key": "continue-unknown", "action": "all", "revision": deck["revision"]}
    response = await client.post(base + "/image-deck/generate", headers=headers, json=body)
    assert response.status_code == 409 and "结果不确定" in response.text
    assert len(images.calls) == 1
    response = await client.post(
        base + "/image-deck/generate",
        headers=headers,
        json={**body, "request_key": "explicitly-redraw", "regenerate_all": True},
    )
    assert response.status_code == 202, response.text
    clean_images = Images()
    done = await drain(
        response.json()["id"], {"skill_chat_model": Model(), "skill_image_provider": clean_images}
    )
    assert done.status == "completed", done.error
    assert len(clean_images.calls) == 5
