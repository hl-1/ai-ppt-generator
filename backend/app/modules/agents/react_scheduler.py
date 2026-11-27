"""Schedule Agent-selected tasks; model choices never bypass artifact or image gates."""

import copy
import re
import uuid
from datetime import datetime

from sqlalchemy import select

from app.core.config import get_settings
from app.infrastructure.database.session import async_session_factory
from app.modules.agents import outbox
from app.modules.agents.contracts import fingerprint
from app.modules.agents.leases import fenced
from app.modules.agents.models import AgentArtifact, AgentDependency, AgentRun
from app.modules.agents.react_capabilities import (
    CAPABILITIES,
    SINGLE_STAGES,
    stages_for,
    validate_page_scope,
)
from app.modules.agents.runtime import execution_context
from app.modules.agents.service import TERMINAL, add_event


async def initialize_react_graph(session, root):
    from app.modules.agents.orchestrator import node

    root.state = {
        **root.state,
        "graph_initialized": True,
        "targets": root.input.get("targets", []),
        "content": {},
        "design": {},
        "image": {},
        "reviews": {},
        "visual_plan": {},
        "preflight_tasks": {},
        "dependency_reviews": {},
        "react_cycle": 0,
    }
    coordinator = await node(session, root, "coordinate:0", "coordinator", "react_coordinate", {})
    root.state = {**root.state, "coordinator_task": str(coordinator.id)}
    root.status = "waiting_dependencies"
    root.lease_owner, root.lease_until = None, None


def related_pages(root, sid):
    """Return the whole relation component, including incoming declarations."""
    pages = root.input.get("pages", [])
    related = {sid}
    while True:
        before = len(related)
        for page in pages:
            peers = {page["id"]} | {
                pages[pos - 1]["id"]
                for pos in page.get("review_with", [])
                if 1 <= pos <= len(pages)
            }
            if peers & related:
                related |= peers
        if len(related) == before:
            return related


def required_review_pages(root, sid):
    """Samples audit their target against the full plan; full decks audit all versions."""
    from app.modules.agents.fixed_image import enabled

    if enabled(root) and root.input.get("image_action") == "sample":
        return related_pages(root, sid) & set(root.input.get("targets", [sid]))
    return related_pages(root, sid)


def fast_sample(root):
    return (
        root.input.get("image_action") == "sample"
        and root.input.get("sample_planning") == "combined"
        and len(root.state.get("targets", [])) == 1
    )


async def plan_fast_sample(run, root):
    """Queue the known sample dependencies once; Agents handle any required repairs."""
    target = root.state["targets"][0]
    scope = related_pages(root, target)
    pages = [p["id"] for p in root.input["pages"] if p["id"] in scope]

    async def task(stage, key, ids=(), deps=()):
        return await delegate(run, stage, f"sample:{key}", list(ids), list(deps), "", [])

    await task("content_baseline", "baseline")
    await task("content_plan_review", "plan-review")
    await task("visual_system", "visual")
    for index in range(0, len(pages), 3):
        group = pages[index : index + 3]
        await task("content_batch", f"draft:{index}", group, ["sample:plan-review"])
        await task("content_batch_review", f"content-review:{index}", group)
    if len(scope) > 1:
        await task("dependency_review", "dependencies", pages)
    await task("approved_content", "approved", [target])
    await task("visual_plan", "design", [target])
    await task("image", "image", [target])
    await task("review_image", "image-review", [target])
    await task("review", "delivery")


def candidate_review_pages(root, state, sid):
    """Once a page's copy repair is exhausted, review the remaining candidates.

    Full delivery still requires the original relation scope.
    """
    return required_review_pages(root, sid) - set(state.get("copy_blocked_pages", []))


def valid_dependency_review(root, state, by_id, sid, *, scope=None):
    scope = required_review_pages(root, sid) if scope is None else scope
    if sid not in scope:
        return False
    if len(scope) <= 1:
        return True
    cross = by_id.get(state.get("dependency_reviews", {}).get(sid))
    if not cross or cross.status != "completed" or not cross.result.get("acceptable"):
        return False
    reviewed = cross.result.get("pages", {})
    for peer in scope:
        approval = by_id.get(state.get("preflight_tasks", {}).get(peer))
        from app.modules.agents.fixed_image import enabled, page_passed

        if (
            not approval
            or approval.status != "completed"
            or not (
                page_passed(approval.result, peer)
                if enabled(root)
                else approval.result.get("acceptable")
            )
        ):
            return False
        if fingerprint(reviewed.get(peer)) != fingerprint(approval.result["pages"].get(peer)):
            return False
    return True


def _requirements(root, state, stage, ids):
    """Mandatory producer references are added server-side, not trusted to a model."""
    required = []

    def one(key):
        value = state.get(key)
        if not value:
            raise ValueError(f"先安排 {key} 对应任务")
        required.append(value)

    def per_page(key):
        for sid in ids:
            value = state.get(key, {}).get(sid)
            if not value:
                raise ValueError(f"页面 {sid} 尚未安排 {key}")
            required.append(value)

    if stage == "content_baseline" and root.input.get("continuation_sample"):
        one("sample_review_task")
    if stage in {"content_plan_review", "content_batch", "visual_system"}:
        one("baseline_task")
    if stage == "content_batch_review":
        one("baseline_task")
        one("plan_review_task")
        per_page("drafts")
    if stage == "dependency_review":
        one("plan_review_task")
        per_page("preflight_tasks")
    if stage == "approved_content":
        per_page("preflight_tasks")
    if stage in {"design", "visual_plan"}:
        per_page("content")
        if stage == "visual_plan":
            one("visual_system_task")
    if stage == "assets":
        per_page("design")
    if stage == "image":
        per_page("visual_plan")
        per_page("preflight_tasks")
        for sid in ids:
            if len(related_pages(root, sid)) > 1:
                value = state.get("dependency_reviews", {}).get(sid)
                if not value:
                    raise ValueError("关联页面必须先安排跨页关系审核")
                required.append(value)
    if stage == "review_image":
        per_page("image")
        one("visual_system_task")
    if stage == "review":
        if set(state.get("reviews" if root.skill_name != "slide-writing" else "design", {})) != set(
            state["targets"]
        ):
            raise ValueError("完整目标清单尚未安排完成，不能进行交付审核")
        required.extend(
            state["reviews" if root.skill_name != "slide-writing" else "design"].values()
        )
    if root.skill_name == "slide-writing" and stage == "content":
        one("plan_task")
    return set(required)


async def delegate(run, stage, task_key, page_ids, dependency_keys, instruction, feedback):
    from app.modules.agents.orchestrator import node

    if run.agent_role != "coordinator" or run.stage != "react_coordinate":
        raise ValueError("只有协调 Agent 可以委派任务")
    if not re.fullmatch(r"[a-zA-Z0-9:_-]{1,120}", task_key):
        raise ValueError("task_key 必须为稳定的 ASCII 任务标识，重放时保持一致")
    if task_key.startswith("coordinate:"):
        raise ValueError("coordinate: 前缀由执行器保留，请为专业任务使用其他标识")
    async with async_session_factory() as session:
        root = await session.get(AgentRun, run.root_run_id, with_for_update=True)
        await fenced(session, run.id, run.lease_owner, run.fencing_token)
        if stage not in stages_for(root):
            raise ValueError("本次任务不允许该阶段")
        children = (
            await session.scalars(
                select(AgentRun)
                .where(AgentRun.root_run_id == root.id)
                .order_by(AgentRun.created_at)
            )
        ).all()
        signature = fingerprint([stage, page_ids, dependency_keys, instruction, feedback])
        existing = next((c for c in children if c.task_key == task_key), None)
        if existing:
            if existing.input.get("delegation_hash") != signature:
                raise ValueError("任务标识已用于不同参数，请使用新的修复任务标识")
            return {"task_id": str(existing.id), "task_key": task_key, "status": existing.status}
        if len(children) >= root.state["limits"]["tool_calls"]:
            raise ValueError("委派任务数达到根任务预算上限")
        pages = root.input.get("pages", root.input.get("outline_pages", []))
        allowed = {p["id"] for p in pages} | set(root.input.get("targets", []))
        ids = list(dict.fromkeys(page_ids))
        if set(ids) - allowed or len(ids) != len(page_ids):
            raise ValueError("页面必须属于本次项目且不能重复")
        validate_page_scope(stage, ids, root.state["targets"])
        if stage == "dependency_review" and any(
            not related_pages(root, sid) <= set(ids) for sid in ids
        ):
            raise ValueError("跨页审核必须覆盖完整关联关系，可包含非生图目标页")
        state = copy.deepcopy(root.state)
        old = [
            c
            for c in children
            if c.stage == stage and (not ids or set(c.input.get("page_ids", [])) & set(ids))
        ]
        frozen_stages = {
            "content_baseline",
            "content_plan_review",
            "visual_system",
            "plan",
            "sample_review",
            "outline_proposal",
            "outline_draft",
        }
        if stage in frozen_stages and any(c.status == "completed" for c in old):
            raise ValueError("共享成果已冻结，请复用；改变共享输入需重新发起根任务")
        attempted = [
            c for c in old if c.finish_reason != "content_revised" and c.status != "blocked"
        ]
        attempts = max(
            (sum(sid in c.input.get("page_ids", []) for c in attempted) for sid in ids),
            default=len(attempted),
        )
        if attempts >= (2 if stage in {"image", "review_image"} else 3):
            raise ValueError("当前页面已达到该阶段的修复轮次上限")
        if old and any(c.status not in TERMINAL for c in old):
            raise ValueError("当前页面的同类任务仍在执行，请先观察结果")
        if stage in {
            "content_batch",
            "content_batch_review",
            "approved_content",
            "visual_plan",
            "content",
            "design",
            "assets",
        }:
            affected = set(ids)
            if stage in {"content_batch", "content_batch_review"}:
                for sid in ids:
                    affected |= related_pages(root, sid)
            for sid in affected:
                image_id = state.get("image", {}).get(sid)
                image = next((c for c in children if str(c.id) == image_id), None)
                if image and image.status in {"pending", "blocked"}:
                    image.status, image.finish_reason = "cancelled", "content_revised"
                elif image and image.status not in {"failed", "cancelled", "blocked"}:
                    raise ValueError("该页已有生图分支，请完成或取消后再修改文案与设计")
            invalidates = {
                "content_batch": [
                    "preflight_tasks",
                    "content",
                    "visual_plan",
                    "design",
                    "image",
                    "reviews",
                    "dependency_reviews",
                ],
                "content_batch_review": [
                    "content",
                    "visual_plan",
                    "design",
                    "image",
                    "reviews",
                    "dependency_reviews",
                ],
                "approved_content": ["visual_plan", "design", "image", "reviews"],
                "visual_plan": ["image", "reviews"],
                "content": ["design"],
                "design": [],
                "assets": [],
            }
            state.pop("review_task", None)
            # Cancel every unstarted descendant, including branches consuming an old
            # cross-page report. Their immutable artifacts remain available for audit.
            stale_ids = {c.id for c in old}
            for mapping in invalidates[stage]:
                for sid in affected if mapping == "dependency_reviews" else ids:
                    rid = state.get(mapping, {}).pop(sid, None)
                    stale = next((c for c in children if str(c.id) == rid), None)
                    if stale:
                        stale_ids.add(stale.id)
            edges = (
                await session.scalars(
                    select(AgentDependency)
                    .join(AgentRun, AgentRun.id == AgentDependency.downstream_id)
                    .where(AgentRun.root_run_id == root.id)
                )
            ).all()
            while True:
                descendants = {d.downstream_id for d in edges if d.upstream_id in stale_ids}
                if descendants <= stale_ids:
                    break
                stale_ids |= descendants
            for stale in children:
                if stale.id in stale_ids and stale.status in {"pending", "blocked"}:
                    stale.status, stale.finish_reason = "cancelled", "content_revised"
            for mapping in (
                "drafts",
                "preflight_tasks",
                "dependency_reviews",
                "content",
                "design",
                "visual_plan",
                "image",
                "reviews",
            ):
                for sid, rid in list(state.get(mapping, {}).items()):
                    if any(
                        c.id in stale_ids
                        and str(c.id) == rid
                        and c.finish_reason == "content_revised"
                        for c in children
                    ):
                        state[mapping].pop(sid)
        by_key = {c.task_key: c for c in children}
        if set(dependency_keys) - by_key.keys():
            raise ValueError("依赖任务尚未创建")
        required = _requirements(root, state, stage, ids)
        if stage == "image" and any(c.status == "completed" for c in old):
            review_id = state.get("reviews", {}).get(ids[0])
            review = next((c for c in children if str(c.id) == review_id), None)
            if not review or review.status != "completed" or review.result.get("acceptable", True):
                raise ValueError("图片返修必须绑定实际未通过的独立审核，不能无原因重复生图")
            required.add(str(review.id))
            feedback = [{"message": issue} for issue in review.result["issues"]]
        if old and stage in {
            "content_batch",
            "content_batch_review",
            "dependency_review",
            "content",
            "design",
            "visual_plan",
            "image",
            "review_image",
        }:
            required.add(str(old[-1].id))
        deps = {str(by_key[k].id) for k in dependency_keys} | required
        for dep in list(deps):
            parent = next(c for c in children if str(c.id) == dep)
            if parent.stage == "react_coordinate" or parent.status in TERMINAL - {"completed"}:
                if dep in {str(c.id) for c in old}:
                    deps.discard(dep)
                    continue
                raise ValueError("不能依赖失败任务或协调任务；请引用成功产物并安排修复")
        data = {
            "page_ids": ids,
            "feedback": feedback or None,
            "round": attempts,
            "local_round": attempts if stage == "image" else 0,
            "delegation_hash": signature,
            "task_instruction": instruction[:12000],
            "bindings": {
                mapping: {sid: rid for sid, rid in state.get(mapping, {}).items() if sid in ids}
                for mapping in (
                    "drafts",
                    "preflight_tasks",
                    "content",
                    "design",
                    "visual_plan",
                    "image",
                )
            },
        }
        if stage in SINGLE_STAGES:
            data["page_id"] = ids[0]
            data["reuse_saved"] = not old and ids[0] in root.input.get("saved_candidates", {})
        if stage == "review_image":
            data["image_run_id"] = state["image"][ids[0]]
        if stage == "review" and root.skill_name != "slide-writing":
            for sid in state["targets"]:
                review = next(c for c in children if str(c.id) == state["reviews"][sid])
                if review.input.get("image_run_id") != state["image"][sid]:
                    raise ValueError("必须先安排当前图片版本的独立审核")
        if stage in {"content", "design", "assets", "image", "review_image"}:
            state.pop("review_task", None)
        if stage == "content":
            for sid in ids:
                state["design"].pop(sid, None)
        role = CAPABILITIES[stage][0]
        child = await node(
            session, root, task_key, role, stage, data, [uuid.UUID(d) for d in sorted(deps)]
        )
        if root.input.get("workflow_phase"):
            child.state = {"prepared": copy.deepcopy(root.state.get("prepared", {}))}
        child.instruction = root.instruction + ("\n" + instruction if instruction else "")
        singular = {
            "content_baseline": "baseline_task",
            "content_plan_review": "plan_review_task",
            "visual_system": "visual_system_task",
            "plan": "plan_task",
            "sample_review": "sample_review_task",
            "review": "review_task",
        }
        plural = {
            "content_batch": "drafts",
            "content_batch_review": "preflight_tasks",
            "dependency_review": "dependency_reviews",
            "approved_content": "content",
            "content": "content",
            "design": "design",
            "assets": "design",
            "visual_plan": "visual_plan",
            "image": "image",
            "review_image": "reviews",
        }
        if stage in singular:
            state[singular[stage]] = str(child.id)
        if stage in plural:
            for sid in ids:
                state.setdefault(plural[stage], {})[sid] = str(child.id)
                if stage == "visual_plan":
                    state["design"][sid] = str(child.id)
        state["repair_round"] = max(state.get("repair_round", 0), attempts)
        root.state = state
        await add_event(
            session,
            root,
            "agent_delegated",
            {
                "message": f"协调 Agent 委派{CAPABILITIES[stage][2]}",
                "child_run_id": str(child.id),
                "agent_role": role,
                "stage": stage,
                "page_ids": ids,
            },
        )
        await session.commit()
        execution_context.get().state.setdefault("delegated", []).append(str(child.id))
        return {"task_id": str(child.id), "task_key": task_key, "status": "pending", "role": role}


async def task_observations(root_id):
    async with async_session_factory() as session:
        rows = (
            await session.scalars(
                select(AgentRun)
                .where(AgentRun.root_run_id == root_id)
                .order_by(AgentRun.created_at)
            )
        ).all()
    observations = []
    for row in rows:
        if row.stage == "react_coordinate":
            continue
        result = row.result or {}
        observations.append(
            {
                "task_key": row.task_key,
                "task_id": str(row.id),
                "role": row.agent_role,
                "stage": row.stage,
                "page_ids": row.input.get("page_ids", []),
                "status": row.status,
                "error": row.error,
                "acceptable": result.get("acceptable"),
                "issues": result.get("issues", []),
                "gaps": result.get("gaps", []),
                "artifact_available": row.status == "completed",
                "result_hash": fingerprint(result),
            }
        )
    return observations


def progress_fingerprint(tasks):
    """Measure the latest semantic outputs, independent of task IDs and audit hashes."""
    metadata = {"key", "input_hash", "content_hash", "reviewed_manifest_hash", "run_id"}

    def content(value):
        if isinstance(value, dict):
            return {k: content(v) for k, v in value.items() if k not in metadata}
        if isinstance(value, list):
            return [content(v) for v in value]
        return value

    latest = {}
    for task in sorted(tasks, key=lambda c: (c.created_at, str(c.id))):
        if task.stage == "react_coordinate" or task.status != "completed":
            continue
        for sid in task.input.get("page_ids") or ["global"]:
            latest[f"{task.stage}:{sid}"] = content(task.result)
    return fingerprint(latest)


async def advance_react_graph(session, project, root, state, children, now):
    from app.modules.agents.orchestrator import commit_results, finish_root, node, role_progress

    # Existing image-review-only workflows keep their frozen deterministic publication path.
    if root.input.get("image_action") == "review":
        raise ValueError("图片复核应使用兼容执行器")
    by_id = {str(c.id): c for c in children}
    state["role_progress"] = role_progress(children)
    root.state = copy.deepcopy(state)
    if root.input.get("preparation_only"):
        from app.modules.agents.orchestrator import cancel_tree
        from app.modules.image_decks.content_center import project_context

        if (
            not project.outline
            or project.outline.status != "confirmed"
            or fingerprint(project_context(project)) != root.input["preparation_hash"]
        ):
            await cancel_tree(session, root)
            root.cancel_requested = False
            await finish_root(session, project, root, "superseded", "大纲已变化，停止旧版内容准备")
            return
    coordinator = by_id[state["coordinator_task"]]
    tasks = [c for c in children if c.stage != "react_coordinate"]
    if coordinator.status in {"failed", "budget_exhausted", "cancelled", "blocked"}:
        # Delegated tasks have not started until this coordinator submits. Preserve
        # pending nodes so an explicit retry can resume its durable observations.
        await finish_root(session, project, root, coordinator.status, coordinator.error)
        return
    deps = (
        await session.scalars(
            select(AgentDependency)
            .join(AgentRun, AgentRun.id == AgentDependency.downstream_id)
            .where(AgentRun.root_run_id == root.id)
        )
    ).all()

    def block_descendants():
        changed = True
        while changed:
            changed = False
            for child in tasks:
                if child.status == "pending" and any(
                    by_id[str(d.upstream_id)].status in TERMINAL - {"completed"}
                    for d in deps
                    if d.downstream_id == child.id
                ):
                    child.status, child.finish_reason = "blocked", "blocked"
                    child.error = "前序任务未通过，等待协调 Agent 调整计划"
                    changed = True

    block_descendants()
    active = [c for c in children if c.status in {"queued", "running"}]
    cfg = get_settings()
    limits = {
        "text": max(1, min(cfg.slide_concurrency, cfg.skill_llm_concurrency)),
        "image": max(1, cfg.skill_image_concurrency),
    }

    def lane(c):
        return "image" if c.stage in {"image", "assets"} else "text"

    ready = [
        c
        for c in children
        if c.status == "pending"
        and (c.stage == "react_coordinate" or coordinator.status == "completed")
        and all(
            by_id[str(d.upstream_id)].status == "completed" for d in deps if d.downstream_id == c.id
        )
        and (not c.state.get("not_before") or datetime.fromisoformat(c.state["not_before"]) <= now)
    ]
    for child in sorted(
        ready,
        key=lambda c: (
            c.stage != "react_coordinate",
            c.stage != "content_plan_review",
            c.created_at,
            str(c.id),
        ),
    ):
        if sum(lane(c) == lane(child) for c in active) >= limits[lane(child)]:
            continue
        # Never feed an unsuccessful approval into a paid branch. Let the Agent repair it.
        parents = [by_id[str(d.upstream_id)] for d in deps if d.downstream_id == child.id]
        if child.stage in {"approved_content", "visual_plan", "image"} and any(
            p.stage in {"content_batch_review", "dependency_review"}
            and p.result
            and not p.result.get("acceptable", False)
            for p in parents
        ):
            child.status, child.finish_reason = "blocked", "blocked"
            child.error = "审核未通过，等待协调 Agent 定向修复"
            continue
        for dep in (d for d in deps if d.downstream_id == child.id):
            artifact = await session.scalar(
                select(AgentArtifact)
                .where(AgentArtifact.run_id == dep.upstream_id)
                .order_by(AgentArtifact.created_at.desc())
            )
            if artifact is None:
                raise ValueError("前序任务缺少版本产物")
            dep.artifact_id = artifact.id
        child.status = "queued"
        await outbox.enqueue(session, child)
        active.append(child)
    # An approval can be rejected during admission above. Propagate immediately;
    # otherwise its pending descendants have no running worker to wake this graph.
    block_descendants()
    if coordinator.status == "completed" and not any(
        c.status in {"queued", "running", "pending"} for c in tasks
    ):
        decision = coordinator.result or {}
        if root.input.get("preparation_only"):
            approved = {}
            for sid in state["targets"]:
                report = by_id.get(state["preflight_tasks"].get(sid))
                if (
                    not report
                    or report.status != "completed"
                    or not report.result.get("acceptable")
                ):
                    continue
                if not valid_dependency_review(root, state, by_id, sid):
                    continue
                approved[sid] = report.result["pages"][sid]
            project.outline.content_preparation = {
                **project.outline.content_preparation,
                "prepared_pages": len(approved),
                "pages": approved,
                "groups": len(set(state["preflight_tasks"].values())),
            }
            if set(approved) == set(state["targets"]):
                project.outline.content_preparation = {
                    **project.outline.content_preparation,
                    "status": "ready",
                    "message": "文案、讲稿及必要关系审核已完成",
                }
                root.result = {"prepared_pages": len(approved)}
                await finish_root(session, project, root, "completed")
                return
        if root.input.get("workflow_phase"):
            result = next(
                (
                    c
                    for c in reversed(tasks)
                    if c.stage == root.input["workflow_phase"] and c.status == "completed"
                ),
                None,
            )
            if result:
                root.result = result.result
                await finish_root(session, project, root, "completed")
                return
        if decision.get("action") == "blocked":
            await finish_root(
                session,
                project,
                root,
                "failed",
                decision.get("message") or "协调 Agent 报告无法继续，已有产物已保留",
            )
            return
        report = by_id.get(state.get("review_task"))
        expected = set(state["targets"])
        final_map = state["design"] if root.skill_name == "slide-writing" else state["reviews"]
        if (
            report
            and report.status == "completed"
            and not any(i["severity"] == "error" for i in report.result["issues"])
            and set(final_map) == expected
            and all(by_id[v].status == "completed" for v in final_map.values())
        ):
            root.state = state
            await commit_results(session, project, root, state, by_id, report)
            return
        cycle = state["react_cycle"] + 1
        observation_hash = progress_fingerprint(tasks)
        state["idle_cycles"] = (
            state.get("idle_cycles", 0) + 1
            if state.get("observation_hash") == observation_hash
            else 0
        )
        state["observation_hash"] = observation_hash
        if state["idle_cycles"] >= 2:
            root.state = copy.deepcopy(state)
            await finish_root(
                session,
                project,
                root,
                "failed",
                "协调 Agent 连续两轮未取得进展，已有成果已保留；请查看任务记录",
            )
            return
        if cycle >= root.state["limits"]["model_calls"]:
            await finish_root(
                session, project, root, "budget_exhausted", "协调轮次达到预算上限，已有成果已保留"
            )
            return
        child = await node(
            session, root, f"coordinate:{cycle}", "coordinator", "react_coordinate", {}
        )
        state.update(react_cycle=cycle, coordinator_task=str(child.id))
        child.status = "queued"
        await outbox.enqueue(session, child)
        children.append(child)
    state["role_progress"] = role_progress(children)
    state["progress"] = "ReAct 多智能体正在按工具结果协作"
    root.state = state
    root.status = "waiting_dependencies"
    root.stage = "react_coordinate" if not active else active[0].stage
