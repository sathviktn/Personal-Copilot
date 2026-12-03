"""Async SQLAlchemy engine, session factory, and DB bootstrap helpers.

This is the single point of contact between the app and Postgres. Anything
that talks to the database imports either :data:`AsyncSessionLocal` (for
direct ``async with`` usage) or :func:`get_db` (the FastAPI dependency
form). The engine itself is module-global and lives for the lifetime of
the process.

Two non-obvious decisions are recorded in this file:

* The DSN coming from ``settings.postgres_dsn`` is the human-friendly
  ``postgresql://...`` or provider-style ``postgres://...`` form.
  SQLAlchemy 2.0's async engine refuses
  anything that doesn't carry an explicit async driver in the scheme, so
  :func:`_to_async_dsn` rewrites it to ``postgresql+asyncpg://...``
  *at engine-construction time*. That keeps ``settings.postgres_dsn``
  driver-agnostic for everywhere else (e.g. ``psql $DATABASE_URL``).
* Tests use :class:`NullPool`; production does not. See ADR-002 for the
  test rationale: FastAPI's TestClient runs ASGI handlers inside anyio's
  portal, which is a different concurrency boundary from pytest's own
  event loop, and pooled asyncpg reuse across those boundaries raises
  ``cannot perform operation: another operation is in progress``.

Schema changes go through Alembic (ADR-008): :func:`init_db` runs
``upgrade head`` from ``app/migrations``. There is no ``create_all`` and
no hand-written ``ALTER`` here any more.
"""

import os
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Any, Mapping

from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.pool import NullPool

from app.core.config import settings


def _to_async_dsn(dsn: str) -> str:
    """Coerce vanilla Postgres DSNs to the asyncpg driver form.

    Args:
        dsn: A Postgres DSN, with or without an explicit ``+driver`` suffix.

    Returns:
        The same DSN but rewritten to ``postgresql+asyncpg://...`` if it
        wasn't already driver-qualified. Other DSNs (including non-Postgres
        ones, should they ever appear) are returned unchanged so the caller
        can still raise a sensible error downstream.
    """
    # Already driver-qualified (e.g. someone passed postgresql+asyncpg://
    # or postgresql+psycopg://) — trust the caller.
    if dsn.startswith("postgresql+"):
        return dsn
    # Plain postgresql:// — rewrite. Slice past the original scheme to
    # preserve user:pass@host:port/db plus query string untouched.
    if dsn.startswith("postgresql://"):
        return "postgresql+asyncpg://" + dsn[len("postgresql://") :]
    # Many hosted providers still emit the older postgres:// alias.
    if dsn.startswith("postgres://"):
        return "postgresql+asyncpg://" + dsn[len("postgres://") :]
    # Some other dialect entirely. Pass through; SQLAlchemy will complain
    # with a more useful error than we could synthesise here.
    return dsn


def _engine_kwargs_for_environment(environ: Mapping[str, str]) -> dict[str, Any]:
    """Return SQLAlchemy engine kwargs for the current runtime environment."""
    if environ.get("TEST_DATABASE_URL"):
        # TestClient/pytest can cross async event-loop boundaries; NullPool
        # prevents a pooled asyncpg connection from being reused there.
        return {"poolclass": NullPool}
    return {}


# Module-global async engine. Tests disable pooling to avoid cross-context
# asyncpg reuse; normal app runs keep SQLAlchemy's default async pool.
engine = create_async_engine(
    _to_async_dsn(settings.postgres_dsn),
    **_engine_kwargs_for_environment(os.environ),
)

# Session factory. ``expire_on_commit=False`` keeps ORM attributes
# accessible after commit, which we rely on when returning ORM objects
# from background tasks (FastAPI sees them after the session has closed).
AsyncSessionLocal = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


class Base(DeclarativeBase):
    """Shared declarative base for all ORM models.

    Subclassing :class:`DeclarativeBase` (the SQLAlchemy 2.0 typed style)
    registers every model on ``Base.metadata``, which is what
    Alembic autogenerate diffs migrations against. Models live in
    ``app/models/`` and the package's ``__init__`` re-exports them so a
    single import triggers registration.
    """


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """FastAPI dependency: yield a fresh ``AsyncSession`` per request.

    The session is closed automatically when the request finishes, which
    in turn closes the underlying asyncpg connection (because of NullPool).
    """
    async with AsyncSessionLocal() as session:
        yield session


# Arbitrary constant key for ``pg_advisory_xact_lock``: serialises
# concurrent migrators (two uvicorn workers, app + ingest script) so only
# one runs DDL; the others wait, then find the DB already at head.
_MIGRATION_LOCK_KEY = 7_202_029

# ``app/migrations`` lives inside the package (not ``backend/migrations``)
# because the Docker image only copies ``app/`` (see backend/Dockerfile).
_MIGRATIONS_DIR = Path(__file__).resolve().parents[1] / "migrations"


def alembic_config() -> Config:
    """Build the Alembic config the app uses, independent of ``alembic.ini``.

    ``alembic.ini`` exists for the CLI; at runtime the working directory is
    not guaranteed to be ``backend/`` (Docker, tests, scripts), so the
    script location is resolved from this file's path instead.
    """
    cfg = Config()
    cfg.set_main_option("script_location", str(_MIGRATIONS_DIR))
    return cfg


def _upgrade_to_head(sync_conn: Connection) -> None:
    """Run ``alembic upgrade head`` on an open sync connection."""
    cfg = alembic_config()
    # env.py picks this up and reuses it instead of opening its own engine.
    cfg.attributes["connection"] = sync_conn
    command.upgrade(cfg, "head")


async def run_migrations(target: AsyncEngine) -> None:
    """Upgrade the database behind ``target`` to the latest revision.

    The advisory lock and the migrations share one transaction, so the
    lock is released exactly when the DDL commits (or rolls back).

    Args:
        target: The async engine whose database should be migrated.
    """
    async with target.begin() as conn:
        await conn.execute(
            text("SELECT pg_advisory_xact_lock(:key)"),
            {"key": _MIGRATION_LOCK_KEY},
        )
        # Alembic's API is sync; ``run_sync`` gives it a sync Connection
        # view of this async connection (ADR-008).
        await conn.run_sync(_upgrade_to_head)


async def init_db() -> None:
    """Bring the app database to the current schema (``alembic upgrade head``).

    Called from the FastAPI lifespan on startup, by ingestion entry points
    that may run outside the app, and by the test fixtures — so CI runs
    the real migrations on every test session. Safe to call repeatedly:
    at head it is a version check and nothing else. Pre-Alembic dev
    databases are adopted in place by the idempotent baseline revision.
    """
    await run_migrations(engine)
