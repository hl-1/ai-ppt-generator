"""Backfill display assets without changing page content, versions or revision."""

import asyncio
import copy
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app.infrastructure.database.session import async_session_factory
from app.infrastructure.storage.display_assets import needs_assets, prepare_assets
from app.infrastructure.storage.media import media_key_from_url
from app.modules.projects.models import Project


async def prepare_display_assets(ctx, project_id):
    identifier = uuid.UUID(str(project_id))
    async with async_session_factory() as session:
        project = await session.get(Project, identifier)
        if not project:
            return
        urls = {
            version["url"]
            for page in (project.image_deck or {}).get("pages", [])
            for version in page.get("versions", [])
            if needs_assets(version)
        }
    prepared = {}
    failed = set()
    semaphore = asyncio.Semaphore(2)

    async def prepare(url):
        key = media_key_from_url(url)
        if not key:
            return
        async with semaphore:
            try:
                prepared[url] = await asyncio.to_thread(prepare_assets, key)
            except (FileNotFoundError, OSError, ValueError):
                failed.add(url)

    await asyncio.gather(*(prepare(url) for url in urls))
    if not prepared and not failed:
        return
    async with async_session_factory() as session:
        project = await session.scalar(
            select(Project).where(Project.id == identifier).with_for_update()
        )
        if not project:
            return
        state = copy.deepcopy(project.image_deck)
        for page in state.get("pages", []):
            for version in page.get("versions", []):
                if version.get("url") in prepared:
                    version["display_assets"] = prepared[version["url"]]
                    version.pop("display_assets_failure", None)
                elif version.get("url") in failed:
                    version["display_assets_failure"] = {
                        "url": version["url"],
                        "retry_after": (datetime.now(UTC) + timedelta(minutes=5)).isoformat(),
                    }
        project.image_deck = state
        await session.commit()
