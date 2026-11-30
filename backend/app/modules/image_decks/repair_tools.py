"""A project-bound, deterministic Tool; it never builds or calls a model client."""

import asyncio
import copy
import hashlib
import uuid

from langchain_core.tools import tool

from app.infrastructure.database.session import async_session_factory
from app.infrastructure.storage.media import load_image, media_key_from_url, media_url, store_image
from app.modules.agents.models import AgentRun
from app.modules.agents.runtime import RunCancelled, execution_context
from app.modules.image_decks.citations import repaired_visible_text, without_internal_refs
from app.modules.image_decks.local_repair import repair_image
from app.modules.image_decks.service import signature
from app.modules.projects.models import Project


def build_local_repair_tool(run):
    """Bind write access to the pages frozen in an explicitly authorized repair run."""
    if run.input.get("image_action") != "repair":
        raise ValueError("局部修复工具只能用于已授权的修复任务")

    @tool
    async def repair_internal_citations(page_id: str) -> dict:
        """在原图上本地清除指定页的内部来源编号，保留历史和区域外像素；失败保留原图。

        仅接受当前修复任务中的 page_id，不调用大模型，不生成新构图。
        返回 ok、页码、修复版本与区域，或失败原因；不返回图片二进制。
        """
        if page_id not in run.input["targets"] or page_id not in run.input["originals"]:
            return {"ok": False, "page_id": page_id, "message": "页面不在本次授权修复范围内"}
        return await _repair_page(run, page_id, run.input["originals"][page_id])

    return repair_internal_citations


async def _repair_page(run, page_id, original):
    from app.modules.image_decks.tasks import _current_page, _update

    context = execution_context.get()
    context.check_budget()
    page = await _current_page(run, page_id)
    if page.get("completed_run_id") == str(run.id):
        return {"ok": True, "page_id": page_id, "position": page["position"], "cached": True}
    checkpoint = page.get("local_repair_result", {})
    if checkpoint.get("run_id") == str(run.id) and checkpoint.get("error"):
        return {
            "ok": False,
            "page_id": page_id,
            "position": page["position"],
            "message": checkpoint["error"],
            "cached": True,
        }
    await context.emit("repair_started", {"message": f"正在本地清除第 {page['position']} 页编号"})
    try:
        if page.get("url") != original["url"]:
            raise ValueError("原图版本已变化，请刷新后重试")
        data = load_image(media_key_from_url(original["url"]) or "")
        if hashlib.sha256(data).hexdigest() != original.get("sha256"):
            raise ValueError("原图校验不一致，已停止修复")
        if original.get("repair", {}).get("method") == "local-citation-removal-v1":
            result = await asyncio.to_thread(repair_image, data, allow_noop=True)
        else:
            result = await asyncio.to_thread(repair_image, data)
        version = {
            **copy.deepcopy(original),
            "id": uuid.uuid4().hex,
            "sha256": hashlib.sha256(result["data"]).hexdigest(),
            "prompt": without_internal_refs(original.get("prompt", "")),
            "visible_text": repaired_visible_text(
                original.get("visible_text", []), result.get("removed_texts", [])
            ),
            "speaker_notes": without_internal_refs(page.get("speaker_notes", "")),
            "model": "本地像素修复（无大模型）",
            "text_model": None,
            "repair": {
                "method": "local-citation-removal-v2",
                "original_version": original["id"],
                "regions": result["regions"],
                "outside_pixels_unchanged": True,
                "removed_texts": result.get("removed_texts", []),
            },
        }
        await _save_repair(run, page_id, original, version, result["data"])
        return {
            "ok": True,
            "page_id": page_id,
            "position": page["position"],
            "version_id": version["id"],
            "regions": result["regions"],
            "cached": False,
        }
    except (ValueError, OSError) as error:
        await _update(
            run,
            page_id,
            status="failed",
            stage="failed",
            error=str(error)[:300],
            local_repair_result={"run_id": str(run.id), "error": str(error)[:300]},
        )
        return {
            "ok": False,
            "page_id": page_id,
            "position": page["position"],
            "message": str(error)[:300],
            "cached": False,
        }


async def _save_repair(run, page_id, original, version, data):
    """Publish pixels, history and sample pointers together under the project lock."""
    async with async_session_factory() as session:
        project = await session.get(Project, run.project_id, with_for_update=True)
        row = await session.get(AgentRun, run.id)
        if (
            not project
            or not row
            or row.cancel_requested
            or row.status not in {"queued", "running"}
        ):
            raise RunCancelled()
        state = copy.deepcopy(project.image_deck)
        if (
            state.get("active_run_id") != str(run.id)
            or state.get("signature") != run.input["signature"]
            or signature(project) != run.input["signature"]
        ):
            raise RunCancelled()
        page = next(p for p in state["pages"] if p["id"] == page_id)
        if page.get("url") != original["url"]:
            raise ValueError("原图版本已变化，请刷新后重试")
        key = await asyncio.to_thread(
            store_image,
            user_id=uuid.UUID(run.input["user_id"]),
            project_id=run.project_id,
            data=data,
            extension=".png",
        )
        version["url"] = media_url(key)
        reviewed = bool(version.get("review", {}).get("acceptable"))
        source_review = version.get("source_review")
        reviewed = reviewed and (
            source_review is None
            or (
                source_review.get("acceptable") is True
                and not source_review.get("relation_pending")
            )
        )
        page.update(
            versions=[*page["versions"], version],
            url=version["url"],
            selected_version=version["id"],
            prompt=version["prompt"],
            visible_text=version["visible_text"],
            speaker_notes=version["speaker_notes"],
            status="ready" if reviewed else "awaiting_review",
            stage="ready" if reviewed else "awaiting_review",
            error=None,
            requires_regeneration=False,
            completed_run_id=str(run.id),
            local_repair_result={"run_id": str(run.id), "version_id": version["id"]},
        )
        if state.get("sample_id") == page_id:
            for field in ("approved_sample_version", "design_sample_version"):
                if state.get(field) == original["id"]:
                    state[field] = version["id"]
        state["revision"] += 1
        project.image_deck = state
        await session.commit()
