"""Private subprocess entry point. No credentials or task payloads appear in argv."""

import asyncio
import importlib
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

from arq import Retry


def parent_watchdog():
    # The supervisor keeps stdin open. Its death closes the pipe, including SIGKILL.
    while os.read(sys.stdin.fileno(), 1024):
        pass
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(os.getpid()), "/T", "/F"],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    else:
        # The cleaner must be outside the target group before freezing that group.
        subprocess.Popen(
            [sys.executable, "-m", "app.worker.processes", str(os.getpid())],
            start_new_session=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )


async def execute(payload):
    # A fresh interpreter does not inherit the parent Worker's ORM registry.
    from app.core.config import get_settings
    from app.core.model_selection import model_selection_scope
    from app.infrastructure.database import models  # noqa: F401
    from app.infrastructure.database.session import engine
    from app.infrastructure.redis.client import close_redis
    from app.infrastructure.redis.queue import close_arq_pool, get_arq_pool
    from app.worker.context import shutdown, startup
    from app.worker.isolation import stop_key

    queue = await get_arq_pool()
    context = {**payload["context"], "redis": queue}
    try:
        if await queue.exists(stop_key(payload["scope"])):
            return {"value": None}
        with model_selection_scope(get_settings()):
            await startup(context)
            module, name = payload["function"].split(":", 1)
            function = getattr(importlib.import_module(module), name)
            value = await function(context, *payload["args"], **payload["kwargs"])
        return {"value": value}
    except Retry as retry:
        return {"retry_ms": retry.defer_score}
    except Exception as error:
        # Provider errors may include credentials or request bodies. Return only the class.
        return {"error": type(error).__name__}
    finally:
        await shutdown(context)
        await close_arq_pool()
        await close_redis()
        await engine.dispose()


def main():
    payload = json.loads(sys.stdin.buffer.readline())
    threading.Thread(target=parent_watchdog, daemon=True).start()
    result = asyncio.run(execute(payload))
    Path(sys.argv[1]).write_text(json.dumps(result))


if __name__ == "__main__":
    main()
