"""Register existing files and PPT text for one owner; resume safely after interruption."""

import argparse
import asyncio
import json

from local_backend import configure


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--email", required=True)
    parser.add_argument("--batches", type=int, default=20)
    args = parser.parse_args()
    if not 1 <= args.batches <= 1000:
        parser.error("--batches must be between 1 and 1000")
    configure()
    from app.infrastructure.database import models  # noqa: F401
    from app.infrastructure.database.session import async_session_factory, engine
    from app.infrastructure.redis.queue import close_arq_pool, get_arq_pool
    from app.modules.auth.models import User
    from app.modules.knowledge.archive import (
        backfill_batch,
        drain_events,
        start_backfill,
    )
    from app.modules.knowledge.models import KnowledgeBackfill
    from app.modules.knowledge.tasks import dispatch
    from sqlalchemy import select

    try:
        async with async_session_factory() as session:
            user = await session.scalar(select(User).where(User.email == args.email))
            if not user:
                raise SystemExit("Existing account not found")
            identifier = user.id
            await start_backfill(session, identifier)
        queue = await get_arq_pool()
        for _ in range(args.batches):
            await backfill_batch(user_id=identifier)
            for job_id in await drain_events(user_id=identifier):
                await dispatch(queue, "execute_knowledge_import", job_id)
            async with async_session_factory() as session:
                state = await session.scalar(
                    select(KnowledgeBackfill).where(
                        KnowledgeBackfill.user_id == identifier
                    )
                )
                if state.status == "completed":
                    break
        print(
            json.dumps(
                {
                    "status": state.status,
                    "scanned": state.counts,
                    "indexing": "Background worker continues pending archive and parsing jobs",
                },
                ensure_ascii=False,
            )
        )
    finally:
        await close_arq_pool()
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
