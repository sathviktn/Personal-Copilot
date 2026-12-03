"""Local development database reset helper (``make reset-db``).

Schema evolution goes through Alembic migrations (ADR-008), so this is
no longer needed after a schema change — ``init_db`` upgrades in place.
It remains the explicit "start over" button: wipe every app table and
re-run the migrations from scratch.

    uv run python -m app.core.reset_db
"""

import asyncio

from sqlalchemy import text

from app import models  # noqa: F401  (side-effect: register models for drop_all)
from app.core.database import Base, engine, init_db


async def reset_db() -> None:
    """Drop all app tables plus Alembic's version row, then re-migrate.

    ``alembic_version`` must go too: if it survived, Alembic would believe
    the now-empty database is already at head and recreate nothing.
    """
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.execute(text("DROP TABLE IF EXISTS alembic_version"))
    await init_db()


def main() -> None:
    """CLI entrypoint for `python -m app.core.reset_db`."""
    asyncio.run(reset_db())


if __name__ == "__main__":
    main()
