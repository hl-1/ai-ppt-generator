"""Simulate an isolated worker interrupted after the local filesystem commit."""

import asyncio
from pathlib import Path

from app.modules.documents.local_files import LocalFiles


async def apply_then_wait(context, root, action, marker):
    LocalFiles(Path(root)).apply(action)
    Path(marker).write_text("filesystem committed")
    await asyncio.sleep(60)
