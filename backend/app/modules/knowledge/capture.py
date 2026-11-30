"""Business transactions register immutable archive events, never call Redis or parsers."""

import hashlib
import json
import uuid
from pathlib import PurePath

from sqlalchemy import event, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.modules.knowledge.models import KnowledgeContext, KnowledgeIngestEvent, KnowledgeSource


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False, default=str).encode()
    ).hexdigest()


def snapshot_order(source, created_at="", sequence=0):
    return (
        source.get("business_version", 0),
        source.get("captured_at") or created_at,
        source.get("capture_sequence", sequence),
    )


def capture(connection, user_id, kind, key, payload):
    # Atomic source cursor serializes concurrent writers. Identical retries don't create events.
    payload = json.loads(json.dumps(payload, default=str))
    fingerprint = digest(payload)
    if kind == "file":
        # Files are immutable; history scans can revisit earlier versions in any ID order.
        previous = connection.execute(
            select(KnowledgeIngestEvent.id)
            .join(KnowledgeSource)
            .where(
                KnowledgeSource.user_id == user_id,
                KnowledgeSource.kind == kind,
                KnowledgeSource.key == str(key),
                KnowledgeIngestEvent.payload["file_id"].astext == payload["file_id"],
                KnowledgeIngestEvent.payload == payload,
            )
            .limit(1)
        ).scalar_one_or_none()
        if previous:
            return None
    table = KnowledgeSource.__table__
    statement = insert(table).values(
        id=uuid.uuid4(),
        user_id=user_id,
        kind=kind,
        key=str(key),
        capture_hash=fingerprint,
        sequence=1,
        suppressed=False,
        removed_spaces=[],
    )
    row = connection.execute(
        statement.on_conflict_do_update(
            index_elements=[table.c.user_id, table.c.kind, table.c.key],
            set_={"capture_hash": fingerprint, "sequence": table.c.sequence + 1},
            where=table.c.capture_hash != fingerprint,
        ).returning(table.c.id, table.c.sequence)
    ).first()
    if row:
        connection.execute(
            insert(KnowledgeIngestEvent).values(
                id=uuid.uuid4(),
                source_id=row.id,
                sequence=row.sequence,
                payload=payload,
                status="pending",
                attempts=0,
                error="",
            )
        )
    return row


def table_rows(connection, model, *conditions):
    return list(connection.execute(select(model.__table__).where(*conditions)).mappings())


def freeze_lineage(connection, user_id, references):
    result = []
    for ref in references:
        if ref["kind"] == "knowledge_version":
            result.append(ref)
            continue
        statement = (
            select(KnowledgeIngestEvent.__table__)
            .join(KnowledgeSource)
            .where(KnowledgeSource.user_id == user_id)
        )
        if ref["kind"] == "file":
            statement = statement.where(
                KnowledgeIngestEvent.payload["file_id"].astext == ref["key"]
            )
        else:
            statement = statement.where(
                KnowledgeSource.kind == ref["kind"], KnowledgeSource.key == ref["key"]
            )
        order = (
            (KnowledgeIngestEvent.created_at.asc(), KnowledgeIngestEvent.sequence.asc())
            if ref["kind"] == "file"
            else (KnowledgeIngestEvent.created_at.desc(), KnowledgeIngestEvent.sequence.desc())
        )
        row = connection.execute(statement.order_by(*order).limit(1)).mappings().first()
        result.append({**ref, "event_id": str(row["id"]) if row else None})
    return result


def context_lineage(connection, user_id, *, context_id=None, project_id=None):
    query = select(KnowledgeContext.__table__).where(KnowledgeContext.user_id == user_id)
    if context_id:
        query = query.where(KnowledgeContext.id == uuid.UUID(str(context_id)))
    elif project_id:
        query = query.where(KnowledgeContext.state["project_id"].astext == str(project_id))
    else:
        return []
    context = (
        connection.execute(query.order_by(KnowledgeContext.created_at.desc()).limit(1))
        .mappings()
        .first()
    )
    result = [
        {
            "kind": "knowledge_version",
            "key": e["version_id"],
            "version_id": e["version_id"],
            "parse_id": e["parse_id"],
            "node_id": e["node_id"],
            "ref": e["ref"],
            "relation": "retrieved",
        }
        for e in (context or {}).get("state", {}).get("evidence", [])
    ]
    result += [
        {"kind": "file", "key": identifier}
        for identifier in (context or {}).get("state", {}).get("inherited_file_ids", [])
    ]
    return result


def capture_file(connection, file):
    from app.modules.documents.models import DocumentRun

    run = None
    if file["run_id"]:
        rows = table_rows(connection, DocumentRun, DocumentRun.id == file["run_id"])
        run = rows[0] if rows else None
        published = {
            str(v.get("id") or v.get("file_id"))
            for v in (run or {}).get("result", {}).get("files", [])
        }
        if (
            not run
            or run["status"] not in {"completed", "partial"}
            or str(file["id"]) not in published
        ):
            return  # retained candidate ancestors are history, not published knowledge
    # Merely opening a local path is not permission to archive a local directory.
    if (
        run
        and run["request"].get("plugin") == "local-files"
        and not run["request"].get("archive_to_knowledge")
    ):
        return
    from app.modules.documents.storage import file_key

    lineage = [
        {"kind": "file", "key": str(i)} for i in (run or {}).get("request", {}).get("file_ids", [])
    ]
    if file["parent_id"]:
        lineage.append({"kind": "file", "key": str(file["parent_id"])})
    lineage += context_lineage(
        connection,
        file["user_id"],
        context_id=(run or {}).get("result", {}).get("knowledge_context_id"),
    )
    capture(
        connection,
        file["user_id"],
        "file",
        file["root_id"],
        {
            "title": file["filename"],
            "format": file["format"],
            "category": "outputs" if run else "inputs",
            "file_id": str(file["id"]),
            "storage_key": file_key(file["user_id"], file["id"]),
            "source": {
                "lineage": freeze_lineage(connection, file["user_id"], lineage),
                "business_version": file["version"],
                "quality": "has_issues" if run and run["status"] == "partial" else "published",
                "warnings": (run or {}).get("result", {}).get("issues", []),
            },
            "origin": {
                "kind": "derived_document" if run else "user_document",
                "root_id": str(file["root_id"]),
                "file_id": str(file["id"]),
                "run_id": str(file["run_id"]) if run else None,
            },
        },
    )


def capture_source(connection, source):
    if source["kind"] == "knowledge":
        return  # Fixed excerpts retain their original lineage; do not recursively archive copies.
    from app.modules.projects.models import Project

    project = (
        connection.execute(select(Project.__table__).where(Project.id == source["project_id"]))
        .mappings()
        .first()
    )
    if not project:
        return
    kind = PurePath(source["filename"] or "source.txt").suffix.lstrip(".").lower() or "txt"
    capture(
        connection,
        project["user_id"],
        "project_source",
        source["id"],
        {
            "title": source["filename"] or f"{project['title']} · 项目资料",
            "format": kind[:16],
            "category": "outputs" if source["kind"] == "topic" else "inputs",
            "storage_key": source["storage_key"],
            "source": {
                "sections": source["sections"],
                "warnings": source["warnings"],
                "quality": "source_text",
            },
            "origin": {
                "source_id": str(source["id"]),
                "project_id": str(project["id"]),
                "kind": {
                    "topic": "model_generated",
                    "web": "external_document",
                    "text": "user_statement",
                }.get(source["kind"], "user_document"),
            },
        },
    )


# Only semantic fields enter the content identity; layout, colors, images and progress don't.
SEMANTIC = {
    "text",
    "title",
    "items",
    "content",
    "label",
    "value",
    "values",
    "data",
    "header",
    "headers",
    "rows",
    "columns",
    "categories",
    "series",
    "bars",
    "lines",
    "line_unit",
    "annotations",
    "name",
    "unit",
    "caption",
    "source_refs",
    "citations",
    "refs",
    "formula",
    "children",
    "blocks",
    "type",
    "alt",
    "credit",
    "desc",
    "note",
    "nodes",
    "edges",
    "source",
    "target",
    "end_badge",
    "callouts",
    "item_index",
    "id",
}


def semantic(value):
    if isinstance(value, dict):
        return {
            k: v if k == "data" else semantic(v)
            for k, v in value.items()
            if k in SEMANTIC and not (k == "id" and "type" in value)
        }
    if isinstance(value, list):
        return [semantic(v) for v in value]
    return value


def copy_text(value):
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "\n".join(filter(None, (copy_text(v) for v in value)))
    if isinstance(value, dict):
        return "\n".join(
            copy_text(v)
            for k, v in value.items()
            if k not in {"type", "source_refs", "refs", "citations"}
        )
    return str(value) if value is not None else ""


def capture_ppt(connection, project_id, *, rendition=None):
    # Lock before reading so the last snapshot includes concurrent edits to other pages.
    from sqlalchemy import text

    from app.modules.decks.models import Slide
    from app.modules.image_decks.content_models import ContentCheckpoint
    from app.modules.outlines.models import ProjectOutline
    from app.modules.projects.models import Project, ProjectSource

    connection.execute(
        text("SELECT pg_advisory_xact_lock(:key)"), {"key": int(project_id.int % (2**63 - 1))}
    )
    project = (
        connection.execute(select(Project.__table__).where(Project.id == project_id))
        .mappings()
        .first()
    )
    if not project:
        return
    outlines = table_rows(connection, ProjectOutline, ProjectOutline.project_id == project_id)
    outline = outlines[0] if outlines else {}
    expected = outline.get("pages", [])
    outline_by_id = {str(p.get("id")): p for p in expected}
    pages, quality, assets = [], {}, []
    state = project["image_deck"] or {}
    if project["generation_method"] == "native":
        slides = table_rows(connection, Slide, Slide.project_id == project_id)
        for slide in sorted(slides, key=lambda s: s["position"]):
            if slide["status"] != "ready":
                continue
            blocks = semantic(slide["blocks"])
            plan = outline_by_id.get(str(slide["outline_page_id"]), {})
            pages.append(
                {
                    "id": str(slide["outline_page_id"]),
                    "position": slide["position"],
                    "title": slide["title"],
                    "visible_text": copy_text(blocks),
                    "speaker_notes": slide["speaker_notes"] or "",
                    "data": blocks,
                    "source_refs": plan.get("source_refs", []),
                    "continuation_of": plan.get("continuation_of"),
                }
            )
            quality[str(slide["outline_page_id"])] = "native_text"
    else:
        approved = {}
        checkpoints = connection.execute(
            select(ContentCheckpoint.__table__)
            .where(
                ContentCheckpoint.project_id == project_id,
                ContentCheckpoint.kind == "approved_group",
            )
            .order_by(ContentCheckpoint.created_at)
        ).mappings()
        for checkpoint in checkpoints:
            payload = checkpoint["payload"]
            if payload.get("acceptable"):
                approved.update(payload.get("pages", {}))
        prepared = outline.get("content_preparation", {})
        if prepared.get("status") == "ready":
            for identifier, value in prepared.get("pages", {}).items():
                approved[identifier] = {**approved.get(identifier, {}), **value}
        live = {str(p["id"]): p for p in state.get("pages", [])}
        for index, page in enumerate(expected or state.get("pages", []), 1):
            identifier = str(page.get("id", ""))
            selected = live.get(identifier, {})
            content = (
                {**approved.get(identifier, {}), **selected}
                if selected.get("visible_text")
                else approved.get(identifier, {})
            )
            if not content.get("visible_text"):
                continue
            pages.append(
                {
                    "id": identifier,
                    "position": index,
                    "title": page.get("title", ""),
                    "visible_text": content["visible_text"],
                    "speaker_notes": content.get("speaker_notes", ""),
                    "data": semantic(content.get("data", {})),
                    "source_refs": page.get("source_refs", page.get("sources", [])),
                    "evidence": content.get("evidence", []),
                    "source_entries": content.get("source_entries", []),
                }
            )
            quality[identifier] = (
                "reviewed_image"
                if selected.get("status") == "ready" and selected.get("url")
                else "planned_text"
            )
        delivery = state.get("delivery", {})
        from app.modules.image_decks.delivery import manifest

        if (
            delivery.get("key")
            and delivery.get("manifest") == manifest(state)
            and state.get("pages")
            and all(p.get("status") == "ready" for p in state["pages"])
            and len(state["pages"]) == len(expected or state["pages"])
        ):
            assets.append(
                {
                    "storage_key": delivery["key"],
                    "filename": f"{project['title']}.pptx",
                    "details": {
                        "kind": "image_pptx",
                        "sha256": delivery.get("sha256"),
                        "manifest": delivery.get("manifest"),
                    },
                }
            )
    if not pages:
        return
    lineage = [
        {
            "kind": "project_source",
            "key": str(s["id"]),
            "content_hash": digest({"sections": s["sections"]}),
        }
        for s in table_rows(connection, ProjectSource, ProjectSource.project_id == project_id)
        if s["kind"] != "knowledge"
    ]
    lineage += context_lineage(connection, project["user_id"], project_id=project_id)
    warnings = []
    if expected and len(pages) < len(expected):
        warnings.append(f"已归档 {len(pages)}/{len(expected)} 页定稿文字，其余页面尚未定稿")
    if "planned_text" in quality.values():
        warnings.append("文字为内容定稿；部分页面尚未完成图片核对，不能视为成品 OCR")
    if rendition:
        assets.append(rendition)
    capture(
        connection,
        project["user_id"],
        "ppt",
        project_id,
        {
            "title": project["title"],
            "format": "pptx",
            "category": "outputs",
            "origin": {
                "kind": "model_generated",
                "project_id": str(project_id),
                "content_type": "ppt_text",
            },
            "source": {
                "pages": pages,
                "lineage": freeze_lineage(connection, project["user_id"], lineage),
                "page_quality": quality,
                "expected_pages": len(expected) or len(pages),
                "warnings": warnings,
                "quality": (
                    "planned_text"
                    if "planned_text" in quality.values()
                    else "native_text"
                    if project["generation_method"] == "native"
                    else "reviewed_image"
                ),
            },
            "assets": assets,
        },
    )


def install_capture():
    if event.contains(Session, "before_flush", _before_flush):
        return
    event.listen(Session, "before_flush", _before_flush)
    event.listen(Session, "after_flush_postexec", _after_flush)
    event.listen(Session, "after_rollback", _rollback)


def _before_flush(session, flush_context, instances):
    from app.modules.decks.models import Slide
    from app.modules.documents.models import DocumentFile, DocumentRun
    from app.modules.outlines.models import ProjectOutline
    from app.modules.projects.models import Project, ProjectSource

    watched = (DocumentFile, DocumentRun, ProjectSource, Project, Slide, ProjectOutline)
    session.info.setdefault("knowledge_capture", []).extend(
        obj
        for obj in session.new.union(session.dirty).union(session.deleted)
        if isinstance(obj, watched)
        and (
            obj in session.new
            or obj in session.deleted
            or session.is_modified(obj, include_collections=False)
        )
    )


def _rollback(session):
    session.info.pop("knowledge_capture", None)


def _after_flush(session, flush_context):
    from app.modules.decks.models import Slide
    from app.modules.documents.models import DocumentFile, DocumentRun
    from app.modules.outlines.models import ProjectOutline
    from app.modules.projects.models import Project, ProjectSource

    objects = session.info.pop("knowledge_capture", [])
    if not objects:
        return
    connection = session.connection()
    projects, files, sources = set(), set(), set()
    for obj in objects:
        if isinstance(obj, DocumentFile):
            files.add(obj.id)
        elif isinstance(obj, DocumentRun):
            files.update(
                r[0]
                for r in connection.execute(
                    select(DocumentFile.id).where(DocumentFile.run_id == obj.id)
                )
            )
        elif isinstance(obj, ProjectSource):
            sources.add(obj.id)
        elif isinstance(obj, Project):
            projects.add(obj.id)
        elif isinstance(obj, (Slide, ProjectOutline)):
            projects.add(obj.project_id)
    for row in table_rows(connection, DocumentFile, DocumentFile.id.in_(files)) if files else []:
        capture_file(connection, row)
    for row in (
        table_rows(connection, ProjectSource, ProjectSource.id.in_(sources)) if sources else []
    ):
        capture_source(connection, row)
    for project_id in sorted(projects):
        capture_ppt(connection, project_id)
