"""Root budget reservations and durable external-operation ledger."""

import copy
import uuid
from datetime import UTC, datetime

from sqlalchemy import func, select, text

from app.core.config import get_settings
from app.infrastructure.database.session import async_session_factory
from app.modules.agents.leases import fenced
from app.modules.agents.models import AgentCall, AgentRun
from app.modules.agents.runtime import BudgetExhausted, RunCancelled


class CapacityDeferred(Exception):
    pass


def root_limits(page_count, *, react=False, shared_page_count=0):
    cfg = get_settings()
    pages = max(1, page_count)
    shared = max(0, shared_page_count) if react else 0
    return {
        "model_calls": min(1000, (50 + pages * 36 + shared * 6) if react else (20 + pages * 18)),
        "tool_calls": 100 + pages * (64 if react else 20) + shared * 12,
        "tokens": min(
            cfg.agent_budget_max_tokens,
            cfg.agent_budget_base_tokens + cfg.agent_budget_tokens_per_page * (pages + shared),
        ),
        "images": pages * 6,
    }


def workflow_limits(run):
    """Shared preparation covers the full deck; image admission covers only targets."""
    shared = len(run.input.get("content_context", {}).get("pages", []))
    return root_limits(
        len(run.input.get("targets", [])) or run.input.get("page_count", 1),
        react=run.executor_version == "multi-react-v1",
        shared_page_count=shared,
    )


def check_limits(usage, limits, kind, tokens):
    key = {"model": "model_calls", "tool": "tool_calls", "image": "images"}[kind]
    label = {"model_calls": "模型调用次数", "tool_calls": "工具调用次数", "images": "图片次数"}[key]
    if usage.get(key, 0) + 1 > limits[key]:
        raise BudgetExhausted(
            f"{label}额度不足：已记录 {usage.get(key, 0):,}，上限 {limits[key]:,}",
            code=key,
            used=usage.get(key, 0),
            requested=1,
            limit=limits[key],
        )
    if usage.get("tokens", 0) + tokens > limits["tokens"]:
        raise BudgetExhausted(
            f"Token 额度不足：已记录 {usage.get('tokens', 0):,}（含未结算预留），"
            f"本次需预留 {tokens:,}，上限 {limits['tokens']:,}；已有候选已保留",
            code="tokens",
            used=usage.get("tokens", 0),
            requested=tokens,
            limit=limits["tokens"],
        )


async def reserve(run, kind, tokens=0):
    async with async_session_factory() as session:
        root = await session.get(AgentRun, run.root_run_id, with_for_update=True)
        await fenced(session, run.id, run.lease_owner, run.fencing_token)
        if root.cancel_requested or root.status not in {
            "waiting_dependencies",
            "running",
            "waiting_user",
        }:
            raise RunCancelled()
        state = copy.deepcopy(root.state)
        usage = state.setdefault(
            "usage", {"model_calls": 0, "tool_calls": 0, "tokens": 0, "images": 0}
        )
        limits = state["limits"]
        key = {"model": "model_calls", "tool": "tool_calls", "image": "images"}[kind]
        if kind in {"model", "image"}:
            # Serialize only quota admission, never the remote request itself.
            await session.execute(
                text("SELECT pg_advisory_xact_lock(:key)"),
                {"key": 3917301 if kind == "model" else 3917302},
            )
            active = await session.scalar(
                select(func.count(AgentCall.id))
                .join(AgentRun, AgentRun.id == AgentCall.run_id)
                .where(
                    AgentCall.kind == kind,
                    AgentCall.status == "reserved",
                    AgentRun.status == "running",
                    AgentRun.lease_until > datetime.now(UTC),
                )
            )
            cfg = get_settings()
            capacity = (
                cfg.skill_image_concurrency
                if kind == "image"
                else min(cfg.slide_concurrency, cfg.skill_llm_concurrency)
            )
            if active >= max(1, capacity):
                raise CapacityDeferred()
        check_limits(usage, limits, kind, tokens)
        usage[key] = usage.get(key, 0) + 1
        usage["tokens"] = usage.get("tokens", 0) + tokens
        usage["reserved_tokens"] = usage.get("reserved_tokens", 0) + tokens
        root.state = state
        call = AgentCall(
            id=uuid.uuid4(),
            root_run_id=root.id,
            run_id=run.id,
            kind=kind,
            status="reserved",
            reserved_tokens=tokens,
            data={"fencing_token": run.fencing_token},
        )
        session.add(call)
        await session.commit()
        return str(call.id)


async def settle(run, call_id, actual=None, data=None, status="completed"):
    async with async_session_factory() as session:
        root = await session.get(AgentRun, run.root_run_id, with_for_update=True)
        await fenced(session, run.id, run.lease_owner, run.fencing_token)
        call = await session.get(AgentCall, uuid.UUID(call_id), with_for_update=True)
        if call.run_id != run.id or call.status != "reserved":
            raise RunCancelled()
        if actual is not None:
            state = copy.deepcopy(root.state)
            state["usage"]["tokens"] += actual - call.reserved_tokens
            state["usage"]["reserved_tokens"] = max(
                0, state["usage"].get("reserved_tokens", 0) - call.reserved_tokens
            )
            root.state = state
            call.actual_tokens = actual
        call.status = status
        if data is not None:
            call.data = {**call.data, "result": data}
        await session.commit()
