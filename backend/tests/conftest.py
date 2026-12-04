"""Shared pytest fixtures for the Personal Copilot backend test suite.

Both gating fixtures (`require_ollama`, `require_db`) are session-scoped
and probe lazily — the check runs only when a test actually requests the
fixture, not at conftest-import time. This prevents a transient probe
failure during pytest startup from permanently skipping the suite.
"""

import asyncio
import json
import os
import tempfile
from pathlib import Path
from urllib.parse import urlparse

import httpx
import pytest
from sqlalchemy import delete

TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL",
    "postgresql://copilot:copilot@localhost:5432/copilot_test",
)

# Tests must not read/write the dev corpus. Set this before any app module
# imports `settings`, because Pydantic gives environment variables precedence
# over the repo-root `.env` file.
os.environ["TEST_DATABASE_URL"] = TEST_DATABASE_URL
os.environ["DATABASE_URL"] = TEST_DATABASE_URL

# Ingest allowlist (#25): pytest's ``tmp_path`` lives under the system temp
# dir, which is outside the default roots (DOCS_FOLDER + $HOME) on both
# macOS (/private/var/folders) and CI (/tmp). Allow it — plus literal /tmp,
# which some tests hard-code and which differs from gettempdir() on macOS —
# for the suite; the allowlist's own tests monkeypatch a narrower list.
os.environ.setdefault(
    "ALLOWED_INGEST_ROOTS",
    json.dumps([tempfile.gettempdir(), "/tmp", str(Path.home()), "./workspace"]),
)

# Host validation (#99): the app answers 400 to any Host outside
# ALLOWED_HOSTS. Starlette's TestClient sends ``Host: testserver`` and a few
# tests use ``httpx`` with ``base_url="http://api"``; allow both for the
# suite on top of the shipped default, so no test hostname ever ships in
# ``config.py``. ``tests/test_request_guards.py`` checks the real default.
os.environ.setdefault(
    "ALLOWED_HOSTS",
    json.dumps(["localhost", "127.0.0.1", "[::1]", "backend", "testserver", "api"]),
)

# Local-first applies to the test suite too: DeepEval (golden-set judge)
# sends anonymous usage telemetry unless opted out, and must read this
# before it is first imported (its pytest plugin is disabled in addopts for
# the same reason). Not overridable: tests must never phone home.
os.environ["DEEPEVAL_TELEMETRY_OPT_OUT"] = "1"


def _maintenance_database_dsn(database_url: str) -> str:
    """Return a Postgres maintenance DSN without rewriting unrelated URL parts."""
    parsed = urlparse(database_url)
    scheme = parsed.scheme.split("+", maxsplit=1)[0]
    return parsed._replace(scheme=scheme, path="/postgres").geturl()


def _ensure_test_database() -> None:
    """Create the dedicated test database if the local Postgres is reachable."""
    import psycopg2
    from psycopg2 import sql

    parsed = urlparse(TEST_DATABASE_URL)
    test_db = parsed.path.lstrip("/")
    maintenance_dsn = _maintenance_database_dsn(TEST_DATABASE_URL)

    conn = psycopg2.connect(maintenance_dsn, connect_timeout=2)
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (test_db,))
            if cur.fetchone() is None:
                create_db = sql.SQL("CREATE DATABASE {}").format(
                    sql.Identifier(test_db)
                )
                cur.execute(create_db)
    finally:
        conn.close()


@pytest.fixture(scope="session")
def require_ollama() -> None:
    """Skip the requesting test if Ollama isn't reachable."""
    from app.core.config import settings

    try:
        resp = httpx.get(settings.ollama_base_url, timeout=2)
    except Exception as exc:
        pytest.skip(f"Ollama not running: {exc}")
    if resp.status_code >= 500:
        pytest.skip(f"Ollama not running — HTTP {resp.status_code}")


@pytest.fixture(scope="session")
def require_db() -> None:
    """Skip the requesting test if PostgreSQL isn't reachable."""
    try:
        import psycopg2
    except ImportError as exc:
        pytest.skip(f"PostgreSQL not available: psycopg2 import failed ({exc})")

    try:
        _ensure_test_database()
    except Exception as exc:
        pytest.skip(f"PostgreSQL not available: cannot create test DB ({exc})")

    try:
        from app.core.config import settings
        from app.core.database import init_db
    except ImportError as exc:
        pytest.skip(f"PostgreSQL not available: cannot import settings ({exc})")

    try:
        asyncio.run(init_db())
    except Exception as exc:
        pytest.skip(f"PostgreSQL not available: cannot initialise schema ({exc})")

    try:
        conn = psycopg2.connect(settings.postgres_dsn, connect_timeout=2)
    except Exception as exc:
        pytest.skip(f"PostgreSQL not available: {exc}")

    try:
        with conn.cursor() as cur:
            cur.execute("SELECT 1")
    except Exception as exc:
        pytest.skip(f"PostgreSQL not available: {exc}")
    finally:
        conn.close()


async def reset_chunks_table() -> None:
    """Delete chunk rows in the dedicated test DB before seeding fixtures."""
    from app.core.database import AsyncSessionLocal
    from app.models.chunk import ChunkRecord

    async with AsyncSessionLocal() as session:
        async with session.begin():
            await session.execute(delete(ChunkRecord))


@pytest.fixture(autouse=True)
def _answer_tracing_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """Answer tracing (#184) is off unless a test turns it on.

    Tracing is on by default in the app, and it writes each trace from a
    background task. Most route tests drive ``/query`` through a short-lived
    ``TestClient`` loop and do not want a stray write against the test
    database; the trace tests set ``trace_retention_days`` themselves.
    """
    from app.core.config import settings

    monkeypatch.setattr(settings, "trace_retention_days", 0)
