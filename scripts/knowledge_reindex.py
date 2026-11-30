"""Build owner-scoped ES/embedding indexes using the same durable worker tasks."""

import argparse
import asyncio
import json

from local_backend import configure


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--email", required=True)
    parser.add_argument("--batches", type=int, default=100)
    parser.add_argument("--rebuild", action="store_true")
    args = parser.parse_args()
    if not 1 <= args.batches <= 1000:
        parser.error("--batches must be between 1 and 1000")
    configure()
    from app.infrastructure.database import models  # noqa: F401
    from app.infrastructure.database.session import async_session_factory, engine
    from app.modules.auth.models import User
    from app.modules.knowledge.indexing import (
        current_profile,
        discover_indexes,
        execute_knowledge_index,
        retry_indexes,
        status,
    )
    from sqlalchemy import select

    if current_profile() is None:
        raise SystemExit("Project search is not configured")
    try:
        async with async_session_factory() as session:
            owner = await session.scalar(
                select(User.id).where(User.email == args.email)
            )
            if owner is None:
                raise SystemExit("Existing account not found")
            if args.rebuild:
                await retry_indexes(session, owner)
        for _ in range(args.batches):
            jobs = await discover_indexes(user_id=owner)
            if not jobs:
                break
            for identifier in jobs:
                await execute_knowledge_index({}, str(identifier))
            async with async_session_factory() as session:
                print(
                    json.dumps(await status(session, owner), ensure_ascii=False),
                    flush=True,
                )
        async with async_session_factory() as session:
            print(json.dumps(await status(session, owner), ensure_ascii=False))
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
