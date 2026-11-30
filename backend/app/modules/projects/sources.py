import asyncio
import hashlib

from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.engine.content.source import ParsedDocument
from app.infrastructure.storage import get_storage
from app.modules.outlines.topic_material import build_topic_document, topic_request_from_sections
from app.modules.projects.ingest.plain import PlainTextParser
from app.modules.projects.ingest.registry import parser_for
from app.modules.projects.ingest.upload import validate_upload
from app.modules.projects.models import Project, ProjectSource
from app.modules.projects.schemas import TextSourceCreate
from app.modules.projects.titles import refresh_draft_title
from app.modules.projects.web_sources import resolve_web_sources


def _persist(project: Project, source: ProjectSource, parsed: ParsedDocument) -> ProjectSource:
    source.project_id = project.id
    source.sections = [section.model_dump() for section in parsed.sections]
    source.warnings = parsed.warnings
    source.char_count = parsed.char_count
    return source


def refresh_topic_sources(project: Project) -> None:
    """Replace legacy simulated material when a topic outline is regenerated."""
    for source in project.sources:
        if source.kind == "topic":
            topic = topic_request_from_sections(source.sections, fallback=project.title)
            _persist(project, source, build_topic_document(topic=topic))


async def prepare_outline_sources(project: Project) -> None:
    refresh_topic_sources(project)
    await resolve_web_sources(project)
    refresh_draft_title(project)


async def add_text_source(
    session: AsyncSession, project: Project, payload: TextSourceCreate, *, commit: bool = True
) -> ProjectSource:
    if payload.kind == "topic":
        parsed = build_topic_document(topic=payload.content)
    else:
        # 长文本与 .txt 文件的切分规则应当一致，直接复用同一个解析器
        parsed = PlainTextParser().parse(payload.content.encode("utf-8"))

    source = _persist(project, ProjectSource(kind=payload.kind), parsed)
    session.add(source)
    if commit:
        await session.commit()
    else:
        await session.flush()
    await session.refresh(source)
    return source


async def add_document_source(
    session: AsyncSession,
    project: Project,
    filename: str,
    content_type: str | None,
    data: bytes,
) -> ProjectSource:
    extension = validate_upload(filename, data)

    # Content-addressed within the project: a lost upload response cannot duplicate material.
    digest = hashlib.sha256(data).hexdigest()
    key = f"uploads/{project.user_id}/{project.id}/{digest}{extension}"
    old = await session.scalar(
        select(ProjectSource).where(
            ProjectSource.project_id == project.id,
            ProjectSource.storage_key == key,
        )
    )
    if old is not None:
        return old
    parsed = await asyncio.to_thread(parser_for(filename).parse, data)
    # Parse outside the lock; serialize only the final insertion for this exact file.
    await session.execute(
        text("SELECT pg_advisory_xact_lock(:key)"),
        {
            "key": int.from_bytes(
                hashlib.sha256(f"{project.id}:{digest}".encode()).digest()[:8], "big", signed=True
            ),
        },
    )
    old = await session.scalar(
        select(ProjectSource).where(
            ProjectSource.project_id == project.id,
            ProjectSource.storage_key == key,
        )
    )
    if old is not None:
        return old
    await session.refresh(project, with_for_update=True)
    if project.status == "generating" or (
        project.outline and project.outline.status in {"generating", "confirmed"}
    ):
        raise HTTPException(409, "材料已进入生成，请等待完成或取消后再上传")
    await asyncio.to_thread(get_storage().save, key, data)

    source = _persist(
        project,
        ProjectSource(
            kind="document",
            filename=filename,
            content_type=content_type,
            size_bytes=len(data),
            storage_key=key,
        ),
        parsed,
    )
    session.add(source)
    await session.commit()
    await session.refresh(source)
    return source


async def delete_source(session: AsyncSession, source: ProjectSource) -> None:
    from app.modules.knowledge.archive import retains_blob

    if source.storage_key and not await retains_blob(session, source.storage_key):
        get_storage().delete(source.storage_key)
    await session.delete(source)
    await session.commit()
