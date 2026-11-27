import json
from pathlib import Path
from urllib.parse import urlparse

from app.core.config import Settings


def image_service_api_key(settings: Settings, base_url: str | None = None) -> str:
    configured_url = settings.skill_image_base_url.rstrip("/")
    target_url = (base_url or configured_url).rstrip("/")
    if settings.skill_image_api_key.strip() and target_url == configured_url:
        return settings.skill_image_api_key
    parsed = urlparse(target_url)
    if settings.app_env != "production" and (parsed.scheme, parsed.hostname) == (
        "https",
        "codex.wlbclub.com",
    ):
        try:
            value = json.loads((Path.home() / ".codex/auth.json").read_text()).get("OPENAI_API_KEY")
            return value if isinstance(value, str) else ""
        except (OSError, ValueError):
            pass
    return ""
