"""Publish a user-confirmed design Agent preview with optimistic version checks."""

import asyncio
import copy
import hashlib
import uuid
from io import BytesIO

from fastapi import HTTPException
from PIL import Image, ImageChops, ImageDraw

from app.core.skill_catalog import requires_sample
from app.infrastructure.ocr import recognize_slide
from app.infrastructure.storage.media import load_image, media_key_from_url
from app.modules.agents.models import AgentRun
from app.modules.image_decks.citations import without_internal_refs
from app.modules.image_decks.local_repair import remaining_artifacts


async def apply_edit(project, session, page_id, body):
    from app.modules.image_decks.router import editable_state
    from app.modules.image_decks.service import public_deck

    run = await session.get(AgentRun, body.run_id)
    if not run or run.project_id != project.id:
        raise HTTPException(404, "修改预览不存在")
    if run.input.get("image_action") != "edit" or (
        page_id is not None and run.input.get("slide_id") != str(page_id)
    ):
        raise HTTPException(404, "修改预览不存在")
    batch = bool(run.input.get("edit_targets"))
    if batch and page_id is not None:
        raise HTTPException(409, "请从批量预览中一起保存")
    if run.status != "completed" or not run.result:
        raise HTTPException(409, "修改预览尚未完成")
    if run.result.get("applied_version_id") or run.result.get("applied_versions"):
        return public_deck(project)
    previews = run.result.get("edits", []) if batch else [run.result]
    if not previews or any(not p.get("preview_url") or not p.get("operations") for p in previews):
        raise HTTPException(409, "Agent 尚未生成可保存的修改预览")
    verified = []
    seen = set()
    for preview in previews:
        target_id = preview["page_id"]
        if target_id in seen or target_id not in run.input["targets"]:
            raise HTTPException(422, "修改预览包含未授权或重复页面")
        seen.add(target_id)
        original = run.input["originals"][target_id]["version"] if batch else run.input["original"]
        output, regions, remaining = await verify_preview(original, preview)
        if batch:
            target = next(t for t in run.input["edit_targets"] if t["page_id"] == target_id)
            from app.modules.image_decks.edit_tools import selection_box

            allowed = [
                selection_box(rect, (original["width"], original["height"]))
                for rect in target["selections"]
            ]
            if any(
                not any(
                    a[0] <= b[0] and a[1] <= b[1] and a[2] >= b[2] and a[3] >= b[3] for a in allowed
                )
                for b in regions
            ):
                raise HTTPException(422, "修改超出用户选区，不能保存")
        verified.append((target_id, original, preview, output, regions, remaining))
    state = await editable_state(project, session, body.revision)
    # Recheck all originals before publishing any version. A stale page aborts the whole save.
    for target_id, original, *_ in verified:
        page = next((p for p in state["pages"] if p["id"] == target_id), None)
        current = next(
            (v for v in reversed((page or {}).get("versions", [])) if v["url"] == page.get("url")),
            None,
        )
        if (
            not page
            or page.get("url") != original["url"]
            or not current
            or current["id"] != original["id"]
        ):
            raise HTTPException(409, "所选页面已有新版本，请重新提交批量修改")
    applied = {}
    for target_id, original, preview, output, regions, remaining in verified:
        page = next(p for p in state["pages"] if p["id"] == target_id)
        applied[target_id] = publish_version(
            state, page, run, original, preview, output, regions, remaining
        )
    ready = all(p["status"] == "ready" for p in state["pages"])
    ready = ready and state.get("workflow_review", {}).get("status") in {None, "completed"}
    if requires_sample(project.generation_method) and not state.get("sample_approved"):
        sample = next((p for p in state["pages"] if p["id"] == state.get("sample_id")), None)
        state["phase"] = "sample_ready" if sample and sample["status"] == "ready" else "partial"
        ready = False
    else:
        state["phase"] = "ready" if ready else "partial"
    project.image_deck = state
    project.status = "ready" if state["phase"] == "ready" else "outline_ready"
    run.result = {
        **run.result,
        **(
            {"applied_versions": applied}
            if batch
            else {"applied_version_id": next(iter(applied.values()))}
        ),
    }
    await session.commit()
    return public_deck(project)


async def verify_preview(original, preview):
    output = load_image(media_key_from_url(preview["preview_url"]) or "")
    source = load_image(media_key_from_url(original["url"]) or "")
    if hashlib.sha256(source).hexdigest() != original["sha256"]:
        raise HTTPException(409, "原图校验失败")
    with Image.open(BytesIO(source)) as before, Image.open(BytesIO(output)) as after:
        if before.size != after.size or before.mode != after.mode:
            raise HTTPException(422, "修改预览尺寸或色彩模式异常")
        mask = Image.new("L", before.size)
        draw = ImageDraw.Draw(mask)
        regions = [r for op in preview["operations"] for r in op["regions"]]
        for x0, y0, x1, y1 in regions:
            draw.rectangle((x0, y0, x1 - 1, y1 - 1), fill=255)
        difference = ImageChops.difference(before, after)
        difference.paste(0, mask=mask)
        if any(high for _, high in difference.getextrema()):
            raise HTTPException(422, "修改区域外像素发生变化，不能保存")
    remaining = remaining_artifacts(await asyncio.to_thread(recognize_slide, output))
    return output, regions, remaining


def edited_visible_text(original, operations, remaining):
    visible = list(original.get("visible_text", []))
    for op in operations:
        matched = False
        for old in op.get("original_texts", []):
            matched = matched or any(old in text for text in visible)
            visible = [text.replace(old, op["replacement_text"]) for text in visible]
        if not matched and op.get("replacement_text"):
            visible.append(op["replacement_text"])
    return (
        visible
        if remaining
        else [clean for text in visible if (clean := without_internal_refs(text))]
    )


def publish_version(state, page, run, original, preview, output, regions, remaining):
    version = copy.deepcopy(original)
    version.update(
        id=uuid.uuid4().hex,
        url=preview["preview_url"],
        sha256=hashlib.sha256(output).hexdigest(),
        model="设计 Agent · 本地局部修改",
        text_model=run.input["text_model_config"]["model"],
        repair={
            "method": "local-chat-edit-v2",
            "original_version": original["id"],
            "regions": regions,
            "outside_pixels_unchanged": True,
            "remaining_internal_refs": bool(remaining),
            "confirmed_by_user": True,
        },
    )
    version["visible_text"] = edited_visible_text(original, preview["operations"], remaining)
    if not remaining:
        version["prompt"] = without_internal_refs(version.get("prompt", ""))
    content_changed = any(op.get("replacement_text") for op in preview["operations"])
    reviewed = bool((original.get("review") or {}).get("acceptable"))
    source_review = original.get("source_review")
    source_passed = source_review is None or (
        source_review.get("acceptable") is True and not source_review.get("relation_pending")
    )
    version["review"] = {
        "acceptable": reviewed and not content_changed,
        "method": "user-confirmed-local-edit",
        "original_review": original.get("review"),
    }
    if content_changed:
        page.pop("source_review", None)
        version["review"]["issues"] = ["局部替换后需要重新检查图片与来源"]
        version["source_review"] = None if source_passed else copy.deepcopy(source_review)
        version["source_review_note"] = "替换内容由用户确认，未重新进行来源审核"
    accepted = reviewed and source_passed and not remaining and not content_changed
    page.update(
        versions=[*page["versions"], version],
        url=version["url"],
        selected_version=version["id"],
        prompt=version["prompt"],
        visible_text=version["visible_text"],
        status="ready" if accepted else "failed" if remaining else "awaiting_review",
        stage="ready" if accepted else "failed" if remaining else "awaiting_review",
        error="仍有内部编号，请继续在聊天中修改" if remaining else None,
    )
    if state.get("sample_id") == page["id"]:
        for field in ("approved_sample_version", "design_sample_version"):
            if state.get(field) == original["id"]:
                state[field] = version["id"]
        if content_changed:
            state["sample_approved"] = False
            state.pop("approved_sample_version", None)
    return version["id"]
