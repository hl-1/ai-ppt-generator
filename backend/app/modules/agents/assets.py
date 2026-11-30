"""Resolve native image blocks in candidates, with the same root operation ledger."""

import asyncio
import uuid

import httpx
from sqlalchemy import select

from app.engine.content.content import Slide
from app.engine.layout.theme import resolve_theme
from app.engine.quality.validation import validate_slide
from app.infrastructure.database.session import async_session_factory
from app.infrastructure.providers.images.base import ImageAsset
from app.infrastructure.providers.images.pipeline import create_image_pipeline
from app.infrastructure.redis.client import get_redis
from app.infrastructure.redis.namespace import redis_key
from app.infrastructure.storage.media import load_image, media_key_from_url, media_url, store_image
from app.modules.agents import budgets
from app.modules.agents.contracts import fingerprint
from app.modules.agents.models import AgentCall
from app.modules.media.slide_images import resolve_slide_images


async def resolve_assets(run, root, candidate, worker):
    slide = Slide.model_validate(candidate["slide"])
    if not any(b.type == "image" and not b.url and not b.locked for b in slide.blocks):
        return candidate

    async def reserve_asset(asset_id):
        return bool(
            await get_redis().set(
                redis_key(f"image-reservation:{root.project_id}:{asset_id}"),
                str(root.id),
                nx=True,
                ex=21600,
            )
        )

    async with httpx.AsyncClient(trust_env=False) as client:
        original = worker.get("image_pipeline") or create_image_pipeline(
            client, reserve=reserve_asset
        )

        class Pipeline:
            def available_for(self, request):
                return original.available_for(request)

            async def fetch(self, request):
                key = fingerprint(request.model_dump(mode="json"))
                async with async_session_factory() as session:
                    calls = (
                        await session.scalars(
                            select(AgentCall).where(
                                AgentCall.run_id == run.id,
                                AgentCall.kind == "image",
                                AgentCall.status == "completed",
                            )
                        )
                    ).all()
                    cached = next(
                        (
                            c.data.get("result")
                            for c in calls
                            if c.data.get("result", {}).get("operation_key") == key
                        ),
                        None,
                    )
                if cached is not None:
                    if cached.get("asset") is None:
                        return None
                    value = cached["asset"]
                    return ImageAsset(
                        data=load_image(media_key_from_url(value["url"])),
                        **{k: v for k, v in value.items() if k != "url"},
                    )
                call_id = await budgets.reserve(run, "image")
                asset = await original.fetch(request)
                result = None
                if asset:
                    stored = await asyncio.to_thread(
                        store_image,
                        user_id=uuid.UUID(root.input["user_id"]),
                        project_id=root.project_id,
                        data=asset.data,
                        extension=".png",
                    )
                    result = {**asset.model_dump(exclude={"data"}), "url": media_url(stored)}
                await budgets.settle(run, call_id, data={"operation_key": key, "asset": result})
                return asset

        theme = resolve_theme(root.input["theme_id"], root.input["theme_overrides"])
        slide = await resolve_slide_images(
            Pipeline(),
            user_id=uuid.UUID(root.input["user_id"]),
            project_id=root.project_id,
            deck_title=root.input["title"],
            page_title=root.input["payloads"][run.input["page_id"]]["page_title"],
            slide=slide,
            theme=theme,
            attempts=1,
            reserve=reserve_asset,
        )
    return {
        **candidate,
        "slide": slide.model_dump(mode="json"),
        "issues": [
            *candidate["issues"],
            *[
                i.model_dump(mode="json")
                for i in validate_slide(slide, theme=theme)
                if i.severity == "error"
            ],
        ],
    }
