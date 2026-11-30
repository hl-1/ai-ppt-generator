"""Create reproducible image jobs under the existing AgentRun project lock."""

import copy
import hashlib
import json
import uuid

from fastapi import HTTPException
from sqlalchemy import select

from app.core.skill_catalog import presentation_catalog, requires_sample
from app.engine.content.image_outline import IMAGE_OUTLINE_CONTRACT, image_outline_page
from app.infrastructure.llm.skill import skill_api_key, skill_model_config
from app.modules.agents.models import AgentMessage, AgentRun
from app.modules.agents.service import add_event, conversation, source_snapshot
from app.modules.agents.skills import load_skill
from app.modules.image_decks.citations import (
    image_has_internal_refs,
    invalidate_internal_ref_images,
)
from app.modules.image_decks.provider import api_key, model_config
from app.modules.image_decks.resources import bundle
from app.modules.outlines.inputs import project_input_signature


def signature(project) -> str:
    value = {
        "method": project.generation_method,
        "style": project.skill_style,
        "pages": project.outline.pages if project.outline else [],
        "input": project_input_signature(project),
        "confirmed": bool(project.outline and project.outline.status == "confirmed"),
    }
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def sample_candidate(state):
    page = next((p for p in state.get("pages", []) if p["id"] == state.get("sample_id")), None)
    if not page or not page.get("url"):
        return None
    version = next((v for v in reversed(page.get("versions", [])) if v["url"] == page["url"]), None)
    return (
        {"page_id": page["id"], "version": copy.deepcopy(version)}
        if version and not image_has_internal_refs(version)
        else None
    )


def normalize_repaired_pages(state):
    """Read old cleanup checkpoints without presenting successful cleanup as a failure."""
    for page in state.get("pages", []):
        if page.get("status") != "failed" or page.get("error") not in {
            "编号已清除，原页面仍需完成图片或来源审核",
            "局部修改已保存，原页面仍需完成审核",
        }:
            continue
        version = next(
            (v for v in page.get("versions", []) if v.get("url") == page.get("url")), None
        )
        checkpoint = page.get("local_repair_result", {})
        if (
            version
            and (
                (
                    version.get("repair", {}).get("method") == "local-citation-removal-v2"
                    and checkpoint.get("version_id") == version["id"]
                )
                or (
                    version.get("repair", {}).get("method") == "local-chat-edit-v2"
                    and version["repair"].get("confirmed_by_user")
                )
            )
            and not image_has_internal_refs(version)
        ):
            page.update(status="awaiting_review", stage="awaiting_review", error=None)


def public_deck(project) -> dict:
    from app.core.config import get_settings
    from app.infrastructure.ocr import available

    state = copy.deepcopy(project.image_deck or {})
    state.pop("bundle", None)
    state.pop("model_config", None)
    state.pop("text_model_config", None)
    state.pop("design_plan", None)
    state.pop("content_context", None)
    state.setdefault("revision", 0)
    state.setdefault("phase", "draft")
    state.setdefault("pages", [])
    from app.infrastructure.storage.display_assets import cached_assets, needs_assets, valid_assets
    from app.infrastructure.storage.media import media_key_from_url

    state["display_assets_pending"] = False
    for page in state["pages"]:
        page.pop("display_assets", None)
        for version in page.get("versions", []):
            assets = version.get("display_assets")
            if not valid_assets(version, assets):
                version.pop("display_assets", None)
                key = media_key_from_url(version.get("url", ""))
                assets = cached_assets(key) if key else None
                if valid_assets(version, assets):
                    version["display_assets"] = assets
                else:
                    assets = None
            if assets and get_settings().media_cdn_base_url:
                assets = copy.deepcopy(assets)
                for role in ("thumbnail", "preview"):
                    assets[role]["url"] = (
                        get_settings().media_cdn_base_url.rstrip("/") + assets[role]["url"]
                    )
                version["display_assets"] = assets
            if page.get("url") == version.get("url"):
                if assets:
                    page["display_assets"] = assets
                elif needs_assets(version):
                    state["display_assets_pending"] = True
            # Display metadata belongs to the page manifest, not the content-version API.
            version.pop("display_assets", None)
            version.pop("display_assets_failure", None)
    normalize_repaired_pages(state)
    state["repair_page_ids"] = invalidate_internal_ref_images(state)
    state["local_repair_available"] = available()
    state["method"] = project.generation_method
    state["style"] = project.skill_style
    state["image_configured"] = bool(api_key())
    state["text_configured"] = bool(skill_api_key())
    state["configured"] = state["image_configured"] and state["text_configured"]
    state["fast_sample_available"] = get_settings().multi_agent_enabled and (
        not get_settings().image_content_pipeline_enabled or get_settings().agent_react_enabled
    )
    state["text_model"] = (project.image_deck or {}).get("text_model_config", {}).get("model")
    state["model"] = (project.image_deck or {}).get("model_config", model_config())["model"]
    state["sample_required"] = requires_sample(project.generation_method)
    state["stale"] = bool(state.get("signature") and state["signature"] != signature(project))
    candidate = sample_candidate(state)
    state["sample_candidate_version_id"] = (
        candidate["version"]["id"]
        if candidate and not state["stale"] and get_settings().multi_agent_enabled
        else None
    )
    return state


async def create_image_run(session, project, body, *, commit=True, retry_of=None):
    from app.core.config import get_settings
    from app.modules.agents.delivery_policy import automatic
    from app.modules.agents.orchestrator import configure, enabled
    from app.modules.agents.registry import load_agent

    auto = automatic(project)
    if auto and project.skill_session.get("phase") == "receiving":
        raise HTTPException(409, "请先提交材料并完成自动整稿容量检查")

    profile = presentation_catalog().get(body.skill)
    if project.generation_method != body.skill or profile is None:
        raise HTTPException(422, "任务与项目生成方式不一致")
    sample_required = profile.sample_required

    if body.image_action == "review" and (not enabled(body) or body.regenerate_all):
        raise HTTPException(422, "复核需要多智能体模式，且不能同时要求重新生成")
    if body.review_all and body.image_action != "review":
        raise HTTPException(422, "全量复核仅用于已有图片复核")
    if body.sample_planning == "combined" and (body.image_action != "sample" or not enabled(body)):
        raise HTTPException(422, "快速规划仅适用于多智能体模式的代表样张")
    if body.sample_version_id and (
        not sample_required or body.image_action not in {"all", "review"} or not enabled(body)
    ):
        raise HTTPException(422, "沿用样张需要启用样张确认和多智能体模式")
    if not project.outline or project.outline.status != "confirmed" or not project.outline.pages:
        raise HTTPException(409, "请先确认大纲")
    if body.image_action == "repair":
        from app.modules.image_decks.repair_jobs import create_repair_run

        return await create_repair_run(session, project, body)
    if body.image_action == "edit":
        from app.modules.image_decks.edit_jobs import create_edit_run

        return await create_edit_run(session, project, body)
    if len(project.outline.pages) > profile.max_pages:
        raise HTTPException(422, f"当前生成方式最多支持 {profile.max_pages} 页")
    previous = retry_of.input if retry_of else {}
    image_config = previous.get("model_config") or model_config()
    text_config = previous.get("text_model_config") or skill_model_config()
    if body.image_action != "review" and not api_key(image_config["base_url"]):
        raise HTTPException(422, "请先配置项目生图服务的 SKILL_IMAGE_API_KEY")
    if not skill_api_key(text_config):
        raise HTTPException(422, "请先配置当前项目文本模型的凭据")
    if body.image_action == "slide" and not body.slide_id:
        raise HTTPException(422, "请选择要重新生成的页面")
    from app.modules.image_decks.preparation_jobs import stop_react_preparation

    await stop_react_preparation(session, project, "已转入用户发起的生成任务，沿用已准备内容")
    active = await session.scalar(
        select(AgentRun.id).where(
            AgentRun.project_id == project.id, AgentRun.status.in_(["queued", "running"])
        )
    )
    if active:
        raise HTTPException(409, "项目已有任务正在执行，请等待完成或取消")
    state = copy.deepcopy(project.image_deck or {})
    if body.revision is not None and body.revision != state.get("revision", 0):
        raise HTTPException(409, "页面状态已更新，请刷新后重试")
    current_signature = signature(project)
    if state.get("signature") != current_signature:
        state = {
            "phase": "draft",
            "revision": state.get("revision", 0),
            "pages": [],
            "signature": current_signature,
            "sample_approved": False,
            "bundle": bundle(body.skill, project.skill_style),
            "model_config": image_config,
        }
    pages_by_id = {p["id"]: p for p in state["pages"]}
    for position, plan in enumerate(project.outline.pages, 1):
        page_id = str(plan["id"])
        pages_by_id.setdefault(
            page_id,
            {
                "id": page_id,
                "position": position,
                "title": plan["title"],
                "status": "pending",
                "versions": [],
                "speaker_notes": "",
            },
        )
    state["pages"] = [pages_by_id[str(p["id"])] for p in project.outline.pages]
    normalize_repaired_pages(state)
    invalidate_internal_ref_images(state)
    continuation = None
    if body.sample_version_id and body.image_action != "review":
        sample = pages_by_id.get(state.get("sample_id"))
        if sample and sample.get("requires_regeneration"):
            raise HTTPException(409, "样张含内部来源编号，请重新生成样张后再继续")
        candidate = sample_candidate(state)
        if not candidate or candidate["version"]["id"] != body.sample_version_id:
            raise HTTPException(409, "样张版本已变化或不存在，请刷新后选择当前图片")
        if not state.get("sample_approved"):
            sample = pages_by_id[candidate["page_id"]]
            if (
                sample["status"] == "ready"
                and candidate["version"].get("review", {}).get("acceptable")
                and state.get("workflow_review", {}).get("status") == "completed"
            ):
                # Clicking continue confirms this exact, already-reviewed version atomically.
                state.update(sample_approved=True, approved_sample_version=body.sample_version_id)
            else:
                continuation = candidate
    if (
        sample_required
        and body.image_action not in {"sample", "review"}
        and not state.get("sample_approved")
        and not continuation
        and not auto
    ):
        raise HTTPException(409, "请先生成并确认一页样张，再生成整份 PPT")
    if body.image_action == "sample":
        target = next((p for p in state["pages"] if p["position"] > 1), state["pages"][0])
        targets = [target["id"]]
        state["sample_id"] = target["id"]
        invalidate_sample(state)
    elif body.image_action == "slide":
        targets = [str(body.slide_id)]
        if targets[0] not in pages_by_id:
            raise HTTPException(404, "页面不存在")
        if targets[0] == state.get("sample_id"):
            invalidate_sample(state)
    else:
        targets = [
            p["id"]
            for p in state["pages"]
            if body.review_all or body.regenerate_all or p["status"] != "ready"
        ]
        if (
            not targets
            and body.image_action != "review"
            and (enabled(body) or get_settings().image_content_pipeline_enabled)
            and state.get("workflow_review", {}).get("status") not in {None, "completed"}
        ):
            targets = [p["id"] for p in state["pages"]]
        if (
            body.image_action != "review"
            and sample_required
            and (state.get("sample_approved") or continuation)
        ):
            targets = [t for t in targets if t != state.get("sample_id")]
    if not targets:
        raise HTTPException(409, "所有页面均已就绪")
    saved = {}
    if (
        (enabled(body) or get_settings().image_content_pipeline_enabled)
        and body.image_action in {"all", "review"}
        and not body.regenerate_all
    ):
        from app.modules.image_decks.recovery import assert_no_uncertain_images, saved_candidates

        saved = await saved_candidates(
            session,
            project,
            state,
            targets,
            body.sample_version_id or state.get("approved_sample_version"),
            review_only=body.image_action == "review",
        )
        if body.image_action == "review":
            targets = [sid for sid in targets if sid in saved]
            if not targets:
                raise HTTPException(409, "没有可复核的已保存图片，请先处理内部编号或图片版本问题")
        else:
            await assert_no_uncertain_images(session, project.id, set(targets) - saved.keys())
    # Saved images can be audited against their original visual system after adapter upgrades.
    saved_design = copy.deepcopy(state.get("design_plan")) if saved else None
    # New runs pick up adapter upgrades; existing runs retain their frozen input.
    current_bundle = bundle(body.skill, project.skill_style)
    if (
        state["bundle"] != current_bundle
        or state.get("text_model_config") != text_config
        or state.get("outline_contract") != IMAGE_OUTLINE_CONTRACT
        or (enabled(body) and state.get("design_contract") != load_agent("design").content_hash)
        or (
            not enabled(body)
            and {p["id"] for p in project.outline.pages}
            - {p["page_id"] for p in state.get("design_plan", {}).get("slides", [])}
        )
        or (
            body.instruction.strip()
            and state.get("design_instruction", "") != body.instruction.strip()
        )
    ):
        state.pop("design_plan", None)
        state.pop("design_sample_version", None)
    state["bundle"] = current_bundle
    state["text_model_config"] = text_config
    state["outline_contract"] = IMAGE_OUTLINE_CONTRACT
    if body.image_action != "review":
        state["model_config"] = image_config
    for p in state["pages"]:
        if p["id"] in targets:
            p["status"], p["error"] = "pending", None
            p.pop("stage", None)
            if body.image_action == "review":
                p.pop("review_attempt", None)
    thread = await conversation(session, project)
    skill = load_skill(body.skill)
    run = AgentRun(
        id=uuid.uuid4(),
        project_id=project.id,
        conversation_id=thread.id,
        request_key=body.request_key,
        skill_name=body.skill,
        skill=skill.model_dump(),
        instruction=body.instruction.strip(),
        input={
            **({"skill_session_id": project.skill_session["id"]} if project.skill_session else {}),
            "title": project.title,
            "sources": source_snapshot(project),
            "pages": [image_outline_page(page) for page in project.outline.pages],
            "outline_contract": IMAGE_OUTLINE_CONTRACT,
            "signature": current_signature,
            "bundle": state["bundle"],
            "model_config": state["model_config"],
            "text_model_config": text_config,
            "design_plan": copy.deepcopy(state.get("design_plan")),
            "design_sample_version": state.get("design_sample_version"),
            "targets": targets,
            "image_action": body.image_action,
            "sample_planning": body.sample_planning,
            "sample_version_id": body.sample_version_id,
            "continuation_sample": continuation,
            "saved_candidates": saved,
            "saved_design": saved_design,
            "reuse_page_count": len(saved),
            "slide_id": str(body.slide_id) if body.slide_id else None,
            "revision": body.revision,
            "regenerate_all": body.regenerate_all,
            "review_all": body.review_all,
            "page_count": len(targets),
        },
        state={"prepared": {"kind": "image-deck"}},
        event_seq=0,
    )
    if project.skill_session or enabled(body):
        configure(run, project)
        run.input["pages"] = [
            {**page, "position": i} for i, page in enumerate(run.input["pages"], 1)
        ]
    elif get_settings().image_content_pipeline_enabled and body.image_action in {
        "sample",
        "all",
        "slide",
    }:
        from app.modules.image_decks.content_center import project_context

        run.input["image_pipeline_version"] = 5
        run.input["content_context"] = project_context(project)
        run.input["content_context"]["text_model_config"] = text_config
        if run.instruction:
            run.input["content_context"]["instructions"].append(run.instruction)
        run.input["pages"] = [
            {**page, "position": i} for i, page in enumerate(run.input["pages"], 1)
        ]
    state.update(
        phase="generating", active_run_id=str(run.id), revision=state.get("revision", 0) + 1
    )
    if auto:
        state["auto_complete"] = True
    project.image_deck, project.status = state, "generating"
    session.add(run)
    await session.flush()
    if run.execution_mode == "multi":
        from app.modules.agents.outbox import enqueue

        await enqueue(session, run)
    session.add(
        AgentMessage(
            conversation_id=thread.id,
            run_id=run.id,
            role="user",
            content="复核已有图片，保留现有画面"
            if body.image_action == "review"
            else run.instruction or "生成样张"
            if body.image_action == "sample"
            else run.instruction or "生成图片式 PPT",
            details={"skill": body.skill, "image_action": body.image_action},
        )
    )
    await add_event(
        session,
        run,
        "queued",
        {
            "message": f"复核 {len(saved)} 页已有图片，审核意见将显示在任务中"
            if body.image_action == "review"
            else f"沿用 {len(saved)} 页已有图片，补齐审核与缺失页面"
            if saved
            else "整页生图任务已保存，等待执行"
        },
    )
    if commit:
        await session.commit()
    else:
        await session.flush()
    return run


async def finish_image_run(session, project, run, status, error):
    state = copy.deepcopy(project.image_deck or {})
    if state.get("active_run_id") != str(run.id):
        return
    state.pop("active_run_id", None)
    if run.input.get("image_pipeline_version", 1) >= 5:
        state["workflow_review"] = {"run_id": str(run.id), "status": status, "error": error}
    if run.input.get("image_action") == "edit":
        # Preview runs never change page pixels, statuses, approvals or review gates.
        state["phase"] = run.input.get("previous_phase", "partial")
        state["revision"] += 1
        project.image_deck = state
        project.status = run.input.get("previous_project_status", "outline_ready")
        return
    for page in state.get("pages", []):
        if page["id"] in run.input["targets"] and page["status"] in {"generating", "pending"}:
            if run.input.get("image_action") == "review" and page.get("url"):
                page.update(status="awaiting_review", stage="awaiting_review", error=None)
            else:
                page["status"], page["error"] = "failed", error or "任务已取消，可重试"
                page["failure_phase"] = (
                    "preparation"
                    if (not page.get("url") and page.get("stage") not in {"image", "reviewing"})
                    else "image"
                )
                page["stage"] = "failed"
    ready = all(p["status"] == "ready" for p in state.get("pages", []))
    if run.input.get("image_action") in {"repair", "edit"}:
        ready = ready and state.get("workflow_review", {}).get("status") in {None, "completed"}
    sample = next((p for p in state["pages"] if p["id"] == state.get("sample_id")), None)
    if sample and sample["status"] == "ready" and not state.get("sample_approved"):
        state["phase"] = "sample_ready"
    else:
        state["phase"] = "ready" if ready else "partial"
    state["revision"] += 1
    project.image_deck = state
    project.status = "ready" if ready else "outline_ready"


def invalidate_sample(state):
    state["sample_approved"] = False
    state.pop("approved_sample_version", None)
    for page in state["pages"]:
        if page["id"] != state.get("sample_id"):
            page.update(status="pending", error=None)
