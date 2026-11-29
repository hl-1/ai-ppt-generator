import asyncio
import copy
import hashlib
import json
import uuid
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core.skill_catalog import is_image_method
from app.engine.layout.flex_layout import FlexContainer
from app.engine.layout.theme import resolve_project_theme
from app.infrastructure.database.session import async_session_factory
from app.modules.agents.models import (
    AgentArtifact,
    AgentConversation,
    AgentEvent,
    AgentMessage,
    AgentRun,
)
from app.modules.agents.schemas import (
    ForceStopResult,
    InstructionCreate,
    MessagePublic,
    ProposalApply,
    RunCreate,
    RunPublic,
    RunRecovery,
)
from app.modules.agents.service import (
    TERMINAL,
    add_event,
    conversation,
    create_run,
    dispatch,
    public_run,
    public_runs,
)
from app.modules.decks.models import Slide
from app.modules.decks.router._shared import QueueDep, SessionDep, _ensure_editable
from app.modules.decks.schemas import AiEditApplyRequest, SlidePublic
from app.modules.projects.router import OwnedProject

router = APIRouter(prefix="/projects/{project_id}", tags=["agents"])


async def owned_run(session, project, run_id, *, lock=False):
    query = select(AgentRun).where(AgentRun.id == run_id, AgentRun.project_id == project.id)
    if lock:
        query = query.with_for_update()
    row = await session.scalar(query)
    if row is None:
        raise HTTPException(404, "任务不存在")
    return row


@router.post("/agent-runs", response_model=RunPublic, status_code=202)
async def start_run(body: RunCreate, project: OwnedProject, session: SessionDep, queue: QueueDep):
    row = await create_run(session, project, body)
    await dispatch(row, queue)
    return public_run(row)


@router.get("/agent-runs", response_model=list[RunPublic])
async def list_runs(
    project: OwnedProject,
    session: SessionDep,
    offset: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
):
    rows = await session.scalars(
        select(AgentRun)
        .where(AgentRun.project_id == project.id, AgentRun.parent_run_id.is_(None))
        .order_by(AgentRun.created_at.desc(), AgentRun.id.desc())
        .offset(offset)
        .limit(limit)
    )
    return await public_runs(session, rows)


@router.get("/agent-runs/{run_id}", response_model=RunPublic)
async def get_run(run_id: uuid.UUID, project: OwnedProject, session: SessionDep):
    return (await public_runs(session, [await owned_run(session, project, run_id)]))[0]


@router.post("/force-stop", response_model=ForceStopResult)
async def force_stop(project: OwnedProject, session: SessionDep, queue: QueueDep):
    from app.modules.agents.termination import force_stop_project

    return await force_stop_project(session, project, queue)


@router.post("/agent-runs/{run_id}/cancel", response_model=RunPublic)
async def cancel_run(run_id: uuid.UUID, project: OwnedProject, session: SessionDep):
    await session.refresh(project, with_for_update=True)
    row = await owned_run(session, project, run_id, lock=True)
    if row.execution_mode == "multi" and row.parent_run_id:
        raise HTTPException(409, "请通过根任务取消协作")
    if row.execution_mode == "multi" and row.status not in TERMINAL:
        from app.modules.agents.orchestrator import cancel_tree, finish_root

        await cancel_tree(session, row)
        await finish_root(session, project, row, "cancelled")
        await session.commit()
        return public_run(row)
    if row.status not in TERMINAL:
        row.cancel_requested = True
        if row.status == "queued":
            row.status, row.finish_reason = "cancelled", "cancelled"
            session.add(
                AgentMessage(
                    conversation_id=row.conversation_id,
                    run_id=row.id,
                    role="assistant",
                    content="任务已取消",
                    details={"status": "cancelled"},
                )
            )
            if is_image_method(row.skill_name):
                from app.modules.image_decks.service import finish_image_run

                await finish_image_run(session, project, row, "cancelled", None)
        prepared = row.state.get("prepared", {})
        if (
            prepared.get("kind") == "outline"
            and project.outline
            and project.outline.job_id == prepared.get("job_id")
            and project.outline.status == "generating"
        ):
            project.outline.status = "cancelled"
        if (
            row.status == "cancelled"
            and prepared.get("kind") == "deck"
            and project.status == "generating"
        ):
            project.status = "outline_ready"
        if row.status == "cancelled" and prepared.get("kind") == "travel":
            from app.modules.travel.models import TravelResearch

            research = await session.get(TravelResearch, uuid.UUID(prepared["research_id"]))
            if research and research.status == "queued":
                research.status, research.error_code = "failed", "cancelled"
        await add_event(session, row, "cancel_requested", {"message": "已请求取消"})
        await session.commit()
    return public_run(row)


class RetryRequest(BaseModel):
    request_key: str = Field(min_length=1, max_length=100)
    page_id: uuid.UUID | None = None
    additional_images: int = Field(default=0, ge=0, le=100)


@router.get("/agent-runs/{run_id}/recovery", response_model=RunRecovery)
async def get_recovery(run_id: uuid.UUID, project: OwnedProject, session: SessionDep):
    from app.modules.agents.recovery import recovery_plan

    row = await owned_run(session, project, run_id)
    assessment, _, _ = await recovery_plan(session, project, row)
    return assessment


@router.post("/agent-runs/{run_id}/retry", response_model=RunPublic, status_code=202)
async def retry_run(
    run_id: uuid.UUID,
    body: RetryRequest,
    project: OwnedProject,
    session: SessionDep,
    queue: QueueDep,
):
    row = await owned_run(session, project, run_id)
    if row.execution_mode == "multi":
        if row.parent_run_id:
            raise HTTPException(409, "请通过根任务补做失败阶段")
        from app.modules.agents.decisions import retry_workflow
        from app.modules.agents.orchestrator import advance
        from app.modules.agents.outbox import flush

        await retry_workflow(
            session,
            project,
            row,
            body.request_key,
            page_id=str(body.page_id) if body.page_id else None,
            additional_images=body.additional_images,
        )
        await advance(row.id)
        await flush(queue)
        await session.refresh(row)
        return public_run(row)
    if body.page_id or body.additional_images:
        raise HTTPException(409, "当前任务不支持单页修复或追加生图额度")
    if row.status not in TERMINAL:
        raise HTTPException(409, "任务仍在执行")
    slide_id = row.input.get("slide_id")
    revision = row.input.get("revision")
    image_run = is_image_method(row.skill_name)
    regenerate_all = row.input.get("regenerate_all", False)
    if image_run:
        existing = await session.scalar(
            select(AgentRun).where(
                AgentRun.project_id == project.id, AgentRun.request_key == body.request_key
            )
        )
        revision = (
            existing.input.get("revision")
            if existing
            else (project.image_deck or {}).get("revision", 0)
        )
        regenerate_all = False
    if slide_id and not is_image_method(row.skill_name):
        slide = await session.get(Slide, uuid.UUID(slide_id))
        revision = slide.revision if slide else revision
    new = await create_run(
        session,
        project,
        RunCreate(
            skill=row.skill_name,
            instruction=row.instruction,
            request_key=body.request_key,
            slide_id=slide_id,
            revision=revision,
            regenerate_all=regenerate_all,
            image_action=row.input.get("image_action", "all"),
        ),
        retry_of=row if image_run else None,
    )
    await dispatch(new, queue)
    return public_run(new)


@router.get("/agent-runs/{run_id}/children", response_model=list[RunPublic])
async def children(
    run_id: uuid.UUID, project: OwnedProject, session: SessionDep, offset: int = 0, limit: int = 100
):
    await owned_run(session, project, run_id)
    rows = await session.scalars(
        select(AgentRun)
        .where(AgentRun.root_run_id == run_id, AgentRun.project_id == project.id)
        .order_by(AgentRun.created_at, AgentRun.id)
        .offset(max(0, offset))
        .limit(min(500, max(1, limit)))
    )
    return await public_runs(session, rows)


@router.get("/agent-runs/{run_id}/artifacts")
async def artifacts(
    run_id: uuid.UUID, project: OwnedProject, session: SessionDep, offset: int = 0, limit: int = 100
):
    await owned_run(session, project, run_id)
    rows = await session.scalars(
        select(AgentArtifact)
        .join(AgentRun, AgentRun.id == AgentArtifact.run_id)
        .where(
            AgentRun.project_id == project.id,
            (AgentRun.id == run_id) | (AgentRun.root_run_id == run_id),
        )
        .order_by(AgentArtifact.created_at, AgentArtifact.id)
        .offset(max(0, offset))
        .limit(min(500, max(1, limit)))
    )
    return [
        {"id": str(row.id), "run_id": str(row.run_id), "kind": row.kind, "data": row.data}
        for row in rows
    ]


class RecoveryDecision(BaseModel):
    child_run_id: uuid.UUID
    expected_hash: str = Field(min_length=64, max_length=64)
    request_key: str = Field(min_length=1, max_length=100)
    decision: Literal["resend"] = "resend"


@router.post("/agent-runs/{run_id}/decisions", response_model=RunPublic)
async def decisions(
    run_id: uuid.UUID,
    body: RecoveryDecision,
    project: OwnedProject,
    session: SessionDep,
    queue: QueueDep,
):
    from app.modules.agents.decisions import decide_resend
    from app.modules.agents.orchestrator import advance
    from app.modules.agents.outbox import flush

    row = await owned_run(session, project, run_id)
    await decide_resend(session, project, row, body)
    await advance(row.id)
    await flush(queue)
    await session.refresh(row)
    return public_run(row)


@router.get("/conversation/messages", response_model=list[MessagePublic])
async def messages(project: OwnedProject, session: SessionDep):
    rows = (
        await session.scalars(
            select(AgentMessage)
            .join(AgentConversation, AgentConversation.id == AgentMessage.conversation_id)
            .where(AgentConversation.project_id == project.id)
            .order_by(AgentMessage.created_at.desc())
            .limit(200)
        )
    ).all()
    return list(reversed(rows))


@router.get("/instructions")
async def instructions(project: OwnedProject):
    return project.instructions


@router.post("/instructions", status_code=201)
async def add_instruction(body: InstructionCreate, project: OwnedProject, session: SessionDep):
    await session.refresh(project, with_for_update=True)
    if project.outline and project.outline.status in {"confirmed", "generating"}:
        raise HTTPException(409, "请先等待大纲完成或取消确认")
    existing = next((i for i in project.instructions if i["id"] == body.request_key), None)
    if existing:
        if existing["content"] != body.content.strip():
            raise HTTPException(409, "请求标识已用于其他内容")
        return existing
    entry = {"id": body.request_key, "content": body.content.strip()}
    if not entry["content"]:
        raise HTTPException(422, "要求不能为空")
    if len(project.instructions) >= 100:
        raise HTTPException(422, "补充要求已达 100 条上限")
    project.instructions = [*project.instructions, entry]
    thread = await conversation(session, project)
    session.add(
        AgentMessage(
            conversation_id=thread.id,
            role="user",
            content=entry["content"],
            details={"kind": "outline_instruction"},
        )
    )
    await session.commit()
    return entry


@router.get("/agent-runs/{run_id}/events")
async def events(
    run_id: uuid.UUID,
    request: Request,
    project: OwnedProject,
    session: SessionDep,
    after_seq: int = 0,
):
    await owned_run(session, project, run_id)
    try:
        cursor = max(0, after_seq, int(request.headers.get("last-event-id", "0")))
    except ValueError:
        raise HTTPException(422, "事件序号无效") from None

    async def stream():
        nonlocal cursor
        while not await request.is_disconnected():
            async with async_session_factory() as db:
                rows = (
                    await db.scalars(
                        select(AgentEvent)
                        .where(AgentEvent.run_id == run_id, AgentEvent.seq > cursor)
                        .order_by(AgentEvent.seq)
                        .limit(100)
                    )
                ).all()
                current = await db.get(AgentRun, run_id)
            for event in rows:
                cursor = event.seq
                payload = json.dumps(
                    {"seq": event.seq, "type": event.kind, **event.data}, ensure_ascii=False
                )
                yield f"id: {event.seq}\nevent: message\ndata: {payload}\n\n"
            if not current or (current.status in TERMINAL and cursor >= current.event_seq):
                return
            yield ": heartbeat\n\n"
            await asyncio.sleep(1)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/proposals/{proposal_id}/dismiss", status_code=204)
async def dismiss_proposal(proposal_id: uuid.UUID, project: OwnedProject, session: SessionDep):
    await session.refresh(project, with_for_update=True)
    artifact = await session.scalar(
        select(AgentArtifact)
        .join(AgentRun, AgentRun.id == AgentArtifact.run_id)
        .where(
            AgentArtifact.id == proposal_id,
            AgentRun.project_id == project.id,
            AgentArtifact.kind == "proposal",
        )
        .with_for_update(of=AgentArtifact)
    )
    if artifact is None:
        raise HTTPException(404, "提案不存在")
    artifact.data = {**artifact.data, "dismissed": True}
    run = await session.get(AgentRun, artifact.run_id)
    run.result = {**run.result, "dismissed": True}
    await session.commit()


@router.post("/proposals/{proposal_id}/apply", response_model=SlidePublic)
async def apply_proposal(
    proposal_id: uuid.UUID, body: ProposalApply, project: OwnedProject, session: SessionDep
):
    # Lock order is project -> proposal -> slide for all partial applications.
    await session.refresh(project, with_for_update=True)
    artifact = await session.scalar(
        select(AgentArtifact)
        .join(AgentRun, AgentRun.id == AgentArtifact.run_id)
        .where(
            AgentArtifact.id == proposal_id,
            AgentRun.project_id == project.id,
            AgentArtifact.kind == "proposal",
        )
        .with_for_update(of=AgentArtifact)
    )
    if artifact is None:
        raise HTTPException(404, "提案不存在")
    if artifact.data.get("dismissed"):
        raise HTTPException(409, "该提案已放弃，请重新生成")
    signature = hashlib.sha256(body.model_dump_json().encode()).hexdigest()
    receipt_key = f"apply:{body.request_key}"
    receipt = await session.scalar(
        select(AgentArtifact).where(
            AgentArtifact.run_id == artifact.run_id, AgentArtifact.artifact_key == receipt_key
        )
    )
    if receipt:
        if receipt.data["signature"] != signature:
            raise HTTPException(409, "请求标识已用于其他应用操作")
        return SlidePublic.model_validate(receipt.data["slide"])
    run = await session.get(AgentRun, artifact.run_id)
    slide = await session.scalar(
        select(Slide)
        .where(Slide.id == uuid.UUID(run.input["slide_id"]), Slide.project_id == project.id)
        .with_for_update()
    )
    if slide is None:
        raise HTTPException(404, "页面不存在")
    _ensure_editable(slide, body.revision)
    expected = artifact.data.get("applied_revision") or artifact.data["revision"]
    if expected != slide.revision:
        raise HTTPException(409, "页面已更新，请重新生成提案")
    operation = next(
        (o for o in artifact.data["operations"] if o["block_id"] == body.block_id), None
    )
    if operation is None:
        raise HTTPException(422, "该内容块不在提案内")
    from app.engine.content.edit_ops import EditStructureError
    from app.modules.decks.edit_workflow import parse_slide_blocks
    from app.modules.decks.router.ai_edit import _apply_one
    from app.modules.decks.service import refresh_slide_issues

    blocks = parse_slide_blocks(slide.blocks)
    if any(b.id == body.block_id and b.locked for b in blocks):
        # AI-applied blocks are not marked locked; manual locks always win.
        raise HTTPException(409, "该内容块已锁定，请重新生成提案")
    tree = FlexContainer.model_validate(slide.layout_tree) if slide.layout_tree else None
    content = operation[body.side]
    request = AiEditApplyRequest(
        revision=body.revision,
        op=operation["op"],
        block_id=body.block_id,
        after_block_id=operation.get("after_block_id"),
        side=body.side,
        replace=content if operation["op"] == "replace" else None,
        block=content if operation["op"] != "replace" else None,
    )
    try:
        blocks, tree = _apply_one(request, blocks, tree)
    except (EditStructureError, ValueError) as error:
        raise HTTPException(422, str(error)) from error
    slide.blocks = [b.model_dump(mode="json") for b in blocks]
    slide.layout_tree = tree.model_dump(mode="json") if tree else None
    refresh_slide_issues(slide, theme=resolve_project_theme(project))
    if any(i.get("severity") == "error" for i in slide.issues):
        raise HTTPException(422, "本次应用未通过页面校验，请刷新提案或调整选择顺序")
    slide.revision += 1
    await session.flush()
    await session.refresh(slide, ["updated_at"])
    data = SlidePublic.model_validate(slide).model_dump(mode="json")
    artifact.data = {
        **artifact.data,
        "applied_revision": slide.revision,
        "active_sides": {**artifact.data.get("active_sides", {}), body.block_id: body.side},
    }
    session.add(
        AgentArtifact(
            run_id=run.id,
            artifact_key=receipt_key,
            kind="apply_receipt",
            data={"signature": signature, "slide": copy.deepcopy(data)},
        )
    )
    run.result = {
        **run.result,
        "applied_revision": slide.revision,
        "active_sides": artifact.data["active_sides"],
    }
    await add_event(
        session,
        run,
        "proposal_applied",
        {
            "message": "已应用所选修改",
            "block_id": body.block_id,
            "side": body.side,
            "revision": slide.revision,
        },
    )
    await session.commit()
    return SlidePublic.model_validate(data)
