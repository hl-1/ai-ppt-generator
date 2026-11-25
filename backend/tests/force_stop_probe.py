"""Local-only simulated model traffic and descendants for process termination tests."""

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import httpx
from arq import Retry


async def probe(context, marker, url):
    child = subprocess.Popen(
        [sys.executable, "-m", __name__, url], start_new_session=os.name != "nt"
    )
    Path(marker).write_text(json.dumps([os.getpid(), child.pid]))
    async with httpx.AsyncClient(trust_env=False, timeout=None) as client:
        # This request intentionally never returns. Its peer must observe disconnection.
        await client.get(url + "/hold")


async def retry_probe(context):
    if context["job_try"] == 1:
        raise Retry(defer=0.125)
    return "completed"


async def generate_deck(context, project_id, marker, url):
    await probe(context, marker, url)


async def child_traffic(url):
    async with httpx.AsyncClient(trust_env=False) as client:
        while True:
            await client.get(url + "/tick")
            await asyncio.sleep(0.01)


async def standalone_supervisor(project_id, scope, marker, url):
    from app.infrastructure.redis.queue import get_arq_pool
    from app.worker.isolation import supervise

    queue = await get_arq_pool()
    await supervise(
        queue,
        project_id,
        scope,
        "tests.force_stop_probe:probe",
        [marker, url],
        {},
        {"job_id": "crash-probe", "job_try": 1},
    )


if __name__ == "__main__":
    if sys.argv[1] == "--supervisor":
        asyncio.run(standalone_supervisor(*sys.argv[2:]))
    else:
        asyncio.run(child_traffic(sys.argv[1]))
