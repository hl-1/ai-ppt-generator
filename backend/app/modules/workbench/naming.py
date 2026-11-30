"""One display name for a conversation, independent of its executors' inputs."""

import asyncio
import hashlib
import json
import logging
import time
import uuid

from sqlalchemy import select

from app.infrastructure.database.session import async_session_factory
from app.modules.projects.naming import _complete_title, _title_chat, enqueue_project_title
from app.modules.projects.titles import _request_subject
from app.modules.workbench.models import WorkbenchConversation, WorkbenchTask

logger = logging.getLogger(__name__)


async def conversation_sources(session, user_id, conversation_ids):
    """Batch source reads and preserve durable task order, including on later pages."""
    from app.modules.workbench.service import SOURCES

    result = {identity: [] for identity in conversation_ids}
    if not result:
        return result
    for kind, model in SOURCES.items():
        rows = await session.execute(
            select(WorkbenchTask, model)
            .join(model, (WorkbenchTask.source_id == model.id))
            .where(
                WorkbenchTask.source_kind == kind,
                WorkbenchTask.conversation_id.in_(result),
                model.user_id == user_id,
            )
        )
        for task, source in rows:
            result[task.conversation_id].append((task, source))
    for sources in result.values():
        sources.sort(key=lambda pair: pair[0].position)
    return result


def material(sources):
    if not sources:
        return {}
    task, source = sources[0]
    if task.source_kind == "project":
        return {"source_id": str(source.id), "kind": "project"}
    return {
        "source_id": str(source.id),
        "kind": task.source_kind,
        "request": source.request.get("instruction") or source.request.get("query") or "",
        "result": json.dumps(source.result or {}, ensure_ascii=False)[:8000],
    }


def input_hash(sources):
    return hashlib.sha256(
        json.dumps(material(sources), ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()


def metadata(row, sources):
    status, needs = "ready", False
    title = row.custom_title
    if not title and sources and sources[0][0].source_kind == "project":
        project = sources[0][1]
        title, status, needs = (
            project.display_title,
            project.title_status,
            project.needs_title_generation,
        )
    elif not title:
        state = row.title_state or {}
        status = (
            state.get("status", "idle")
            if state.get("input_hash") == input_hash(sources)
            else "idle"
        )
        if status in {"queued", "running"} and time.time() - state.get("started_at", 0) > 120:
            status = "idle"
        if status == "ready":
            title = state.get("title")
        needs = bool(
            sources and sources[0][1].status in {"completed", "partial"} and status == "idle"
        )
    title = title or _request_subject(row.title) or "新建对话"
    return {
        "id": row.id,
        "title": row.title,
        "display_title": title,
        "title_status": status,
        "needs_title_generation": needs,
        "title_generation_key": (
            sources[0][1].title_generation_key
            if sources and sources[0][0].source_kind == "project"
            else input_hash(sources) + ":" + (row.title_state or {}).get("job_id", "")
        ),
        "pinned_at": row.pinned_at,
        "is_unread": row.is_unread,
    }


async def enqueue_title(session, row, sources, queue):
    if not metadata(row, sources)["needs_title_generation"]:
        return
    if sources[0][0].source_kind == "project":
        await enqueue_project_title(session, sources[0][1], queue)
        return
    state = {
        "status": "queued",
        "input_hash": input_hash(sources),
        "job_id": f"conversation-title-{row.id}-{uuid.uuid4().hex}",
        "started_at": time.time(),
    }
    row.title_state = state
    await session.commit()
    try:
        await queue.enqueue_job(
            "generate_conversation_title", str(row.id), state["job_id"], _job_id=state["job_id"]
        )
    except Exception:
        row.title_state = {**state, "status": "failed"}
        await session.commit()
        logger.warning("conversation naming enqueue failed conversation=%s", row.id)


async def generate_conversation_title(ctx, conversation_id, job_id):
    identity = uuid.UUID(conversation_id)
    async with async_session_factory() as session:
        row = await session.get(WorkbenchConversation, identity, with_for_update=True)
        if not row or row.custom_title:
            return
        state = dict(row.title_state or {})
        sources = (await conversation_sources(session, row.user_id, [identity]))[identity]
        if state.get("job_id") != job_id or state.get("status") != "queued":
            return
        if state.get("input_hash") != input_hash(sources):
            row.title_state = {}
            await session.commit()
            return
        payload = material(sources)
        row.title_state = {**state, "status": "running"}
        await session.commit()
    try:
        async with asyncio.timeout(45):
            chat = ctx.get("title_chat") or _title_chat(ctx)
            result = await _complete_title(chat, payload)
        final = {**state, "status": "ready", **result.model_dump()}
    except Exception as error:
        logger.warning(
            "conversation naming failed conversation=%s type=%s", identity, type(error).__name__
        )
        final = {**state, "status": "failed"}
    async with async_session_factory() as session:
        row = await session.get(WorkbenchConversation, identity, with_for_update=True)
        if not row or row.custom_title or (row.title_state or {}).get("job_id") != job_id:
            return
        sources = (await conversation_sources(session, row.user_id, [identity]))[identity]
        row.title_state = final if input_hash(sources) == state["input_hash"] else {}
        await session.commit()
