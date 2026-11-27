"""User-owned Word templates backed by immutable file revisions."""

import uuid

from fastapi import APIRouter, HTTPException
from sqlalchemy import func, select

from app.modules.documents.models import DocumentFile, DocumentTemplate
from app.modules.documents.schemas import TemplateCreate, TemplateInfo, TemplateRevision
from app.modules.projects.router import CurrentUser, SessionDep

router = APIRouter(prefix="/templates")


async def find_template(session, user_id, template_id, version=None):
    query = select(DocumentTemplate).where(
        DocumentTemplate.template_id == template_id, DocumentTemplate.user_id == user_id
    )
    if version is not None:
        query = query.where(DocumentTemplate.version == version)
    row = await session.scalar(query.order_by(DocumentTemplate.version.desc()).limit(1))
    if row is None:
        raise HTTPException(404, "找不到模板或指定版本")
    return row


async def _store(session, user_id, template_id, version, body):
    file = await session.get(DocumentFile, body.file_id)
    if file is None or file.user_id != user_id:
        raise HTTPException(404, "模板文件不存在")
    if file.format != "docx":
        raise HTTPException(422, "样式模板需要 DOCX 文件")
    row = DocumentTemplate(
        template_id=template_id, user_id=user_id, file_id=file.id, version=version, name=body.name
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return row


@router.get("", response_model=list[TemplateInfo])
async def list_templates(session: SessionDep, current_user: CurrentUser, offset: int = 0):
    latest = (
        select(DocumentTemplate.template_id, func.max(DocumentTemplate.version).label("version"))
        .where(DocumentTemplate.user_id == current_user.id)
        .group_by(DocumentTemplate.template_id)
        .subquery()
    )
    return list(
        await session.scalars(
            select(DocumentTemplate)
            .join(
                latest,
                (DocumentTemplate.template_id == latest.c.template_id)
                & (DocumentTemplate.version == latest.c.version),
            )
            .order_by(DocumentTemplate.created_at.desc(), DocumentTemplate.template_id)
            .offset(max(0, offset))
            .limit(100)
        )
    )


@router.post("", response_model=TemplateInfo, status_code=201)
async def create_template(body: TemplateCreate, session: SessionDep, current_user: CurrentUser):
    return await _store(session, current_user.id, uuid.uuid4(), 1, body)


@router.get("/{template_id}/versions", response_model=list[TemplateInfo])
async def template_versions(template_id: uuid.UUID, session: SessionDep, current_user: CurrentUser):
    await find_template(session, current_user.id, template_id)
    return list(
        await session.scalars(
            select(DocumentTemplate)
            .where(
                DocumentTemplate.template_id == template_id,
                DocumentTemplate.user_id == current_user.id,
            )
            .order_by(DocumentTemplate.version.desc())
        )
    )


@router.post("/{template_id}/versions", response_model=TemplateInfo, status_code=201)
async def revise_template(
    template_id: uuid.UUID,
    body: TemplateRevision,
    session: SessionDep,
    current_user: CurrentUser,
):
    await session.refresh(current_user, with_for_update=True)
    latest = await find_template(session, current_user.id, template_id)
    if latest.version != body.expected_version:
        raise HTTPException(409, "模板已有更新，请核对最新版本")
    return await _store(session, current_user.id, template_id, latest.version + 1, body)
