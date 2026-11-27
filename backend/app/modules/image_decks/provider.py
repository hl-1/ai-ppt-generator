"""Strict full-slide image generation. Never fall back to stock or crop slide text."""

import base64
import json
from io import BytesIO
from pathlib import Path
from urllib.parse import urlparse

import httpx
from PIL import Image, UnidentifiedImageError

from app.core.config import get_settings


class SlideImageError(ValueError):
    pass


class SlideImageRequestRejected(SlideImageError):
    """An explicit HTTP rejection, as opposed to a lost provider response."""

    def __init__(self, status_code: int):
        super().__init__(f"整页生图请求被服务商拒绝（HTTP {status_code}）")
        self.status_code = status_code


def api_key() -> str:
    settings = get_settings()
    if settings.skill_image_api_key:
        return settings.skill_image_api_key
    # 本地沿用用户指定的 Codex 凭证位置；生产必须显式注入，密钥不写入项目。
    if (
        settings.app_env != "production"
        and urlparse(settings.skill_image_base_url).hostname == "codex.wlbclub.com"
    ):
        try:
            value = json.loads((Path.home() / ".codex/auth.json").read_text()).get("OPENAI_API_KEY")
            return value if isinstance(value, str) else ""
        except (OSError, ValueError):
            pass
    return ""


def model_config() -> dict:
    settings = get_settings()
    return {
        "base_url": settings.skill_image_base_url.rstrip("/"),
        "model": settings.skill_image_model,
        "size": settings.skill_image_size,
        "quality": settings.skill_image_quality,
        "output_format": "png",
        "references_enabled": settings.skill_image_references_enabled,
    }


def validate_image(data: bytes) -> tuple[int, int]:
    if len(data) > 40 * 1024 * 1024:
        raise SlideImageError("整页图片超过 40 MB，请降低分辨率后重试")
    try:
        with Image.open(BytesIO(data)) as image:
            width, height = image.size
            if width < 1280 or height < 720 or abs(width / height - 16 / 9) > 0.015:
                raise SlideImageError(
                    f"实际图片为 {width}×{height}，需要至少 1280×720 的 16:9 图片；请重新生成"
                )
            if image.format != "PNG":
                raise SlideImageError("整页图片必须为 PNG，请检查生图接口")
            image.verify()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as error:
        raise SlideImageError("生图接口返回了无效图片") from error
    return width, height


class SlideImageProvider:
    def __init__(self, config: dict, client: httpx.AsyncClient):
        self.config, self.client = config, client

    async def generate(self, prompt: str, references: list[bytes] | None = None) -> bytes:
        settings = get_settings()
        key = api_key()
        if not key:
            raise SlideImageError("请配置 SKILL_IMAGE_API_KEY；两个 Skill 共用此配置")
        payload = {key: self.config[key] for key in ("model", "size", "quality", "output_format")}
        payload.update(prompt=prompt, n=1)
        headers = {"Authorization": f"Bearer {key}"}
        try:
            if references:
                if not self.config.get("references_enabled"):
                    raise SlideImageError("参考图输入尚未启用，请验证接口后开启相关配置")
                response = await self.client.post(
                    self.config["base_url"] + "/images/edits",
                    headers=headers,
                    data={k: str(v) for k, v in payload.items()},
                    files=[
                        ("image[]", (f"reference-{i}.png", data, "image/png"))
                        for i, data in enumerate(references)
                    ],
                    timeout=settings.skill_image_timeout_seconds,
                )
            else:
                response = await self.client.post(
                    self.config["base_url"] + "/images/generations",
                    headers=headers,
                    json=payload,
                    timeout=settings.skill_image_timeout_seconds,
                )
            response.raise_for_status()
            item = response.json()["data"][0]
            # The configured endpoint returns base64. Do not fetch arbitrary result URLs.
            data = base64.b64decode(item["b64_json"], validate=True)
        except httpx.HTTPStatusError as error:
            if error.response.status_code in {400, 401, 402, 403, 404, 413, 415, 422, 429}:
                raise SlideImageRequestRejected(error.response.status_code) from error
            raise SlideImageError(
                f"整页生图请求失败（HTTP {error.response.status_code}），请重试"
            ) from error
        except (httpx.HTTPError, KeyError, ValueError, IndexError) as error:
            if isinstance(error, SlideImageError):
                raise
            raise SlideImageError("整页生图响应无效或连接超时，请重试") from error
        validate_image(data)
        return data
