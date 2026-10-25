"""Persist generated continuation pages and their outlines in one transaction."""

from __future__ import annotations

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.engine.content.content_pagination import split_generated_slide
from app.engine.content.slide_pages import clone_slide_content
from app.engine.layout.generated_layout import fit_generated_slide, title_block
from app.engine.layout.theme import resolve_project_theme
from app.engine.layout.visual_layout import prepare_visual_layout
from app.engine.quality.quality import check_evidence_alignment
from app.engine.quality.validation import validate_slide
from app.modules.decks.models import Slide
from app.modules.decks.service import outline_pages, to_content_slide
from app.modules.projects.models import Project
from app.modules.projects.schemas import MAX_DECK_PAGE_COUNT


def _chunk_key_points(chunk) -> list[str]:
    """Describe this continuation's content instead of copying the parent plan."""
    heading = title_block(chunk)
    points = []
    for block in chunk.blocks:
        if block is heading:
            continue
        if block.type == "text":
            points.append(block.text)
        elif block.type == "bullets":
            points.extend(block.items)
        elif block.type == "cards":
            points.extend(f"{item.title}：{item.desc}" for item in block.items)
        elif block.type == "table":
            points.extend(" / ".join(row) for row in block.rows)
        elif block.type == "financial_table":
            points.extend(" / ".join([row.label, *row.values]) for row in block.rows)
        elif block.type == "diagram":
            points.extend(f"{node.title}：{node.desc}" for node in block.nodes)
    points = list(dict.fromkeys(point for point in points if point))[:5]
    return (
        points
        if len(points) >= 2
        else [*(points or ["本页可编辑图表"]), "保留本页证据的完整口径与约束"]
    )


def _chunk_plan(page, chunk):
    """A continuation promises the evidence it actually carries, not its siblings'."""
    kind = page.evidence_kind
    if check_evidence_alignment(chunk, kind):
        kind = "narrative"
    return page.model_copy(
        update={
            "key_points": _chunk_key_points(chunk),
            "key_message": "",
            "evidence_kind": kind,
            "visual_type": page.visual_type if kind == page.evidence_kind else "auto",
            "image_plan": page.image_plan if any(b.type == "image" for b in chunk.blocks) else None,
            "visual": page.visual if any(b.type == "image" for b in chunk.blocks) else None,
        }
    )


async def paginate_generated_slides(
    session: AsyncSession,
    project: Project,
    slides: list[Slide],
    *,
    generated_ids: set[uuid.UUID] | None = None,
    preserve_continuations: bool = False,
    strict: bool = False,
) -> list[Slide]:
    if project.outline is None:
        return slides
    pages = {page.id: page for page in outline_pages(project)}
    theme = resolve_project_theme(project)
    generated_ids = generated_ids or set()
    ordered = []
    new_pages = []
    removed = set()
    changed = False
    projected_count = len(slides)
    for row in slides:
        page = pages.get(row.outline_page_id)
        if row.id in removed:
            continue
        if page is None:
            if strict:
                raise ValueError("页面与大纲不一致，请刷新并修复大纲后再修改主题")
            ordered.append(row)
            continue
        if page.continuation_of and not preserve_continuations:
            ordered.append(row)
            new_pages.append(page.model_dump(mode="json"))
            continue
        children = [
            s
            for s in slides
            if pages.get(s.outline_page_id)
            and pages[s.outline_page_id].continuation_of == page.id
            and not preserve_continuations
        ]
        if children and row.id not in generated_ids:
            ordered.append(row)
            new_pages.append(page.model_dump(mode="json"))
            continue
        if row.status != "ready" or (generated_ids and row.id not in generated_ids):
            ordered.append(row)
            new_pages.append(page.model_dump(mode="json"))
            continue
        if any(any(b.get("locked") for b in s.blocks) for s in children):
            row.issues = [
                *row.issues,
                {
                    "severity": "error",
                    "slide_id": str(row.id),
                    "slot_id": None,
                    "code": "table_pagination_locked",
                    "message": "续页包含已锁定内容，无法更新表格分页",
                },
            ]
            row.status = "failed"
            row.error = "续页包含已锁定内容，无法替换；请先解锁续页后重新生成"
            ordered.append(row)
            new_pages.append(page.model_dump(mode="json"))
            continue
        content = prepare_visual_layout(to_content_slide(row), theme)
        try:
            chunks = split_generated_slide(
                content,
                theme,
                max_parts=MAX_DECK_PAGE_COUNT - projected_count + len(children) + 1,
            )
        except ValueError as error:
            if strict:
                raise
            row.issues = [
                *row.issues,
                {
                    "severity": "error",
                    "slide_id": str(row.id),
                    "slot_id": None,
                    "code": "content_pagination",
                    "message": str(error),
                },
            ]
            row.status = "failed"
            row.error = str(error)
            ordered.append(row)
            new_pages.append(page.model_dump(mode="json"))
            continue
        for child in children:
            await session.delete(child)
            removed.add(child.id)
        if children:
            await session.flush()
        changed = changed or len(chunks) > 1 or bool(children)
        projected_count += len(chunks) - len(children) - 1
        retained_issues = [
            issue
            for issue in row.issues
            if issue.get("code")
            not in {
                "overflow",
                "capacity",
                "content_pagination",
                "layout_bounds",
                "text_overlap",
                "duplicate_numbering",
            }
        ]
        for part, chunk in enumerate(chunks):
            if part == 0:
                target = row
                blocks = [b.model_dump(mode="json") for b in chunk.blocks]
                tree = chunk.layout_tree.model_dump(mode="json") if chunk.layout_tree else None
                if target.blocks != blocks or target.layout_tree != tree:
                    target.revision += 1
                target.blocks = blocks
                target.layout_tree = tree
                target.issues = retained_issues + [
                    i.model_dump(mode="json") for i in validate_slide(chunk, theme=theme)
                ]
                # The root retains the complete generation contract so a
                # later retry can rebuild the whole continuation family.
                outline = page
            else:
                outline = _chunk_plan(page, chunk).model_copy(
                    update={
                        "id": (
                            uuid.uuid4()
                            if preserve_continuations
                            else uuid.uuid5(page.id, f"table-continuation-{part}")
                        ),
                        "title": f"{page.title[:90]} (续 {part + 1})",
                        "continuation_of": page.continuation_of or page.id,
                        "key_points": _chunk_key_points(chunk),
                        "key_message": "",
                    }
                )
                heading = title_block(chunk)
                if heading:
                    chunk = chunk.model_copy(
                        update={
                            "blocks": [
                                block.model_copy(update={"text": outline.title})
                                if block.id == heading.id
                                else block
                                for block in chunk.blocks
                            ]
                        }
                    )
                    chunk = fit_generated_slide(chunk, theme, page_role=page.page_role)
                blocks, tree = clone_slide_content(
                    [b.model_dump(mode="json") for b in chunk.blocks],
                    chunk.layout_tree.model_dump(mode="json") if chunk.layout_tree else None,
                )
                target = Slide(
                    id=uuid.uuid4(),
                    project_id=project.id,
                    outline_page_id=outline.id,
                    position=0,
                    layout_id=row.layout_id,
                    layout_mode=row.layout_mode,
                    layout_tree=tree,
                    title=outline.title,
                    status="ready",
                    blocks=blocks,
                    issues=[{**issue, "slide_id": str(chunk.id)} for issue in retained_issues],
                    revision=1,
                    speaker_notes=row.speaker_notes,
                )
                session.add(target)
                target.issues += [
                    i.model_dump(mode="json")
                    for i in validate_slide(to_content_slide(target), theme=theme)
                ]
            errors = [issue for issue in target.issues if issue.get("severity") == "error"]
            if strict and errors:
                raise ValueError("；".join(issue["message"] for issue in errors))
            target.status = "failed" if errors else "ready"
            target.error = "自动分页后仍有布局错误，请调整本页内容" if errors else None
            ordered.append(target)
            new_pages.append(outline.model_dump(mode="json"))
    if changed:
        for position, row in enumerate(ordered, start=1):
            row.position = position
        project.outline.pages = new_pages
        project.outline.revision += 1
        project.page_count = len(ordered)
        await session.flush()
    return ordered


# Compatibility for callers that previously only paginated tables.
paginate_tables = paginate_generated_slides
