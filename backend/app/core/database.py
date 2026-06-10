"""Async SQLAlchemy engine, session factory, and DB bootstrap helpers.

This is the single point of contact between the app and Postgres. Anything
that talks to the database imports either :data:`AsyncSessionLocal` (for
direct ``async with`` usage) or :func:`get_db` (the FastAPI dependency
form). The engine itself is module-global and lives for the lifetime of
the process.

Two non-obvious decisions are recorded in this file:

* The DSN coming from ``settings.postgres_dsn`` is the human-friendly
  ``postgresql://...`` form. SQLAlchemy 2.0's async engine refuses
  anything that doesn't carry an explicit async driver in the scheme, so
  :func:`_to_async_dsn` rewrites it to ``postgresql+asyncpg://...``
  *at engine-construction time*. That keeps ``settings.postgres_dsn``
  driver-agnostic for everywhere else (e.g. ``psql $DATABASE_URL``).
* The engine uses :class:`NullPool`. See ADR-002 for the full rationale;
  the short version is that FastAPI's TestClient runs ASGI handlers
  inside anyio's portal, which is a different concurrency boundary from
  pytest's own event loop, and any pooled asyncpg connection that
  crosses those boundaries raises
  ``cannot perform operation: another operation is in progress``.
"""

from collections.abc import AsyncGenerator

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.pool import NullPool

from app.core.config import settings


def _to_async_dsn(dsn: str) -> str:
    """Coerce a vanilla ``postgresql://...`` DSN to the asyncpg driver form.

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
    # Some other dialect entirely. Pass through; SQLAlchemy will complain
    # with a more useful error than we could synthesise here.
    return dsn


# Module-global async engine. ``poolclass=NullPool`` means every session
# opens its own asyncpg connection on enter and closes it on exit — no
# cross-context reuse. See ADR-002 for why this is mandatory and not just
# a performance preference.
engine = create_async_engine(
    _to_async_dsn(settings.postgres_dsn),
    future=True,
    poolclass=NullPool,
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
    :func:`init_db` later iterates over to create tables. Models live in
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


async def init_db() -> None:
    """Ensure pgvector is installed and create every registered table.

    Called from the FastAPI lifespan handler on startup. Safe to call
    repeatedly — both statements are idempotent.

    The local import is a *deliberate* hack: importing the models module
    has the side effect of registering ORM classes on ``Base.metadata``.
    Putting it at the top of this file would create an import cycle
    (``models/chunk.py`` imports ``Base`` from here).
    """
    # Side-effect import: registers ChunkRecord etc. on Base.metadata.
    # The noqa silences both "unused import" (it *is* used, for its side
    # effects) and the import-order linter.
    from app import models  # noqa: F401  (side-effect: register models)

    async with engine.begin() as conn:
        # ``CREATE EXTENSION IF NOT EXISTS`` is idempotent; running it on
        # every boot is cheap and avoids a separate "is this database
        # provisioned?" code path.
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        # ``run_sync`` is required because ``Base.metadata.create_all`` is a
        # sync API; SQLAlchemy gives us a sync ``Connection`` view here.
        await conn.run_sync(Base.metadata.create_all)
        # Phase 2 is still local-first/pre-production, so we avoid a full
        # Alembic migration stack. These idempotent ALTERs keep existing
        # Phase 1 dev databases usable after pulling the branch.
        await conn.execute(
            text(
                "ALTER TABLE chunks "
                "ADD COLUMN IF NOT EXISTS namespace VARCHAR(32) NOT NULL "
                "DEFAULT 'raw'"
            )
        )
        await conn.execute(
            text(
                "ALTER TABLE chunks "
                "ADD COLUMN IF NOT EXISTS file_hash VARCHAR(64) NOT NULL "
                "DEFAULT ''"
            )
        )
