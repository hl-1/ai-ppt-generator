"""Create reproducible image jobs under the existing AgentRun project lock."""

import copy
import hashlib
import json
import uuid

from fastapi import HTTPException
from sqlalchemy import select

from app.engine.content.image_outline import IMAGE_OUTLINE_CONTRACT, image_outline_page
from app.infrastructure.llm.skill import skill_api_key, skill_model_config
from app.modules.agents.models import AgentMessage, AgentRun
from app.modules.agents.service import add_event, conversation, source_snapshot
from app.modules.agents.skills import load_skill
from app.modules.image_decks.provider import api_key, model_config
from app.modules.image_decks.resources import METHODS, bundle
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


def public_deck(project) -> dict:
    state = copy.deepcopy(project.image_deck or {})
    state.pop("bundle", None)
    state.pop("model_config", None)
    state.pop("text_model_config", None)
    state.pop("design_plan", None)
    state.setdefault("revision", 0)
    state.setdefault("phase", "draft")
    state.setdefault("pages", [])
    state["method"] = project.generation_method
    state["style"] = project.skill_style
    state["image_configured"] = bool(api_key())
    state["text_configured"] = bool(skill_api_key())
    state["configured"] = state["image_configured"] and state["text_configured"]
    state["text_model"] = (project.image_deck or {}).get("text_model_config", {}).get("model")
    state["model"] = (project.image_deck or {}).get("model_config", model_config())["model"]
    state["stale"] = bool(state.get("signature") and state["signature"] != signature(project))
    return state


async def create_image_run(session, project, body):
    if project.generation_method != body.skill or body.skill not in METHODS:
        raise HTTPException(422, "任务与项目生成方式不一致")
    if not project.outline or project.outline.status != "confirmed" or not project.outline.pages:
        raise HTTPException(409, "请先确认大纲")
    if body.skill == "baoyu-slide-deck" and len(project.outline.pages) > 30:
        raise HTTPException(422, "Baoyu 幻灯片最多支持 30 页")
    if not api_key():
        raise HTTPException(422, "请先配置 SKILL_IMAGE_API_KEY，两个 Skill 共用此配置")
    if not skill_api_key():
        raise HTTPException(422, "请先配置独立的 SKILL_LLM_API_KEY，两个 Skill 不使用默认 LLM 配置")
    if body.image_action == "slide" and not body.slide_id:
        raise HTTPException(422, "请选择要重新生成的页面")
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
            "model_config": model_config(),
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
    if (
        body.skill == "codex-ppt"
        and body.image_action != "sample"
        and not state.get("sample_approved")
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
        targets = [p["id"] for p in state["pages"] if body.regenerate_all or p["status"] != "ready"]
        if body.skill == "codex-ppt" and state.get("sample_approved"):
            targets = [t for t in targets if t != state.get("sample_id")]
    if not targets:
        raise HTTPException(409, "所有页面均已就绪")
    # New runs pick up adapter upgrades; existing runs retain their frozen input.
    current_bundle = bundle(body.skill, project.skill_style)
    text_config = skill_model_config()
    if (
        state["bundle"] != current_bundle
        or state.get("text_model_config") != text_config
        or state.get("outline_contract") != IMAGE_OUTLINE_CONTRACT
    ):
        state.pop("design_plan", None)
        state.pop("design_sample_version", None)
    state["bundle"] = current_bundle
    state["text_model_config"] = text_config
    state["outline_contract"] = IMAGE_OUTLINE_CONTRACT
    if body.image_action == "sample" or (body.skill == "baoyu-slide-deck" and body.regenerate_all):
        state["model_config"] = model_config()
    for p in state["pages"]:
        if p["id"] in targets:
            p["status"], p["error"] = "pending", None
            p.pop("stage", None)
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
            "slide_id": str(body.slide_id) if body.slide_id else None,
            "revision": body.revision,
            "regenerate_all": body.regenerate_all,
            "page_count": len(targets),
        },
        state={"prepared": {"kind": "image-deck"}},
        event_seq=0,
    )
    from app.modules.agents.orchestrator import configure, enabled

    if enabled(body):
        configure(run, project)
        run.input["pages"] = [
            {**page, "position": i} for i, page in enumerate(run.input["pages"], 1)
        ]
    state.update(
        phase="generating", active_run_id=str(run.id), revision=state.get("revision", 0) + 1
    )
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
            content=run.instruction or "生成样张"
            if body.image_action == "sample"
            else run.instruction or "生成图片式 PPT",
            details={"skill": body.skill, "image_action": body.image_action},
        )
    )
    await add_event(session, run, "queued", {"message": "整页生图任务已保存，等待执行"})
    await session.commit()
    return run


async def finish_image_run(session, project, run, status, error):
    state = copy.deepcopy(project.image_deck or {})
    if state.get("active_run_id") != str(run.id):
        return
    state.pop("active_run_id", None)
    for page in state.get("pages", []):
        if page["id"] in run.input["targets"] and page["status"] in {"generating", "pending"}:
            page["status"], page["error"] = "failed", error or "任务已取消，可重试"
            page["stage"] = "failed"
    ready = all(p["status"] == "ready" for p in state.get("pages", []))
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
