"""``/health`` reports the configured chat model and context size (#206).

The hardware tiers let a user pick a smaller model than the default; the
UI (and anyone debugging a slow answer) needs to see which one the backend
actually loaded. The values come straight from ``Settings``, so the test
overrides them and checks they are echoed back unchanged.
"""

import httpx
import pytest
from fastapi.testclient import TestClient


def test_health_reports_configured_model_and_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.api.health as health_api
    from app.main import app

    async def no_ollama(client: httpx.AsyncClient) -> tuple[bool, None]:
        return False, None

    monkeypatch.setattr(health_api, "_probe_ollama", no_ollama)
    monkeypatch.setattr(health_api.settings, "llm_model", "qwen3:8b")
    monkeypatch.setattr(health_api.settings, "llm_num_ctx", 4096)

    body = TestClient(app).get("/health").json()

    assert body["llm_model"] == "qwen3:8b"
    assert body["llm_num_ctx"] == 4096
