from collections.abc import Awaitable, Callable

import httpx

from app.core.config import get_settings
from app.infrastructure.providers.images.base import ImageAsset, ImageProvider, ImageRequest
from app.infrastructure.providers.images.config import image_service_api_key
from app.infrastructure.providers.images.errors import ImageFetchError
from app.infrastructure.providers.images.generated import GeneratedImageProvider
from app.infrastructure.providers.images.unsplash import UnsplashImageProvider


class ImagePipeline:
    """按配图计划尝试图源；真实对象只用图库，公开错误交给图片状态展示。"""

    def __init__(self, providers: list[ImageProvider]) -> None:
        self._providers = providers

    @property
    def enabled(self) -> bool:
        return any(provider.available() for provider in self._providers)

    async def fetch(self, request: ImageRequest) -> ImageAsset | None:
        providers = self._providers
        if request.require_real or request.preferred_source == "stock":
            providers = sorted(providers, key=lambda p: p.source != "stock")
        if request.preferred_source == "generated":
            providers = sorted(providers, key=lambda p: p.source != "generated")
        failures = []
        for provider in providers:
            if request.require_real and provider.source != "stock":
                continue
            if not provider.available():
                continue
            try:
                # Automatic stock fallbacks must still match the planned subject.
                provider_request = (
                    request.model_copy(update={"preferred_source": "stock"})
                    if provider.source == "stock" and request.subject
                    else request
                )
                asset = await provider.fetch(provider_request)
            except ImageFetchError as error:
                failures.append(str(error))
                continue
            if asset is not None:
                return asset
        if failures:
            raise ImageFetchError("；".join(dict.fromkeys(failures)))
        return None

    def available_for(self, request: ImageRequest) -> bool:
        return any(
            p.available() and (not request.require_real or p.source == "stock")
            for p in self._providers
        )


def create_image_pipeline(
    client: httpx.AsyncClient,
    *,
    reserve: Callable[[str], Awaitable[bool]] | None = None,
) -> ImagePipeline:
    settings = get_settings()
    return ImagePipeline(
        [
            GeneratedImageProvider(
                client=client,
                base_url=settings.skill_image_base_url,
                api_key=image_service_api_key(settings),
                model=settings.skill_image_model,
                quality=settings.skill_image_quality,
                timeout_seconds=settings.skill_image_timeout_seconds,
            ),
            UnsplashImageProvider(
                client=client,
                access_key=settings.unsplash_access_key,
                timeout_seconds=settings.image_timeout_seconds,
                search_timeout_seconds=settings.stock_search_timeout_seconds,
                reserve=reserve,
            ),
        ]
    )
