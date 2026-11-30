"""Supervise each billable job in a killable process group, outside the ARQ worker."""

import asyncio
import functools
import json
import logging
import os
import sys
import tempfile
import time
import uuid
from contextlib import suppress
from pathlib import Path

from arq import Retry
from redis.exceptions import RedisError

from app.core.paths import BACKEND_DIR
from app.infrastructure.database.session import async_session_factory
from app.infrastructure.redis.namespace import redis_key

logger = logging.getLogger(__name__)
WATCHDOG_POLL_TIMEOUT = 0.5
WATCHDOG_REDIS_GRACE = 5.0

AGENT_JOBS = {"execute_agent_run", "execute_multi_agent_run"}
PROJECT_JOBS = {
    "generate_project_title",
    "generate_outline",
    "prepare_outline_content",
    "generate_outline_proposal",
    "generate_deck",
    "generate_preview",
    "generate_slide_images",
}
KNOWLEDGE_JOBS = {"execute_knowledge_import", "execute_rag_query", "execute_knowledge_index"}
JOB_NAMES = (
    AGENT_JOBS
    | PROJECT_JOBS
    | KNOWLEDGE_JOBS
    | {"generate_travel_research", "execute_document_run", "generate_conversation_title"}
)
REGISTER = """
if redis.call('EXISTS', KEYS[1]) == 1 then return 0 end
redis.call('ZADD', KEYS[2], ARGV[1], ARGV[2])
return 1
"""


def stop_key(scope):
    return redis_key(f"task-stop:{scope}")


def process_key(project_id):
    return redis_key(f"task-processes:{project_id}")


async def identity(function, args, job_id, *, include_terminal=False):
    """Resolve ownership from durable records, never from a client-supplied PID."""
    from app.modules.agents.models import AgentRun
    from app.modules.agents.service import TERMINAL
    from app.modules.travel.models import TravelResearch

    if not args:
        return None
    if function not in JOB_NAMES:
        return None
    if function in AGENT_JOBS:
        async with async_session_factory() as session:
            row = await session.get(AgentRun, uuid.UUID(str(args[0])))
            if row is None or (
                not include_terminal and (row.cancel_requested or row.status in TERMINAL)
            ):
                return None
            return str(row.project_id), f"run:{row.root_run_id or row.id}"
    if function in KNOWLEDGE_JOBS:
        from app.modules.knowledge.models import KnowledgeJob, KnowledgeSearchIndex, RagRun

        model = {
            "execute_knowledge_import": KnowledgeJob,
            "execute_rag_query": RagRun,
            "execute_knowledge_index": KnowledgeSearchIndex,
        }[function]
        async with async_session_factory() as session:
            row = await session.get(model, uuid.UUID(str(args[0])))
            accepted = (
                {"queued", "partial", "failed", "deleting"}
                if function == "execute_knowledge_index"
                else {"queued"}
            )
            if row is None or (not include_terminal and row.status not in accepted):
                return None
            return str(row.id), f"knowledge:{function}:{row.id}"
    if function == "execute_document_run":
        from app.modules.documents.models import DocumentRun

        async with async_session_factory() as session:
            row = await session.get(DocumentRun, uuid.UUID(str(args[0])))
            if row is None or (not include_terminal and row.status != "queued"):
                return None
            return str(row.id), f"document:{row.id}"
    if function == "generate_travel_research":
        async with async_session_factory() as session:
            row = await session.get(TravelResearch, uuid.UUID(str(args[0])))
            return (str(row.project_id), f"job:{job_id}") if row else None
    return str(uuid.UUID(str(args[0]))), f"job:{job_id}"


async def signal_stop(queue, scopes):
    if not scopes:
        return
    pipe = queue.pipeline(transaction=True)
    for scope in scopes:
        # Durable tombstones cover delayed enqueues, retries and missed pub/sub messages.
        pipe.set(stop_key(scope), "1")
        pipe.publish(stop_key(scope), "stop")
    await pipe.execute()


async def wait_stopped(queue, project_id, scopes, timeout=6):
    deadline = time.monotonic() + timeout
    while True:
        key = process_key(project_id)
        members = await queue.zrange(key, 0, -1)
        if not any(member.decode().split("|", 1)[0] in scopes for member in members):
            return True
        if time.monotonic() >= deadline:
            return False
        await asyncio.sleep(0.02)


async def kill_group(process):
    if os.name == "nt":
        killer = await asyncio.create_subprocess_exec(
            "taskkill",
            "/PID",
            str(process.pid),
            "/T",
            "/F",
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await killer.wait()
    else:
        from app.worker.processes import kill_tree

        await asyncio.to_thread(kill_tree, process.pid)
    await process.wait()


async def supervise(queue, project_id, scope, function_path, args, kwargs, context):
    member = f"{scope}|{uuid.uuid4().hex}"
    key = process_key(project_id)
    registered = await queue.eval(REGISTER, 2, stop_key(scope), key, time.time(), member)
    if not registered:
        return
    process = None
    monitor = None
    waiter = None
    kill_lock = asyncio.Lock()
    killed = False

    async def terminate():
        nonlocal killed
        async with kill_lock:
            if process is not None and not killed:
                await kill_group(process)
                killed = True

    try:
        async with queue.pubsub() as pubsub:
            await pubsub.subscribe(stop_key(scope))
            if await queue.exists(stop_key(scope)):
                return
            with tempfile.TemporaryDirectory(prefix="aippt-job-") as directory:
                result_file = Path(directory) / "result.json"
                process = await asyncio.create_subprocess_exec(
                    sys.executable,
                    "-m",
                    "app.worker.isolated_job",
                    str(result_file),
                    cwd=BACKEND_DIR,
                    stdin=asyncio.subprocess.PIPE,
                    start_new_session=os.name != "nt",
                )

                async def watch():
                    last_healthy = time.monotonic()
                    disconnected = False
                    try:
                        while True:
                            try:
                                async with asyncio.timeout(WATCHDOG_POLL_TIMEOUT):
                                    if await queue.exists(stop_key(scope)):
                                        break
                                    await queue.zadd(key, {member: time.time()})
                                    message = await pubsub.get_message(
                                        ignore_subscribe_messages=True, timeout=0.1
                                    )
                                    if message and message["type"] == "message":
                                        break
                                last_healthy = time.monotonic()
                                if disconnected:
                                    logger.info("Job stop monitor reconnected scope=%s", scope)
                                disconnected = False
                            except (TimeoutError, RedisError):
                                if time.monotonic() - last_healthy >= WATCHDOG_REDIS_GRACE:
                                    raise TimeoutError(
                                        "任务停止监控持续失联，已终止执行进程"
                                    ) from None
                                if not disconnected:
                                    logger.warning(
                                        "Job stop monitor temporarily unavailable scope=%s", scope
                                    )
                                disconnected = True
                                # Retain in-flight requests during a bounded reconnect window.
                                # Every attempt checks the durable stop key before pub/sub.
                                await asyncio.sleep(0.1)
                    except asyncio.CancelledError:
                        raise
                    finally:
                        # Kill even while the parent is still sending a large stdin payload.
                        await terminate()

                monitor = asyncio.create_task(watch())
                waiter = asyncio.create_task(process.wait())
                # The child reads no work until registration and the final stop check pass.
                if await queue.exists(stop_key(scope)):
                    return
                payload = {
                    "function": function_path,
                    "args": args,
                    "kwargs": kwargs,
                    "context": {k: context[k] for k in ("job_id", "job_try") if k in context},
                    "scope": scope,
                }
                if function_path.endswith(":execute_document_run"):
                    payload["context"]["job_workspace"] = directory
                process.stdin.write((json.dumps(payload) + "\n").encode())
                await process.stdin.drain()
                done, _ = await asyncio.wait((monitor, waiter), return_when=asyncio.FIRST_COMPLETED)
                if monitor in done:
                    # Return normally on force stop so ARQ cannot retry a CancelledError.
                    monitor.result()
                    return
                if await queue.exists(stop_key(scope)):
                    return
                if process.returncode != 0 or not result_file.exists():
                    raise RuntimeError("任务执行进程异常退出")
                result = json.loads(result_file.read_text())
                if "retry_ms" in result:
                    raise Retry(defer=(result["retry_ms"] or 0) / 1000)
                if result.get("error"):
                    raise RuntimeError(f"任务执行失败 ({result['error']})")
                return result.get("value")
    finally:
        # Acknowledgement is removed only after the entire process group has been killed.
        if process is not None:
            await terminate()
            if process.stdin:
                process.stdin.close()
        for task in (monitor, waiter):
            if task is not None:
                task.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    await task
        await queue.zrem(key, member)


def isolated(function):
    @functools.wraps(function)
    async def execute(context, *args, **kwargs):
        resolved = await identity(function.__name__, args, context["job_id"])
        if resolved is None:
            return
        if function.__name__ == "execute_multi_agent_run":
            from app.modules.agents.fixed_image import MECHANICAL, enabled
            from app.modules.agents.models import AgentRun

            async with async_session_factory() as session:
                row = await session.get(AgentRun, uuid.UUID(str(args[0])))
                root = await session.get(AgentRun, row.root_run_id) if row.root_run_id else row
                inline = enabled(root) and (row.root_run_id is None or row.stage in MECHANICAL)
            if inline:
                # Leases, role permissions, budgets and immutable artifacts still apply.
                # Pure projections never start another interpreter or external model.
                return await function(context, *args, **kwargs)
        project_id, scope = resolved
        return await supervise(
            context["redis"],
            project_id,
            scope,
            f"{function.__module__}:{function.__name__}",
            args,
            kwargs,
            context,
        )

    return execute
