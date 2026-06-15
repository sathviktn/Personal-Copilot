# ADR-002: asyncpg with NullPool, session-scoped pytest event loop
> Status: Accepted | Date: 2026-05-18

## Context
The FastAPI app is async end-to-end (`async def` routes, async lifespan, `init_db()` runs `CREATE EXTENSION`). That forces an async-capable Postgres driver, and SQLAlchemy 2.0's async engine needs one explicitly via the DSN scheme.

Two operational realities surfaced during File 14/15 implementation that this ADR records:

1. **Concurrency boundaries** — pytest-asyncio creates a fresh event loop per test by default; FastAPI's `TestClient` runs ASGI handlers inside anyio's *portal* (its own concurrency boundary). The module-level engine's pooled asyncpg connections are tied to whichever loop / portal first touched them, and explode with `cannot perform operation: another operation is in progress` the moment a second context tries to use the same physical connection.

2. **Phase 1 traffic profile** — one user, a few API calls a minute at most. The cost of opening a new asyncpg connection (~10–20 ms over a local Unix socket) is invisible at this scale.

## Decision
Three coupled choices that solve the above together:

1. **asyncpg** as the async driver (`postgresql+asyncpg://...`). Coerced inside `app.core.database._to_async_dsn` so `settings.postgres_dsn` stays the human-friendly `postgresql://...` URL everywhere else.
2. **`poolclass=NullPool`** on the `create_async_engine` call. Every `AsyncSessionLocal()` opens a fresh asyncpg connection and closes it on context exit. No cross-context pooling, no portal-crossing connections.
3. **`asyncio_default_fixture_loop_scope = "session"`** and **`asyncio_default_test_loop_scope = "session"`** in `[tool.pytest.ini_options]`. One event loop for the whole pytest session; async fixtures and tests share it. Required even with NullPool to keep `pytest_asyncio.fixture` and `async def test_*` consistent.

## Alternatives Considered

| Option | Why rejected |
|---|---|
| **psycopg3 (`psycopg[binary]`)** | Equally capable (sync + async in one driver, could drop `psycopg2-binary`). Less mature ecosystem for async-specific tuning; community examples for SQLAlchemy + Postgres still default to asyncpg. Revisitable later — DSN swap is the only code change. |
| **Keep `psycopg2-binary`, use sync SQLAlchemy** | Contradicts FastAPI's async-native design; every route handler would either block the event loop or be wrapped in `run_in_executor`. We bought async at the route layer; can't refuse it at the DB layer. |
| **Keep default `QueuePool`, use a session-scoped pool reset** | Tried implicitly — the symptom is the InterfaceError above. Doable with `engine.dispose()` between tests but adds a fixture nobody will remember to wire on new test files. NullPool is the surgically correct answer for the actual cause (connection identity across concurrency contexts), not a workaround. |
| **Per-test engine** | Solves it, but every fixture would have to take an `engine` parameter instead of importing the module-level singleton. Forces the engine into the dependency graph everywhere — high blast radius for a problem with a one-line fix. |

## Consequences

**Positive**
- Tests are reliable: `pytest -v` is currently 27/27 green and reproducible across cold and warm runs.
- The same engine works from CLI scripts, the FastAPI app, and `TestClient`-driven integration tests without per-context configuration.
- The DSN abstraction in `_to_async_dsn` lets `settings.postgres_dsn` stay driver-agnostic — handy when someone runs `psql $DATABASE_URL` from the shell.

**Negative / accepted risk**
- Under sustained concurrent load (think: bulk ingestion of thousands of files in parallel, or many simultaneous `/query` users) we'll pay the connection-setup cost on every session. Mitigations available when needed: switch to `AsyncAdaptedQueuePool` once we have a stable engine-per-context story, or front the app with PgBouncer in transaction mode.
- `greenlet>=3.5.0` is now a runtime dependency. It's a SQLAlchemy async implementation detail (not an asyncpg one), and on Python 3.11 + Apple Silicon it isn't auto-installed by the SQLAlchemy wheel.
- Hard-codes asyncpg's behaviour into our test infra. If we ever swap to psycopg3 we'll need to re-verify the portal-boundary behaviour.

## Related
- `backend/app/core/database.py` — implements the three decisions above
- `backend/pyproject.toml` — `asyncio_default_*_loop_scope` settings live in `[tool.pytest.ini_options]`
- [ADR-001: pgvector](adr-001-pgvector.md) — the upstream choice that made an async Postgres driver mandatory
