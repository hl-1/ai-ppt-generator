"""Deterministic display renditions; original bytes remain the export authority."""

import hashlib
import json
from datetime import UTC, datetime
from io import BytesIO

from PIL import Image, ImageOps

from app.infrastructure.storage import get_storage, media_cache

PROFILE = "display-v1"


def valid_assets(version, assets=None):
    from app.infrastructure.storage.media import media_key_from_url

    assets = assets if assets is not None else version.get("display_assets", {})
    return bool(
        assets
        and assets.get("profile") == PROFILE
        and assets.get("original_key") == media_key_from_url(version.get("url", ""))
        and (not version.get("sha256") or assets.get("original_sha256") == version["sha256"])
        and all(assets.get(role, {}).get("url") for role in ("thumbnail", "preview"))
    )


def needs_assets(version):
    from app.infrastructure.storage.media import media_key_from_url

    if not media_key_from_url(version.get("url", "")) or valid_assets(version):
        return False
    failure = version.get("display_assets_failure", {})
    return not (
        failure.get("url") == version["url"]
        and failure.get("retry_after", "") > datetime.now(UTC).isoformat()
    )


def manifest_key(key):
    return f"{key}.{PROFILE}.json"


def cached_assets(key):
    data = media_cache.read(manifest_key(key))
    if data:
        try:
            return json.loads(data)
        except (ValueError, TypeError):
            pass
    return None


def prepare_assets(key, data=None):
    from app.infrastructure.storage.media import load_image, media_url

    with media_cache.resource_lock(manifest_key(key)):
        cached = cached_assets(key)
        if cached and cached.get("original_key") == key:
            return cached
        storage = get_storage()
        if data is None:
            try:
                saved = storage.load(manifest_key(key))
                result = json.loads(saved)
                if result.get("original_key") == key and result.get("profile") == PROFILE:
                    media_cache.write(manifest_key(key), saved)
                    return result
            except (FileNotFoundError, ValueError, TypeError):
                pass
        data = data if data is not None else load_image(key)
        with Image.open(BytesIO(data)) as source:
            image = ImageOps.exif_transpose(source).convert(
                "RGBA" if "A" in source.getbands() else "RGB"
            )
            result = {
                "profile": PROFILE,
                "original_key": key,
                "original_sha256": hashlib.sha256(data).hexdigest(),
            }
            for role, width in (("thumbnail", 360), ("preview", 1600)):
                resized = image.copy()
                resized.thumbnail((width, width * 10), Image.Resampling.LANCZOS)
                output = BytesIO()
                resized.save(output, "WEBP", quality=90, method=4)
                payload = output.getvalue()
                target = f"{key}.{PROFILE}.{role}.webp"
                if len(payload) >= len(data) and resized.size == image.size:
                    target, payload = key, data
                else:
                    storage.save(target, payload)
                media_cache.write(target, payload)
                result[role] = {
                    "url": media_url(target),
                    "width": resized.width,
                    "height": resized.height,
                    "bytes": len(payload),
                    "sha256": hashlib.sha256(payload).hexdigest(),
                    "mime": "image/webp" if target != key else Image.MIME.get(source.format),
                }
        encoded = json.dumps(result).encode()
        storage.save(manifest_key(key), encoded)
        media_cache.write(manifest_key(key), encoded)
        return result
