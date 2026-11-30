"""Persistent DAG scheduling. Waiting roots never occupy a Worker slot."""

from __future__ import annotations

import copy
import uuid
from datetime import UTC, datetime, timedelta

from fastapi import HTTPException
from sqlalchemy import select

from app.core.config import get_settings
from app.core.skill_catalog import is_image_method, requires_sample
from app.infrastructure.database.session import async_session_factory
from app.modules.agents import outbox
from app.modules.agents.budgets import root_limits, workflow_limits
from app.modules.agents.contracts import fingerprint
from app.modules.agents.models import (
    AgentArtifact,
    AgentCall,
    AgentDependency,
    AgentMessage,
    AgentRun,
)
from app.modules.agents.registry import load_agent
from app.modules.agents.service import TERMINAL, add_event
from app.modules.projects.models import Project

VERSION = "multi-v1"
REACT_VERSION = "multi-react-v1"
ACTIVE = {"queued", "running", "pending", "waiting_dependencies", "waiting_user"}


def role_progress(children):
    return {
        role: {
            "total": sum(c.agent_role == role for c in children),
            "completed": sum(c.agent_role == role and c.status == "completed" for c in children),
            "failed": sum(
                c.agent_role == role and c.status in {"failed", "budget_exhausted", "superseded"}
                for c in children
            ),
            "blocked": sum(c.agent_role == role and c.status == "blocked" for c in children),
        }
        for role in ["coordinator", "researcher", "content", "design", "reviewer"]
    }


def enabled(body=None):
    requested = getattr(body, "execution_mode", None)
    return requested == "multi" or (requested != "single" and get_settings().multi_agent_enabled)


async def assert_admission(session, project, *, exclude=None, multi_only=False):
    active = await session.scalar(
        select(AgentRun.id).where(
            AgentRun.project_id == project.id,
            AgentRun.parent_run_id.is_(None),
            AgentRun.status.in_(ACTIVE),
            AgentRun.id != exclude if exclude else True,
            AgentRun.execution_mode == "multi" if multi_only else True,
        )
    )
    if active:
        raise HTTPException(409, "项目已有任务正在执行或等待处理，请完成或取消后重试")


def configure(run, project):
    """Called in the same transaction as domain admission and request creation."""
    from app.infrastructure.llm.client import chat_model_config
    from app.infrastructure.llm.skill import skill_model_config

    cfg = get_settings()
    run.execution_mode = "multi"
    use_react = (
        cfg.agent_react_enabled
        and run.input.get("image_action") != "review"
        and (
            not is_image_method(run.skill_name)
            or run.input.get("workflow_phase")
            or cfg.image_content_pipeline_enabled
        )
    )
    run.executor_version = REACT_VERSION if use_react else VERSION
    run.agent_role, run.stage = "coordinator", "planning"
    run.agent_spec = load_agent("coordinator").model_dump(mode="json")
    run.input = {
        **run.input,
        "audience": project.audience,
        "tone": project.tone,
        "user_id": str(project.user_id),
        "theme_id": project.theme_id,
        "theme_overrides": project.theme_overrides,
        "layout_mode": project.layout_mode,
        "content_density": project.content_density,
        "outline_revision": project.outline.revision if project.outline else None,
        "outline_pages": copy.deepcopy(project.outline.pages) if project.outline else [],
        "text_model_config": run.input.get("text_model_config")
        or (
            skill_model_config()
            if is_image_method(project.generation_method)
            else chat_model_config(cfg)
        ),
        "role_specs": {
            r: load_agent(r).model_dump(mode="json")
            for r in ["coordinator", "content", "design", "reviewer", "researcher"]
        },
        **({"image_pipeline_version": 4} if is_image_method(run.skill_name) else {}),
    }
    from app.modules.agents.fixed_image import POLICY

    delivery = (project.skill_session or {}).get("delivery", {})
    fixed = delivery.get("execution_policy") == POLICY or (
        cfg.skill_fixed_image_enabled
        and use_react
        and is_image_method(run.skill_name)
        and (
            run.input.get("image_action") in {"sample", "all", "slide"}
            or run.input.get("workflow_phase") == "outline_draft"
        )
    )
    if fixed:
        run.input = {**run.input, "execution_policy": POLICY}
        text_config = run.input["text_model_config"]
        if text_config.get("profile") != "unified":
            text_config["reasoning_effort"] = cfg.skill_delivery_reasoning_effort
        run.executor_version, use_react = REACT_VERSION, True
    if delivery.get("execution_policy") == POLICY:
        run.input = {**run.input, "execution_policy": POLICY, "delivery_id": delivery["id"]}
        if delivery.get("capacity"):
            run.input["delivery_capacity"] = copy.deepcopy(delivery["capacity"])
    if (
        is_image_method(run.skill_name)
        and (cfg.image_content_pipeline_enabled or delivery.get("execution_policy") == POLICY)
        and run.input.get("image_action") in {"sample", "all", "slide", "prepare"}
    ):
        from app.modules.image_decks.content_center import project_context

        run.input["image_pipeline_version"] = 6 if use_react else 5
        run.input["content_context"] = project_context(project)
        run.input["content_context"]["text_model_config"] = run.input["text_model_config"]
        run.input["content_context"]["role_specs"] = {
            r: run.input["role_specs"][r]
            for r in ("coordinator", "content", "reviewer", "researcher")
        }
        if run.instruction.strip():
            run.input["content_context"]["instructions"].append(run.instruction.strip())
    timeout = (
        cfg.skill_deck_timeout_seconds
        if is_image_method(run.skill_name)
        else cfg.agent_timeout_seconds
    )
    run.deadline = datetime.now(UTC) + timedelta(seconds=timeout)
    if fixed:
        run.deadline = datetime.now(UTC) + timedelta(seconds=600)
    if delivery.get("execution_policy") == POLICY:
        run.deadline = datetime.fromisoformat(delivery["deadline"])
    run.input_hash = fingerprint(run.input)
    run.state = {
        **run.state,
        "limits": workflow_limits(run),
        "budget_policy_version": 4 if use_react else 2,
        "usage": {
            "model_calls": 0,
            "tool_calls": 0,
            "tokens": 0,
            "images": 0,
            "reserved_tokens": 0,
        },
        "repair_round": 0,
    }


async def node(session, root, key, role, stage, data, deps=()):
    if delivery_id := root.input.get("delivery_id"):
        from app.modules.agents.models import AgentDelivery
        from app.modules.agents.runtime import BudgetExhausted

        delivery = await session.get(AgentDelivery, uuid.UUID(delivery_id), with_for_update=True)
        memory = copy.deepcopy(delivery.state)
        scopes = data.get("page_ids") or [data.get("page_id") or "shared"]
        for scope in scopes:
            logical_key = f"{stage}:{scope}"
            attempts = memory.setdefault("attempts", {}).get(logical_key, 0)
            cap = 2 if stage in {"image", "review_image"} else 3
            if stage == "review_image" and root.input.get("execution_policy") == "fixed-image-v1":
                cap = 3  # Initial image, one local text correction, one redraw.
            if attempts >= cap:
                raise BudgetExhausted("当前阶段达到交付修复上限", code="attempts")
            memory["attempts"][logical_key] = attempts + 1
        delivery.state = memory
    if page_id := data.get("page_id"):
        page = root.input.get("payloads", {}).get(page_id) or next(
            (p for p in root.input.get("pages", []) if p["id"] == page_id), {}
        )
        data = {
            **data,
            "page_title": page.get("page_title") or page.get("title"),
            "page_position": page.get("position"),
        }
    spec = root.input["role_specs"][role]
    skill_name = {
        "coordinator": "outline-planning",
        "content": "slide-content",
        "design": "slide-design",
        "reviewer": "deck-review",
        "researcher": "material-research",
    }[role]
    skill = spec["skills"][skill_name]
    child = AgentRun(
        id=uuid.uuid4(),
        project_id=root.project_id,
        conversation_id=root.conversation_id,
        request_key=f"node:{root.id}:{fingerprint(key)[:32]}",
        skill_name=skill_name,
        skill=skill,
        execution_mode="multi",
        executor_version=root.executor_version,
        root_run_id=root.id,
        parent_run_id=root.id,
        agent_role=role,
        stage=stage,
        task_key=key,
        agent_spec=spec,
        input=copy.deepcopy(data),
        input_hash=fingerprint(
            {"root": root.input_hash, "key": key, "data": data, "deps": [str(d) for d in deps]}
        ),
        instruction=root.instruction,
        status="pending",
        state={},
        event_seq=0,
        attempt=1,
        deadline=root.deadline,
    )
    session.add(child)
    await session.flush()
    for dep in deps:
        session.add(AgentDependency(upstream_id=dep, downstream_id=child.id))
    return child


async def initialize(run):
    """Freeze actual confirmed targets once; retries reuse this manifest."""
    if run.state.get("graph_initialized"):
        return
    from app.modules.agents import fixed_image

    if fixed_image.enabled(run) and run.input.get("workflow_phase"):
        from app.modules.agents.leases import fenced

        async with async_session_factory() as session:
            root = await fenced(session, run.id, run.lease_owner, run.fencing_token)
            root.state = fixed_image.initial_state(root.state, [])
            root.status = "waiting_dependencies"
            root.lease_owner, root.lease_until = None, None
            await session.commit()
        return
    if run.input.get("preparation_only"):
        from app.modules.agents.leases import fenced
        from app.modules.agents.react_scheduler import initialize_react_graph

        async with async_session_factory() as session:
            root = await fenced(session, run.id, run.lease_owner, run.fencing_token)
            await initialize_react_graph(session, root)
            await session.commit()
        return
    if run.input.get("workflow_phase") in {"outline_proposal", "outline_draft"}:
        from app.modules.agents.presentation_workflow import initialize_preparation

        return await initialize_preparation(run)
    payloads, revisions = {}, {}
    if run.skill_name == "slide-writing":
        from app.modules.agents.adapters import prepare_domain
        from app.modules.agents.runtime import execution_context
        from app.modules.decks.tasks import _load_context, page_payload

        state = await prepare_domain(run, "deck")
        run.state = copy.deepcopy(execution_context.get().state)
        deck = await _load_context(run.project_id)
        if deck is None:
            raise ValueError("已确认大纲不存在")
        targets = state["slide_ids"]
        async with async_session_factory() as session:
            from app.modules.decks.models import Slide

            for sid in targets:
                slide = await session.get(Slide, uuid.UUID(sid))
                revisions[sid] = slide.revision
                payloads[sid] = page_payload(deck, uuid.UUID(sid)).model_dump(mode="json")
    else:
        targets = run.input["targets"]
        async with async_session_factory() as session:
            project = await session.get(Project, run.project_id)
            state = project.image_deck
            sample = next((p for p in state["pages"] if p["id"] == state.get("sample_id")), None)
            from app.infrastructure.storage.media import media_key_from_url

            continuation = run.input.get("continuation_sample")
            run.input = {
                **run.input,
                "sample_key": media_key_from_url(continuation["version"]["url"])
                if continuation
                else media_key_from_url(sample.get("url", ""))
                if sample and state.get("sample_approved")
                else None,
                "sample_version": continuation["version"]["id"]
                if continuation
                else sample.get("selected_version")
                if sample and state.get("sample_approved")
                else None,
            }
    if not targets:
        raise ValueError("所有页面均已生成，如需重做请选择整份重新生成")
    async with async_session_factory() as session:
        project = await session.get(Project, run.project_id, with_for_update=True)
        root = await session.get(AgentRun, run.id, with_for_update=True)
        from app.modules.agents.leases import fenced

        await fenced(session, root.id, run.lease_owner, run.fencing_token)
        if root.state.get("graph_initialized"):
            return
        root.input = {**run.input, "payloads": payloads, "revisions": revisions, "targets": targets}
        root.input_hash = fingerprint(root.input)
        if fixed_image.enabled(root):
            root.state = fixed_image.initial_state(root.state, targets)
            root.status = "waiting_dependencies"
            root.lease_owner, root.lease_until = None, None
            await session.commit()
            return
        if root.executor_version == REACT_VERSION and root.input.get("image_action") != "review":
            from app.modules.agents.react_scheduler import initialize_react_graph

            await initialize_react_graph(session, root)
            await session.commit()
            return
        if root.input.get("image_action") == "review":
            from app.modules.image_decks.review_jobs import initialize_reviews

            await initialize_reviews(session, root)
            await session.commit()
            return
        if root.input.get("image_pipeline_version", 1) >= 5:
            from app.modules.image_decks.content_pipeline import initialize_content_graph

            await initialize_content_graph(session, root)
            await session.commit()
            return
        plan = await node(session, root, "plan", "coordinator", "plan", {})
        admission = plan
        if root.input.get("continuation_sample"):
            admission = await node(
                session,
                root,
                "sample-review",
                "reviewer",
                "sample_review",
                {"page_id": root.input["continuation_sample"]["page_id"]},
                [plan.id],
            )
        combined = root.input.get("sample_planning") == "combined"
        bundle = None
        if combined:
            bundle = await node(
                session,
                root,
                "sample-bundle",
                "design",
                "sample_bundle",
                {"page_id": targets[0]},
                [admission.id],
            )
        evidence = None
        if root.input.get("sources") and not combined:
            evidence = await node(
                session, root, "evidence", "researcher", "evidence", {}, [admission.id]
            )
        global_design = None
        if is_image_method(root.skill_name):
            global_design = await node(
                session,
                root,
                "visual-system",
                "design",
                "visual_system",
                {},
                [bundle.id] if bundle else [admission.id],
            )
        graph = {
            "graph_initialized": True,
            "targets": targets,
            "content": {},
            "design": {},
            "image": {},
            "reviews": {},
            "visual_plan": {},
        }
        for sid in targets:
            data = {
                "page_id": sid,
                "feedback": None,
                "round": 0,
                "local_round": 0,
                "reuse_saved": sid in root.input.get("saved_candidates", {}),
            }
            content = await node(
                session,
                root,
                f"content:{sid}:0",
                "content",
                "content",
                data,
                [bundle.id]
                if bundle
                else [
                    plan.id,
                    *([admission.id] if admission.id != plan.id else []),
                    *([evidence.id] if evidence else []),
                ],
            )
            graph["content"][sid] = str(content.id)
        preflight = None
        if global_design and root.input.get("image_pipeline_version", 1) >= 4:
            preflight = await node(
                session,
                root,
                "content-review:0",
                "reviewer",
                "content_review",
                {},
                [uuid.UUID(v) for v in graph["content"].values()],
            )
            graph["preflight_task"] = str(preflight.id)
        for sid in targets:
            data = {
                "page_id": sid,
                "feedback": None,
                "round": 0,
                "local_round": 0,
                "reuse_saved": sid in root.input.get("saved_candidates", {}),
            }
            content_id = uuid.UUID(graph["content"][sid])
            if global_design:
                design = await node(
                    session,
                    root,
                    f"design:{sid}:0",
                    "design",
                    "visual_plan",
                    data,
                    [
                        content_id,
                        global_design.id,
                        *([bundle.id] if bundle else []),
                        *([preflight.id] if preflight else []),
                    ],
                )
                image = await node(
                    session, root, f"image:{sid}:0:0", "design", "image", data, [design.id]
                )
                review = await node(
                    session,
                    root,
                    f"visual-review:{sid}:0:0",
                    "reviewer",
                    "review_image",
                    data,
                    [image.id, global_design.id],
                )
                graph["visual_plan"][sid], graph["image"][sid], graph["reviews"][sid] = (
                    str(design.id),
                    str(image.id),
                    str(review.id),
                )
            else:
                design = await node(
                    session, root, f"design:{sid}:0", "design", "design", data, [content_id]
                )
                design = await node(
                    session, root, f"assets:{sid}:0", "design", "assets", data, [design.id]
                )
            graph["design"][sid] = str(design.id)
        actual_pages = max(1, len(targets))
        root.state = {
            **root.state,
            **graph,
            "limits": root_limits(actual_pages),
        }
        root.status, root.stage = "waiting_dependencies", "content"
        root.lease_owner, root.lease_until = None, None
        await add_event(
            session,
            root,
            "graph_ready",
            {"message": "协作计划已保存，正在分派角色任务", "total": len(targets)},
        )
        await session.commit()


async def finish_root(session, project, root, status, error=None):
    if status == "completed" and root.input.get("knowledge_context_id"):
        from app.modules.knowledge.context import validate_project

        await validate_project(session, project)
    if (
        status == "completed"
        and root.input.get("delivery_id")
        and not root.input.get("workflow_phase")
        and root.input.get("image_action") == "all"
        and (
            datetime.now(UTC) >= root.deadline
            or not project.image_deck.get("delivery", {}).get("available_at")
        )
    ):
        status, error = "failed", "未在交付期限内完成可下载文件"
    # Fence live workers before publishing a terminal root. Pending nodes remain
    # available to explicit recovery, but no worker may keep updating its clock.
    live = (
        await session.scalars(
            select(AgentRun)
            .where(AgentRun.root_run_id == root.id, AgentRun.status.in_(["queued", "running"]))
            .with_for_update()
        )
    ).all()
    for child in live:
        child.status, child.finish_reason = "cancelled", "root_stopped"
        child.fencing_token += 1
        child.lease_owner, child.lease_until = None, None
        await add_event(session, child, "cancelled", {"message": "根任务已结束，停止当前阶段"})
    from app.modules.agents.budgets import refresh_image_accounting, refresh_token_accounting

    await refresh_token_accounting(session, root, close_stale=True)
    await refresh_image_accounting(session, root, close_stale=True)
    root.status, root.finish_reason, root.error = status, status, error
    root.lease_owner, root.lease_until = None, None
    if root.input.get("preparation_only"):
        if project.outline and project.outline.content_preparation.get(
            "context_hash"
        ) == root.input.get("preparation_hash"):
            if status != "completed":
                project.outline.content_preparation = {
                    **project.outline.content_preparation,
                    "status": "failed",
                    "message": error or "内容准备已停止，已完成内容仍可复用",
                }
    elif root.input.get("workflow_phase"):
        if status != "completed" and root.input["workflow_phase"] == "outline_proposal":
            project.outline_proposal = {
                **project.outline_proposal,
                "status": "cancelled" if status == "cancelled" else "failed",
                "error": error,
            }
        elif status != "completed" and project.outline and project.outline.status == "generating":
            project.outline.status = "cancelled" if status == "cancelled" else "failed"
            project.outline.error = error
    elif is_image_method(root.skill_name):
        from app.modules.image_decks.service import finish_image_run

        await finish_image_run(session, project, root, status, error)
        state = copy.deepcopy(project.image_deck)
        state["workflow_review"] = {"run_id": str(root.id), "status": status, "error": error}
        if status != "completed":
            state["phase"] = "partial"
            project.status = "outline_ready"
        project.image_deck = state
    elif project.status == "generating":
        project.status = "ready" if status == "completed" else "outline_ready"
    root.state = {
        **root.state,
        "progress": error or ("协作已完成" if status == "completed" else "协作已停止"),
    }
    if status == "completed":
        root.state.pop("failure", None)
    from app.modules.agents.delivery_policy import automatic

    handoff_error = None
    if automatic(project) and root.input.get("delivery_id"):
        choices = copy.deepcopy(project.skill_session)
        delivery = choices["delivery"]
        if status != "completed":
            delivery.update(status=status, error=error)
            if delivery.get("submitted_at"):
                delivery["elapsed_seconds"] = round(
                    (
                        datetime.now(UTC) - datetime.fromisoformat(delivery["submitted_at"])
                    ).total_seconds(),
                    3,
                )
            project.skill_session = choices
        elif root.input.get("workflow_phase") == "outline_draft":
            from app.modules.agents.schemas import RunCreate
            from app.modules.image_decks.service import create_image_run

            if not project.outline or not 1 <= len(project.outline.pages) <= 20:
                handoff_error = "自动整稿大纲须在 20 页以内"
            elif (
                root.input.get("delivery_capacity")
                and len(project.outline.pages) != root.input["page_count"]
            ):
                handoff_error = "自动整稿大纲页数与提交页数不一致"
            else:
                project.outline.status = "confirmed"
                project.status = "outline_ready"
                await session.flush()
                try:
                    await create_image_run(
                        session,
                        project,
                        RunCreate(
                            skill=project.generation_method,
                            execution_mode="multi",
                            image_action="all",
                            request_key=f"delivery:{choices['delivery']['id']}:images",
                        ),
                        commit=False,
                    )
                except HTTPException as failure:
                    handoff_error = str(failure.detail)
            if handoff_error:
                choices["delivery"].update(status="failed", error=handoff_error)
                project.skill_session = choices
                status, error = "failed", handoff_error
                root.status = root.finish_reason = status
                root.error = error
                root.state = {**root.state, "progress": error}
        elif root.input.get("image_action") == "all":
            artifact = project.image_deck.get("delivery", {})
            available_at = artifact["available_at"]
            delivery.update(
                status="available",
                available_at=available_at,
                error=None,
                elapsed_seconds=round(
                    (
                        datetime.fromisoformat(available_at)
                        - datetime.fromisoformat(delivery["submitted_at"])
                    ).total_seconds(),
                    3,
                ),
            )
            project.skill_session = choices
    session.add(
        AgentMessage(
            conversation_id=root.conversation_id,
            run_id=root.id,
            role="assistant",
            content=root.state["progress"],
            details={"status": status},
        )
    )
    await add_event(
        session,
        root,
        status,
        {"message": root.state["progress"], "usage": root.state.get("usage", {})},
    )


async def cancel_tree(session, root):
    rows = (
        await session.scalars(
            select(AgentRun).where(AgentRun.root_run_id == root.id).with_for_update()
        )
    ).all()
    for child in rows:
        if child.status not in TERMINAL:
            child.cancel_requested = True
            child.status, child.finish_reason = "cancelled", "cancelled"
            child.fencing_token += 1
            child.lease_owner, child.lease_until = None, None
    root.cancel_requested = True


async def block_dependents(session, root, children, deps):
    """Stop only the unstarted descendants of failed/stopped tasks."""
    by_id = {c.id: c for c in children}
    downstream = {}
    for dep in deps:
        downstream.setdefault(dep.upstream_id, []).append(dep.downstream_id)
    stopped = [c.id for c in children if c.status in TERMINAL - {"completed"}]
    while stopped:
        upstream_id = stopped.pop()
        for child_id in downstream.get(upstream_id, []):
            child = by_id[child_id]
            if child.status != "pending":
                continue
            child.status, child.finish_reason = "blocked", "upstream_failed"
            child.error = "前序任务失败或已停止，本任务未执行"
            await add_event(
                session,
                child,
                "blocked",
                {"message": child.error, "upstream_run_id": str(upstream_id)},
            )
            await add_event(
                session,
                root,
                "child_blocked",
                {"message": child.error, "child_run_id": str(child.id)},
            )
            stopped.append(child.id)


async def advance(root_id):
    async with async_session_factory() as session:
        info = await session.get(AgentRun, root_id)
        if not info:
            return
        project = await session.get(Project, info.project_id, with_for_update=True)
        root = await session.get(AgentRun, root_id, with_for_update=True, populate_existing=True)
        if root.status in TERMINAL or not root.state.get("graph_initialized"):
            return
        if root.cancel_requested:
            await cancel_tree(session, root)
            await finish_root(session, project, root, "cancelled")
            await session.commit()
            return
        children = (
            await session.scalars(
                select(AgentRun).where(AgentRun.root_run_id == root.id).with_for_update()
            )
        ).all()
        by_id = {str(c.id): c for c in children}
        now = datetime.now(UTC)
        state = copy.deepcopy(root.state)
        for child in children:
            if child.status == "running" and child.lease_until and child.lease_until <= now:
                uncertain = await session.scalar(
                    select(AgentCall).where(
                        AgentCall.run_id == child.id,
                        AgentCall.kind == "image",
                        AgentCall.status == "reserved",
                    )
                )
                stale_calls = (
                    await session.scalars(
                        select(AgentCall).where(
                            AgentCall.run_id == child.id,
                            AgentCall.kind == "model",
                            AgentCall.status == "reserved",
                        )
                    )
                ).all()
                for call in stale_calls:
                    call.status = "outcome_unknown"
                child.fencing_token += 1
                child.lease_owner, child.lease_until = None, None
                if uncertain:
                    uncertain.status = "external_outcome_unknown"
                    child.status = "waiting_user"
                    if not root.input.get("delivery_capacity"):
                        state.setdefault("paused_at", now.isoformat())
                    child.error = "生图请求结果不确定，重发可能再次计费"
                else:
                    child.status = "queued"
                    child.attempt += 1
                    await outbox.enqueue(session, child)
        if root.input.get("execution_policy") == "fixed-image-v1":
            from app.modules.agents.budgets import refresh_image_accounting

            root.state = state
            await refresh_image_accounting(session, root)
            state = copy.deepcopy(root.state)
        if (
            root.input.get("execution_policy") == "fixed-image-v1"
            and root.input.get("delivery_id")
            and root.deadline <= now
        ):
            await cancel_tree(session, root)
            root.cancel_requested = False
            await finish_root(
                session, project, root, "budget_exhausted", "达到 600 秒交付期限，已保存完成产物"
            )
            await session.commit()
            return
        if not root.input.get("delivery_capacity") and any(
            c.status == "waiting_user" for c in children
        ):
            root.status = "waiting_user"
            state.setdefault("paused_at", now.isoformat())
            state["progress"] = "有外部请求结果待确认，请查看任务详情"
            state["role_progress"] = role_progress(children)
            root.state = state
            await session.commit()
            return
        if root.deadline and now >= root.deadline:
            await cancel_tree(session, root)
            root.cancel_requested = False
            await finish_root(
                session, project, root, "budget_exhausted", "整稿达到阶段耗时上限，已保存候选结果"
            )
            await session.commit()
            return
        from app.modules.agents import fixed_image

        if fixed_image.enabled(root):
            from app.modules.agents.runtime import BudgetExhausted

            try:
                await fixed_image.advance(session, project, root, state, children, now)
            except BudgetExhausted as error:
                root.state = {**root.state, "failure": error.details}
                await finish_root(session, project, root, "budget_exhausted", str(error))
            await session.commit()
            return
        if root.executor_version == REACT_VERSION:
            from app.modules.agents.react_scheduler import advance_react_graph

            await advance_react_graph(session, project, root, state, children, now)
            await session.commit()
            return
        if root.input.get("workflow_phase"):
            from app.modules.agents.presentation_workflow import advance_preparation

            return await advance_preparation(session, project, root)
        failed = [c for c in children if c.status in {"failed", "budget_exhausted", "superseded"}]
        if failed:
            # Continue independent branches, but never publish a partial manifest as complete.
            state["progress"] = "部分任务失败，独立页面仍可继续；完成后可补做失败任务"
        root.status = "waiting_dependencies"
        running = next((c for c in children if c.status in {"queued", "running"}), None)
        root.stage = running.stage if running else "review"
        if state.get("content_groups"):
            from app.modules.image_decks.content_pipeline import advance_content_groups

            await advance_content_groups(session, root, state, children)
            by_id = {str(c.id): c for c in children}
        if root.input.get("image_action") == "review" and state.get("review_pipeline_version") == 2:
            from app.modules.image_decks.review_jobs import advance_reviews

            root.state = state
            await advance_reviews(session, project, root, children)
            await session.commit()
            return
        if state.get("preflight_task"):
            preflight = by_id[state["preflight_task"]]
            if preflight.status == "completed":
                errors = [i for i in preflight.result["issues"] if i["severity"] == "error"]
                if errors and root.input.get("image_action") == "review":
                    await cancel_tree(session, root)
                    root.cancel_requested = False
                    await finish_root(
                        session,
                        project,
                        root,
                        "failed",
                        "复核发现来源或文案问题，图片已保留；请查看审核意见并补充材料或修改文案",
                    )
                    root.state = {**root.state, **state, "progress": root.error}
                    await session.commit()
                    return
                if errors and state.get("preflight_round", 0) < 2:
                    await repair_preflight(session, root, state, children, errors)
                    by_id = {str(c.id): c for c in children}
                elif errors:
                    await cancel_tree(session, root)
                    root.cancel_requested = False
                    await finish_root(
                        session,
                        project,
                        root,
                        "failed",
                        "生图前来源校验未通过，未发送生图请求；请补充材料或修改文案",
                    )
                    root.state = {**root.state, **state, "progress": root.error}
                    await session.commit()
                    return
        # Persisted visual repair: exactly one local regeneration for each page generation round.
        for sid, rid in list(state.get("reviews", {}).items()):
            review = by_id[rid]
            if (
                review.status == "completed"
                and not review.result["acceptable"]
                and review.input.get("local_round", 0) == 0
                and root.input.get("image_action") != "review"
            ):
                data = {
                    **review.input,
                    "local_round": 1,
                    "feedback": review.result,
                    "reuse_saved": False,
                }
                rnd = data["round"]
                image = await node(
                    session,
                    root,
                    f"image:{sid}:{rnd}:1",
                    "design",
                    "image",
                    data,
                    [uuid.UUID(state["visual_plan"][sid]), review.id],
                )
                global_row = next(c for c in children if c.stage == "visual_system")
                new = await node(
                    session,
                    root,
                    f"visual-review:{sid}:{rnd}:1",
                    "reviewer",
                    "review_image",
                    data,
                    [image.id, global_row.id],
                )
                state["image"][sid], state["reviews"][sid] = str(image.id), str(new.id)
                children.extend([image, new])
                by_id[str(image.id)] = image
                by_id[str(new.id)] = new
        finals = state.get("reviews") or state["design"]
        if all(by_id[v].status == "completed" for v in finals.values()):
            if not state.get("review_task"):
                review = await node(
                    session,
                    root,
                    f"review:{state['repair_round']}",
                    "reviewer",
                    "review",
                    {},
                    [uuid.UUID(v) for v in finals.values()],
                )
                state["review_task"] = str(review.id)
                children.append(review)
                by_id[str(review.id)] = review
            report = by_id[state["review_task"]]
            if report.status == "completed":
                errors = [i for i in report.result["issues"] if i["severity"] == "error"]
                if errors and root.input.get("image_action") == "review":
                    await finish_root(
                        session,
                        project,
                        root,
                        "failed",
                        "复核发现画面问题，图片已保留；请查看审核意见并单独修复",
                    )
                elif errors and root.input.get("image_pipeline_version", 1) >= 4:
                    await finish_root(
                        session,
                        project,
                        root,
                        "failed",
                        "图片修正后仍未通过画面检查，已保存候选；来源校验已通过",
                    )
                elif errors and state["repair_round"] < 2:
                    await repair(session, root, state, children, errors)
                elif errors:
                    await finish_root(
                        session,
                        project,
                        root,
                        "failed",
                        "两轮修复后仍有问题，请查看审核报告与候选结果",
                    )
                else:
                    await commit_results(session, project, root, state, by_id, report)
        by_id = {str(c.id): c for c in children}
        # Per-root admission follows configured provider capacity; global paid-call gates remain.
        await session.flush()
        deps = (
            await session.scalars(
                select(AgentDependency)
                .join(AgentRun, AgentRun.id == AgentDependency.downstream_id)
                .where(AgentRun.root_run_id == root.id)
            )
        ).all()
        await block_dependents(session, root, children, deps)
        failed = [c for c in children if c.status in {"failed", "budget_exhausted", "superseded"}]
        cfg = get_settings()
        limits = (
            {
                "text": max(1, min(cfg.slide_concurrency, cfg.skill_llm_concurrency)),
                "image": max(1, cfg.skill_image_concurrency),
            }
            if is_image_method(root.skill_name)
            else {"text": max(1, cfg.slide_concurrency)}
        )

        def group(child):
            return "image" if "image" in limits and child.stage == "image" else "text"

        active = [c for c in children if c.status in {"queued", "running"}]
        ready = [
            c
            for c in children
            if c.status == "pending"
            and (
                not c.state.get("not_before")
                or datetime.fromisoformat(c.state["not_before"]) <= now
            )
            and all(
                by_id[str(d.upstream_id)].status == "completed"
                for d in deps
                if d.downstream_id == c.id
            )
        ]
        # Balance text stages so later content pages cannot starve behind a long design/review.
        # Images have their own slots and never displace text work. Global call gates still apply.
        priority = {
            "plan": 0,
            "sample_review": 0,
            "evidence": 0,
            "visual_system": 0,
            "visual_plan": 1,
            "review_image": 2,
            "content": 3,
        }
        while ready and root.status not in TERMINAL:
            eligible = [
                c for c in ready if sum(group(a) == group(c) for a in active) < limits[group(c)]
            ]
            if not eligible:
                break
            child = min(
                eligible,
                key=lambda c: (
                    sum(a.stage == c.stage for a in active),
                    priority.get(c.stage, 4),
                    c.input.get("page_position") or 0,
                    c.created_at,
                    str(c.id),
                ),
            )
            parents = [d for d in deps if d.downstream_id == child.id]
            if child.stage not in {"content_batch", "content_research"} and any(
                by_id[str(d.upstream_id)].stage in {"content_review", "content_batch_review"}
                and any(
                    i["severity"] == "error" for i in by_id[str(d.upstream_id)].result["issues"]
                )
                for d in parents
            ):
                ready.remove(child)
                continue
            for dep in parents:
                artifact = await session.scalar(
                    select(AgentArtifact)
                    .where(AgentArtifact.run_id == dep.upstream_id)
                    .order_by(AgentArtifact.created_at.desc())
                )
                dep.artifact_id = artifact.id
            child.status = "queued"
            await outbox.enqueue(session, child)
            active.append(child)
            ready.remove(child)
        unfinished = [c for c in children if c.status in {"running", "queued", "pending"}]
        runnable = [c for c in unfinished if c.status in {"running", "queued"}]
        deferred = any(
            c.status == "pending"
            and all(
                by_id[str(d.upstream_id)].status == "completed"
                for d in deps
                if d.downstream_id == c.id
            )
            for c in children
        )
        if failed and not runnable and not deferred and root.status not in TERMINAL:
            exhausted = next((c for c in failed if c.status == "budget_exhausted"), None)
            await finish_root(
                session,
                project,
                root,
                "budget_exhausted" if exhausted else "failed",
                (exhausted or failed[0]).error or "子任务失败，已有候选已保留",
            )
        state["role_progress"] = role_progress(children)
        state["progress"] = (
            root.state.get("progress", "")
            if root.status in TERMINAL
            else state.get("progress", "各角色正在协作")
        )
        root.state = state
        await session.commit()


async def repair_preflight(session, root, state, children, issues):
    """Repair only source-bound copy before any page is allowed to reach the image provider."""
    rnd = state.get("preflight_round", 0) + 1
    state["preflight_round"] = rnd
    grouped = {}
    for issue in issues:
        if issue["page_id"] not in state["targets"]:
            raise ValueError("来源审核引用未授权页面")
        grouped.setdefault(issue["page_id"], []).append(issue)
    for sid, feedback in grouped.items():
        data = {"page_id": sid, "feedback": feedback, "round": rnd, "local_round": 0}
        deps = [uuid.UUID(state["content"][sid])]
        if any(i["owner"] == "researcher" for i in feedback):
            evidence = await node(
                session,
                root,
                f"preflight-evidence:{sid}:{rnd}",
                "researcher",
                "evidence",
                data,
                deps,
            )
            children.append(evidence)
            deps.append(evidence.id)
        content = await node(
            session, root, f"preflight-content:{sid}:{rnd}", "content", "content", data, deps
        )
        state["content"][sid] = str(content.id)
        children.append(content)
    preflight = await node(
        session,
        root,
        f"content-review:{rnd}",
        "reviewer",
        "content_review",
        {},
        [uuid.UUID(v) for v in state["content"].values()],
    )
    state["preflight_task"] = str(preflight.id)
    children.append(preflight)
    global_row = next(c for c in children if c.stage == "visual_system")
    by_id = {str(c.id): c for c in children}
    for sid in state["targets"]:
        # All these branches still wait on the failed preflight and have made no requests.
        for mapping in ("visual_plan", "image", "reviews"):
            old = by_id[state[mapping][sid]]
            if old.status != "pending":
                raise ValueError("生图前审核的下游任务已提前启动")
            old.status, old.finish_reason = "cancelled", "content_revised"
        data = {
            "page_id": sid,
            "feedback": None,
            "round": rnd,
            "local_round": 0,
            "reuse_saved": sid not in grouped
            and by_id[state["image"][sid]].input.get("reuse_saved", False),
        }
        design = await node(
            session,
            root,
            f"preflight-design:{sid}:{rnd}",
            "design",
            "visual_plan",
            data,
            [uuid.UUID(state["content"][sid]), global_row.id, preflight.id],
        )
        image = await node(
            session, root, f"image:{sid}:{rnd}:0", "design", "image", data, [design.id]
        )
        review = await node(
            session,
            root,
            f"visual-review:{sid}:{rnd}:0",
            "reviewer",
            "review_image",
            data,
            [image.id, global_row.id],
        )
        state["visual_plan"][sid] = state["design"][sid] = str(design.id)
        state["image"][sid], state["reviews"][sid] = str(image.id), str(review.id)
        children.extend([design, image, review])
    await add_event(
        session,
        root,
        "content_repair_planned",
        {"message": f"来源校验未通过，先修正文案（第 {rnd} 轮），尚未发送生图请求"},
    )


async def repair(session, root, state, children, issues):
    state["repair_round"] += 1
    rnd = state["repair_round"]
    grouped = {}
    for issue in issues:
        if issue["page_id"] not in state["targets"]:
            raise ValueError("审核报告包含未授权页面")
        grouped.setdefault(issue["page_id"], []).append(issue)
    for sid, feedback in grouped.items():
        data = {"page_id": sid, "feedback": feedback, "round": rnd, "local_round": 0}
        content_id = uuid.UUID(state["content"][sid])
        created = []
        if any(i["owner"] in {"content", "researcher"} for i in feedback):
            deps = [content_id]
            if any(i["owner"] == "researcher" for i in feedback):
                evidence = await node(
                    session, root, f"evidence:{sid}:{rnd}", "researcher", "evidence", data, deps
                )
                created.append(evidence)
                deps = [evidence.id, content_id]
            content = await node(
                session, root, f"content:{sid}:{rnd}", "content", "content", data, deps
            )
            content_id = content.id
            state["content"][sid] = str(content.id)
            created.append(content)
        if is_image_method(root.skill_name):
            global_row = next(c for c in children if c.stage == "visual_system")
            design = await node(
                session,
                root,
                f"design:{sid}:{rnd}",
                "design",
                "visual_plan",
                data,
                [content_id, global_row.id],
            )
            image = await node(
                session, root, f"image:{sid}:{rnd}:0", "design", "image", data, [design.id]
            )
            review = await node(
                session,
                root,
                f"visual-review:{sid}:{rnd}:0",
                "reviewer",
                "review_image",
                data,
                [image.id, global_row.id],
            )
            state["visual_plan"][sid], state["image"][sid], state["reviews"][sid] = (
                str(design.id),
                str(image.id),
                str(review.id),
            )
            created.extend([image, review])
        else:
            design = await node(
                session, root, f"design:{sid}:{rnd}", "design", "design", data, [content_id]
            )
        created.append(design)
        if not is_image_method(root.skill_name):
            design = await node(
                session, root, f"assets:{sid}:{rnd}", "design", "assets", data, [design.id]
            )
            created.append(design)
        state["design"][sid] = str(design.id)
        children.extend(created)
    state.pop("review_task", None)
    await add_event(
        session,
        root,
        "repair_planned",
        {"message": f"审核发现问题，开始第 {rnd} 轮定向修复", "round": rnd, "pages": list(grouped)},
    )


async def commit_results(session, project, root, state, by_id, report):
    from app.modules.outlines.inputs import project_input_signature

    if is_image_method(root.skill_name):
        from app.modules.image_decks.service import signature

        valid = signature(project) == root.input["signature"]
    else:
        valid = (
            project_input_signature(project) == root.input["input_version"]
            and project.outline
            and project.outline.status == "confirmed"
            and project.outline.revision == root.input["outline_revision"]
            and project.theme_id == root.input["theme_id"]
            and project.theme_overrides == root.input["theme_overrides"]
            and project.layout_mode == root.input["layout_mode"]
            and project.content_density == root.input["content_density"]
        )
    if not valid:
        await finish_root(
            session, project, root, "failed", "项目输入或设计设置已变化，候选结果已保留，请重新生成"
        )
        return
    if root.skill_name == "slide-writing":
        from app.modules.decks.models import Slide

        # Lock and validate the entire target set before writing any page.
        targets = []
        for sid in state["targets"]:
            slide = await session.get(Slide, uuid.UUID(sid), with_for_update=True)
            if (
                not slide
                or slide.revision != root.input["revisions"][sid]
                or any(b.get("locked") for b in slide.blocks)
            ):
                await finish_root(
                    session,
                    project,
                    root,
                    "failed",
                    "页面已被人工修改或锁定，候选结果未覆盖现有页面",
                )
                return
            targets.append(slide)
        candidates = {sid: by_id[state["design"][sid]].result for sid in state["targets"]}
        if fingerprint(candidates) != report.result["reviewed_manifest_hash"]:
            raise ValueError("审核对象与待发布清单不一致")
        for slide in targets:
            result = candidates[str(slide.id)]
            content = result["slide"]
            for field in ["blocks", "layout_tree", "layout_mode", "layout_id", "speaker_notes"]:
                setattr(slide, field, content.get(field))
            slide.issues = result["issues"]
            slide.status = "ready"
            slide.error = None
            slide.revision += 1
        root.result = {
            "tools": {
                "generate_deck": {"ready": len(targets), "total": len(targets), "failed": []}
            },
            "review": report.result,
        }
    else:
        from app.modules.agents.image_workflow import review_candidate

        candidates = {
            sid: review_candidate(by_id[state["image"][sid]].result, by_id[rid].result)
            for sid, rid in state["reviews"].items()
        }
        if fingerprint(candidates) != report.result["reviewed_manifest_hash"]:
            raise ValueError("审核对象与待发布图片清单不一致")
        root.result = {
            "image_deck": True,
            "reviewed" if root.input.get("image_action") == "review" else "generated": len(
                state["targets"]
            ),
            "review": report.result,
        }
        if (
            root.input.get("image_pipeline_version", 1) >= 5
            and all(p["status"] == "ready" for p in project.image_deck.get("pages", []))
            and (
                not requires_sample(project.generation_method)
                or project.image_deck.get("sample_approved")
                or root.input.get("execution_policy") == "fixed-image-v1"
            )
        ):
            from app.modules.image_decks.delivery import ensure_delivery

            delivery_state = copy.deepcopy(project.image_deck)
            try:
                await ensure_delivery(session, project, delivery_state)
            except (ValueError, FileNotFoundError, OSError) as error:
                await finish_root(
                    session, project, root, "failed", f"页面已保留，交付文件校验失败：{error}"
                )
                return
            project.image_deck = delivery_state
    await finish_root(session, project, root, "completed")
