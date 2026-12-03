"""Tests for database bootstrap helpers that do not need a live Postgres."""

import inspect


class FakeConnection:
    """Connection stand-in that records init_db operations."""

    def __init__(self) -> None:
        self.executed = []
        self.synced = []

    async def execute(self, stmt, params=None) -> None:
        del params
        self.executed.append(str(stmt))

    async def run_sync(self, func) -> None:
        self.synced.append(func)


class FakeEngineBegin:
    """Async context manager returned by fake engine.begin()."""

    def __init__(self, conn: FakeConnection) -> None:
        self.conn = conn

    async def __aenter__(self) -> FakeConnection:
        return self.conn

    async def __aexit__(self, exc_type, exc, tb) -> None:
        return None


class FakeEngine:
    """Engine stand-in for init_db tests."""

    def __init__(self) -> None:
        self.conn = FakeConnection()

    def begin(self) -> FakeEngineBegin:
        return FakeEngineBegin(self.conn)


def test_to_async_dsn_coerces_postgres_scheme() -> None:
    """Hosted-provider `postgres://` URLs should use the asyncpg driver."""
    from app.core.database import _to_async_dsn

    dsn = "postgres://copilot:secret@localhost:5432/copilot"

    assert _to_async_dsn(dsn) == (
        "postgresql+asyncpg://copilot:secret@localhost:5432/copilot"
    )


def test_to_async_dsn_leaves_qualified_and_unknown_schemes_unchanged() -> None:
    """Driver-qualified or non-Postgres DSNs should pass through unchanged."""
    from app.core.database import _to_async_dsn

    assert _to_async_dsn("postgresql+asyncpg://u:p@host/db") == (
        "postgresql+asyncpg://u:p@host/db"
    )
    assert _to_async_dsn("sqlite:///local.db") == "sqlite:///local.db"


def test_engine_uses_sqlalchemy_two_defaults() -> None:
    """SQLAlchemy 2.0 no longer needs the deprecated `future=True` opt-in."""
    import app.core.database as database

    source = inspect.getsource(database)

    assert "future=True" not in source


def test_null_pool_is_only_selected_for_test_environment() -> None:
    """Production engines should use SQLAlchemy's default connection pool."""
    from sqlalchemy.pool import NullPool

    from app.core.database import _engine_kwargs_for_environment

    assert _engine_kwargs_for_environment({}) == {}
    assert _engine_kwargs_for_environment(
        {"TEST_DATABASE_URL": "postgresql://test"}
    ) == {"poolclass": NullPool}


async def test_init_db_runs_alembic_upgrade_under_advisory_lock(
    monkeypatch,
) -> None:
    """init_db takes the migration lock, then runs ``upgrade head`` (#29)."""
    import app.core.database as database

    fake_engine = FakeEngine()
    monkeypatch.setattr(database, "engine", fake_engine)

    await database.init_db()

    assert any("pg_advisory_xact_lock" in s for s in fake_engine.conn.executed)
    # No more create_all / ad-hoc ALTERs: Alembic owns the schema.
    assert not any("ALTER TABLE" in s for s in fake_engine.conn.executed)
    assert fake_engine.conn.synced == [database._upgrade_to_head]


def test_upgrade_to_head_passes_connection_to_alembic(monkeypatch) -> None:
    """The caller's connection is handed to env.py, then upgraded to head."""
    import app.core.database as database

    calls = []
    monkeypatch.setattr(
        database.command,
        "upgrade",
        lambda cfg, rev: calls.append((cfg.attributes["connection"], rev)),
    )
    sentinel = object()

    database._upgrade_to_head(sentinel)  # type: ignore[arg-type]

    assert calls == [(sentinel, "head")]


def test_alembic_config_points_at_packaged_migrations() -> None:
    """Migrations ship inside ``app/`` so the Docker image (COPY app) has them."""
    from pathlib import Path

    from app.core.database import alembic_config

    location = Path(alembic_config().get_main_option("script_location") or "")
    assert location.parts[-2:] == ("app", "migrations")
    assert (location / "env.py").is_file()


async def test_reset_db_drops_and_recreates_schema(monkeypatch) -> None:
    """reset_db drops app tables AND alembic_version, then re-migrates.

    Dropping ``alembic_version`` is load-bearing: otherwise Alembic would
    think the empty DB is already at head and create nothing.
    """
    import app.core.reset_db as reset_module

    events: list[str] = []

    class ResetConnection:
        async def __aenter__(self):
            events.append("begin")
            return self

        async def __aexit__(self, exc_type, exc, tb) -> None:
            events.append("end")

        async def run_sync(self, func) -> None:
            del func
            events.append("drop_all")

        async def execute(self, stmt) -> None:
            events.append(str(stmt))

    class ResetEngine:
        def begin(self) -> ResetConnection:
            return ResetConnection()

    async def fake_init_db() -> None:
        events.append("init_db")

    monkeypatch.setattr(reset_module, "engine", ResetEngine())
    monkeypatch.setattr(reset_module, "init_db", fake_init_db)

    await reset_module.reset_db()

    assert events == [
        "begin",
        "drop_all",
        "DROP TABLE IF EXISTS alembic_version",
        "end",
        "init_db",
    ]


async def test_get_db_yields_session(monkeypatch) -> None:
    """get_db should yield the request-scoped async session."""
    import app.core.database as database

    fake_session = FakeConnection()
    monkeypatch.setattr(
        database,
        "AsyncSessionLocal",
        lambda: FakeEngineBegin(fake_session),
    )

    yielded = []
    async for session in database.get_db():
        yielded.append(session)

    assert yielded == [fake_session]


def test_bare_postgresql_dsn_is_pinned_to_asyncpg() -> None:
    """SQLAlchemy 2.1 made bare ``postgresql://`` mean psycopg 3 (#19).

    Our settings use bare DSNs, so the rewrite is load-bearing: without it
    2.1 would silently pick a driver this project doesn't install.
    """
    from app.core.database import _to_async_dsn

    assert _to_async_dsn("postgresql://u:p@localhost:5432/db") == (
        "postgresql+asyncpg://u:p@localhost:5432/db"
    )


def test_engine_uses_asyncpg_driver() -> None:
    """The process-wide engine resolves to the asyncpg dialect driver."""
    from app.core import database

    assert database.engine.dialect.driver == "asyncpg"
