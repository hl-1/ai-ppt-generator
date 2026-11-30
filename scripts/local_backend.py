"""Launch against the existing project PostgreSQL and shared Redis; no containers created."""

import os
import runpy
import sys
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))


def configure():
    from dotenv import dotenv_values

    if os.environ.get("APP_ENV") == "production":
        raise RuntimeError("This launcher is for local development only")
    infra = Path(os.environ.get("AIPPT_DEV_INFRA", ROOT.parent / "dev-infra"))
    shared = dotenv_values(infra / ".env")
    project = dotenv_values(infra / "projects" / "aippt.env")
    if project.get("REDIS_URL"):
        redis_url = project["REDIS_URL"]
    else:
        password = shared.get("PUFA_REDIS_PASSWORD")
        if not password:
            raise RuntimeError(
                "Shared Redis credential unavailable; configure dev-infra/projects/aippt.env"
            )
        port = shared.get("REDIS_PORT", "16379")
        redis_url = f"redis://default:{quote(password, safe='')}@127.0.0.1:{port}/15"
    os.environ.setdefault("REDIS_URL", redis_url)
    os.environ.setdefault("REDIS_PREFIX", "aippt:")
    os.environ.setdefault("APP_ENV", "development")
    if project.get("DATABASE_URL"):
        os.environ.setdefault("DATABASE_URL", project["DATABASE_URL"])
    for name, value in project.items():
        if name.startswith("KNOWLEDGE_ES_") and value is not None:
            os.environ.setdefault(name, value)


def main():
    configure()
    os.chdir(ROOT / "backend")
    mode = sys.argv[1]
    if mode == "api":
        import uvicorn

        uvicorn.run("app.main:app", host="127.0.0.1", port=39800)
    elif mode == "worker":
        from app.worker.settings import WorkerSettings
        from arq.worker import run_worker

        run_worker(WorkerSettings)
    elif mode == "migrate":
        from alembic import command
        from alembic.config import Config

        command.upgrade(Config("alembic.ini"), "head")
    elif mode == "exec":
        sys.argv = sys.argv[2:]
        if sys.argv[0] == "-m":
            module = sys.argv.pop(1)
            sys.argv.pop(0)
            sys.argv.insert(0, module)
            runpy.run_module(module, run_name="__main__", alter_sys=True)
        else:
            runpy.run_path(sys.argv[0], run_name="__main__")
    elif mode in {"check-idle", "check-infra"}:
        import asyncio

        from app.infrastructure.redis.namespace import redis_key
        from app.infrastructure.redis.queue import close_arq_pool, get_arq_pool

        async def check_idle():
            queue = await get_arq_pool()
            if mode == "check-infra":
                from app.infrastructure.database.session import engine
                from sqlalchemy import text

                async with engine.connect() as connection:
                    await connection.execute(text("SELECT 1"))
                await engine.dispose()
                await queue.ping()
                await close_arq_pool()
                print("Reusing project PostgreSQL :39432 and shared Redis :16379/15")
                return
            from arq.jobs import Job

            jobs = await queue.zrange(redis_key("arq:queue"), 0, -1)
            maintenance = {
                "cron:reconcile_agent_runs",
                "cron:reconcile_content_preparation",
                "cron:reconcile_document_runs",
                "cron:reconcile_knowledge_jobs",
            }
            pending = []
            for job_id in jobs:
                job = await Job(job_id.decode(), queue).info()
                if job is None or job.function not in maintenance:
                    pending.append(job_id)
            # ARQ keeps cron in-progress markers for 60s after completion.
            cron_prefix = tuple(
                redis_key(f"arq:in-progress:{name}:").encode() for name in maintenance
            )
            active = [
                k
                async for k in queue.scan_iter(match=redis_key("arq:in-progress:*"))
                if not k.startswith(cron_prefix)
            ]
            await close_arq_pool()
            if pending or active:
                raise RuntimeError(
                    "Project jobs are queued or running; wait for completion before restart"
                )

        asyncio.run(check_idle())
    else:
        raise SystemExit("Usage: local_backend.py api|worker|migrate|exec ...")


if __name__ == "__main__":
    main()
