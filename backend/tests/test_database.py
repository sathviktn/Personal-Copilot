"""Tests for database bootstrap helpers that do not need a live Postgres."""

import inspect


def test_to_async_dsn_coerces_postgres_scheme() -> None:
    """Hosted-provider `postgres://` URLs should use the asyncpg driver."""
    from app.core.database import _to_async_dsn

    dsn = "postgres://copilot:secret@localhost:5432/copilot"

    assert _to_async_dsn(dsn) == (
        "postgresql+asyncpg://copilot:secret@localhost:5432/copilot"
    )


def test_engine_uses_sqlalchemy_two_defaults() -> None:
    """SQLAlchemy 2.0 no longer needs the deprecated `future=True` opt-in."""
    import app.core.database as database

    source = inspect.getsource(database)

    assert "future=True" not in source
