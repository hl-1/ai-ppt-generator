"""Durable, local citation cleanup, independent of paid generation and sample planning."""

import copy
import uuid

from fastapi import HTTPException

from app.infrastructure.ocr import available
from app.modules.agents.models import AgentMessage, AgentRun
from app.modules.agents.runtime import execution_context
from app.modules.agents.service import add_event, conversation
from app.modules.agents.skills import load_skill
from app.modules.image_decks.citations import page_has_internal_refs
from app.modules.image_decks.service import signature


async def create_repair_run(session, project, body):
    from app.modules.agents.orchestrator import assert_admission

    await assert_admission(session, project)
    if not available():
        raise HTTPException(422, "本地文字识别不可用，请安装 Tesseract 后再使用批量修复")
    state = copy.deepcopy(project.image_deck or {})
    if body.revision != state.get("revision", 0):
        raise HTTPException(409, "页面状态已更新，请刷新后重试")
    if state.get("signature") != signature(project):
        raise HTTPException(409, "大纲或风格已变化，请先处理输入变化")
    originals = {}
    for page in state.get("pages", []):
        if not page_has_internal_refs(page):
            continue
        version = next(
            (v for v in reversed(page.get("versions", [])) if v["url"] == page["url"]), None
        )
        if not version:
            raise HTTPException(409, f"第 {page['position']} 页缺少原图版本记录，无法自动修复")
        originals[page["id"]] = copy.deepcopy(version)
    if not originals:
        raise HTTPException(409, "没有需要修复内部编号的页面")
    thread = await conversation(session, project)
    run = AgentRun(
        id=uuid.uuid4(),
        project_id=project.id,
        conversation_id=thread.id,
        request_key=body.request_key,
        skill_name=body.skill,
        skill=load_skill(body.skill).model_dump(),
        instruction=body.instruction.strip(),
        execution_mode="single",
        input={
            "title": project.title,
            "sources": [],
            "image_action": "repair",
            "targets": list(originals),
            "originals": originals,
            "user_id": str(project.user_id),
            "signature": signature(project),
            "page_count": len(originals),
            "revision": body.revision,
            "regenerate_all": body.regenerate_all,
            "slide_id": str(body.slide_id) if body.slide_id else None,
            "sample_planning": body.sample_planning,
            "sample_version_id": body.sample_version_id,
        },
        state={"prepared": {"kind": "image-deck"}},
    )
    for page in state["pages"]:
        if page["id"] in originals:
            page.update(status="pending", stage="repairing", error=None)
    state.update(phase="repairing", active_run_id=str(run.id), revision=state["revision"] + 1)
    project.image_deck, project.status = state, "generating"
    session.add(run)
    await session.flush()
    session.add(
        AgentMessage(
            conversation_id=thread.id,
            run_id=run.id,
            role="user",
            content=f"批量修复 {len(originals)} 页内部编号，保留原有画面",
            details={"image_action": "repair"},
        )
    )
    await add_event(session, run, "queued", {"message": "本地批量修复已排队，无需大模型调用"})
    await session.commit()
    return run


async def execute_batch_repair(run):
    from app.modules.image_decks.repair_tools import build_local_repair_tool

    context = execution_context.get()
    repair = build_local_repair_tool(run)
    repaired, manual = 0, []
    for page_id in run.input["targets"]:
        context.check_budget()
        context.usage["tool_calls"] += 1
        await context.emit(
            "tool_started",
            {"tool": repair.name, "page_id": page_id, "message": "正在本地定位并清除内部编号"},
        )
        result = await repair.ainvoke({"page_id": page_id})
        if result["ok"]:
            repaired += 1
        else:
            manual.append(
                {"page_id": page_id, "position": result["position"], "message": result["message"]}
            )
        await context.emit(
            "tool_completed",
            {
                "tool": repair.name,
                "page_id": page_id,
                "result": result,
                "message": f"已处理 {repaired + len(manual)} / {len(run.input['targets'])} 页",
            },
        )
    return {"image_deck": True, "repaired": repaired, "manual": manual}
