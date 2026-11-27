"""Run backend tests in a fresh database and Redis namespace, then clean only those."""

import asyncio
import os
import sys
import uuid

from local_backend import ROOT, configure


async def main():
    import asyncpg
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
            "DATABASE_URL": url.set(database=database).render_as_string(hide_password=False),
            "REDIS_PREFIX": prefix,
            "AGENT_RUNS_ENABLED": "false",
            "MULTI_AGENT_ENABLED": "false",
            "LOCAL_FILES_ROOT": "",
            "LOCAL_FILES_OWNER": "",
            "LOCAL_FILES_BACKUP_ROOT": "",
        }
        python = str(
            ROOT / "backend/.venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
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
        keys = [key async for key in redis.scan_iter(match=prefix + "*")]
        if keys:
            await redis.delete(*keys)
        await redis.aclose()
        await admin.execute(f'DROP DATABASE IF EXISTS "{database}" WITH (FORCE)')
        await admin.close()
        print(f"Cleaned test database {database} and Redis namespace {prefix}")


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
