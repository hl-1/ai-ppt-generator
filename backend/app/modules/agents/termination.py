"""Stop project generation without stopping the API, web server or shared worker."""

import asyncio
import copy
import time
import uuid

from arq.jobs import Job
from fastapi import HTTPException
from sqlalchemy import select

from app.infrastructure.redis.namespace import redis_key
from app.modules.agents.models import AgentCall, AgentRun
from app.modules.agents.orchestrator import cancel_tree, finish_root
from app.modules.agents.service import TERMINAL, add_event
from app.modules.decks.models import Slide
from app.modules.travel.models import TravelResearch
from app.worker.isolation import JOB_NAMES, identity, process_key, signal_stop, wait_stopped


async def force_stop_project(session, project, queue):
    roots = list(
        (
            await session.scalars(
                select(AgentRun.id).where(
                    AgentRun.project_id == project.id,
                    AgentRun.parent_run_id.is_(None),
                    AgentRun.status.not_in(TERMINAL),
                )
            )
        ).all()
    )
    scopes = {f"run:{root_id}" for root_id in roots}
    registry = process_key(project.id)
    scopes.update(
        member.decode().split("|", 1)[0] for member in await queue.zrange(registry, 0, -1)
    )

    queue_key = redis_key("arq:queue")
    job_ids = [value.decode() for value in await queue.zrange(queue_key, 0, -1)]
    jobs = await asyncio.gather(*(Job(job_id, queue).info() for job_id in job_ids))
    targets = []
    for job_id, job in zip(job_ids, jobs, strict=True):
        if job is None or job.function not in JOB_NAMES:
            continue
        resolved = await identity(job.function, job.args, job_id, include_terminal=True)
        if resolved and resolved[0] == str(project.id):
            targets.append(job_id)
            scopes.add(resolved[1])

    # Notify supervisors before waiting on database locks held by the processes being killed.
    await signal_stop(queue, scopes)
    if targets:
        pipe = queue.pipeline(transaction=True)
        for job_id in targets:
            pipe.zrem(queue_key, job_id)
            # Abort also prevents the supervisor's ARQ wrapper from being retried on shutdown.
            pipe.zadd(redis_key("arq:abort"), {job_id: time.time() * 1000})
            pipe.delete(redis_key(f"arq:job:{job_id}"), redis_key(f"arq:retry:{job_id}"))
        await pipe.execute()
    stopped = await wait_stopped(queue, project.id, scopes)

    await session.refresh(project, with_for_update=True)
    # Reload after killing processes: a last checkpoint may have committed during signalling.
    await session.refresh(project, ["outline"])
    was_generating = project.status == "generating"
    root_ids = [uuid.UUID(scope[4:]) for scope in scopes if scope.startswith("run:")]
    affected_roots = await session.scalars(
        select(AgentRun)
        .where(
            AgentRun.project_id == project.id,
            AgentRun.id.in_(root_ids),
            AgentRun.parent_run_id.is_(None),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    for root in affected_roots:
        await cancel_tree(session, root)
        root.fencing_token += 1
        root.lease_owner, root.lease_until = None, None
        root.state = {**root.state, "force_stopped": True}
        if root.status not in TERMINAL and stopped:
            await finish_root(session, project, root, "cancelled")
            await add_event(session, root, "force_stopped", {"message": "已强制终止全部生成进程"})
        elif root.status not in TERMINAL:
            root.status = "waiting_user"
            root.state = {**root.state, "progress": "已封锁后续请求，正在确认进程退出"}
    # Preserve uncertainty for requests already accepted by an external provider.
    calls = await session.scalars(
        select(AgentCall)
        .join(AgentRun, AgentRun.id == AgentCall.run_id)
        .where(AgentRun.project_id == project.id, AgentCall.status == "reserved")
    )
    for call in calls:
        call.status = "external_outcome_unknown"
        call.data = {**call.data, "force_stopped": True}
    if project.outline:
        outline = project.outline
        if outline.status == "generating":
            outline.status, outline.error, outline.error_code = "cancelled", None, None
            if outline.execution:
                outline.execution = {**outline.execution, "status": "cancelled"}
        if outline.content_preparation.get("status") in {"preparing", "stale"}:
            outline.content_preparation = {
                **outline.content_preparation,
                "status": "failed",
                "force_stopped": True,
                "message": "内容准备已强制终止，已完成内容已保留",
            }
    if project.outline_proposal.get("status") == "generating":
        project.outline_proposal = {
            **project.outline_proposal,
            "status": "cancelled",
            "error": None,
        }
    if project.status == "generating":
        project.status = "outline_ready" if project.outline else "draft"
    slides = await session.scalars(
        select(Slide).where(
            Slide.project_id == project.id,
            Slide.status.in_(["pending", "generating"] if was_generating else ["generating"]),
        )
    )
    for slide in slides:
        slide.status, slide.error = "failed", "任务已强制终止，可重新生成这一页"
    # Legacy image jobs and old terminal roots can still leave active page indicators.
    state = copy.deepcopy(project.image_deck or {})
    if state.get("active_run_id") or state.get("phase") == "generating":
        state.pop("active_run_id", None)
        state["phase"] = "partial"
        for page in state.get("pages", []):
            if page.get("status") == "generating":
                page.update(status="failed", stage="failed", error="任务已强制终止")
        state["revision"] = state.get("revision", 0) + 1
        project.image_deck = state
    for research in await session.scalars(
        select(TravelResearch).where(
            TravelResearch.project_id == project.id,
            TravelResearch.status.in_(["queued", "researching"]),
        )
    ):
        research.status, research.error_code = "failed", "cancelled"
    await session.commit()
    if not stopped:
        # Never claim completion while any targeted supervisor is still acknowledging its kill.
        raise HTTPException(503, "已封锁后续生成请求，正在确认进程退出，请再次点击强制终止")
    return {"status": "terminated", "runs": len(roots), "jobs": len(targets)}
