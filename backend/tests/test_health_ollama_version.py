"""``/health`` reports the Ollama server version (#22).

Uses ``httpx.MockTransport`` as a fake Ollama so these tests never need a
real server, and so the "down" / "garbage" paths are deterministic.
"""

import httpx
import pytest
from fastapi.testclient import TestClient


def _fake_ollama(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_ollama_version_parsed_from_api_version() -> None:
    from app.api.health import _ollama_version

    async with _fake_ollama(
        lambda req: httpx.Response(200, json={"version": "0.23.2"})
    ) as client:
        assert await _ollama_version(client) == "0.23.2"


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(500),
        httpx.Response(200, json={"unexpected": True}),
        httpx.Response(200, text="not json"),
    ],
)
async def test_ollama_version_is_none_on_bad_responses(response) -> None:
    from app.api.health import _ollama_version

    async with _fake_ollama(lambda req: response) as client:
        assert await _ollama_version(client) is None


async def test_ollama_version_is_none_when_unreachable() -> None:
    from app.api.health import _ollama_version

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    async with _fake_ollama(refuse) as client:
        assert await _ollama_version(client) is None


def test_health_endpoint_includes_ollama_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.api.health as health_api
    from app.main import app

    async def fake_version(client: httpx.AsyncClient) -> str:
        return "0.23.2"

    monkeypatch.setattr(health_api, "_ollama_version", fake_version)
    body = TestClient(app).get("/health").json()

    assert body["ollama_version"] == "0.23.2"
