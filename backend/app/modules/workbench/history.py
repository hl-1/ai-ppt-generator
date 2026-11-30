"""Account-scoped inventory from business records, without generating or exporting files."""

from datetime import UTC, datetime

from sqlalchemy import select

from app.modules.documents.models import DocumentFile, DocumentRun
from app.modules.knowledge.models import KnowledgeIngestEvent, KnowledgeSource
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
    project_ids = {str(project.id) for project in projects}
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
            "versions": {},
        }
        delivery = (project.image_deck or {}).get("delivery", {})
        if delivery.get("key"):
            # Only a successfully published immutable delivery is evidence of a PPTX.
            from app.modules.image_decks.delivery import manifest

            state = project.image_deck
            if (
                delivery.get("manifest") == manifest(state)
                and state.get("pages")
                and all(page.get("status") == "ready" for page in state["pages"])
            ):
                entries["project:" + identifier]["versions"][delivery["manifest"]] = (
                    datetime.fromisoformat(delivery["available_at"])
                    if delivery.get("available_at")
                    else project.created_at
                )

    # Transactional export snapshots also cover native exports and prior image versions,
    # without depending on the asynchronous knowledge search index being ready.
    snapshots = await session.execute(
        select(
            KnowledgeSource.key,
            KnowledgeIngestEvent.payload,
            KnowledgeIngestEvent.created_at,
        )
        .join(KnowledgeIngestEvent, KnowledgeIngestEvent.source_id == KnowledgeSource.id)
        .where(
            KnowledgeSource.user_id == user_id,
            KnowledgeSource.kind == "ppt",
        )
    )
    for identifier, payload, created_at in snapshots:
        if identifier not in project_ids:
            continue
        for asset in payload.get("assets", []):
            if (
                asset.get("filename", "").lower().endswith(".pptx")
                and asset.get("storage_key")
                and asset.get("details", {}).get("kind") in {"native_pptx", "image_pptx"}
            ):
                versions = entries["project:" + identifier]["versions"]
                details = asset.get("details", {})
                version_key = (
                    details.get("manifest")
                    or details.get("content_fingerprint")
                    or asset["storage_key"]
                )
                versions[version_key] = min(versions.get(version_key, created_at), created_at)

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
        "scope": "当前账号仍保留的项目、成功发布的文件和可确认的导出记录",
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
        f"**{result['file_count']} 份已生成的 PPTX**"
        f"（共 {result['version_count']} 个已记录版本）。",
        "重复下载不重复计数，上传的源文件及失败任务不计入已生成文件。",
        f"统计范围：{result['scope']}。历史导出记录不完整时，无法还原全部累计生成数量。",
    ]
    for item in result["items"]:
        # Escape user-controlled titles before embedding links in Markdown.
        name = item["name"].replace("\\", "\\\\")
        for character in "[]*_`<>\n\r":
            name = name.replace(character, " " if character in "\n\r" else "\\" + character)
        lines.append(
            f"- [{name}]({item['href']}) · {item['created_at'][:10]} · "
            f"{labels.get(item['status'], item['status'])} · {item['versions']} 个已记录版本"
        )
    if result["next_offset"] is not None:
        lines.append(
            f"当前显示第 {result['offset'] + 1}–"
            f"{result['offset'] + len(result['items'])} 条，共 {result['total']} 条；"
            "可继续查看下一页。"
        )
    return "\n\n".join(lines)
