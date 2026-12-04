"""``/health`` says whether each configured model is pulled (#207).

The first-run guide shows four readiness rows: database, Ollama, the
embedding model and the chat model. The first two were already in
``/health``; these tests pin the one additive field that gives the other
two: ``models``, read from Ollama's ``/api/tags``. ``present`` is ``None``
when Ollama cannot be asked, so the UI can say "waiting for Ollama"
instead of "not pulled". ``httpx.MockTransport`` plays Ollama.
"""

import httpx
import pytest
from fastapi.testclient import TestClient

TAGS = {
    "models": [
        {"name": "nomic-embed-text:latest", "model": "nomic-embed-text:latest"},
        {"name": "llama3:8b", "model": "llama3:8b"},
    ]
}


def _fake_ollama(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


@pytest.fixture
def model_names(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin the configured names so the tests do not depend on the env file."""
    from app.api import health as health_api

    monkeypatch.setattr(health_api.settings, "embed_model", "nomic-embed-text")
    monkeypatch.setattr(health_api.settings, "llm_model", "qwen3:14b")


@pytest.mark.usefixtures("model_names")
async def test_model_statuses_mark_pulled_and_missing_models() -> None:
    """An untagged name matches ``:latest``; a tagged name must match exactly."""
    from app.api.health import _model_statuses

    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        return httpx.Response(200, json=TAGS)

    async with _fake_ollama(handler) as client:
        statuses = await _model_statuses(client)

    assert seen == ["/api/tags"]
    assert [s.model_dump() for s in statuses] == [
        {"role": "embedding", "name": "nomic-embed-text", "present": True},
        {"role": "chat", "name": "qwen3:14b", "present": False},
    ]


@pytest.mark.usefixtures("model_names")
@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(500),
        httpx.Response(200, text="not json"),
        httpx.Response(200, json={"models": "nope"}),
    ],
)
async def test_model_statuses_unknown_on_bad_answers(response) -> None:
    """Anything but a model list means "could not check", never "missing"."""
    from app.api.health import _model_statuses

    async with _fake_ollama(lambda req: response) as client:
        statuses = await _model_statuses(client)

    assert [s.present for s in statuses] == [None, None]


@pytest.mark.usefixtures("model_names")
async def test_model_statuses_unknown_when_ollama_unreachable() -> None:
    from app.api.health import _model_statuses

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    async with _fake_ollama(refuse) as client:
        statuses = await _model_statuses(client)

    assert [(s.role, s.present) for s in statuses] == [
        ("embedding", None),
        ("chat", None),
    ]


def test_health_endpoint_includes_models(monkeypatch: pytest.MonkeyPatch) -> None:
    import app.api.health as health_api
    from app.main import app
    from app.models.schemas import ModelStatus

    async def fake_models(client: httpx.AsyncClient) -> list[ModelStatus]:
        return [
            ModelStatus(role="embedding", name="nomic-embed-text", present=True),
            ModelStatus(role="chat", name="qwen3:14b", present=False),
        ]

    monkeypatch.setattr(health_api, "_model_statuses", fake_models)
    body = TestClient(app).get("/health").json()

    assert body["models"] == [
        {"role": "embedding", "name": "nomic-embed-text", "present": True},
        {"role": "chat", "name": "qwen3:14b", "present": False},
    ]
