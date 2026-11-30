"""Account-scoped inventory from business records, without generating or exporting files."""

from datetime import UTC, datetime

from sqlalchemy import func, select

from app.modules.decks.models import Slide
from app.modules.documents.models import DocumentFile, DocumentRun
from app.modules.projects.artifact_models import ProjectArtifact
from app.modules.projects.models import Project
from app.modules.workbench.intent import HistoryFilter


def _matches(name, timestamp, query):
    return (
        query.name.casefold() in name.casefold()
        and (not query.start or timestamp >= query.start)
        and (not query.end or timestamp < query.end)
    )


async def presentation_history(session, user_id, query: HistoryFilter) -> dict:
    projects = list(await session.scalars(select(Project).where(Project.user_id == user_id)))
    entries = {}
    native_ready = dict(
        (
            await session.execute(
                select(Slide.project_id, func.count())
                .where(Slide.project_id.in_([p.id for p in projects]), Slide.status == "ready")
                .group_by(Slide.project_id)
            )
        ).all()
    )
    for project in projects:
        identifier = str(project.id)
        entries["project:" + identifier] = {
            "id": identifier,
            "kind": "project",
            "name": project.display_title,
            "status": project.status,
            "method": project.generation_method,
            "created_at": project.created_at,
            "href": f"/projects/{identifier}",
            "ready_pages": native_ready.get(project.id, 0)
            if project.generation_method == "native"
            else sum(
                page.get("status") == "ready" and bool(page.get("url"))
                for page in (project.image_deck or {}).get("pages", [])
            ),
            "total_pages": (len(project.outline.pages) if project.outline else project.page_count)
            if project.generation_method == "native"
            else (len((project.image_deck or {}).get("pages", [])) or project.page_count),
            "versions": {},
        }
    records = await session.scalars(
        select(ProjectArtifact).where(
            ProjectArtifact.user_id == user_id, ProjectArtifact.format == "pptx"
        )
    )
    for record in records:
        entry = entries.get("project:" + str(record.project_id))
        if entry:
            entry["versions"][record.content_fingerprint] = record.created_at

    files = await session.execute(
        select(DocumentFile, DocumentRun)
        .join(
            DocumentRun,
            DocumentRun.id == DocumentFile.run_id,
        )
        .where(
            DocumentFile.user_id == user_id,
            DocumentRun.user_id == user_id,
            DocumentFile.format == "pptx",
            DocumentRun.status.in_(["completed", "partial"]),
        )
    )
    for file, run in files:
        outputs = {item.get("file_id") for item in run.result.get("files", [])}
        if str(file.id) not in outputs or run.result.get("local_action"):
            continue
        identifier = str(file.root_id)
        key = "file:" + identifier
        entry = entries.setdefault(
            key,
            {
                "id": identifier,
                "kind": "file",
                "name": file.filename,
                "status": "ready",
                "method": "document-workflow",
                "created_at": file.created_at,
                "href": f"/create?thread={run.id}&artifact={run.id}:{file.id}",
                "file_id": str(file.id),
                "run_id": str(run.id),
                "versions": {},
            },
        )
        entry["versions"][str(file.id)] = file.created_at
        if file.created_at >= entry["created_at"]:
            entry.update(
                name=file.filename,
                created_at=file.created_at,
                href=f"/create?thread={run.id}&artifact={run.id}:{file.id}",
                file_id=str(file.id),
                run_id=str(run.id),
            )

    matching = []
    project_count = file_count = version_count = 0
    for entry in entries.values():
        versions = {
            key: date
            for key, date in entry["versions"].items()
            if _matches(entry["name"], date, query)
        }
        project_match = entry["kind"] == "project" and _matches(
            entry["name"], entry["created_at"], query
        )
        if not project_match and not versions:
            continue
        project_count += int(project_match)
        file_count += bool(versions)
        version_count += len(versions)
        matching.append(
            {**entry, "versions": len(versions), "created_at": entry["created_at"].isoformat()}
        )
    matching.sort(key=lambda item: (item["created_at"], item["id"]), reverse=True)
    total = len(matching)
    return {
        "project_count": project_count,
        "file_count": file_count,
        "version_count": version_count,
        "total": total,
        "offset": query.offset,
        "items": matching[query.offset : query.offset + query.limit],
        "next_offset": query.offset + query.limit if total > query.offset + query.limit else None,
        "scope": "当前账号仍保留的项目、已校验归档的 PPTX 和已发布的工作流文件",
        "queried_at": datetime.now(UTC).isoformat(),
    }


def history_message(result: dict) -> str:
    labels = {
        "draft": "草稿",
        "outline_ready": "大纲就绪",
        "generating": "制作中",
        "ready": "已完成",
    }
    lines = [
        f"当前可查到 **{result['project_count']} 个演示文稿项目**，"
        f"**{result['file_count']} 份已归档的 PPTX**"
        f"（共 {result['version_count']} 个文件版本）。",
        "页面完成数和 PPTX 归档版本分别统计；重复下载不重复计数。",
        f"统计范围：{result['scope']}。没有文件归档证据的历史下载无法补计。",
    ]
    for item in result["items"]:
        # Escape user-controlled titles before embedding links in Markdown.
        name = item["name"].replace("\\", "\\\\")
        for character in "[]*_`<>\n\r":
            name = name.replace(character, " " if character in "\n\r" else "\\" + character)
        progress = (
            f"已完成 {item['ready_pages']}/{item['total_pages']} 页 · "
            if item["kind"] == "project"
            else ""
        )
        archive = f"PPTX 已归档 {item['versions']} 个版本" if item["versions"] else "PPTX 尚未归档"
        status = (
            ""
            if item["kind"] == "project" and item["status"] == "ready"
            else (labels.get(item["status"], item["status"]) + " · ")
        )
        lines.append(
            f"- [{name}]({item['href']}) · {item['created_at'][:10]} · {status}{progress}{archive}"
        )
    if result["next_offset"] is not None:
        lines.append(
            f"当前显示第 {result['offset'] + 1}–"
            f"{result['offset'] + len(result['items'])} 条，共 {result['total']} 条；"
            "可继续查看下一页。"
        )
    return "\n\n".join(lines)
