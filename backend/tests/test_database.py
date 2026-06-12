"""Tests for database bootstrap helpers that do not need a live Postgres."""


def test_to_async_dsn_coerces_postgres_scheme() -> None:
    """Hosted-provider `postgres://` URLs should use the asyncpg driver."""
    from app.core.database import _to_async_dsn

    dsn = "postgres://copilot:secret@localhost:5432/copilot"

    assert _to_async_dsn(dsn) == (
        "postgresql+asyncpg://copilot:secret@localhost:5432/copilot"
    )
