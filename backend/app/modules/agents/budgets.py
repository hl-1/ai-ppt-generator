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


class TokenSettlementDeferred(CapacityDeferred):
    """Wait for live reservations to settle without cancelling their requests."""


class ImageSettlementDeferred(CapacityDeferred):
    """Wait for the currently reserved image slots to settle."""


def tracks_image_results(root):
    return root.input.get("execution_policy") == "fixed-image-v1"


async def image_accounting(session, root, *, delivery_id=None, close_stale=False):
    scope = (
        AgentCall.data["delivery_id"].as_string() == delivery_id
        if delivery_id
        else AgentCall.root_run_id == root.id
    )
    rows = (
        await session.execute(
            select(AgentCall, AgentRun)
            .join(AgentRun, AgentRun.id == AgentCall.run_id)
            .where(scope, AgentCall.kind == "image")
        )
    ).all()
    counts = {
        "image_attempts": len(rows),
        "image_completed": 0,
        "image_reserved": 0,
        "image_uncertain": 0,
        "image_resends": 0,
        "image_failed": 0,
    }
    now = datetime.now(UTC)
    for call, run in rows:
        status = call.status
        if status == "reserved" and (
            run.status != "running"
            or not run.lease_until
            or run.lease_until <= now
            or call.data.get("fencing_token") != run.fencing_token
        ):
            status = "external_outcome_unknown"
            if close_stale:
                call.status = status
        counter = {
            "completed": "image_completed",
            "reserved": "image_reserved",
            "external_outcome_unknown": "image_uncertain",
            "resend_authorized": "image_resends",
        }
        counts[counter.get(status, "image_failed")] += 1
    counts["images"] = counts["image_completed"] + counts["image_reserved"]
    return counts


async def refresh_image_accounting(session, root, *, close_stale=False):
    if not tracks_image_results(root):
        return
    state = copy.deepcopy(root.state)
    state.setdefault("usage", {}).update(
        await image_accounting(session, root, close_stale=close_stale)
    )
    root.state = state
    if delivery_id := root.input.get("delivery_id"):
        from app.modules.agents.models import AgentDelivery

        delivery = await session.get(AgentDelivery, uuid.UUID(delivery_id), with_for_update=True)
        if delivery:
            shared = copy.deepcopy(delivery.state)
            shared["usage"].update(await image_accounting(session, root, delivery_id=delivery_id))
            delivery.state = shared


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
    if run.input.get("execution_policy") == "fixed-image-v1":
        from app.modules.agents.delivery_policy import limits

        return limits(max(shared, run.input.get("page_count", 1)))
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


async def check_admission(session, root, usage, limits, kind, tokens, *, delivery_id=None):
    try:
        check_limits(usage, limits, kind, tokens)
    except BudgetExhausted as error:
        if (
            error.details["code"] == "images"
            and kind == "image"
            and tracks_image_results(root)
            and usage.get("image_reserved", 0)
            and usage.get("image_completed", 0) < limits["images"]
        ):
            raise ImageSettlementDeferred() from None
        if error.details["code"] != "tokens":
            raise
        scope = (
            AgentCall.data["delivery_id"].as_string() == delivery_id
            if delivery_id
            else AgentCall.root_run_id == root.id
        )
        pending = await session.scalar(
            select(func.coalesce(func.sum(AgentCall.reserved_tokens), 0))
            .join(AgentRun, AgentRun.id == AgentCall.run_id)
            .where(
                scope,
                AgentCall.kind == "model",
                AgentCall.status == "reserved",
                AgentCall.data["fencing_token"].as_integer() == AgentRun.fencing_token,
                AgentRun.status == "running",
                AgentRun.lease_until > datetime.now(UTC),
            )
        )
        # Unknown/ended requests remain charged. Only a live request can release
        # its reservation through settlement; no quota is granted speculatively.
        if pending and usage.get("tokens", 0) - pending + tokens <= limits["tokens"]:
            raise TokenSettlementDeferred() from None
        raise


async def refresh_token_accounting(session, root, *, close_stale=False):
    calls = list(
        await session.scalars(
            select(AgentCall).where(AgentCall.root_run_id == root.id, AgentCall.kind == "model")
        )
    )
    if close_stale:
        runs = {
            row.id: row
            for row in await session.scalars(
                select(AgentRun).where(AgentRun.id.in_([c.run_id for c in calls]))
            )
        }
        now = datetime.now(UTC)
        for call in calls:
            run = runs[call.run_id]
            if call.status == "reserved" and (
                run.status != "running"
                or not run.lease_until
                or run.lease_until <= now
                or call.data.get("fencing_token") != run.fencing_token
            ):
                call.status = "external_outcome_unknown"
    state = copy.deepcopy(root.state)
    usage = state.setdefault("usage", {})
    usage["actual_tokens"] = sum(c.actual_tokens or 0 for c in calls)
    usage["reserved_tokens"] = sum(c.reserved_tokens for c in calls if c.status == "reserved")
    usage["uncertain_tokens"] = sum(
        c.reserved_tokens for c in calls if c.actual_tokens is None and c.status != "reserved"
    )
    # Keep the original charged total, including all unknown provider outcomes.
    root.state = state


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
        track_images = kind == "image" and tracks_image_results(root)
        if track_images:
            usage.update(await image_accounting(session, root))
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
            if root.input.get("execution_policy") == "fixed-image-v1":
                capacity = (
                    cfg.skill_delivery_image_concurrency
                    if kind == "image"
                    else cfg.skill_delivery_text_concurrency
                )
            if active >= max(1, capacity):
                raise CapacityDeferred()
        delivery = None
        if delivery_id := root.input.get("delivery_id"):
            from app.modules.agents.models import AgentDelivery

            delivery = await session.get(
                AgentDelivery, uuid.UUID(delivery_id), with_for_update=True
            )
            if not delivery or delivery.project_id != root.project_id:
                raise RunCancelled()
            if datetime.now(UTC) >= delivery.deadline:
                raise BudgetExhausted("整稿达到提交后 600 秒期限", code="time_limit")
            shared = copy.deepcopy(delivery.state)
            if track_images:
                shared["usage"].update(
                    await image_accounting(session, root, delivery_id=delivery_id)
                )
            await check_admission(
                session,
                root,
                shared["usage"],
                shared["limits"],
                kind,
                tokens,
                delivery_id=delivery_id,
            )
            if kind in {"model", "image"} and not track_images:
                attempts = shared.setdefault("call_attempts", {})
                for scope in run.input.get("page_ids") or ["shared"]:
                    logical = f"{run.stage}:{scope}"
                    cap = 2 if run.stage in {"image", "review_image"} else 3
                    if (
                        run.stage == "review_image"
                        and root.input.get("execution_policy") == "fixed-image-v1"
                    ):
                        cap = 3
                    if attempts.get(logical, 0) >= cap:
                        raise BudgetExhausted("当前阶段达到交付调用上限", code="attempts")
                    attempts[logical] = attempts.get(logical, 0) + 1
            shared["usage"][key] = shared["usage"].get(key, 0) + 1
            if track_images:
                shared["usage"]["image_attempts"] += 1
                shared["usage"]["image_reserved"] += 1
            shared["usage"]["tokens"] = shared["usage"].get("tokens", 0) + tokens
            delivery.state = shared
        await check_admission(session, root, usage, limits, kind, tokens)
        usage[key] = usage.get(key, 0) + 1
        if track_images:
            usage["image_attempts"] += 1
            usage["image_reserved"] += 1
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
            data={
                "fencing_token": run.fencing_token,
                "delivery_id": root.input.get("delivery_id"),
                "stage": run.stage,
                "page_ids": run.input.get("page_ids", []),
                "input_hash": run.input_hash,
            },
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
        state = copy.deepcopy(root.state)
        if actual is not None:
            state["usage"]["tokens"] += actual - call.reserved_tokens
            if delivery_id := root.input.get("delivery_id"):
                from app.modules.agents.models import AgentDelivery

                delivery = await session.get(
                    AgentDelivery, uuid.UUID(delivery_id), with_for_update=True
                )
                shared = copy.deepcopy(delivery.state)
                shared["usage"]["tokens"] += actual - call.reserved_tokens
                delivery.state = shared
            call.actual_tokens = actual
        if call.kind == "model":
            usage = state["usage"]
            usage["reserved_tokens"] = max(
                0, usage.get("reserved_tokens", 0) - call.reserved_tokens
            )
            usage["actual_tokens"] = usage.get("actual_tokens", 0) + (actual or 0)
            usage["uncertain_tokens"] = usage.get("uncertain_tokens", 0) + (
                call.reserved_tokens if actual is None else 0
            )
        root.state = state
        call.status = status
        if data is not None:
            call.data = {**call.data, "result": data}
        if call.kind == "image":
            await refresh_image_accounting(session, root)
        await session.commit()
