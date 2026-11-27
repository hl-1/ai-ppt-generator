import asyncio
import uuid
from pathlib import PurePosixPath

from app.infrastructure.storage import get_storage


def safe_filename(name: str, kind: str) -> str:
    raw = PurePosixPath(name.replace("\\", "/")).stem
    clean = "".join(char for char in raw if char.isprintable()).strip(" .")
    return f"{clean[:185] or '文档'}.{kind}"


def file_key(user_id: uuid.UUID, file_id: uuid.UUID) -> str:
    return f"documents/{user_id}/files/{file_id}"


def preview_key(user_id: uuid.UUID, run_id: uuid.UUID, file_id: uuid.UUID, page: int) -> str:
    return f"documents/{user_id}/runs/{run_id}/{file_id}/{page}.png"


async def remove_pending(keys: list[str]) -> None:
    storage = get_storage()
    for key in keys:
        await asyncio.to_thread(storage.delete, key)
