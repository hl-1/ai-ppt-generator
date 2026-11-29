import asyncio
import uuid
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, File, HTTPException, Query, UploadFile
from fastapi.responses import Response
from sqlalchemy import delete, func, select

from app.engine.documents.common import (
    MAX_FILE,
    MIME_TYPES,
    DocumentError,
    file_format,
    validate_file,
)
from app.infrastructure.llm.client import chat_model_config
from app.infrastructure.storage import get_storage
from app.modules.documents.models import DocumentFile
from app.modules.documents.storage import file_key, safe_filename
from app.modules.knowledge import service
from app.modules.knowledge.models import (
    KnowledgeItem,
    KnowledgeJob,
    KnowledgeMembership,
    KnowledgeSpace,
    KnowledgeVersion,
    RagRun,
)
from app.modules.knowledge.parsers import FORMATS
from app.modules.knowledge.schemas import (
    ImportInput,
    ItemInput,
    QueryInput,
    ReadInput,
    Scope,
    SearchInput,
    SpaceInput,
)
from app.modules.knowledge.tasks import dispatch
from app.modules.projects.router import CurrentUser, QueueDep, SessionDep

router = APIRouter(prefix="/knowledge", tags=["knowledge"])


@router.get("/capabilities")
async def capabilities(current_user: CurrentUser):
    return {
        "formats": sorted(FORMATS),
        "max_file_bytes": MAX_FILE,
        "search": "keyword",
        "imports": ["upload", "file", "text", "project_source"],
        "format_details": {
            "txt": {"content": ["正文"], "locator": "行范围", "encoding": "UTF-8"},
            "md": {"content": ["标题", "正文", "代码与表格原文"], "locator": "行范围"},
            "docx": {"content": ["正文段落", "标题", "表格"], "locator": "段落／表格行"},
            "pdf": {"content": ["文字层", "表格"], "locator": "页码", "ocr": False},
            "xlsx": {
                "content": ["全部工作表", "单元格", "公式及缓存"],
                "locator": "工作表／单元格",
            },
            "pptx": {"content": ["页面文字", "表格", "支持的图表", "讲稿"], "locator": "页／形状"},
            "html": {"content": ["去除脚本和导航的正文"], "locator": "提取后的行范围"},
            "tex": {"content": ["源码文本"], "locator": "行范围", "rendered_math": False},
        },
        "limits": {
            "pages": 160,
            "characters": 2_000_000,
            "nodes": 10_000,
            "xlsx_cells": 100_000,
            "pending_imports_per_user": 100,
            "pending_queries_per_user": 10,
            "running_per_user": 2,
            "running_total": 3,
        },
        "warnings": ["扫描 PDF 暂需先通过文档 OCR 补充文字；图像内容尚未自动入库"],
    }


@router.get("/spaces")
async def spaces(session: SessionDep, current_user: CurrentUser):
    rows = list(
        await session.scalars(
            select(KnowledgeSpace)
            .where(KnowledgeSpace.user_id == current_user.id)
            .order_by(KnowledgeSpace.created_at)
        )
    )
    return [
        {
            "id": str(row.id),
            "name": row.name,
            "description": row.description,
            "created_at": row.created_at,
        }
        for row in rows
    ]


@router.post("/spaces", status_code=201)
async def create_space(body: SpaceInput, session: SessionDep, current_user: CurrentUser):
    if not body.name.strip():
        raise HTTPException(422, "请输入知识库名称")
    row = KnowledgeSpace(
        user_id=current_user.id, name=body.name.strip(), description=body.description
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return {
        "id": str(row.id),
        "name": row.name,
        "description": row.description,
        "created_at": row.created_at,
    }


@router.post("/files", status_code=201)
async def upload_file(
    session: SessionDep, current_user: CurrentUser, file: Annotated[UploadFile, File()]
):
    try:
        kind = file_format(file.filename or "")
        if kind not in FORMATS:
            raise DocumentError("此格式尚未支持知识库解析")
        data = await file.read(MAX_FILE + 1)
        await asyncio.to_thread(validate_file, kind, data)
    except DocumentError as error:
        raise HTTPException(422, str(error)) from error
    finally:
        await file.close()
    identifier = uuid.uuid4()
    storage = get_storage()
    key = file_key(current_user.id, identifier)
    row = DocumentFile(
        id=identifier,
        root_id=identifier,
        user_id=current_user.id,
        version=1,
        filename=safe_filename(file.filename or "file", kind),
        format=kind,
        size=len(data),
    )
    try:
        await asyncio.to_thread(storage.save, key, data)
        session.add(row)
        await session.commit()
    except Exception:
        await asyncio.to_thread(storage.delete, key)
        raise
    return {"id": str(identifier), "filename": row.filename, "format": kind, "size": len(data)}


@router.post("/imports", status_code=202)
async def import_item(
    body: ImportInput, session: SessionDep, current_user: CurrentUser, queue: QueueDep
):
    row = await service.create_import(session, current_user, body)
    if row.status == "queued":
        await dispatch(queue, "execute_knowledge_import", row.id)
    return service.job_info(row)


@router.get("/items")
async def items(
    session: SessionDep,
    current_user: CurrentUser,
    space_id: uuid.UUID | None = None,
    q: str = "",
    format: str = "",
    tag: str = "",
    offset: int = 0,
    limit: int = Query(default=50, ge=1, le=100),
):
    statement = select(KnowledgeItem).where(
        KnowledgeItem.user_id == current_user.id, KnowledgeItem.deleted_at.is_(None)
    )
    if space_id:
        await service.own_space(session, space_id, current_user.id)
        statement = statement.where(
            KnowledgeItem.id.in_(
                select(KnowledgeMembership.item_id).where(KnowledgeMembership.space_id == space_id)
            )
        )
    if q:
        statement = statement.where(
            KnowledgeItem.title.ilike("%" + q.replace("%", "\\%").replace("_", "\\_") + "%")
        )
    if format:
        statement = statement.where(KnowledgeItem.format == format)
    if tag:
        statement = statement.where(KnowledgeItem.tags.contains([tag]))
    rows = list(
        await session.scalars(
            statement.order_by(KnowledgeItem.created_at.desc(), KnowledgeItem.id)
            .offset(max(0, offset))
            .limit(limit + 1)
        )
    )
    return {
        "items": [await service.item_info(session, row) for row in rows[:limit]],
        "next_offset": offset + limit if len(rows) > limit else None,
    }


@router.get("/items/{item_id}")
async def item_detail(item_id: uuid.UUID, session: SessionDep, current_user: CurrentUser):
    return await service.item_info(
        session, await service.owned(session, KnowledgeItem, item_id, current_user.id)
    )


@router.patch("/items/{item_id}")
async def edit_item(
    item_id: uuid.UUID, body: ItemInput, session: SessionDep, current_user: CurrentUser
):
    row = await service.owned(session, KnowledgeItem, item_id, current_user.id)
    if body.title is not None:
        if not body.title.strip():
            raise HTTPException(422, "资料标题不能为空")
        row.title = body.title.strip()
    if body.tags is not None:
        if any(len(tag) > 60 for tag in body.tags):
            raise HTTPException(422, "标签过长")
        row.tags = body.tags
    await session.commit()
    return await service.item_info(session, row)


@router.get("/items/{item_id}/versions")
async def versions(item_id: uuid.UUID, session: SessionDep, current_user: CurrentUser):
    await service.owned(session, KnowledgeItem, item_id, current_user.id)
    rows = list(
        await session.scalars(
            select(KnowledgeVersion)
            .where(KnowledgeVersion.item_id == item_id)
            .order_by(KnowledgeVersion.version.desc())
            .limit(100)
        )
    )
    return [
        {
            "id": str(row.id),
            "version": row.version,
            "created_at": row.created_at,
            "parse_id": str(row.published_parse_id) if row.published_parse_id else None,
            "file_id": str(row.file_id) if row.file_id else None,
        }
        for row in rows
    ]


@router.get("/versions/{version_id}/content")
async def content(
    version_id: uuid.UUID,
    session: SessionDep,
    current_user: CurrentUser,
    parse_id: uuid.UUID | None = None,
    node_id: str | None = None,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=30, ge=1, le=100),
):
    return await service.read_content(
        session, current_user.id, version_id, parse_id, node_id, offset, limit
    )


@router.get("/versions/{version_id}/download")
async def download(version_id: uuid.UUID, session: SessionDep, current_user: CurrentUser):
    row = await session.get(KnowledgeVersion, version_id)
    if not row:
        raise HTTPException(404, "文件版本不存在")
    item = await service.owned(session, KnowledgeItem, row.item_id, current_user.id)
    if not await service.valid_origin(session, item, row) or not row.file_id:
        raise HTTPException(404, "文件不可用")
    file = await session.get(DocumentFile, row.file_id)
    if not file or file.user_id != current_user.id:
        raise HTTPException(404, "文件不存在")
    try:
        data = await asyncio.to_thread(get_storage().load, file_key(current_user.id, file.id))
    except FileNotFoundError as error:
        raise HTTPException(404, "文件不存在") from error
    return Response(
        data,
        media_type=MIME_TYPES[file.format],
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(file.filename, safe='')}",
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/jobs/{job_id}")
async def job(job_id: uuid.UUID, session: SessionDep, current_user: CurrentUser):
    row = await service.owned(session, KnowledgeJob, job_id, current_user.id)
    await service.owned(session, KnowledgeItem, row.item_id, current_user.id)
    return service.job_info(row)


@router.post("/jobs/{job_id}/retry", status_code=202)
async def retry(job_id: uuid.UUID, session: SessionDep, current_user: CurrentUser, queue: QueueDep):
    row = await service.owned(session, KnowledgeJob, job_id, current_user.id)
    item = await service.owned(session, KnowledgeItem, row.item_id, current_user.id)
    if not await service.valid_origin(session, item):
        raise HTTPException(409, "资料来源已失效")
    await session.refresh(row, with_for_update=True)
    if row.status == "failed":
        row.status, row.error = "queued", ""
        await session.commit()
    if row.status == "queued":
        await dispatch(queue, "execute_knowledge_import", row.id)
    return service.job_info(row)


@router.post("/spaces/{space_id}/items", status_code=201)
async def membership(
    space_id: uuid.UUID, session: SessionDep, current_user: CurrentUser, item_id: uuid.UUID
):
    await service.own_space(session, space_id, current_user.id)
    await service.owned(session, KnowledgeItem, item_id, current_user.id)
    await session.refresh(current_user, with_for_update=True)
    if not await session.get(KnowledgeMembership, (space_id, item_id)):
        session.add(KnowledgeMembership(space_id=space_id, item_id=item_id))
        await session.commit()
    return {"item_id": str(item_id), "space_id": str(space_id)}


@router.delete("/spaces/{space_id}/items/{item_id}")
async def remove_membership(
    space_id: uuid.UUID, item_id: uuid.UUID, session: SessionDep, current_user: CurrentUser
):
    await service.own_space(session, space_id, current_user.id)
    await service.owned(session, KnowledgeItem, item_id, current_user.id)
    await session.execute(
        delete(KnowledgeMembership).where(
            KnowledgeMembership.space_id == space_id, KnowledgeMembership.item_id == item_id
        )
    )
    await session.commit()
    return {"removed": True}


@router.delete("/items/{item_id}")
async def remove_item(item_id: uuid.UUID, session: SessionDep, current_user: CurrentUser):
    await service.remove_item(
        session, await service.owned(session, KnowledgeItem, item_id, current_user.id)
    )
    return {"deleted": True, "original_file_retained": True}


@router.post("/search")
async def search(body: SearchInput, session: SessionDep, current_user: CurrentUser):
    return await service.search(session, current_user.id, body)


@router.post("/read")
async def read_scoped(body: ReadInput, session: SessionDep, current_user: CurrentUser):
    return await service.scoped_read(session, current_user.id, body)


@router.get("/queries")
async def query_history(
    session: SessionDep,
    current_user: CurrentUser,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=50),
):
    rows = list(
        await session.scalars(
            select(RagRun)
            .where(RagRun.user_id == current_user.id)
            .order_by(RagRun.created_at.desc(), RagRun.id)
            .offset(offset)
            .limit(limit)
        )
    )
    return [await query_info(row, session, current_user.id) for row in rows]


@router.post("/queries", status_code=202)
async def query(body: QueryInput, session: SessionDep, current_user: CurrentUser, queue: QueueDep):
    await session.refresh(current_user, with_for_update=True)
    digest = service.fingerprint(body.model_dump(mode="json"))
    row = await session.scalar(
        select(RagRun).where(
            RagRun.user_id == current_user.id, RagRun.request_key == body.request_key
        )
    )
    if row:
        if row.request_hash != digest:
            raise HTTPException(409, "该请求标识已用于其他问题")
    else:
        pending = await session.scalar(
            select(func.count())
            .select_from(RagRun)
            .where(RagRun.user_id == current_user.id, RagRun.status.in_(["queued", "running"]))
        )
        if pending >= 10:
            raise HTTPException(429, "问答任务已达上限，请等待完成后再提交")
        versions, warnings = await service.resolve_scope(session, current_user.id, body.scope)
        row = RagRun(
            id=uuid.uuid4(),
            user_id=current_user.id,
            request_key=body.request_key,
            request_hash=digest,
            request={
                **body.model_dump(mode="json"),
                "snapshot": service.snapshot(versions),
                "scope_warnings": warnings,
                "model_config": chat_model_config(),
            },
            result={"warnings": warnings},
        )
        session.add(row)
        from app.modules.workbench.service import bind_source

        await bind_source(
            session, current_user.id, "knowledge", row, body.workbench_conversation_id
        )
        await session.commit()
    await dispatch(queue, "execute_rag_query", row.id)
    return await query_info(row, session, current_user.id)


async def query_info(row, session, user_id):
    from sqlalchemy import inspect

    if "updated_at" in inspect(row).unloaded:
        await session.refresh(row, attribute_names=["updated_at"])
    try:
        await service.resolve_scope(
            session,
            user_id,
            Scope.model_validate(row.request["scope"]),
            frozen=row.request["snapshot"],
        )
    except HTTPException:
        return {
            "id": str(row.id),
            "status": "unavailable",
            "question": row.request["query"],
            "result": {"message": "原任务资料范围已变化，引用与回答已停止展示"},
            "evidence": [],
        }
    return {
        "id": str(row.id),
        "status": row.status,
        "question": row.request["query"],
        "mode": row.request["mode"],
        "result": row.result,
        "evidence": row.evidence,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
        "workbench_conversation_id": row.request.get("workbench_conversation_id"),
    }


@router.get("/queries/{run_id}")
async def get_query(run_id: uuid.UUID, session: SessionDep, current_user: CurrentUser):
    row = await service.owned(session, RagRun, run_id, current_user.id)
    return await query_info(row, session, current_user.id)


@router.post("/queries/{run_id}/cancel")
async def cancel_query(run_id: uuid.UUID, session: SessionDep, current_user: CurrentUser):
    row = await service.owned(session, RagRun, run_id, current_user.id)
    await session.refresh(row, with_for_update=True)
    if row.status in {"queued", "running"}:
        row.status = "cancelled"
        await session.commit()
    return await query_info(row, session, current_user.id)
