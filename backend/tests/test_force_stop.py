"""Use isolated DB/Redis and a local HTTP peer; never call a billable provider."""

import asyncio
import copy
import json
import os
import subprocess
import sys
import time
import uuid
from contextlib import suppress

import pytest
from arq import Retry
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.api.deps import get_queue
from app.core.config import get_settings
from app.infrastructure.database.session import async_session_factory
from app.infrastructure.redis.namespace import redis_key
from app.infrastructure.redis.queue import close_arq_pool, get_arq_pool
from app.main import app
from app.modules.agents.models import AgentCall, AgentDispatch, AgentRun
from app.modules.agents.orchestrator import ACTIVE
from app.modules.agents.outbox import flush
from app.modules.projects.models import Project
from app.worker.isolation import (
    JOB_NAMES,
    isolated,
    process_key,
    signal_stop,
    supervise,
    wait_stopped,
)
from tests.test_slide_ai_edit_api import _project_with_slide, _sign_up


@pytest.fixture
async def queue(monkeypatch):
    monkeypatch.setattr(get_settings(), "agent_runs_enabled", True)
    pool = await get_arq_pool()
    app.dependency_overrides[get_queue] = lambda: pool
    try:
        yield pool
    finally:
        app.dependency_overrides.pop(get_queue, None)
        await close_arq_pool()


@pytest.fixture
async def peer():
    metrics = {"ticks": 0, "connections": 0}
    handlers = set()

    async def handle(reader, writer):
        task = asyncio.current_task()
        handlers.add(task)
        try:
            request = await reader.readuntil(b"\r\n\r\n")
            if b"/hold " in request:
                metrics["connections"] += 1
                try:
                    await reader.read()
                finally:
                    metrics["connections"] -= 1
            else:
                metrics["ticks"] += 1
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")
                await writer.drain()
        finally:
            writer.close()
            with suppress(ConnectionError):
                await writer.wait_closed()
            handlers.discard(task)

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
    try:
        yield url, metrics
    finally:
        server.close()
        await server.wait_closed()
        for task in list(handlers):
            task.cancel()
        await asyncio.gather(*handlers, return_exceptions=True)


async def eventually(predicate, timeout=15):
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.01)


async def seed(client, headers):
    project, _ = await _project_with_slide(client, headers)
    response = await client.post(
        f"/api/v1/projects/{project['id']}/agent-runs",
        headers=headers,
        json={"skill": "deck-review", "execution_mode": "single", "request_key": uuid.uuid4().hex},
    )
    assert response.status_code == 202, response.text
    run_id = uuid.UUID(response.json()["id"])
    async with async_session_factory() as session:
        root = await session.get(AgentRun, run_id)
        root.execution_mode, root.status = "multi", "waiting_dependencies"
        child = AgentRun(
            project_id=root.project_id,
            conversation_id=root.conversation_id,
            request_key=uuid.uuid4().hex,
            skill_name=root.skill_name,
            skill=copy.deepcopy(root.skill),
            instruction="local cancellation test",
            input=copy.deepcopy(root.input),
            state={},
            status="running",
            execution_mode="multi",
            root_run_id=root.id,
            parent_run_id=root.id,
        )
        session.add(child)
        await session.flush()
        session.add(AgentDispatch(run_id=child.id))
        session.add(
            AgentCall(
                root_run_id=root.id,
                run_id=child.id,
                kind="model",
                status="reserved",
                data={},
            )
        )
        saved = await session.get(Project, root.project_id)
        saved.status = "generating"
        await session.commit()
        return project, run_id, child.id


def alive(pid):
    result = subprocess.run(["ps", "-p", str(pid), "-o", "stat="], capture_output=True, text=True)
    return result.returncode == 0 and not result.stdout.strip().startswith("Z")


@pytest.mark.skipif(os.name == "nt", reason="POSIX process-group verification")
async def test_force_stop_kills_http_requests_and_descendants_without_stopping_project(
    queue, peer, tmp_path
):
    url, metrics = peer
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        headers = await _sign_up(client)
        project, root_id, child_id = await seed(client, headers)
        stranger = await _sign_up(client)
        scope = f"run:{root_id}"
        unrelated_scope = f"run:{uuid.uuid4()}"
        unrelated_project = str(uuid.uuid4())
        marker = tmp_path / "pids.json"
        unrelated_marker = tmp_path / "unrelated.json"
        runners = [
            asyncio.create_task(
                supervise(
                    queue,
                    project["id"],
                    scope,
                    "tests.force_stop_probe:probe",
                    [str(marker), url],
                    {},
                    {"job_id": "simulated", "job_try": 1},
                )
            ),
            asyncio.create_task(
                supervise(
                    queue,
                    unrelated_project,
                    unrelated_scope,
                    "tests.force_stop_probe:probe",
                    [str(unrelated_marker), url],
                    {},
                    {"job_id": "unrelated", "job_try": 1},
                )
            ),
        ]
        try:
            await eventually(
                lambda: (
                    marker.exists()
                    and unrelated_marker.exists()
                    and metrics["connections"] == 2
                    and metrics["ticks"] >= 4
                )
            )
            pids = json.loads(marker.read_text())
            other_pids = json.loads(unrelated_marker.read_text())
            deferred_id = f"multi-{child_id}-deferred"
            await queue.enqueue_job(
                "execute_multi_agent_run", str(child_id), _job_id=deferred_id, _defer_by=60
            )
            # Ownership is enforced; another user cannot stop this task.
            denied = await client.post(
                f"/api/v1/projects/{project['id']}/force-stop", headers=stranger
            )
            assert denied.status_code == 404
            assert all(alive(pid) for pid in pids)
            started = time.monotonic()
            response = await client.post(
                f"/api/v1/projects/{project['id']}/force-stop", headers=headers
            )
            elapsed = time.monotonic() - started
            assert response.status_code == 200, response.text
            assert elapsed < 1, f"Force stop took {elapsed:.3f}s"
            print(f"Force stop acknowledged in {elapsed * 1000:.1f} ms")
            await asyncio.wait_for(runners[0], timeout=1)
            await eventually(lambda: metrics["connections"] == 1, timeout=1)
            assert not any(alive(pid) for pid in pids)
            assert all(alive(pid) for pid in other_pids)
            assert not runners[1].done()
            assert await queue.zscore(redis_key("arq:queue"), deferred_id) is None
            async with async_session_factory() as session:
                root = await session.get(AgentRun, root_id)
                child = await session.get(AgentRun, child_id)
                assert root.status == child.status == "cancelled"
                assert root.cancel_requested and child.cancel_requested
                assert root.state["force_stopped"]
                call = await session.scalar(select(AgentCall).where(AgentCall.run_id == child_id))
                assert call.status == "external_outcome_unknown"
                assert not (
                    await session.scalars(
                        select(AgentRun).where(
                            AgentRun.project_id == uuid.UUID(project["id"]),
                            AgentRun.status.in_(ACTIVE),
                        )
                    )
                ).all()
            # Reconciliation/outbox and a delayed duplicate cannot restart stopped work.
            await flush(queue)
            blocked_marker = tmp_path / "must-not-start.json"
            await supervise(
                queue,
                project["id"],
                scope,
                "tests.force_stop_probe:probe",
                [str(blocked_marker), url],
                {},
                {"job_try": 2},
            )
            assert not blocked_marker.exists()
            assert await queue.zcard(process_key(project["id"])) == 0
            again = await client.post(
                f"/api/v1/projects/{project['id']}/force-stop", headers=headers
            )
            assert again.status_code == 200
            assert (await client.get("/api/v1/health")).json()["database"] == "ok"
            assert (
                await client.get(f"/api/v1/projects/{project['id']}", headers=headers)
            ).status_code == 200
        finally:
            await signal_stop(queue, {scope, unrelated_scope})
            await asyncio.gather(*runners, return_exceptions=True)
        await eventually(lambda: metrics["connections"] == 0, timeout=1)
        ticks = metrics["ticks"]
        await asyncio.sleep(0.2)
        assert metrics["ticks"] == ticks


async def test_isolated_job_preserves_retry_and_result(queue):
    project_id, scope = str(uuid.uuid4()), f"job:{uuid.uuid4()}"
    with pytest.raises(Retry) as retried:
        await supervise(
            queue, project_id, scope, "tests.force_stop_probe:retry_probe", [], {}, {"job_try": 1}
        )
    assert retried.value.defer_score == 125
    result = await supervise(
        queue, project_id, scope, "tests.force_stop_probe:retry_probe", [], {}, {"job_try": 2}
    )
    assert result == "completed"
    assert await queue.zcard(process_key(project_id)) == 0


@pytest.mark.parametrize("failure", ["timeout", "connection"])
async def test_transient_redis_monitor_failure_keeps_inflight_processes(
    queue, peer, tmp_path, failure
):
    from redis.exceptions import ConnectionError as RedisConnectionError

    url, metrics = peer
    project_id, scope = str(uuid.uuid4()), f"job:{uuid.uuid4()}"
    marker = tmp_path / "transient-pids.json"
    inject, seen, recovered = asyncio.Event(), asyncio.Event(), asyncio.Event()

    class Pubsub:
        def __init__(self):
            self.actual = queue.pubsub()

        async def __aenter__(self):
            await self.actual.__aenter__()
            return self

        async def __aexit__(self, *args):
            return await self.actual.__aexit__(*args)

        async def subscribe(self, *args):
            return await self.actual.subscribe(*args)

        async def get_message(self, **kwargs):
            if inject.is_set():
                inject.clear()
                seen.set()
                if failure == "connection":
                    raise RedisConnectionError("injected monitor connection loss")
                await asyncio.sleep(2)
            result = await self.actual.get_message(**kwargs)
            if seen.is_set():
                recovered.set()
            return result

    class Queue:
        def __getattr__(self, name):
            return getattr(queue, name)

        def pubsub(self):
            return Pubsub()

    runner = asyncio.create_task(
        supervise(
            Queue(),
            project_id,
            scope,
            "tests.force_stop_probe:probe",
            [str(marker), url],
            {},
            {"job_try": 1},
        )
    )
    try:
        await eventually(
            lambda: marker.exists() and metrics["connections"] == 1 and metrics["ticks"] > 2
        )
        pids = json.loads(marker.read_text())
        ticks = metrics["ticks"]
        inject.set()
        await asyncio.wait_for(recovered.wait(), timeout=3)
        assert all(alive(pid) for pid in pids)
        assert not runner.done()
        assert metrics["connections"] == 1 and metrics["ticks"] > ticks
        started = time.monotonic()
        await signal_stop(queue, {scope})
        await asyncio.wait_for(runner, timeout=1)
        assert time.monotonic() - started < 1
        assert not any(alive(pid) for pid in pids)
        await eventually(lambda: metrics["connections"] == 0, timeout=1)
        assert await queue.zcard(process_key(project_id)) == 0
    finally:
        await signal_stop(queue, {scope})
        await asyncio.gather(runner, return_exceptions=True)


async def test_sustained_redis_monitor_failure_still_kills_process_tree(
    queue, peer, tmp_path, monkeypatch
):
    from app.worker import isolation

    monkeypatch.setattr(isolation, "WATCHDOG_REDIS_GRACE", 1.2)
    url, metrics = peer
    project_id, scope = str(uuid.uuid4()), f"job:{uuid.uuid4()}"
    marker = tmp_path / "disconnected-pids.json"
    inject = asyncio.Event()

    class Queue:
        def __getattr__(self, name):
            return getattr(queue, name)

        async def exists(self, key):
            if inject.is_set():
                await asyncio.sleep(2)
            return await queue.exists(key)

    runner = asyncio.create_task(
        supervise(
            Queue(),
            project_id,
            scope,
            "tests.force_stop_probe:probe",
            [str(marker), url],
            {},
            {"job_try": 1},
        )
    )
    try:
        await eventually(
            lambda: marker.exists() and metrics["connections"] == 1 and metrics["ticks"] > 2
        )
        pids = json.loads(marker.read_text())
        inject.set()
        with pytest.raises(TimeoutError, match="监控持续失联"):
            await asyncio.wait_for(runner, timeout=4)
        assert not any(alive(pid) for pid in pids)
        await eventually(lambda: metrics["connections"] == 0, timeout=1)
        assert await queue.zcard(process_key(project_id)) == 0
    finally:
        await signal_stop(queue, {scope})
        await asyncio.gather(runner, return_exceptions=True)


async def test_real_arq_initializes_sample_in_fresh_process(queue, monkeypatch):
    from arq.worker import Worker, func

    from app.modules.agents.multi_tasks import execute_multi_agent_run
    from tests.test_image_decks import project as image_project

    settings = get_settings()
    for name in ("multi_agent_enabled", "agent_react_enabled", "image_content_pipeline_enabled"):
        monkeypatch.setattr(settings, name, True)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        headers = await _sign_up(client)
        base = await image_project(client, headers)
        response = await client.post(
            base + "/image-deck/generate",
            headers=headers,
            json={"request_key": "cold-start", "action": "sample", "revision": 0},
        )
        assert response.status_code == 202, response.text
        run_id = uuid.UUID(response.json()["id"])
    queue_name = redis_key(f"arq:test-cold-start:{uuid.uuid4()}")
    job = await queue.enqueue_job(
        "execute_multi_agent_run",
        str(run_id),
        _queue_name=queue_name,
    )
    worker = Worker(
        [func(isolated(execute_multi_agent_run))],
        redis_pool=queue,
        queue_name=queue_name,
        burst=True,
        poll_delay=0.01,
        handle_signals=False,
    )
    await asyncio.wait_for(worker.async_run(), timeout=20)
    await job.result(timeout=1)
    async with async_session_factory() as session:
        root = await session.get(AgentRun, run_id)
        assert root.status == "waiting_dependencies"
        assert root.state["graph_initialized"]
        assert root.input["execution_policy"] == "fixed-image-v1"
        children = list(
            await session.scalars(select(AgentRun).where(AgentRun.root_run_id == root.id))
        )
        assert {child.stage for child in children} == {"content_baseline", "visual_system"}
        assert all(child.status == "queued" for child in children)
        assert root.state["usage"]["model_calls"] == 0
        assert root.state["usage"]["images"] == 0
    assert await queue.zcard(process_key(str(root.project_id))) == 0


async def test_real_arq_abort_cleans_process_tree_and_does_not_retry(queue, peer, tmp_path):
    from arq.worker import Worker, func

    from tests.force_stop_probe import generate_deck

    project_id = str(uuid.uuid4())
    url, metrics = peer
    marker = tmp_path / "arq-pids.json"
    job_id = f"force-stop-arq-{uuid.uuid4()}"
    queue_name = redis_key(f"arq:test-force-stop:{uuid.uuid4()}")
    worker = Worker(
        [func(isolated(generate_deck), name="generate_deck")],
        redis_pool=queue,
        queue_name=queue_name,
        burst=True,
        poll_delay=0.01,
        handle_signals=False,
        allow_abort_jobs=True,
    )
    job = await queue.enqueue_job(
        "generate_deck",
        project_id,
        str(marker),
        url,
        _job_id=job_id,
        _queue_name=queue_name,
    )
    runner = asyncio.create_task(worker.async_run())
    try:
        await eventually(
            lambda: marker.exists() and metrics["connections"] == 1 and metrics["ticks"] > 1
        )
        pids = json.loads(marker.read_text())
        assert await job.abort(timeout=2, poll_delay=0.01)
        await asyncio.wait_for(runner, timeout=2)
        assert not any(alive(pid) for pid in pids)
        await eventually(lambda: metrics["connections"] == 0, timeout=1)
        assert await queue.zcard(process_key(project_id)) == 0
        assert await queue.zcard(queue_name) == 0
        assert worker.jobs_retried == 0
    finally:
        await signal_stop(queue, {f"job:{job_id}"})
        await worker.close()
        with suppress(asyncio.CancelledError):
            await runner


@pytest.mark.skipif(os.name == "nt", reason="POSIX orphan watchdog verification")
async def test_supervisor_crash_cannot_leave_billable_descendants(queue, peer, tmp_path):
    url, metrics = peer
    project_id, scope = str(uuid.uuid4()), f"job:{uuid.uuid4()}"
    marker = tmp_path / "orphan-pids.json"
    supervisor = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "tests.force_stop_probe",
        "--supervisor",
        project_id,
        scope,
        str(marker),
        url,
    )
    try:
        await eventually(
            lambda: marker.exists() and metrics["connections"] == 1 and metrics["ticks"] > 1
        )
        pids = json.loads(marker.read_text())
        supervisor.kill()
        await supervisor.wait()
        await eventually(
            lambda: metrics["connections"] == 0 and not any(alive(pid) for pid in pids), timeout=3
        )
        ticks = metrics["ticks"]
        await asyncio.sleep(0.2)
        assert metrics["ticks"] == ticks
    finally:
        if supervisor.returncode is None:
            supervisor.kill()
            await supervisor.wait()
        if marker.exists():
            for pid in json.loads(marker.read_text()):
                with suppress(ProcessLookupError):
                    os.kill(pid, 9)


async def test_stale_registry_is_never_mistaken_for_acknowledged_exit(queue):
    project_id, scope = str(uuid.uuid4()), f"job:{uuid.uuid4()}"
    await queue.zadd(process_key(project_id), {f"{scope}|unconfirmed": 0})
    await signal_stop(queue, {scope})
    assert not await wait_stopped(queue, project_id, {scope}, timeout=0.02)


async def test_force_stop_preserves_saved_images_and_prevents_preparation_recovery(queue):
    from app.modules.image_decks.preparation_jobs import reconcile_content_preparation

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        headers = await _sign_up(client)
        project, root_id, _ = await seed(client, headers)
        saved = {"id": "saved", "status": "ready", "versions": [{"id": "v1", "url": "/saved.png"}]}
        async with async_session_factory() as session:
            row = await session.get(Project, uuid.UUID(project["id"]))
            root = await session.get(AgentRun, root_id)
            root.skill_name = "codex-ppt"
            root.input = {
                **root.input,
                "targets": ["saved", "unfinished"],
                "image_pipeline_version": 5,
            }
            row.image_deck = {
                "active_run_id": str(root_id),
                "phase": "generating",
                "revision": 1,
                "pages": [saved, {"id": "unfinished", "status": "generating"}],
            }
            row.outline.content_preparation = {"status": "preparing", "revision": 2}
            await session.commit()
        result = await client.post(f"/api/v1/projects/{project['id']}/force-stop", headers=headers)
        assert result.status_code == 200, result.text
        recovery = await client.get(
            f"/api/v1/projects/{project['id']}/agent-runs/{root_id}/recovery", headers=headers
        )
        assert recovery.status_code == 200, recovery.text
        assert recovery.json()["action"] == "restart"
        assert recovery.json()["code"] == "force_stopped"
        assert recovery.json()["eligible"] is False
        retry = await client.post(
            f"/api/v1/projects/{project['id']}/agent-runs/{root_id}/retry",
            headers=headers,
            json={"request_key": uuid.uuid4().hex},
        )
        assert retry.status_code == 409, retry.text
        await reconcile_content_preparation({"redis": queue})
        async with async_session_factory() as session:
            row = await session.get(Project, uuid.UUID(project["id"]))
            assert row.image_deck["pages"][0] == saved
            assert row.image_deck["pages"][1]["status"] == "failed"
            assert "active_run_id" not in row.image_deck
            assert row.outline.content_preparation["status"] == "failed"
            assert row.status == "outline_ready"
            root = await session.get(AgentRun, root_id)
            assert root.status == "cancelled"
            assert root.state["force_stopped"]


def test_every_registered_job_uses_process_isolation():
    from app.worker.settings import WorkerSettings

    names = set()
    for entry in WorkerSettings.functions:
        function = getattr(entry, "coroutine", entry)
        assert hasattr(function, "__wrapped__")
        names.add(function.__name__)
    assert names == JOB_NAMES
