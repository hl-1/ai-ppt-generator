"""Backfill only files evidenced by delivery metadata or transactional archive snapshots."""

import asyncio
import hashlib
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.infrastructure.database.session import async_session_factory, engine
from app.infrastructure.storage import get_storage
from app.modules.knowledge.models import KnowledgeIngestEvent, KnowledgeSource
from app.modules.projects.artifact_models import ProjectArtifact
from app.modules.projects.artifacts import publish_artifact
from app.modules.projects.models import Project


async def backfill_project(session, project):
    candidates = []
    delivery = (project.image_deck or {}).get("delivery", {})
    if delivery.get("key") and delivery.get("manifest") and delivery.get("sha256"):
        candidates.append(
            {
                "key": delivery["key"],
                "fingerprint": delivery["manifest"],
                "sha256": delivery["sha256"],
                "pages": delivery.get("pages"),
                "created_at": datetime.fromisoformat(delivery["available_at"])
                if delivery.get("available_at")
                else datetime.now(UTC),
            }
        )
    rows = await session.execute(
        select(KnowledgeIngestEvent.payload, KnowledgeIngestEvent.created_at)
        .join(KnowledgeSource, KnowledgeSource.id == KnowledgeIngestEvent.source_id)
        .where(
            KnowledgeSource.user_id == project.user_id,
            KnowledgeSource.kind == "ppt",
            KnowledgeSource.key == str(project.id),
        )
        .order_by(KnowledgeIngestEvent.created_at)
    )
    for payload, created in rows:
        for asset in payload.get("assets", []):
            details = asset.get("details", {})
            if (
                asset.get("filename", "").lower().endswith(".pptx")
                and details.get("kind") in {"image_pptx", "native_pptx"}
                and asset.get("storage_key")
            ):
                candidates.append(
                    {
                        "key": asset["storage_key"],
                        "fingerprint": details.get("manifest")
                        or details.get("content_fingerprint"),
                        "sha256": details.get("sha256"),
                        "created_at": created,
                    }
                )
    existing = set(
        await session.scalars(
            select(ProjectArtifact.content_fingerprint).where(
                ProjectArtifact.project_id == project.id, ProjectArtifact.format == "pptx"
            )
        )
    )
    counts = {"published": 0, "skipped": 0}
    seen = set()
    for candidate in sorted(candidates, key=lambda item: item["created_at"]):
        key, content = candidate["key"], candidate.get("fingerprint")
        if key in seen or content in existing:
            continue
        seen.add(key)
        if not any(
            key.startswith(f"{prefix}/{project.user_id}/{project.id}/")
            for prefix in ("media", "previews", "knowledge/renditions", "artifacts")
        ):
            counts["skipped"] += 1
            continue
        try:
            payload = await asyncio.to_thread(get_storage().load, key)
            digest = hashlib.sha256(payload).hexdigest()
            if candidate.get("sha256") and candidate["sha256"] != digest:
                counts["skipped"] += 1
                continue
            content = content or digest
            if content in existing:
                continue
            await publish_artifact(
                session,
                project,
                content,
                payload,
                origin="legacy-backfill",
                storage_key=key,
                page_count=candidate.get("pages"),
                created_at=candidate["created_at"],
            )
        except SQLAlchemyError:
            raise
        except Exception:
            # Inaccessible, corrupt or mismatched evidence is never counted as an export.
            counts["skipped"] += 1
            continue
        existing.add(content)
        counts["published"] += 1
    return counts


async def main(email=None):
    from app.infrastructure.database import models  # noqa: F401
    from app.modules.auth.models import User

    counts = {"projects": 0, "published": 0, "skipped": 0}
    async with async_session_factory() as session:
        query = select(Project.id).order_by(Project.id)
        if email:
            query = query.join(User, User.id == Project.user_id).where(User.email == email)
        identifiers = list(await session.scalars(query))
    for identifier in identifiers:
        async with async_session_factory() as session:
            project = await session.get(Project, identifier)
            if not project:
                continue
            result = await backfill_project(session, project)
            await session.commit()
            counts["projects"] += 1
            for name in result:
                counts[name] += result[name]
    await engine.dispose()
    print(counts)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    scope = parser.add_mutually_exclusive_group(required=True)
    scope.add_argument("--user-email")
    scope.add_argument("--all", action="store_true")
    arguments = parser.parse_args()
    asyncio.run(main(arguments.user_email))
