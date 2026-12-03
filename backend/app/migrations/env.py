"""Alembic environment: how migrations reach the database (ADR-008).

Two entry paths share this file:

* **App startup / tests** — :func:`app.core.database.run_migrations` opens
  an async connection itself, takes a Postgres advisory lock, and hands
  the *sync view* of that connection in via ``config.attributes
  ["connection"]``. We reuse it so the lock and the migration share one
  transaction (two processes booting at once can't both run DDL).
* **CLI** (``uv run alembic upgrade head`` / ``revision --autogenerate``
  from ``backend/``) — no connection is passed, so we build a short-lived
  async engine from ``settings.postgres_dsn`` (same DSN coercion as the
  app) and run the migrations through ``run_sync``.

``target_metadata`` is the app's ``Base.metadata`` with every model
imported, so ``--autogenerate`` diffs against the real ORM.
"""

import asyncio

from alembic import context
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from app import models  # noqa: F401  (side-effect: register models on Base)
from app.core.config import settings
from app.core.database import Base, _to_async_dsn

config = context.config
target_metadata = Base.metadata


def _configure_and_run(connection: Connection) -> None:
    """Run pending migrations on an already-open sync connection."""
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        # Catch VARCHAR(32)→VARCHAR(64)-style changes in autogenerate.
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


async def _run_with_own_engine() -> None:
    """CLI path: open a throwaway async engine and migrate through it."""
    engine = create_async_engine(
        _to_async_dsn(settings.postgres_dsn), poolclass=NullPool
    )
    try:
        async with engine.begin() as conn:
            await conn.run_sync(_configure_and_run)
    finally:
        await engine.dispose()


def run_migrations_offline() -> None:
    """``alembic upgrade head --sql``: emit SQL without a live database."""
    context.configure(
        url=_to_async_dsn(settings.postgres_dsn),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Migrate a live database, reusing the caller's connection if given."""
    connection = config.attributes.get("connection")
    if connection is not None:
        _configure_and_run(connection)
    else:
        asyncio.run(_run_with_own_engine())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
