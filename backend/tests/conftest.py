"""Shared pytest fixtures for the Personal Copilot backend test suite.

Both gating fixtures (`require_ollama`, `require_db`) are session-scoped
and probe lazily — the check runs only when a test actually requests the
fixture, not at conftest-import time. This prevents a transient probe
failure during pytest startup from permanently skipping the suite.
"""

import httpx
import pytest


@pytest.fixture(scope="session")
def require_ollama() -> None:
    """Skip the requesting test if Ollama isn't reachable."""
    try:
        resp = httpx.get("http://127.0.0.1:11434", timeout=2)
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
        from app.core.config import settings
    except ImportError as exc:
        pytest.skip(f"PostgreSQL not available: cannot import settings ({exc})")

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
