"""Task leases and fencing; no project connection is held during external calls."""

import uuid
from datetime import UTC, datetime, timedelta

from app.infrastructure.database.session import async_session_factory
from app.modules.agents.models import AgentRun
from app.modules.agents.runtime import RunCancelled

LEASE_SECONDS = 45


async def fenced(session, run_id, owner, token):
    row = await session.get(AgentRun, run_id, with_for_update=True, populate_existing=True)
    if (
        not row
        or row.cancel_requested
        or row.status != "running"
        or row.lease_owner != owner
        or row.fencing_token != token
        or not row.lease_until
        or row.lease_until <= datetime.now(UTC)
    ):
        raise RunCancelled()
    return row


async def claim(run_id):
    async with async_session_factory() as session:
        # Always root -> child, matching scheduler and budget reservation order.
        info = await session.get(AgentRun, run_id)
        if not info:
            return None
        root = await session.get(
            AgentRun, info.root_run_id or info.id, with_for_update=True, populate_existing=True
        )
        row = (
            root
            if info.id == root.id
            else await session.get(AgentRun, run_id, with_for_update=True, populate_existing=True)
        )
        now = datetime.now(UTC)
        if (
            root.cancel_requested
            or row.cancel_requested
            or (
                row.root_run_id
                and root.status
                in {"completed", "failed", "cancelled", "budget_exhausted", "superseded"}
            )
            or row.status not in {"queued", "running"}
        ):
            return None
        if row.status == "running" and row.lease_until and row.lease_until > now:
            return None
        row.status, row.lease_owner = "running", uuid.uuid4().hex
        row.fencing_token += 1
        row.lease_until = now + timedelta(seconds=LEASE_SECONDS)
        await session.commit()
        return row


async def renew(run_id, owner, token):
    async with async_session_factory() as session:
        row = await fenced(session, run_id, owner, token)
        root = await session.get(AgentRun, row.root_run_id) if row.root_run_id else row
        from app.modules.agents.service import TERMINAL

        if root.cancel_requested or root.status in TERMINAL:
            raise RunCancelled()
        row.lease_until = datetime.now(UTC) + timedelta(seconds=LEASE_SECONDS)
        await session.commit()
