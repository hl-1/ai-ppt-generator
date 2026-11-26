import asyncio
import copy
import uuid

import pytest
from httpx import ASGITransport, AsyncClient
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import tool
from sqlalchemy import select

from app.api.deps import get_queue
from app.core.config import get_settings
from app.infrastructure.database.session import async_session_factory
from app.main import app
from app.modules.agents.models import AgentArtifact, AgentRun
from app.modules.agents.runtime import ExecutionContext, execution_context, tool_loop
from app.modules.agents.skills import load_skill
from app.modules.agents.tasks import execute_agent_run, reconcile_agent_runs
from tests.test_slide_ai_edit_api import _project_with_slide, _sign_up


class Model:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = 0

    def bind_tools(self, tools):
        self.tools = tools
        return self

    async def ainvoke(self, messages):
        self.calls += 1
        return self.responses.pop(0)


class BrokenQueue:
    async def enqueue_job(self, *args, **kwargs):
        raise ConnectionError("test transport offline")


@pytest.fixture
async def client(monkeypatch):
    monkeypatch.setattr(get_settings(), "agent_runs_enabled", True)
    app.dependency_overrides[get_queue] = lambda: BrokenQueue()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client
    app.dependency_overrides.pop(get_queue, None)


async def test_project_run_history_paginates_without_losing_older_attempts(client):
    headers = await _sign_up(client)
    project, _ = await _project_with_slide(client, headers)
    base = f"/api/v1/projects/{project['id']}/agent-runs"
    ids = []
    for index in range(3):
        response = await client.post(
            base,
            headers=headers,
            json={
                "skill": "deck-review",
                "execution_mode": "single",
                "request_key": str(index),
            },
        )
        assert response.status_code == 202, response.text
        ids.append(response.json()["id"])
        async with async_session_factory() as session:
            row = await session.get(AgentRun, uuid.UUID(ids[-1]))
            row.status = "cancelled"
            await session.commit()
    pages = [
        (await client.get(base, headers=headers, params={"offset": i, "limit": 1})).json()
        for i in range(4)
    ]
    assert [row["id"] for page in pages for row in page] == list(reversed(ids))
    assert pages[-1] == []
    other = await _sign_up(client)
    assert (await client.get(base, headers=other)).status_code == 404


async def test_activity_distinguishes_scheduled_nodes_from_actual_execution(client):
    from app.modules.agents.orchestrator import node
    from app.modules.agents.registry import load_agent
    from app.modules.agents.service import add_event

    headers = await _sign_up(client)
    project, _ = await _project_with_slide(client, headers)
    base = f"/api/v1/projects/{project['id']}/agent-runs"
    response = await client.post(
        base,
        headers=headers,
        json={"skill": "deck-review", "execution_mode": "single", "request_key": "activity"},
    )
    assert response.status_code == 202, response.text
    root_id = response.json()["id"]
    async with async_session_factory() as session:
        root = await session.get(AgentRun, uuid.UUID(root_id))
        root.input = {
            **root.input,
            "role_specs": {"content": load_agent("content").model_dump(mode="json")},
        }
        for key, status, state, started_event in [
            ("pending", "pending", {}, False),
            ("queued", "queued", {}, False),
            ("blocked", "blocked", {}, False),
            ("cancelled-before-start", "cancelled", {"active_skill": "slide-content"}, False),
            ("failed-before-start", "failed", {}, False),
            ("running", "running", {}, False),
            ("cancelled-after-start", "cancelled", {"elapsed_seconds": 0}, False),
            ("failed-after-start", "failed", {"loaded_skills": ["slide-content"]}, False),
            ("legacy-cancelled", "cancelled", {}, True),
        ]:
            child = await node(session, root, key, "content", "content_batch", {"page_title": key})
            child.status, child.state = status, state
            # Termination fencing alone does not mean a worker actually started.
            child.fencing_token = 2
            if started_event:
                await add_event(session, child, "tool_started", {"tool": "draft_page_content"})
        await session.commit()
    response = await client.get(base + f"/{root_id}/children", headers=headers)
    assert response.status_code == 200, response.text
    rows = {row["input"]["page_title"]: row for row in response.json()}
    assert {key for key, row in rows.items() if row["execution_started"]} == {
        "running",
        "cancelled-after-start",
        "failed-after-start",
        "legacy-cancelled",
    }
    assert rows["cancelled-before-start"]["loaded_skills"] == []
    assert rows["failed-after-start"]["loaded_skills"] == ["slide-content"]


def test_versioned_skills_and_path_restrictions():
    for name in [
        "outline-planning",
        "slide-writing",
        "slide-editing",
        "deck-review",
        "material-research",
        "visual-assets",
        "travel-planning",
        "flowchart-generation",
    ]:
        skill = load_skill(name)
        assert skill.version == "2.0.0"
        assert len(skill.content_hash) == 64
        assert skill.instructions and skill.tools
    with pytest.raises(ValueError):
        load_skill("../../secrets")


async def test_resume_after_committed_tool_does_not_repeat_candidate_mutation():
    candidate = {"edits": []}
    durable = {}

    @tool
    def replace_text(block_id: str, text: str):
        """Edit a candidate in a test."""
        candidate["edits"].append(text)
        return "已更新"

    async def record(kind, data, state):
        nonlocal durable
        durable = copy.deepcopy(state)
        if kind == "tool_completed":
            raise RuntimeError("simulated process crash after checkpoint")

    model = Model(
        [
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "replace_text",
                        "args": {"block_id": "b", "text": "new"},
                        "id": "c1",
                        "type": "tool_call",
                    }
                ],
            )
        ]
    )
    context = ExecutionContext(skill=load_skill("slide-editing"), record=record)
    kwargs = dict(
        tools=[replace_text],
        skill=context.skill,
        messages=[HumanMessage(content="edit")],
        snapshot=lambda: copy.deepcopy(candidate),
        restore=lambda s: (candidate.clear(), candidate.update(copy.deepcopy(s))),
    )
    token = execution_context.set(context)
    try:
        with pytest.raises(RuntimeError):
            await tool_loop(model=model, **kwargs)
    finally:
        execution_context.reset(token)
    candidate.clear()
    resumed = ExecutionContext(skill=context.skill, state=durable)
    token = execution_context.set(resumed)
    try:
        assert await tool_loop(model=Model([AIMessage(content="完成")]), **kwargs) == "completed"
    finally:
        execution_context.reset(token)
    assert candidate == {"edits": ["new"]}
    assert resumed.usage["tool_calls"] == 1


async def test_tool_exception_rolls_back_and_budget_stops_calls():
    candidate = {"value": "old"}

    @tool
    def replace_text(block_id: str, text: str):
        """Test rollback after partial mutation."""
        candidate["value"] = text
        raise ValueError("invalid")

    context = ExecutionContext(skill=load_skill("slide-editing"), max_model_calls=1)
    model = Model(
        [
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "replace_text",
                        "args": {"block_id": "b", "text": "bad"},
                        "id": "c",
                        "type": "tool_call",
                    }
                ],
            )
        ]
    )
    token = execution_context.set(context)
    try:
        reason = await tool_loop(
            model=model,
            tools=[replace_text],
            skill=context.skill,
            messages=[],
            snapshot=lambda: dict(candidate),
            restore=lambda v: candidate.update(v),
        )
    finally:
        execution_context.reset(token)
    assert reason == "budget_exhausted" and model.calls == 1
    assert candidate["value"] == "old"


async def test_run_outbox_ownership_replay_and_atomic_apply(client):
    headers = await _sign_up(client)
    project, slide = await _project_with_slide(client, headers)
    base = f"/api/v1/projects/{project['id']}"
    body = {
        "skill": "slide-editing",
        "instruction": "标题改为新的标题",
        "slide_id": str(slide.id),
        "revision": 1,
        "request_key": uuid.uuid4().hex,
    }
    response = await client.post(base + "/agent-runs", json=body, headers=headers)
    assert response.status_code == 202, response.text
    run_id = response.json()["id"]
    assert (await client.post(base + "/agent-runs", json=body, headers=headers)).json()[
        "id"
    ] == run_id
    conflict = await client.post(
        base + "/agent-runs", json={**body, "instruction": "另一个要求"}, headers=headers
    )
    assert conflict.status_code == 409
    foreign_headers = await _sign_up(client)
    assert (
        await client.get(base + f"/agent-runs/{run_id}", headers=foreign_headers)
    ).status_code == 404
    model = Model(
        [
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "replace_text",
                        "args": {"block_id": "t1", "text": "新的标题"},
                        "id": "edit1",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(content="完成"),
        ]
    )
    await execute_agent_run({"chat_model": model}, run_id)
    finished = (await client.get(base + f"/agent-runs/{run_id}", headers=headers)).json()
    assert finished["status"] == "completed", finished
    assert finished["usage"]["tool_calls"] == 1
    proposal = finished["result"]["proposal_id"]
    apply_body = {"revision": 1, "request_key": "apply1", "block_id": "t1", "side": "after"}
    applied, concurrent = await asyncio.gather(
        *[
            client.post(base + f"/proposals/{proposal}/apply", json=apply_body, headers=headers)
            for _ in range(2)
        ]
    )
    assert applied.status_code == 200, applied.text
    assert concurrent.status_code == 200 and concurrent.json() == applied.json()
    assert applied.json()["revision"] == 2 and applied.json()["blocks"][0]["text"] == "新的标题"
    repeated = await client.post(
        base + f"/proposals/{proposal}/apply", json=apply_body, headers=headers
    )
    assert repeated.json() == applied.json()
    async with async_session_factory() as session:
        receipts = (
            await session.scalars(
                select(AgentArtifact).where(
                    AgentArtifact.run_id == uuid.UUID(run_id), AgentArtifact.kind == "apply_receipt"
                )
            )
        ).all()
        assert len(receipts) == 1
    stale = await client.post(
        base + f"/proposals/{proposal}/apply",
        json={**apply_body, "request_key": "stale"},
        headers=headers,
    )
    assert stale.status_code == 409
    events = await client.get(base + f"/agent-runs/{run_id}/events?after_seq=1", headers=headers)
    ids = [int(line[4:]) for line in events.text.splitlines() if line.startswith("id: ")]
    assert ids == sorted(set(ids)) and min(ids) == 2
    assert "reasoning_content" not in events.text
    # A replayed queue delivery must not invoke the model or create another proposal.
    await execute_agent_run({"chat_model": Model([])}, run_id)
    # Even a caller with the newest revision cannot apply an older proposal after a manual edit.
    async with async_session_factory() as session:
        from app.modules.decks.models import Slide

        current = await session.get(Slide, slide.id)
        current.revision += 1
        await session.commit()
    manual_conflict = await client.post(
        base + f"/proposals/{proposal}/apply",
        json={**apply_body, "revision": 3, "request_key": "manual-conflict"},
        headers=headers,
    )
    assert manual_conflict.status_code == 409
    # Discarding is durable, including after a successful application.
    assert (
        await client.post(base + f"/proposals/{proposal}/dismiss", headers=headers)
    ).status_code == 204
    restored = (await client.get(base + f"/agent-runs/{run_id}", headers=headers)).json()
    assert restored["result"]["dismissed"] is True
    assert (
        await client.post(
            base + f"/proposals/{proposal}/apply",
            json={**apply_body, "revision": 2, "request_key": "dismissed", "side": "before"},
            headers=headers,
        )
    ).status_code == 409
    following = await client.post(
        base + "/agent-runs",
        json={**body, "revision": 3, "instruction": "继续调整", "request_key": "history-following"},
        headers=headers,
    )
    assert following.status_code == 202
    async with async_session_factory() as session:
        row = await session.get(AgentRun, uuid.UUID(following.json()["id"]))
        assert row.input["history"] == [{"instruction": body["instruction"], "note": None}]


async def test_cancelled_run_never_calls_model_and_instructions_are_not_sources(client):
    headers = await _sign_up(client)
    project, slide = await _project_with_slide(client, headers)
    base = f"/api/v1/projects/{project['id']}"
    body = {
        "skill": "slide-editing",
        "instruction": "修改标题",
        "slide_id": str(slide.id),
        "revision": 1,
        "request_key": uuid.uuid4().hex,
    }
    run = (await client.post(base + "/agent-runs", json=body, headers=headers)).json()
    cancelled = await client.post(base + f"/agent-runs/{run['id']}/cancel", headers=headers)
    assert cancelled.json()["status"] == "cancelled"
    model = Model([])
    await execute_agent_run({"chat_model": model}, run["id"])
    assert model.calls == 0
    async with async_session_factory() as session:
        from app.modules.outlines.models import ProjectOutline

        outline = await session.scalar(
            select(ProjectOutline).where(ProjectOutline.project_id == uuid.UUID(project["id"]))
        )
        outline.status = "draft"
        await session.commit()
    instruction = {"content": "重点突出业务价值", "request_key": "ins1"}
    assert (
        await client.post(base + "/instructions", json=instruction, headers=headers)
    ).status_code == 201
    assert (await client.get(base + "/instructions", headers=headers)).json() == [
        {"id": "ins1", "content": instruction["content"]}
    ]
    assert not (await client.get(base, headers=headers)).json()["sources"]


async def test_reconciler_recovers_committed_queued_run(client):
    from datetime import UTC, datetime, timedelta

    headers = await _sign_up(client)
    project, slide = await _project_with_slide(client, headers)
    response = await client.post(
        f"/api/v1/projects/{project['id']}/agent-runs",
        headers=headers,
        json={
            "skill": "slide-editing",
            "instruction": "修改标题",
            "slide_id": str(slide.id),
            "revision": 1,
            "request_key": uuid.uuid4().hex,
        },
    )
    run_id = response.json()["id"]
    async with async_session_factory() as session:
        run = await session.get(AgentRun, uuid.UUID(run_id))
        run.updated_at = datetime.now(UTC) - timedelta(minutes=1)
        await session.commit()

    class Queue:
        calls = []

        async def enqueue_job(self, *args, **kwargs):
            self.calls.append(args)

    queue = Queue()
    await reconcile_agent_runs({"redis": queue})
    assert ("execute_agent_run", run_id) in queue.calls


async def test_repair_keeps_previous_candidate_and_diffs_against_original():
    from app.engine.content.content import TextBlock
    from app.infrastructure.llm.base import SlideEditInput
    from app.infrastructure.llm.slide_edit import DeepSeekSlideEditGenerator, block_to_edit_input

    blocks = [TextBlock(id="t1", slot_id="title", text="原标题")]
    payload = SlideEditInput(
        deck_title="测试",
        tone="专业",
        page_title="标题",
        layout_id="bullets",
        instruction="修改标题",
        original_blocks=blocks,
        blocks=[block_to_edit_input(b) for b in blocks],
    )
    model = Model(
        [
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "replace_text",
                        "args": {"block_id": "t1", "text": "修改后的标题"},
                        "id": "repair1",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(content="完成"),
            AIMessage(content="保留已修改标题"),
        ]
    )
    generator = DeepSeekSlideEditGenerator(model=model, api_key="test")
    context = ExecutionContext(skill=load_skill("slide-editing"))
    token = execution_context.set(context)
    try:
        first = await generator.generate(payload)
        repaired = await generator.generate(payload.model_copy(update={"issues": ["请核对排版"]}))
    finally:
        execution_context.reset(token)
    assert first.operations == repaired.operations
    assert repaired.blocks[0].text == "修改后的标题" and blocks[0].text == "原标题"
    assert context.usage["tool_calls"] == 1


async def test_shared_redis_namespace_for_arq_worker_result_and_abort():
    import importlib.metadata

    from arq.connections import RedisSettings, create_pool
    from arq.jobs import Job, JobStatus
    from arq.worker import Worker, func

    from app.infrastructure.redis.namespace import redis_key

    assert importlib.metadata.version("arq") == "0.28.0"
    assert get_settings().redis_prefix.startswith("aippt:test:")
    pool = await create_pool(RedisSettings.from_dsn(get_settings().redis_url))

    async def namespace_probe(ctx, value):
        return value

    worker = Worker(
        [func(namespace_probe, name="namespace_probe")],
        redis_pool=pool,
        burst=True,
        poll_delay=0.01,
        handle_signals=False,
        allow_abort_jobs=True,
    )
    try:
        job = await pool.enqueue_job("namespace_probe", "ok")
        await worker.async_run()
        assert await job.result(timeout=1) == "ok"
        # Job constructed independently must use the same queue/result defaults.
        assert await Job(job.job_id, pool).status() == JobStatus.complete
        pending = await pool.enqueue_job("namespace_probe", "cancel", _defer_by=30)
        abort = asyncio.create_task(pending.abort(timeout=2, poll_delay=0.01))
        for _ in range(100):
            if await pool.zscore(redis_key("arq:abort"), pending.job_id) is not None:
                break
            await asyncio.sleep(0.01)
        await worker.async_run()
        assert await abort is True
        assert await pool.exists(redis_key("arq:result:") + pending.job_id)
        assert not await pool.exists("arq:job:" + pending.job_id)
    finally:
        await worker.close()
        await pool.aclose()


def flow_call(name, args, call_id):
    return AIMessage(
        content="", tool_calls=[{"name": name, "args": args, "id": call_id, "type": "tool_call"}]
    )


def flow_args(**updates):
    return {
        "nodes": [
            {"id": "a", "title": "接收"},
            {"id": "b", "title": "处理"},
            {"id": "c", "title": "完成"},
        ],
        "edges": [{"source": "a", "target": "b"}, {"source": "b", "target": "c"}],
        "source_refs": ["U1"],
        **updates,
    }


async def test_independent_flowchart_task_recovers_from_invalid_tool_result(client):
    headers = await _sign_up(client)
    project, _ = await _project_with_slide(client, headers)
    base = f"/api/v1/projects/{project['id']}"
    response = await client.post(
        base + "/agent-runs",
        headers=headers,
        json={
            "skill": "flowchart-generation",
            "instruction": "流程图：先接收，再处理，最后完成。",
            "request_key": uuid.uuid4().hex,
        },
    )
    assert response.status_code == 202, response.text
    run_id = response.json()["id"]
    model = Model(
        [
            flow_call("search_project_sources", {}, "search"),
            flow_call("generate_flowchart", flow_args(source_refs=["invented"]), "bad"),
            flow_call("generate_flowchart", flow_args(), "good"),
            flow_call("validate_flowchart", {}, "check"),
            AIMessage(content="完成"),
        ]
    )
    await execute_agent_run({"chat_model": model}, run_id)
    finished = (await client.get(base + f"/agent-runs/{run_id}", headers=headers)).json()
    assert finished["status"] == "completed", finished
    tools = finished["result"]["tools"]
    assert tools["generate_flowchart"]["valid"]
    assert tools["generate_flowchart"]["source_refs"] == ["U1"]
    assert tools["validate_flowchart"]["node_count"] == 3
    assert finished["usage"]["tool_calls"] == 4
    # A repeated queue delivery reads the saved terminal result.
    await execute_agent_run({"chat_model": Model([])}, run_id)


@pytest.mark.parametrize("existing_diagram", [False, True])
async def test_flowchart_proposal_apply_undo_and_locks(client, existing_diagram):
    from tests.test_slide_ai_edit_api import _flex_cover_blocks, _flex_cover_tree

    headers = await _sign_up(client)
    blocks = _flex_cover_blocks()
    if existing_diagram:
        from app.engine.content.content import DiagramBlock

        blocks[1] = DiagramBlock(
            id="pg-lead",
            slot_id="pg-lead",
            diagram_type="flow",
            nodes=[{"id": "a", "title": "输入"}, {"id": "b", "title": "输出"}],
            edges=[{"source": "a", "target": "b"}],
        ).model_dump(mode="json")
    project, slide = await _project_with_slide(
        client, headers, blocks=blocks, layout_mode="flex", layout_tree=_flex_cover_tree()
    )
    base = f"/api/v1/projects/{project['id']}"
    response = await client.post(
        base + "/agent-runs",
        headers=headers,
        json={
            "skill": "slide-editing",
            "instruction": "将pg-lead改为流程图：先接收，再处理，最后完成。保留标题。",
            "slide_id": str(slide.id),
            "revision": 1,
            "request_key": uuid.uuid4().hex,
        },
    )
    assert response.status_code == 202, response.text
    run_id = response.json()["id"]
    model = Model(
        [
            flow_call("generate_flowchart", flow_args(block_id="pg-lead"), "flow"),
            flow_call("validate_flowchart", {"block_id": "pg-lead"}, "check"),
            AIMessage(content="完成"),
        ]
    )
    await execute_agent_run({"chat_model": model}, run_id)
    finished = (await client.get(base + f"/agent-runs/{run_id}", headers=headers)).json()
    assert finished["status"] == "completed", finished
    proposal = finished["result"]
    operation = proposal["operations"][0]
    assert operation["op"] == ("replace" if existing_diagram else "change_type")
    assert operation["after"]["type"] == "diagram"
    url = base + f"/proposals/{proposal['proposal_id']}/apply"
    applied = await client.post(
        url,
        headers=headers,
        json={
            "block_id": "pg-lead",
            "revision": 1,
            "request_key": "flow-apply",
            "side": "after",
        },
    )
    assert applied.status_code == 200, applied.text
    updated = next(b for b in applied.json()["blocks"] if b["id"] == "pg-lead")
    assert updated["type"] == "diagram" and len(updated["nodes"]) == 3
    assert updated["geometry"] and updated["mermaid"]
    stale = await client.post(
        url,
        headers=headers,
        json={
            "block_id": "pg-lead",
            "revision": 1,
            "request_key": "stale-flow",
            "side": "before",
        },
    )
    assert stale.status_code == 409
    undone = await client.post(
        url,
        headers=headers,
        json={
            "block_id": "pg-lead",
            "revision": 2,
            "request_key": "flow-undo",
            "side": "before",
        },
    )
    assert undone.status_code == 200, undone.text
    restored = next(b for b in undone.json()["blocks"] if b["id"] == "pg-lead")
    assert restored["type"] == blocks[1]["type"]
    if existing_diagram:
        assert restored["nodes"] == blocks[1]["nodes"]
    else:
        assert restored["text"] == blocks[1]["text"]
    async with async_session_factory() as session:
        from app.modules.decks.models import Slide

        row = await session.get(Slide, slide.id)
        row.blocks = [{**b, "locked": True} if b["id"] == "pg-lead" else b for b in row.blocks]
        await session.commit()
    locked = await client.post(
        url,
        headers=headers,
        json={
            "block_id": "pg-lead",
            "revision": 3,
            "request_key": "locked-flow",
            "side": "after",
        },
    )
    assert locked.status_code == 409
