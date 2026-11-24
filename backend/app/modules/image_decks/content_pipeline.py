"""Page streaming DAG backed by small, independently audited content shards."""

import uuid

from app.modules.agents.contracts import fingerprint
from app.modules.image_decks.content_center import review_groups


async def page_branch(session, root, state, sid, approval, baseline, round_=0):
    from app.modules.agents.orchestrator import node

    data = {
        "page_id": sid,
        "round": round_,
        "local_round": 0,
        "reuse_saved": sid in root.input.get("saved_candidates", {}),
    }
    content = await node(
        session,
        root,
        f"approved-content:{sid}:{round_}",
        "content",
        "approved_content",
        data,
        [approval.id],
    )
    design = await node(
        session,
        root,
        f"design:{sid}:{round_}",
        "design",
        "visual_plan",
        data,
        [content.id, baseline.id, approval.id],
    )
    image = await node(
        session, root, f"image:{sid}:{round_}:0", "design", "image", data, [design.id]
    )
    review = await node(
        session,
        root,
        f"visual-review:{sid}:{round_}:0",
        "reviewer",
        "review_image",
        data,
        [image.id, baseline.id],
    )
    for mapping, row in (
        ("content", content),
        ("design", design),
        ("visual_plan", design),
        ("image", image),
        ("reviews", review),
    ):
        state[mapping][sid] = str(row.id)
    state["preflight_tasks"][sid] = str(approval.id)
    return [content, design, image, review]


async def initialize_content_graph(session, root):
    from app.modules.agents.orchestrator import node
    from app.modules.agents.service import add_event

    admission = []
    if root.input.get("continuation_sample"):
        sample = await node(
            session,
            root,
            "sample-review",
            "reviewer",
            "sample_review",
            {"page_id": root.input["continuation_sample"]["page_id"]},
        )
        admission.append(sample.id)
    baseline = await node(
        session, root, "shared-content-baseline", "coordinator", "content_baseline", {}, admission
    )
    visual = await node(
        session, root, "visual-system", "design", "visual_system", {}, [baseline.id]
    )
    state = {
        **root.state,
        "graph_initialized": True,
        "targets": root.input["targets"],
        "content": {},
        "design": {},
        "image": {},
        "reviews": {},
        "visual_plan": {},
        "preflight_tasks": {},
        "content_groups": {},
        "baseline_task": str(baseline.id),
    }
    for ids in review_groups(root.input["content_context"]):
        targets = [sid for sid in ids if sid in root.input["targets"]]
        if not targets:
            continue
        key = fingerprint(ids)[:16]
        data = {"page_ids": ids, "group_key": key, "round": 0}
        draft = await node(
            session, root, f"content-batch:{key}:0", "content", "content_batch", data, [baseline.id]
        )
        review = await node(
            session,
            root,
            f"content-batch-review:{key}:0",
            "reviewer",
            "content_batch_review",
            data,
            [draft.id, baseline.id],
        )
        state["content_groups"][key] = {
            "page_ids": ids,
            "targets": targets,
            "draft": str(draft.id),
            "review": str(review.id),
            "round": 0,
        }
        for sid in targets:
            await page_branch(session, root, state, sid, review, visual)
    root.state = state
    root.status, root.stage = "waiting_dependencies", "content"
    root.lease_owner, root.lease_until = None, None
    await add_event(
        session,
        root,
        "graph_ready",
        {
            "message": "分片审核流水线已保存，通过的页面将独立进入生图",
            "total": len(root.input["targets"]),
        },
    )


async def advance_content_groups(session, root, state, children):
    """A bad shard blocks its own pages, while other shards continue."""
    from app.modules.agents.orchestrator import node
    from app.modules.agents.service import add_event

    by_id = {str(c.id): c for c in children}
    visual = next(c for c in children if c.stage == "visual_system")
    for key, group in state["content_groups"].items():
        report = by_id[group["review"]]
        if report.status != "completed":
            continue
        errors = [i for i in report.result["issues"] if i["severity"] == "error"]
        if not errors:
            continue
        if group["round"] >= 2:
            report.status = report.finish_reason = "failed"
            report.error = "本分片两轮文案修复后仍未通过审核，未发送相关页面生图请求"
            continue
        rnd = group["round"] + 1
        data = {"page_ids": group["page_ids"], "group_key": key, "round": rnd, "feedback": errors}
        dependencies = [uuid.UUID(group["draft"]), report.id, uuid.UUID(state["baseline_task"])]
        if rnd == 1 and any(i["owner"] == "researcher" for i in errors):
            research = await node(
                session,
                root,
                f"content-research:{key}",
                "researcher",
                "content_research",
                data,
                [report.id],
            )
            children.append(research)
            dependencies.append(research.id)
        draft = await node(
            session,
            root,
            f"content-batch:{key}:{rnd}",
            "content",
            "content_batch",
            data,
            dependencies,
        )
        review = await node(
            session,
            root,
            f"content-batch-review:{key}:{rnd}",
            "reviewer",
            "content_batch_review",
            data,
            [draft.id, uuid.UUID(state["baseline_task"])],
        )
        children.extend([draft, review])
        group.update(draft=str(draft.id), review=str(review.id), round=rnd)
        for sid in group["targets"]:
            for mapping in ("content", "design", "image", "reviews"):
                old = by_id[state[mapping][sid]]
                if old.status != "pending":
                    raise ValueError("未通过内容审核的页面已经提前执行")
                old.status, old.finish_reason = "cancelled", "content_revised"
            children.extend(await page_branch(session, root, state, sid, review, visual, rnd))
        await add_event(
            session,
            root,
            "content_repair_planned",
            {
                "message": f"仅修复当前分片文案（第 {rnd} 轮），其他分片继续执行",
                "page_ids": group["page_ids"],
            },
        )
