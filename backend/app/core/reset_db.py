"""Local development database reset helper.

Phase 2 changes the chunk schema while the project is still local-first
and pre-production. Instead of introducing Alembic before the schema
settles, this module provides an explicit reset command for local dev:

    uv run python -m app.core.reset_db
"""

import asyncio

from app.core.database import Base, engine, init_db


async def reset_db() -> None:
    """Drop all app tables and recreate the current schema."""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await init_db()


def main() -> None:
    """CLI entrypoint for `python -m app.core.reset_db`."""
    asyncio.run(reset_db())


if __name__ == "__main__":
    main()
