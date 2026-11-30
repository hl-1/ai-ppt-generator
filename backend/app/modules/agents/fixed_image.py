"""Bounded image DAG: models produce/review artifacts; code owns scheduling."""

import copy

from sqlalchemy import select

from app.core.config import get_settings
from app.modules.agents import outbox
from app.modules.agents.contracts import fingerprint
from app.modules.agents.models import AgentArtifact, AgentDependency
from app.modules.agents.react_capabilities import CAPABILITIES

POLICY = "fixed-image-v1"
MECHANICAL = {"content_baseline", "approved_content", "visual_plan", "review"}
VISUAL_FAILURES = {"图片重绘后仍未通过审核", "已达到整稿重绘预算", "已达到整稿图片预算"}


def enabled(root):
    return root.input.get("execution_policy") == POLICY


def page_passed(report, sid):
    return sid in report.get("pages", {}) and not any(
        i["severity"] == "error" and i["page_id"] == sid for i in report.get("issues", [])
    )


async def advance(session, project, root, state, children, now):
    from app.modules.agents.delivery_policy import MAX_REDRAW_PAGES, PAGE_BATCH_SIZE, call_timeout
    from app.modules.agents.orchestrator import (
        block_dependents,
        commit_results,
        finish_root,
        node,
        role_progress,
    )
    from app.modules.agents.react_scheduler import (
        candidate_review_pages,
        required_review_pages,
        valid_dependency_review,
    )

    automatic = bool(root.input.get("delivery_capacity"))
    completed = {str(c.id): c for c in children if c.status == "completed"}
    sample = root.input.get("image_action") == "sample" and not root.input.get("workflow_phase")
    if sample:
        # Older sample roots eagerly prepared entire relation components. Keep completed
        # target drafts/approvals, retire obsolete preparation without deleting artifacts.
        targets = set(root.input["targets"])
        retained = {
            mapping[sid]
            for key in ("drafts", "preflight_tasks")
            for mapping in [state.get(key, {})]
            for sid in targets
            if sid in mapping
        }
        relevant = [
            c
            for c in children
            if c.stage != "dependency_review"
            and (
                not c.input.get("page_ids")
                or set(c.input["page_ids"]) <= targets
                or (c.status == "completed" and str(c.id) in retained)
            )
        ]
        useful = {str(c.id) for c in relevant}
        for child in children:
            if str(child.id) not in useful and child.status in {
                "pending",
                "queued",
                "running",
                "blocked",
            }:
                child.status, child.cancel_requested = "cancelled", True
                child.finish_reason = "sample_scope_reduced"
                child.lease_owner, child.lease_until = None, None
        for key in (
            "drafts",
            "preflight_tasks",
            "content",
            "design",
            "visual_plan",
            "image",
            "reviews",
        ):
            state[key] = {
                sid: rid
                for sid, rid in state.get(key, {}).items()
                if sid in targets and rid in useful
            }
        state["dependency_reviews"] = {}
        for key in ("fixed_failures", "candidate_history"):
            state[key] = {sid: value for sid, value in state.get(key, {}).items() if sid in targets}
        state["copy_blocked_pages"] = [
            sid for sid in state.get("copy_blocked_pages", []) if sid in targets
        ]
        children = relevant

    by_id = {**completed, **{str(c.id): c for c in children}}
    by_key = {c.task_key: c for c in children}
    state.setdefault("fixed_failures", {})
    state.setdefault("candidate_history", {})

    async def ensure(stage, key, ids=(), parents=(), feedback=None, extra=None):
        if key in by_key:
            return by_key[key]
        parents = list({str(p.id): p for p in parents if p}.values())
        if any(p.status != "completed" for p in parents):
            return None
        data = {**(extra or {}), "page_ids": list(ids), "feedback": feedback, "round": 0}
        if stage == "image" and ids[0] in root.input.get("saved_candidates", {}):
            data["reuse_saved"] = not bool(feedback or data.get("repair_version_id"))
        if len(ids) == 1:
            data["page_id"] = ids[0]
        if stage == "review_image":
            data["image_run_id"] = state["image"][ids[0]]
        role = "design" if stage == "auto_text_repair" else CAPABILITIES[stage][0]
        child = await node(session, root, key, role, stage, data, [p.id for p in parents])
        by_key[key], by_id[str(child.id)] = child, child
        children.append(child)
        return child

    def done(row):
        return row is not None and row.status == "completed"

    async def stop(message):
        root.state = copy.deepcopy(state)
        await finish_root(session, project, root, "failed", message)

    state.setdefault("targets", root.input.get("targets", []))
    if root.input.get("workflow_phase"):
        phase = root.input["workflow_phase"]
        child = await ensure(phase, "fixed:preparation", extra=root.input)
        child.state = {**child.state, "prepared": copy.deepcopy(state.get("prepared", {}))}
        if done(child):
            root.result = child.result
            await finish_root(session, project, root, "completed")
            return
    else:
        sample_gate = None
        if root.input.get("continuation_sample"):
            sample_gate = await ensure("sample_review", "fixed:saved-sample-review")
            state["sample_review_task"] = str(sample_gate.id)
        # Design has no dependency on the factual baseline. Freeze before drafting pages.
        baseline = await ensure("content_baseline", "fixed:baseline")
        visual = await ensure("visual_system", "fixed:style")
        state.update(baseline_task=str(baseline.id), visual_system_task=str(visual.id))
        planning = await ensure("content_plan_review", "fixed:planning-review", parents=[baseline])
        if planning:
            state["plan_review_task"] = str(planning.id)
        scope = set().union(*(required_review_pages(root, sid) for sid in state["targets"]))
        pages = [p["id"] for p in root.input["pages"] if p["id"] in scope]
        if done(visual) and (done(planning) or (automatic and done(baseline))):
            for offset in range(0, len(pages), PAGE_BATCH_SIZE):
                ids = pages[offset : offset + PAGE_BATCH_SIZE]
                if sample and all(sid in state["preflight_tasks"] for sid in ids):
                    continue
                prefix = "fixed:sample" if sample else "fixed"
                draft = await ensure(
                    "content_batch",
                    f"{prefix}:draft:{offset}",
                    ids,
                    [baseline, visual] if automatic else [baseline, planning, visual],
                    None if automatic else planning.result.get("issues", []),
                )
                for sid in ids:
                    state.setdefault("drafts", {}).setdefault(sid, str(draft.id))
                report = (
                    await ensure(
                        "content_batch_review",
                        f"{prefix}:copy-review:{offset}",
                        ids,
                        [baseline, planning, draft],
                    )
                    if done(planning)
                    else None
                )
                if report:
                    for sid in ids:
                        state["preflight_tasks"].setdefault(sid, str(report.id))
            for sid in pages:
                report = by_id.get(state["preflight_tasks"].get(sid))
                cross = by_id.get(state["dependency_reviews"].get(sid))
                if (
                    not automatic
                    and done(cross)
                    and done(report)
                    and not cross.result.get("acceptable")
                    and cross.input.get("approval_runs", {}).get(sid) == str(report.id)
                    and not page_passed(cross.result, sid)
                ):
                    report = cross
                if not done(report) or page_passed(report.result, sid):
                    continue
                # A changed phrase/task key never resets these per-page repair attempts.
                history = state["candidate_history"].setdefault(sid, [])
                candidate = report.result["pages"][sid]
                digest = fingerprint(
                    {
                        k: candidate.get(k)
                        for k in (
                            "visible_text",
                            "speaker_notes",
                            "composition",
                            "evidence",
                            "gaps",
                        )
                    }
                )
                if not history or history[-1]["review"] != str(report.id):
                    repeated = any(h["hash"] == digest for h in history)
                    issues = sorted(
                        i["issue_id"]
                        for i in report.result["issues"]
                        if i["page_id"] == sid and i["severity"] == "error"
                    )
                    history.append({"hash": digest, "review": str(report.id), "issues": issues})
                    if repeated or len(history) >= (2 if automatic else 3):
                        state["fixed_failures"][sid] = "文案修复未解决阻断问题"
                        blocked = state.setdefault("copy_blocked_pages", [])
                        if sid not in blocked:
                            blocked.append(sid)
                if sid in state["fixed_failures"]:
                    continue
                attempt = len(history)
                feedback = [i for i in report.result["issues"] if i["page_id"] == sid]
                research = None
                if any(i["owner"] == "researcher" for i in feedback):
                    research = await ensure(
                        "content_research", f"fixed:research:{sid}", [sid], [report], feedback
                    )
                    if not done(research):
                        continue
                draft = await ensure(
                    "content_batch",
                    f"fixed:repair:{sid}:{attempt}",
                    [sid],
                    [baseline, planning, visual, by_id[state["drafts"][sid]], research],
                    feedback,
                )
                review = await ensure(
                    "content_batch_review",
                    f"fixed:repair-review:{sid}:{attempt}",
                    [sid],
                    [baseline, planning, draft, research],
                )
                state["drafts"][sid] = str(draft.id)
                if review:
                    state["preflight_tasks"][sid] = str(review.id)
        # Automatic delivery checks all declared relations in one versioned review.
        # Pages outside those relations flow independently.
        groups = set()
        for sid in pages:
            if sid in state.get("copy_blocked_pages", []):
                continue
            peers = candidate_review_pages(root, state, sid)
            if len(peers) > 1:
                groups.add(tuple(sorted(peers)))
        if automatic and groups:
            groups = {tuple(sorted({sid for group in groups for sid in group}))}
        for peers in sorted(groups):
            approvals = [by_id.get(state["preflight_tasks"].get(p)) for p in peers]
            if not all(
                done(r) and page_passed(r.result, p) for r, p in zip(approvals, peers, strict=True)
            ):
                continue
            key = "fixed:relations:" + fingerprint([str(r.id) for r in approvals])[:24]
            cross = await ensure(
                "dependency_review",
                key,
                peers,
                [planning, *approvals],
                extra={
                    "approval_runs": {p: str(r.id) for p, r in zip(peers, approvals, strict=True)}
                },
            )
            for p in peers:
                state["dependency_reviews"][p] = str(cross.id)
                if automatic and done(cross) and not cross.result.get("acceptable"):
                    state["fixed_failures"][p] = "跨页关系审核未通过，请查看审核意见"
        for sid in state["targets"]:
            if sample_gate and not done(sample_gate):
                continue
            approval = by_id.get(state["preflight_tasks"].get(sid))
            if not done(approval) or not page_passed(approval.result, sid):
                continue
            scope = candidate_review_pages(root, state, sid)
            if not valid_dependency_review(root, state, by_id, sid, scope=scope):
                continue
            content = await ensure("approved_content", f"fixed:approved:{sid}", [sid], [approval])
            state["content"][sid] = str(content.id)
            plan = await ensure("visual_plan", f"fixed:layout:{sid}", [sid], [content, visual])
            if not plan:
                continue
            state["visual_plan"][sid] = state["design"][sid] = str(plan.id)
            image = by_id.get(state["image"].get(sid))
            review = by_id.get(state["reviews"].get(sid))
            redraw = done(review) and not review.result.get("acceptable")
            if redraw and review.input.get("image_run_id") != str(image.id):
                redraw = False
            if redraw:
                if state["fixed_failures"].get(sid) in VISUAL_FAILURES:
                    continue
                repairs = state.setdefault("local_text_repairs", {})
                repair = by_id.get(repairs.get(sid))
                if repair is None:
                    repair = await ensure(
                        "auto_text_repair",
                        f"fixed:text-repair:{sid}",
                        [sid],
                        [image, review],
                        extra={
                            "original": image.result,
                            "review": review.result,
                            "local_round": image.input.get("local_round", 0),
                        },
                    )
                    repairs[sid] = str(repair.id)
                if not done(repair):
                    continue
                if (
                    repair.result.get("id")
                    and image.result["id"] == repair.input["original"]["id"]
                ):
                    # Review the exact repair artifact before changing the displayed page.
                    state["image"][sid] = str(repair.id)
                    repaired_review = await ensure(
                        "review_image",
                        f"fixed:visual-review:{repair.id}",
                        [sid],
                        [repair, visual],
                        extra={
                            "repair_candidate": repair.result,
                            "repair_original": repair.input["original"],
                        },
                    )
                    state["reviews"][sid] = str(repaired_review.id)
                    continue
                current_round = image.input.get("local_round", 0)
                # Delivery has a shared deadline and a two-call stage cap. Interactive
                # tasks may use a second correction, or one explicitly requested retry.
                repair_caps = state.get("image_repair_caps", {})
                cap = 1 if root.input.get("delivery_id") else repair_caps.get(sid, 2)
                if current_round >= cap:
                    state["fixed_failures"][sid] = "图片重绘后仍未通过审核"
                    continue
                redraws = state.setdefault("redraw_pages", [])
                if sid not in redraws:
                    if len(redraws) >= MAX_REDRAW_PAGES and sid not in repair_caps:
                        state["fixed_failures"][sid] = "已达到整稿重绘预算"
                        continue
                # Reserve enough budget for other pages that still need their first
                # candidate. Successful calls are counted by the durable ledger.
                planned = sum(
                    c.stage == "image"
                    and c.status in {"pending", "queued", "running", "waiting_user"}
                    for c in children
                ) + sum(p not in state["image"] for p in state["targets"])
                usage = state.get("usage", {})
                if (
                    usage.get("image_completed", usage.get("images", 0)) + planned
                    >= state["limits"]["images"]
                ):
                    state["fixed_failures"][sid] = "已达到整稿图片预算"
                    continue
                if sid not in redraws:
                    redraws.append(sid)
            if image is None or redraw:
                round_ = image.input.get("local_round", 0) + 1 if redraw else 0
                parents = [plan, approval]
                if sample_gate:
                    parents.append(sample_gate)
                cross = by_id.get(state["dependency_reviews"].get(sid)) if len(scope) > 1 else None
                if cross:
                    parents.append(cross)
                extra = {"local_round": round_, "relation_scope": sorted(scope)}
                feedback = None
                if redraw:
                    parents.extend([image, review])
                    feedback = [{"message": i} for i in review.result.get("issues", [])]
                    instruction = review.result.get("repair_instruction")
                    if instruction:
                        feedback.append({"repair_instruction": instruction})
                    if not feedback:
                        feedback = [{"message": "上一版图片审核未通过，请核对定稿文字、构图和关系"}]
                    extra["repair_version_id"] = image.result["id"]
                image = await ensure(
                    "image",
                    f"fixed:image:{sid}:{round_}",
                    [sid],
                    parents,
                    feedback,
                    extra=extra,
                )
                if image:
                    state["image"][sid] = str(image.id)
            if image:
                review = await ensure(
                    "review_image", f"fixed:visual-review:{image.id}", [sid], [image, visual]
                )
                if review:
                    state["reviews"][sid] = str(review.id)
        reviews = [by_id.get(state["reviews"].get(s)) for s in state["targets"]]
        if (
            reviews
            and not state["fixed_failures"]
            and all(done(r) and r.result.get("acceptable") for r in reviews)
            and all(valid_dependency_review(root, state, by_id, sid) for sid in state["targets"])
        ):
            report = await ensure("review", "fixed:delivery-review", parents=reviews)
            state["review_task"] = str(report.id)
            if done(report):
                if any(i["severity"] == "error" for i in report.result["issues"]):
                    await stop("完整交付审核未通过")
                else:
                    root.state = copy.deepcopy(state)
                    await commit_results(session, project, root, state, by_id, report)
                return

    for child in children:
        if (
            child.status == "failed"
            and child.stage != "image"
            and (not automatic or child.stage != "dependency_review")
            and child.state.get("failure", {}).get("code") == "invalid_output"
            and child.state.get("failure", {}).get("reason") != "review_page_scope"
            and not child.state.get("contract_retry")
            and (call_timeout(child, root) or 0) >= 20
        ):
            child.state = {**child.state, "contract_retry": 1}
            child.state.get("react_candidate", {}).pop("produced", None)
            child.state.pop("failure", None)
            child.status, child.error, child.finish_reason = "pending", None, None
            child.attempt += 1
    failed = [c for c in children if c.status in {"failed", "budget_exhausted", "superseded"}]
    fatal = [
        c
        for c in failed
        if not automatic
        or not c.input.get("page_ids")
        or c.state.get("failure", {}).get("code")
        in {"auth_failed", "credits_exhausted", "not_configured"}
    ]
    if fatal:
        child = fatal[0]
        failure = child.state.get("failure", {})
        state["failure"] = {**failure, "stage": child.stage, "child_run_id": str(child.id)}
        await stop(child.error or failure.get("message") or "阶段执行失败，已保留完成产物")
        return
    active = [c for c in children if c.status in {"queued", "running"}]
    cfg = get_settings()
    limits = {
        "image": cfg.skill_delivery_image_concurrency,
        "text": cfg.skill_delivery_text_concurrency,
    }
    if automatic:
        for lane in limits:
            limits[lane] = min(limits[lane], root.input["delivery_capacity"][f"{lane}_concurrency"])
    deps = list(
        await session.scalars(
            select(AgentDependency).where(
                AgentDependency.downstream_id.in_([c.id for c in children])
            )
        )
    )
    if automatic and failed:
        await block_dependents(session, root, children, deps)
    upstream = {}
    for edge in deps:
        upstream.setdefault(edge.downstream_id, []).append(edge)
    lane_use = {
        lane: sum(("image" if c.stage == "image" else "text") == lane for c in active)
        for lane in limits
    }
    artifacts = {}
    for child in sorted(
        children, key=lambda c: ("review" not in c.stage, c.created_at or now, str(c.id))
    ):
        if child.status != "pending":
            continue
        edges = upstream.get(child.id, ())
        if not all(done(by_id[str(d.upstream_id)]) for d in edges):
            continue
        lane = "image" if child.stage == "image" else "text"
        if lane_use[lane] >= limits[lane]:
            continue
        for edge in edges:
            if edge.upstream_id not in artifacts:
                artifacts[edge.upstream_id] = await session.scalar(
                    select(AgentArtifact.id)
                    .where(AgentArtifact.run_id == edge.upstream_id)
                    .order_by(AgentArtifact.created_at.desc())
                    .limit(1)
                )
            artifact = artifacts[edge.upstream_id]
            if not artifact:
                raise ValueError("前序任务缺少版本产物")
            edge.artifact_id = artifact
        child.status = "queued"
        await outbox.enqueue(session, child)
        active.append(child)
        lane_use[lane] += 1
    waiting = [c for c in children if c.status == "waiting_user"]
    state["pending_image_decisions"] = len(waiting)
    if not active and not waiting:
        if failed:
            child = failed[0]
            failure = child.state.get("failure", {})
            state["failure"] = {**failure, "stage": child.stage, "child_run_id": str(child.id)}
            await stop(child.error or failure.get("message") or "阶段执行失败，已保留完成产物")
            return
        if state["fixed_failures"]:
            state["failure"] = {
                "code": "page_review_failed",
                "page_ids": list(state["fixed_failures"]),
            }
        reasons = list(dict.fromkeys(state["fixed_failures"].values()))
        await stop(
            f"{len(state['fixed_failures'])} 页审核未通过：{'；'.join(reasons)}"
            if reasons
            else "任务图无可执行节点"
        )
        return
    state["role_progress"] = role_progress(children)
    if waiting and not active:
        root.status, root.stage = "waiting_user", "image"
        state["progress"] = "其余可执行页面已处理，请确认待处理的生图请求"
    else:
        root.status = "waiting_dependencies"
        root.stage = active[0].stage
        state["progress"] = "有页面等待确认，其他页面仍在生成" if waiting else "正在逐页生成与审核"
    root.state = copy.deepcopy(state)


def initial_state(state, targets):
    return {
        **state,
        "copy_policy_version": 2,
        "graph_initialized": True,
        "targets": targets,
        "react_cycle": 0,
        **{
            k: {}
            for k in (
                "content",
                "design",
                "drafts",
                "image",
                "reviews",
                "visual_plan",
                "preflight_tasks",
                "dependency_reviews",
            )
        },
    }
