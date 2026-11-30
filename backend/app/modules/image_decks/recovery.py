"""Recover exact saved candidates only from the same confirmed inputs and sample."""

import asyncio
import copy
import hashlib
from functools import lru_cache

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import aliased

from app.infrastructure.storage.media import load_image, media_key_from_url
from app.modules.agents.contracts import fingerprint
from app.modules.agents.models import AgentArtifact, AgentCall, AgentRun
from app.modules.image_decks.citations import (
    image_has_internal_refs,
    repaired_visible_text,
    without_internal_refs,
)


@lru_cache(maxsize=256)
def _image_digest(key):
    # Media objects have server-generated unique keys and are never overwritten.
    return hashlib.sha256(load_image(key)).hexdigest()


def _repair_lineage(page, version, repairs, allow_edits=False):
    """Bind a cleaned image to frozen repair inputs, including older cleanup passes."""
    checkpoint = page.get("local_repair_result", {})
    method = version.get("repair", {}).get("method")
    if method == "automatic-text-repair-v1":
        job = next(
            (
                job
                for job in repairs
                if job.stage == "auto_text_repair"
                and job.input.get("page_id") == page["id"]
                and ((job.result or {}).get("candidate") or job.result or {}).get("id")
                == version["id"]
            ),
            None,
        )
        if not job:
            return None
        candidate = (job.result or {}).get("candidate") or job.result
        original = job.input["original"]
        if (
            any(
                candidate.get(k) != version.get(k)
                for k in (
                    "id",
                    "url",
                    "sha256",
                    "width",
                    "height",
                    "prompt",
                    "visible_text",
                    "repair",
                )
            )
            or version["repair"].get("original_version") != original["id"]
            or version["repair"].get("outside_pixels_unchanged") is not True
            or not version.get("review", {}).get("acceptable")
            or not (version.get("source_review") or {}).get("acceptable")
        ):
            return None
        key = media_key_from_url(version["url"])
        if not key or _image_digest(key) != version["sha256"]:
            return None
        parent = (
            _repair_lineage(page, original, [r for r in repairs if r.id != job.id], allow_edits)
            if original.get("repair")
            else None
        )
        if original.get("repair") and not parent:
            return None
        return {
            "original": parent["original"] if parent else original,
            "versions": (parent["versions"] if parent else {original["id"]}) | {version["id"]},
            "run_id": str(job.id),
            "review_erase_regions": None,
        }
    if method == "local-citation-removal-v2":
        if checkpoint.get("version_id") != version["id"] or checkpoint.get("error"):
            return None
        run_id = checkpoint.get("run_id")
    elif method == "local-chat-edit-v2":
        run_id = None
    else:
        return None
    current, seen, latest_job = version, set(), None
    review_erase_regions = None
    while current.get("repair", {}).get("method") in {
        "local-citation-removal-v1",
        "local-citation-removal-v2",
        "local-chat-edit-v2",
    }:
        if current["id"] in seen:
            return None
        seen.add(current["id"])
        repair = current["repair"]
        chat_edit = repair["method"] == "local-chat-edit-v2"

        def original_for(job, chat_edit=chat_edit):
            original = job.input.get("originals", {}).get(page["id"], {})
            if chat_edit:
                return original.get("version") or (
                    job.input.get("original", {}) if job.input.get("slide_id") == page["id"] else {}
                )
            return original

        def edit_preview(job):
            result = job.result or {}
            return next(
                (p for p in result.get("edits", []) if p.get("page_id") == page["id"]), result
            )

        def confirmed_edit(job, chat_edit=chat_edit, repair=repair, current=current):
            if not chat_edit:
                return job.input.get("image_action") == "repair"
            if job.input.get("image_action") != "edit" or not repair.get("confirmed_by_user"):
                return False
            result = job.result or {}
            preview = edit_preview(job)
            applied = result.get("applied_versions", {}).get(page["id"]) or result.get(
                "applied_version_id"
            )
            return (
                applied == current["id"]
                and preview.get("page_id") == page["id"]
                and preview.get("preview_url") == current.get("url")
                and bool(preview.get("operations"))
                and (
                    allow_edits
                    or all(not op.get("replacement_text") for op in preview["operations"])
                )
            )

        job = next(
            (
                job
                for job in repairs
                if (not run_id or str(job.id) == run_id)
                and page["id"] in job.input.get("targets", [])
                and original_for(job).get("id") == repair.get("original_version")
                and confirmed_edit(job)
            ),
            None,
        )
        if not job or repair.get("outside_pixels_unchanged") is not True:
            return None
        if latest_job is None and chat_edit:
            review_erase_regions = [
                region
                for op in edit_preview(job)["operations"]
                if not op.get("replacement_text")
                for region in op["regions"]
            ]
        latest_job = latest_job or job
        original = original_for(job)
        expected_text = repaired_visible_text(
            original.get("visible_text", []), repair.get("removed_texts", [])
        )
        remaining = chat_edit and repair.get("remaining_internal_refs", False)
        if chat_edit:
            from app.modules.image_decks.edit_apply import edited_visible_text

            expected_text = edited_visible_text(
                original, edit_preview(job)["operations"], remaining
            )
        expected_prompt = original.get("prompt", "")
        if not remaining:
            expected_prompt = without_internal_refs(expected_prompt)
        if (
            current.get("prompt") != expected_prompt
            or current.get("visible_text") != expected_text
            or any(current.get(key) != original.get(key) for key in ("width", "height"))
        ):
            return None
        current, run_id = original, None
    key = media_key_from_url(version.get("url", ""))
    if not key:
        return None
    try:
        if _image_digest(key) != version.get("sha256"):
            return None
    except (ValueError, OSError):
        return None
    return {
        "original": current,
        "versions": seen | {current["id"]},
        "run_id": str(latest_job.id),
        "review_erase_regions": review_erase_regions,
    }


def _legacy_review_copy(page, version, erase_regions=None):
    """Derive old cleaned copy from verified original pixels and recorded erase boxes."""
    from app.infrastructure.ocr import recognize_slide
    from app.modules.image_decks.local_repair import covered_line_texts, erased_line_texts

    repair = version.get("repair", {})
    chat_erase = repair.get("method") == "local-chat-edit-v2" and bool(erase_regions)
    legacy_cleanup = (
        repair.get("method") == "local-citation-removal-v2" and "removed_texts" not in repair
    )
    if not chat_erase and not legacy_cleanup:
        return version["visible_text"]
    original = next(
        (v for v in page["versions"] if v["id"] == repair.get("original_version")), None
    )
    if not original:
        return version["visible_text"]
    data = load_image(media_key_from_url(original["url"]) or "")
    if hashlib.sha256(data).hexdigest() != original.get("sha256"):
        raise ValueError("清理前图片校验不一致，不能调整复核文案")
    lines = recognize_slide(data)
    size = (original["width"], original["height"])
    if chat_erase:
        from app.modules.image_decks.edit_apply import edited_visible_text

        removed = covered_line_texts(lines, size, erase_regions)
        return edited_visible_text(
            version, [{"original_texts": removed, "replacement_text": ""}], False
        )
    removed = erased_line_texts(lines, size, repair.get("regions", []))
    return repaired_visible_text(version["visible_text"], removed)


async def saved_candidates(session, project, state, targets, sample_version, *, review_only=False):
    # First visits have no frozen generation inputs or images to recover.
    # Never substitute today's signature for a missing saved input signature.
    if not state.get("signature") or not state.get("pages") or not targets:
        return {}
    repairs = (
        await session.scalars(
            select(AgentRun)
            .where(
                AgentRun.project_id == project.id,
                AgentRun.skill_name == project.generation_method,
                AgentRun.input["image_action"].astext.in_(["repair", "edit"]),
                AgentRun.input["signature"].astext == state["signature"],
                AgentRun.status == "completed",
            )
            .order_by(AgentRun.created_at.desc())
        )
    ).all()
    producer = aliased(AgentRun)
    repairs = list(repairs) + list(
        await session.scalars(
            select(AgentRun)
            .join(producer, producer.id == AgentRun.root_run_id)
            .where(
                AgentRun.project_id == project.id,
                AgentRun.stage == "auto_text_repair",
                AgentRun.status == "completed",
                producer.input["signature"].astext == state["signature"],
            )
        )
    )
    selected = {}
    for page in state["pages"]:
        if page["id"] not in targets and page["id"] != state.get("sample_id"):
            continue
        version = next(
            (v for v in reversed(page.get("versions", [])) if v.get("url") == page.get("url")),
            None,
        )
        if (
            version
            and not image_has_internal_refs(version)
            and not (review_only and (version.get("source_review") or {}).get("relation_pending"))
        ):
            selected[page["id"]] = (page, version)
    # Storage may be remote; independent checks must not block the API event loop.
    verified = await asyncio.gather(
        *(
            asyncio.to_thread(_repair_lineage, page, version, repairs, review_only)
            for page, version in selected.values()
        )
    )
    lineages = dict(zip(selected, verified, strict=True))
    sample_versions = {sample_version}
    sample = selected.get(state.get("sample_id"))
    sample_lineage = lineages.get(state.get("sample_id"))
    if sample and sample[1]["id"] == sample_version and sample_lineage:
        sample_versions.update(sample_lineage["versions"])
    candidates = {}
    for page, version in selected.values():
        if page["id"] not in targets:
            continue
        lineage = lineages[page["id"]]
        if version.get("repair") and not lineage:
            continue
        original = lineage["original"] if lineage else version
        candidates[original["id"]] = (page, version, original, lineage)
    if not candidates:
        return {}
    root = aliased(AgentRun)
    rows = list(
        await session.execute(
            select(AgentArtifact, AgentRun.input, root.input)
            .join(AgentRun, AgentRun.id == AgentArtifact.run_id)
            .join(root, root.id == AgentRun.root_run_id)
            .where(
                root.project_id == project.id,
                root.skill_name == project.generation_method,
                AgentArtifact.kind == "image",
                AgentArtifact.data["payload"]["id"].astext.in_(candidates),
            )
            .order_by(AgentArtifact.created_at.desc())
        )
    )
    single = await session.execute(
        select(AgentArtifact, AgentRun.input)
        .join(AgentRun, AgentRun.id == AgentArtifact.run_id)
        .where(
            AgentRun.project_id == project.id,
            AgentRun.skill_name == project.generation_method,
            AgentRun.execution_mode == "single",
            AgentRun.input["image_pipeline_version"].as_integer() == 5,
            AgentArtifact.kind == "image",
            AgentArtifact.data["payload"]["id"].astext.in_(candidates),
        )
        .order_by(AgentArtifact.created_at.desc())
    )
    rows.extend(
        (
            artifact,
            {"page_id": artifact.data["page_id"]},
            {
                **snapshot,
                "sample_version": artifact.data.get("sample_version"),
            },
        )
        for artifact, snapshot in single
    )
    result = {}
    for artifact, child_input, producer_input in rows:
        original = artifact.data["payload"]
        page, version, anchor, lineage = candidates[original["id"]]
        if (
            page["id"] in result
            or child_input.get("page_id") != page["id"]
            or producer_input.get("signature") != state["signature"]
            or (not review_only and producer_input.get("sample_version") not in sample_versions)
            or original.get("url") != anchor["url"]
            or original.get("sha256") != anchor.get("sha256")
            or original.get("prompt") != anchor.get("prompt")
            or original.get("visible_text") != anchor.get("visible_text")
            or artifact.data.get("content_hash") != fingerprint(original)
            or (not lineage and image_has_internal_refs(original))
        ):
            continue
        # The immutable artifact binds the actual rendered text; notes may have been edited.
        restored = copy.deepcopy(version if lineage else original)
        restored["speaker_notes"] = page.get("speaker_notes", restored["speaker_notes"])
        if review_only and lineage:
            restored["review_visible_text"] = await asyncio.to_thread(
                _legacy_review_copy, page, version, lineage.get("review_erase_regions")
            )
        result[page["id"]] = {"version": restored, "artifact_id": str(artifact.id)}
        if lineage:
            result[page["id"]]["repair_run_id"] = lineage["run_id"]
    return result


async def assert_no_uncertain_images(session, project_id, targets):
    uncertain = await session.scalar(
        select(AgentCall.id)
        .join(AgentRun, AgentRun.id == AgentCall.run_id)
        .where(
            AgentRun.project_id == project_id,
            AgentRun.input["page_id"].astext.in_(targets),
            AgentCall.kind == "image",
            AgentCall.status.in_(["reserved", "external_outcome_unknown"]),
        )
        .limit(1)
    )
    if uncertain:
        raise HTTPException(
            409,
            "未保存图片的页面有生图请求结果不确定，继续可能重复计费；"
            "请在原任务确认重发，或明确选择重新生成",
        )
