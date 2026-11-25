"""Slash Skill entry and durable user choices before any model/image work."""

import copy
import uuid
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.modules.agents.contracts import fingerprint
from app.modules.agents.orchestrator import assert_admission
from app.modules.image_decks.resources import selected_style, styles
from app.modules.projects.models import Project
from app.modules.projects.router import CurrentUser, OwnedProject, QueueDep, SessionDep
from app.modules.projects.schemas import ProjectCreate, ProjectDetail, TextSourceCreate
from app.modules.projects.sources import add_text_source

router = APIRouter(tags=["skills"])
PresentationSkill = Literal["baoyu-slide-deck", "codex-ppt"]


class SkillStart(BaseModel):
    skill: PresentationSkill
    request_key: str = Field(min_length=1, max_length=100)
    instruction: str = Field(default="", max_length=20000)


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


@router.post("/skill-sessions", response_model=ProjectDetail, status_code=201)
async def start_skill(body: SkillStart, session: SessionDep, current_user: CurrentUser):
    # Serializing this user's starts makes network retries return the same project.
    await session.refresh(current_user, with_for_update=True)
    old = await session.scalar(
        select(Project).where(
            Project.user_id == current_user.id,
            Project.skill_session["request_key"].astext == body.request_key,
        )
    )
    signature = fingerprint(body.model_dump())
    if old:
        if old.skill_session.get("start_hash") != signature:
            raise HTTPException(409, "请求标识已用于其他 Skill 或内容")
        return old
    instruction = body.instruction.strip()
    state = {
        "id": uuid.uuid4().hex,
        "skill": body.skill,
        "request_key": body.request_key,
        "start_hash": signature,
        "revision": 1,
        "replies": {},
        "messages": [],
    }
    message(state, "user", f"/{body.skill}" + (f" {instruction}" if instruction else ""))
    message(state, "assistant", f"已启用 {body.skill} skill。我们先确认制作要求。")
    ask(state, "style" if instruction else "material")
    defaults = ProjectCreate(
        title=instruction[:100] or "新建演示文稿",
        generation_method=body.skill,
        skill_style=selected_style(body.skill, None),
        page_count_mode="auto",
    ).model_dump(exclude={"auto_title", "discuss_before_outline"})
    project = Project(user_id=current_user.id, title_state={"automatic": True}, **defaults)
    project.skill_session = state
    session.add(project)
    await session.flush()
    if instruction:
        await add_text_source(
            session, project, TextSourceCreate(kind="text", content=instruction), commit=False
        )
    await session.commit()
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
        limit = 30 if state["skill"] == "baoyu-slide-deck" else 80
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
