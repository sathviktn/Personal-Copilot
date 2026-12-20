"""``/health`` reports the chat model's provider (ADR-011 step a, #308).

The new ``chat`` object says which kind of server answers (``ollama`` or
``openai_compatible``), whether its address is on this machine, the model
name and whether the server has it (``None`` when it could not be asked).
Never the address of a local server, never a key. Ollama stays required for
embeddings, so with another provider ``models`` keeps only the embedding row.
"""

import httpx
import pytest
from fastapi.testclient import TestClient

from app.api import health as health_api
from app.services import chat_provider
from app.services.chat_provider import OpenAICompatibleProvider

TAGS = {"models": [{"name": "nomic-embed-text:latest"}, {"name": "qwen3.5:9b"}]}
BASE = "http://127.0.0.1:1234/v1"


@pytest.fixture(autouse=True)
def model_names(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(health_api.settings, "embed_model", "nomic-embed-text")
    monkeypatch.setattr(health_api.settings, "llm_model", "qwen3.5:9b")


def _ollama(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def _openai_style(monkeypatch: pytest.MonkeyPatch, handler) -> None:
    """Make the active provider an OpenAI-style server played by ``handler``."""
    monkeypatch.setattr(health_api.settings, "llm_provider", "openai_compatible")
    monkeypatch.setattr(health_api.settings, "llm_base_url", BASE)
    provider = OpenAICompatibleProvider(
        base_url=BASE, model="qwen3.5:9b", transport=httpx.MockTransport(handler)
    )
    monkeypatch.setattr(chat_provider, "active_provider", lambda: provider)
    monkeypatch.setattr(health_api, "active_provider", lambda: provider)


async def test_ollama_chat_object_follows_the_pulled_list() -> None:
    async with _ollama(lambda _r: httpx.Response(200, json=TAGS)) as client:
        models, chat = await health_api._model_report(client)

    assert [m.role for m in models] == ["embedding", "chat"]
    assert chat.model_dump() == {
        "provider": "ollama",
        "is_local": True,
        "host": None,
        "model": "qwen3.5:9b",
        "model_present": True,
    }


async def test_ollama_chat_object_unknown_while_ollama_is_down() -> None:
    async with _ollama(lambda _r: httpx.Response(500)) as client:
        _, chat = await health_api._model_report(client)

    assert chat.model_present is None


@pytest.mark.parametrize(
    ("listed", "present"),
    [
        (httpx.Response(200, json={"data": [{"id": "qwen3.5:9b"}]}), True),
        (httpx.Response(200, json={"data": [{"id": "other"}]}), False),
        (httpx.Response(404), None),
    ],
)
async def test_openai_style_chat_object(
    monkeypatch: pytest.MonkeyPatch, listed: httpx.Response, present: bool | None
) -> None:
    _openai_style(monkeypatch, lambda _r: listed)

    async with _ollama(lambda _r: httpx.Response(200, json=TAGS)) as client:
        models, chat = await health_api._model_report(client)

    assert [m.role for m in models] == ["embedding"]  # Ollama serves embeddings only
    assert chat.model_dump() == {
        "provider": "openai_compatible",
        "is_local": True,
        "host": None,  # named for a cloud provider only (step c)
        "model": "qwen3.5:9b",
        "model_present": present,
    }


def test_health_body_carries_the_chat_object_and_no_address(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.main import app

    _openai_style(monkeypatch, lambda _r: httpx.Response(404))

    body = TestClient(app).get("/health").json()

    assert body["chat"]["provider"] == "openai_compatible"
    assert "127.0.0.1:1234" not in str(body)
