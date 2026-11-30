"""Link existing executors through owned conversations; never duplicate their results."""

import json
import uuid

from fastapi import HTTPException
from sqlalchemy import String, cast, func, select
from sqlalchemy.orm.attributes import flag_modified

from app.modules.documents.models import DocumentRun
from app.modules.knowledge.models import RagRun
from app.modules.projects.models import Project
from app.modules.workbench.models import WorkbenchConversation, WorkbenchTask

SOURCES = {"document": DocumentRun, "project": Project, "knowledge": RagRun}


async def owned_conversation(session, user_id, identifier):
    row = await session.get(WorkbenchConversation, identifier)
    if row is None or row.user_id != user_id:
        raise HTTPException(404, "工作台会话不存在")
    return row


async def owned_source(session, user_id, kind, identifier):
    model = SOURCES.get(kind)
    row = await session.get(model, identifier) if model else None
    if row is None or row.user_id != user_id:
        raise HTTPException(404, "原任务不存在")
    return row


async def task_link(session, kind, identifier):
    return await session.scalar(
        select(WorkbenchTask).where(
            WorkbenchTask.source_kind == kind, WorkbenchTask.source_id == identifier
        )
    )


async def bind_source(session, user_id, kind, source, conversation_id=None):
    if source.user_id != user_id or kind not in SOURCES:
        raise HTTPException(404, "原任务不存在")
    existing = await task_link(session, kind, source.id)
    if existing:
        await owned_conversation(session, user_id, existing.conversation_id)
        if conversation_id and existing.conversation_id != uuid.UUID(str(conversation_id)):
            raise HTTPException(409, "任务已属于另一个工作台会话")
        return existing.conversation_id
    inherited = None
    if kind == "document" and source.request.get("parent_run_id"):
        parent = await owned_source(
            session, user_id, kind, uuid.UUID(source.request["parent_run_id"])
        )
        inherited = await bind_source(session, user_id, kind, parent)
    selected = uuid.UUID(str(conversation_id)) if conversation_id else inherited
    if inherited and selected != inherited:
        raise HTTPException(409, "后续任务必须保留原工作台会话")
    if selected:
        conversation = await owned_conversation(session, user_id, selected)
    else:
        title = (
            source.title
            if kind == "project"
            else source.request.get("instruction") or source.request.get("query")
        )
        conversation = WorkbenchConversation(
            id=uuid.uuid4(), user_id=user_id, title=(title or "新建对话")[:100]
        )
        session.add(conversation)
        await session.flush()
    await session.refresh(conversation, with_for_update=True)
    position = await session.scalar(
        select(func.coalesce(func.max(WorkbenchTask.position), 0)).where(
            WorkbenchTask.conversation_id == conversation.id
        )
    )
    session.add(
        WorkbenchTask(
            id=uuid.uuid4(),
            conversation_id=conversation.id,
            source_kind=kind,
            source_id=source.id,
            position=position + 1,
            created_at=source.created_at,
        )
    )
    # This is distinct from DocumentRun.request.conversation_id, which is the document chain.
    if kind != "project":
        original_updated_at = source.updated_at
        source.request = {**source.request, "workbench_conversation_id": str(conversation.id)}
        source.updated_at = original_updated_at
        flag_modified(
            source, "updated_at"
        )  # Indexing history must not restart its clock or recency.
    await session.flush()
    await session.refresh(source, attribute_names=["updated_at"])
    return conversation.id


async def resolve_source(session, user_id, kind, identifier):
    source = await owned_source(session, user_id, kind, identifier)
    if kind != "document":
        return await bind_source(session, user_id, kind, source)
    # Import the whole legacy chain or batch together, once, without changing its IDs.
    if batch := source.request.get("batch_id"):
        condition = DocumentRun.request["batch_id"].astext == batch
    else:
        root = source.request.get("conversation_id") or str(source.id)
        condition = (
            func.coalesce(
                DocumentRun.request["conversation_id"].astext, cast(DocumentRun.id, String)
            )
            == root
        )
    rows = list(
        await session.scalars(
            select(DocumentRun)
            .where(DocumentRun.user_id == user_id, condition)
            .order_by(DocumentRun.created_at, DocumentRun.id)
        )
    )
    existing = await session.scalar(
        select(WorkbenchTask.conversation_id)
        .where(
            WorkbenchTask.source_kind == "document",
            WorkbenchTask.source_id.in_([row.id for row in rows]),
        )
        .limit(1)
    )
    selected = existing
    for row in rows:
        selected = await bind_source(session, user_id, kind, row, selected)
    return selected


async def source_data(session, user_id, task):
    source = await owned_source(session, user_id, task.source_kind, task.source_id)
    if task.source_kind == "document":
        from app.modules.documents.artifact_visibility import removed_artifacts
        from app.modules.documents.schemas import ConversationRunInfo

        ids = select(WorkbenchTask.source_id).where(
            WorkbenchTask.conversation_id == task.conversation_id,
            WorkbenchTask.source_kind == "document",
        )
        removed = await removed_artifacts(session, user_id, DocumentRun.id.in_(ids), [source])
        from app.modules.knowledge.context import document_public

        data = (await document_public(session, source, ConversationRunInfo)).model_copy(
            update={"removed_artifact_file_ids": removed.get(source.id, [])}
        )
        return (
            "unavailable" if data.result.get("code") == "knowledge_unavailable" else source.status,
            source.request.get("instruction", ""),
            source.updated_at,
            data.model_dump(mode="json"),
        )
    if task.source_kind == "knowledge":
        from app.modules.knowledge.router import query_info

        data = await query_info(
            source, session, user_id
        )  # Revalidate the frozen scope on every read.
        return data["status"], source.request["query"], source.updated_at, data
    from app.modules.agents.models import AgentRun
    from app.modules.agents.service import public_run

    run = await session.scalar(
        select(AgentRun)
        .where(AgentRun.project_id == source.id, AgentRun.parent_run_id.is_(None))
        .order_by(AgentRun.created_at.desc(), AgentRun.id.desc())
        .limit(1)
    )
    status = run.status if run else "waiting_user" if source.skill_session else source.status
    data = {
        "id": str(source.id),
        "title": source.display_title,
        "status": source.status,
        "skill": source.generation_method,
        "phase": source.skill_session.get("phase"),
        "run": public_run(run).model_dump(mode="json") if run else None,
        "message": next(
            (
                item["content"]
                for item in reversed(source.skill_session.get("messages", []))
                if item["role"] == "assistant"
            ),
            "打开演示文稿继续编辑。",
        ),
    }
    return (
        status,
        source.display_title,
        max(source.updated_at, run.updated_at) if run else source.updated_at,
        data,
    )


async def context_text(session, user_id, conversation_id, task_ids):
    await owned_conversation(session, user_id, conversation_id)
    rows = list(
        await session.scalars(
            select(WorkbenchTask)
            .where(WorkbenchTask.conversation_id == conversation_id, WorkbenchTask.id.in_(task_ids))
            .order_by(WorkbenchTask.position)
        )
    )
    if len(rows) != len(set(task_ids)):
        raise HTTPException(404, "引用的任务不属于当前会话")
    parts = []
    for row in rows:
        status, instruction, _, data = await source_data(session, user_id, row)
        if status not in {"completed", "partial", "ready"}:
            raise HTTPException(409, "引用的任务尚未完成或资料已不可用")
        if row.source_kind == "knowledge":
            text = "\n".join(
                claim["text"] + " " + " ".join(claim.get("refs", []))
                for claim in data["result"].get("claims", [])
            )
            text += "\n" + "\n".join(
                f"[{e['ref']}] {e['title']} · v{e['version']} · {e['locator']}\n{e['text']}"
                for e in data["evidence"]
            )
        elif row.source_kind == "document":
            text = data["result"].get("message", "")
        else:
            result = (data.get("run") or {}).get("result") or {}
            text = result.get("message") or data["message"]
            project = await owned_source(session, user_id, "project", row.source_id)
            if project.outline:
                pages = [
                    {
                        key: page[key]
                        for key in (
                            "title",
                            "objective",
                            "key_message",
                            "key_points",
                            "bullets",
                            "source_refs",
                        )
                        if key in page
                    }
                    for page in project.outline.pages or []
                ]
                text += "\n演示内容大纲：\n" + json.dumps(pages, ensure_ascii=False)
        parts.append(
            f"参考任务 {row.source_kind}:{row.source_id}\n原要求：{instruction[:1000]}\n"
            f"已交付内容：\n{text[:14000]}"
        )
    return "\n\n".join(parts)[:24000]
