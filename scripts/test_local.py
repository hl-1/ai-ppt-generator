"""Run backend tests in a fresh database and Redis namespace, then clean only those."""

import asyncio
import os
import sys
import uuid

from local_backend import ROOT, configure


async def clean_search(suffix):
    import httpx
    from app.core.config import get_settings

    settings = get_settings()
    headers = {}
    if settings.knowledge_es_api_key.get_secret_value():
        headers["Authorization"] = (
            "ApiKey " + settings.knowledge_es_api_key.get_secret_value()
        )
    auth = (
        (
            settings.knowledge_es_username,
            settings.knowledge_es_password.get_secret_value(),
        )
        if settings.knowledge_es_username and not headers
        else None
    )
    async with httpx.AsyncClient(
        base_url=os.environ["KNOWLEDGE_ES_URL"],
        headers=headers,
        auth=auth,
        timeout=10,
        trust_env=False,
    ) as client:
        response = await client.get(
            f"/_cat/indices/aippt_knowledge_test_{suffix}_*",
            params={"format": "json", "h": "index"},
        )
        response.raise_for_status()
        for row in response.json():
            if not row["index"].startswith(f"aippt_knowledge_test_{suffix}_"):
                raise RuntimeError("Refusing to clean an unowned ES index")
            result = await client.delete("/" + row["index"])
            result.raise_for_status()
    print(f"Cleaned ES namespace aippt_knowledge_test_{suffix}_*")


async def main():
    import asyncpg
    import httpx
    from dotenv import dotenv_values
    from redis.asyncio import Redis
    from sqlalchemy.engine import make_url

    configure()
    env_file = ROOT / "backend/.env.ai.ppt.generator.local"
    if not env_file.is_file():
        env_file = ROOT / "backend/.env"
    values = dotenv_values(env_file)
    url = make_url(
        os.environ.get("DATABASE_URL")
        or values.get("DATABASE_URL")
        or "postgresql+asyncpg://aippt:aippt@127.0.0.1:39432/aippt"
    )
    if url.host not in {"localhost", "127.0.0.1"}:
        raise RuntimeError("Local tests require a local PostgreSQL host")
    suffix = uuid.uuid4().hex[:16]
    database = f"aippt_test_{suffix}"
    prefix = f"aippt:test:{suffix}:"
    admin = await asyncpg.connect(
        url.set(drivername="postgresql").render_as_string(hide_password=False)
    )
    redis = Redis.from_url(os.environ["REDIS_URL"])
    try:
        await admin.execute(f'CREATE DATABASE "{database}"')
        env = {
            **os.environ,
            "DATABASE_URL": url.set(database=database).render_as_string(
                hide_password=False
            ),
            "REDIS_PREFIX": prefix,
            "AGENT_RUNS_ENABLED": "false",
            "MULTI_AGENT_ENABLED": "false",
            "LOCAL_FILES_ROOT": "",
            "LOCAL_FILES_OWNER": "",
            "LOCAL_FILES_BACKUP_ROOT": "",
            "KNOWLEDGE_ES_URL": os.environ.get("KNOWLEDGE_ES_URL", "")
            if os.environ.get("KNOWLEDGE_ES_LIVE_TEST") == "1"
            else "",
            "KNOWLEDGE_ES_INDEX_PREFIX": f"aippt_knowledge_test_{suffix}",
        }
        python = str(
            ROOT
            / "backend/.venv"
            / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        )
        migrate = await asyncio.create_subprocess_exec(
            python, str(ROOT / "scripts/local_backend.py"), "migrate", env=env
        )
        if await migrate.wait():
            return 1
        args = sys.argv[1:] or ["-q"]
        process = await asyncio.create_subprocess_exec(
            python, "-m", "pytest", *args, cwd=ROOT / "backend", env=env
        )
        return await process.wait()
    finally:
        search_error = None
        if os.environ.get("KNOWLEDGE_ES_LIVE_TEST") == "1":
            try:
                await clean_search(suffix)
            except (httpx.HTTPError, ValueError, RuntimeError) as error:
                search_error = type(error).__name__
        try:
            keys = [key async for key in redis.scan_iter(match=prefix + "*")]
            if keys:
                await redis.delete(*keys)
        finally:
            await redis.aclose()
            await admin.execute(f'DROP DATABASE IF EXISTS "{database}" WITH (FORCE)')
            await admin.close()
        print(f"Cleaned test database {database} and Redis namespace {prefix}")
        if search_error:
            raise RuntimeError(
                f"ES cleanup failed ({search_error}); namespace: aippt_knowledge_test_{suffix}_*"
            )


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
