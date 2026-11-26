"""Replayable dispatch. Lost queue messages are reissued until a lease is claimed."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app.infrastructure.database.session import async_session_factory
from app.modules.agents.models import AgentDispatch, AgentRun


async def enqueue(session, run):
    existing = await session.scalar(select(AgentDispatch).where(AgentDispatch.run_id == run.id))
    if existing is None:
        session.add(AgentDispatch(run_id=run.id, attempts=0))
    else:
        existing.sent_at = None


async def flush(queue):
    if queue is None:
        return
    async with async_session_factory() as session:
        rows = (
            await session.scalars(
                select(AgentDispatch)
                .join(AgentRun, AgentRun.id == AgentDispatch.run_id)
                .where(
                    AgentRun.status == "queued",
                    (AgentDispatch.sent_at.is_(None))
                    | (AgentDispatch.sent_at < datetime.now(UTC) - timedelta(seconds=30)),
                )
                .order_by(AgentDispatch.created_at)
                .with_for_update(of=AgentDispatch, skip_locked=True)
                .limit(100)
            )
        ).all()
        for row in rows:
            try:
                run = await session.get(AgentRun, row.run_id)
                deferred = {}
                if not_before := run.state.get("not_before"):
                    deferred["_defer_until"] = datetime.fromisoformat(not_before)
                await queue.enqueue_job(
                    "execute_multi_agent_run",
                    str(row.run_id),
                    _job_id=f"multi-{row.run_id}-{row.attempts}",
                    **deferred,
                )
            except Exception:
                continue
            row.attempts += 1
            row.sent_at = datetime.now(UTC)
        await session.commit()
