"""Slash Skill entry and durable user choices before any model/image work."""

import copy
import re
import uuid
from datetime import datetime

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core.skill_catalog import PresentationSkill, page_limit
from app.modules.agents.contracts import fingerprint
from app.modules.agents.orchestrator import assert_admission
from app.modules.image_decks.resources import selected_style, styles
from app.modules.knowledge.schemas import KnowledgeOptions
from app.modules.projects.models import Project
from app.modules.projects.router import CurrentUser, OwnedProject, QueueDep, SessionDep
from app.modules.projects.schemas import ProjectCreate, ProjectDetail, TextSourceCreate
from app.modules.projects.sources import add_text_source
from app.modules.workbench.service import bind_source, context_text

router = APIRouter(tags=["skills"])


class SkillStart(BaseModel):
    route_token: str | None = None
    knowledge: KnowledgeOptions | None = Field(default=None, exclude_if=lambda value: value is None)
    skill: PresentationSkill
    request_key: str = Field(min_length=1, max_length=100)
    instruction: str = Field(default="", max_length=20000)
    auto_generate: bool = False
    page_count: int = Field(default=10, ge=5, le=20)
    style: str | None = None
    submitted_at: datetime | None = None
    workbench_conversation_id: uuid.UUID | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    context_task_ids: list[uuid.UUID] = Field(
        default_factory=list, max_length=8, exclude_if=lambda value: not value
    )


class SkillReply(BaseModel):
    request_key: str = Field(min_length=1, max_length=100)
    revision: int = Field(ge=1)
    value: str = Field(min_length=1, max_length=20000)


def message(state, role, content):
    if role == "assistant" and state.get("messages") and state["messages"][-1]["role"] == role:
        state["messages"][-1]["content"] += "\n\n" + content
        return
    state.setdefault("messages", []).append(
        {"id": uuid.uuid4().hex, "role": role, "content": content}
    )


def ask(state, phase):
    state["phase"] = phase
    prompt = {
        "material": "请告诉我这份 PPT 的主题和内容，或上传参考文档。",
        "style": "这份 PPT 想用什么视觉风格？选择一种后，我会继续和你确认页数。",
        "pages": "计划制作多少页？可以指定页数，也可以让我先结合材料提出建议。",
        "ready": "制作要求已确认。接下来先整理大纲，确认后再生成页面。",
    }[phase]
    message(state, "assistant", prompt)


def start_options(body: SkillStart):
    instruction = body.instruction.strip()
    # Only an explicit leading command can bypass the interactive confirmations.
    # Quoted material and subsequent lines never select the execution mode.
    command = re.split(r"[\r\n。]|(?:材料|内容)\s*[:：]", instruction, maxsplit=1)[0]
    command_auto = bool(
        re.match(
            r"^(?:请\s*)?(?:自动|直接)\s*(?:生成|制作|完成)\s*"
            r"(?:整稿|整份\s*ppt|全部页面)(?:[，,；;：:\s]|$)",
            command,
            re.IGNORECASE,
        )
    )
    auto_generate = body.auto_generate or command_auto
    page_count = body.page_count
    if command_auto and (count := re.search(r"(?<!\d)(\d{1,3})\s*页", command)):
        page_count = int(count[1])
    limit = min(20, page_limit(body.skill, 20))
    if auto_generate and not 5 <= page_count <= limit:
        raise HTTPException(422, f"自动整稿支持 5–{limit} 页")
    if not auto_generate:
        page_count = min(page_count, page_limit(body.skill, 80))
    try:
        named_style = next(
            (
                s["id"]
                for s in styles(body.skill)
                if command_auto and (s["name"] in command or s["id"] in command)
            ),
            None,
        )
        style = selected_style(body.skill, body.style or named_style)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    if auto_generate and body.submitted_at is not None and body.submitted_at.tzinfo is None:
        raise HTTPException(422, "提交时间必须包含时区")
    return auto_generate, page_count, style


@router.post("/skill-sessions", response_model=ProjectDetail, status_code=201)
async def start_skill(body: SkillStart, session: SessionDep, current_user: CurrentUser):
    routed = intent = None
    if body.route_token:
        from app.modules.workbench.intent import read_ticket

        routed, intent = read_ticket(body.route_token, current_user.id)
        if (
            intent.action != "create-presentation"
            or routed.instruction != body.instruction
            or routed.workbench_conversation_id != body.workbench_conversation_id
            or routed.context_task_ids != body.context_task_ids
            or (intent.method and intent.method != body.skill)
        ):
            raise HTTPException(409, "制作请求与路由结果不一致")
    # Serializing this user's starts makes network retries return the same project.
    await session.refresh(current_user, with_for_update=True)
    old = await session.scalar(
        select(Project).where(
            Project.user_id == current_user.id,
            Project.skill_session["request_key"].astext == body.request_key,
        )
    )
    signature = fingerprint(body.model_dump(exclude={"route_token"}))
    if old:
        if old.skill_session.get("start_hash") != signature:
            raise HTTPException(409, "请求标识已用于其他 Skill 或内容")
        if routed:
            from app.modules.workbench.router import attach_request_sources

            await attach_request_sources(session, current_user.id, old, routed, intent)
            await session.refresh(old)
        return old
    instruction = body.instruction.strip()
    auto_generate, page_count, style = start_options(body)
    state = {
        "knowledge": body.knowledge.model_dump(mode="json") if body.knowledge else None,
        "id": uuid.uuid4().hex,
        "skill": body.skill,
        "request_key": body.request_key,
        "start_hash": signature,
        "revision": 1,
        "replies": {},
        "messages": [],
    }
    if intent:
        state["resolved_intent"] = intent.model_dump(mode="json")
    message(state, "user", f"/{body.skill}" + (f" {instruction}" if instruction else ""))
    message(state, "assistant", f"已启用 {body.skill} skill。我们先确认制作要求。")
    ask(state, "style" if instruction else "material")
    defaults = ProjectCreate(
        title=instruction[:100] or "新建演示文稿",
        generation_method=body.skill,
        skill_style=style,
        page_count=page_count,
        page_count_mode="fixed" if auto_generate else "auto",
    ).model_dump(exclude={"auto_title", "discuss_before_outline"})
    project = Project(user_id=current_user.id, title_state={"automatic": True}, **defaults)
    project.skill_session = state
    session.add(project)
    await session.flush()
    conversation_id = await bind_source(
        session, current_user.id, "project", project, body.workbench_conversation_id
    )
    if body.context_task_ids:
        context = await context_text(
            session, current_user.id, conversation_id, body.context_task_ids
        )
        await add_text_source(
            session,
            project,
            TextSourceCreate(
                kind="text", content="以下是用户选择的先前任务结果，作为参考资料：\n" + context
            ),
            commit=False,
        )
    if auto_generate:
        from app.modules.agents.delivery_policy import new_delivery

        state = copy.deepcopy(state)
        delivery, envelope = new_delivery(project, body.submitted_at)
        if body.submitted_at is None:
            envelope.update(submitted_at=None, deadline=None)
        else:
            session.add(delivery)
        state.update(delivery=envelope, phase="receiving")
        state["messages"] = []
        message(state, "user", f"/{body.skill} {instruction}")
        message(state, "assistant", f"自动制作 {page_count} 页，材料接收后开始生成。")
        project.skill_session = copy.deepcopy(state)
    if instruction:
        source_instruction = (
            f"{routed.clarification_context}\n当前补充：{instruction}"
            if routed and routed.clarification_context
            else instruction
        )
        await add_text_source(
            session,
            project,
            TextSourceCreate(kind="text", content=source_instruction),
            commit=False,
        )
    await session.commit()
    await session.refresh(project)
    if routed:
        from app.modules.workbench.router import attach_request_sources

        await attach_request_sources(session, current_user.id, project, routed, intent)
        await session.refresh(project)
    return project


@router.post("/projects/{project_id}/skill-session/submit", response_model=ProjectDetail)
async def submit_skill(project: OwnedProject, session: SessionDep, queue: QueueDep):
    from datetime import UTC, timedelta

    from app.modules.agents.delivery_policy import (
        DEADLINE_SECONDS,
        automatic,
        check_capacity,
        limits,
        new_delivery,
    )
    from app.modules.agents.models import AgentDelivery
    from app.modules.outlines.router import generate_outline

    await session.refresh(project, with_for_update=True)
    state = copy.deepcopy(project.skill_session)
    if not automatic(project):
        raise HTTPException(409, "当前项目未选择自动整稿")
    if state["phase"] != "receiving":
        return project
    envelope = state["delivery"]
    now = datetime.now(UTC)
    draft = not envelope.get("deadline")
    deadline = (
        now + timedelta(seconds=DEADLINE_SECONDS)
        if draft
        else datetime.fromisoformat(envelope["deadline"])
    )
    if now >= deadline:
        raise HTTPException(409, "本次交付期限已到，已保存上传材料")
    if not any(s.char_count for s in project.sources):
        raise HTTPException(422, "请先提交可读取的材料")
    plan = await check_capacity(session, project, deadline)
    delivery_id = uuid.UUID(envelope["id"])
    if draft:
        row, envelope = new_delivery(project, now, delivery_id=delivery_id)
        state["delivery"] = envelope
        session.add(row)
    else:
        row = await session.get(AgentDelivery, delivery_id, with_for_update=True)
        if not row or row.project_id != project.id:
            raise HTTPException(409, "本次交付记录已失效，请重新提交")
    row.state = {**row.state, "limits": limits(project.page_count), "capacity": plan}
    envelope.update(status="generating", capacity=plan)
    state.update(phase="started", revision=state["revision"] + 1)
    project.skill_session = state
    await session.flush()
    await generate_outline(project, session, queue)
    await session.refresh(project)
    return project


@router.post("/projects/{project_id}/skill-session/reply", response_model=ProjectDetail)
async def reply_skill(body: SkillReply, project: OwnedProject, session: SessionDep):
    await session.refresh(project, with_for_update=True)
    state = copy.deepcopy(project.skill_session)
    if not state:
        raise HTTPException(409, "请先通过 /Skill 启动制作")
    signature = fingerprint(body.model_dump())
    previous = state["replies"].get(body.request_key)
    if previous:
        if previous != signature:
            raise HTTPException(409, "请求标识已用于其他回答")
        return project
    if state["revision"] != body.revision:
        raise HTTPException(409, "对话已更新，请根据最新问题回答")
    if project.outline or state["phase"] not in {"material", "style", "pages", "ready"}:
        raise HTTPException(409, "当前制作要求已确认")
    value = body.value.strip()
    phase = state["phase"]
    if phase == "ready":
        if value not in {"edit_style", "edit_pages"}:
            raise HTTPException(422, "请选择需要调整的制作要求")
        message(state, "user", "调整风格" if value == "edit_style" else "调整页数")
        ask(state, "style" if value == "edit_style" else "pages")
    elif phase == "material":
        if value != "__uploaded__":
            if not value:
                raise HTTPException(422, "请输入主题或内容")
            await add_text_source(
                session, project, TextSourceCreate(kind="text", content=value), commit=False
            )
            message(state, "user", value)
        else:
            documents = [source for source in project.sources if source.kind == "document"]
            if not documents:
                raise HTTPException(422, "请先上传参考文档")
            message(state, "user", "\n".join(source.filename for source in documents))
        ask(state, "style")
    elif phase == "style":
        match = next((item for item in styles(state["skill"]) if value in item.values()), None)
        if match is None:
            raise HTTPException(422, "请选择当前 Skill 支持的风格")
        project.skill_style = match["id"]
        state["style_name"] = match["name"]
        message(state, "user", match["name"])
        ask(state, "pages")
    else:
        limit = page_limit(state["skill"], 80)
        if value in {"auto", "自动", "自动规划", "AI 自动规划"}:
            project.page_count_mode = "auto"
            project.outline_proposal = {"required": True}
            state["page_label"] = "AI 建议页数，确认后生成大纲"
        else:
            raw = value.removesuffix("页").strip()
            if not raw.isascii() or not raw.isdecimal() or not 5 <= int(raw) <= limit:
                raise HTTPException(422, f"请输入 5–{limit} 页，或选择自动规划")
            project.page_count, project.page_count_mode = int(raw), "fixed"
            state["page_label"] = f"{project.page_count} 页"
        message(
            state,
            "user",
            "自动规划页数" if project.page_count_mode == "auto" else state["page_label"],
        )
        ask(state, "ready")
    state["revision"] += 1
    state["replies"][body.request_key] = signature
    project.skill_session = state
    await session.commit()
    await session.refresh(project)
    return project


@router.post("/projects/{project_id}/skill-session/continue", response_model=ProjectDetail)
async def continue_skill(
    body: SkillReply, project: OwnedProject, session: SessionDep, queue: QueueDep
):
    await session.refresh(project, with_for_update=True)
    state = copy.deepcopy(project.skill_session)
    if not state:
        raise HTTPException(409, "请先启动 Skill")
    if state["phase"] == "started":
        return project
    if body.value != "confirm":
        raise HTTPException(422, "请明确确认当前制作方案")
    if state["phase"] != "ready" or state["revision"] != body.revision:
        raise HTTPException(409, "请先完成风格和页数选择")
    await assert_admission(session, project)
    if not any(source.char_count for source in project.sources):
        raise HTTPException(422, "请先补充可读取的内容材料")
    message(state, "user", "确认制作要求，开始整理大纲")
    state.update(phase="started", revision=state["revision"] + 1)
    project.skill_session = state
    await session.flush()
    if project.page_count_mode == "auto":
        from app.modules.outlines.proposal import ProposalRequest, propose

        await propose(ProposalRequest(request_key=body.request_key), project, session, queue)
    else:
        from app.modules.outlines.router import generate_outline

        await generate_outline(project, session, queue)
    await session.refresh(project)
    return project
