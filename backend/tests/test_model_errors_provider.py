"""``failure_message`` is provider-neutral (ADR-011 step a, #308).

Ollama keeps its ``ollama pull`` hint. The OpenAI-style adapter's typed
errors get their own sentences: a refused key, a model the server does not
have, a server that is not answering. With a non-Ollama chat model an
Ollama 404 can only be the embedding model, so only that one is named.
"""

import pytest
from ollama import ResponseError

from app.core.config import settings
from app.services.chat_provider import (
    ChatAuthRefused,
    ChatModelNotFound,
    ChatServerUnavailable,
)
from app.services.model_errors import (
    CHAT_SERVER_REFUSED_AUTH,
    CHAT_SERVER_UNAVAILABLE,
    MODEL_UNAVAILABLE,
    failure_message,
)


@pytest.fixture
def openai_style(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "llm_provider", "openai_compatible")
    monkeypatch.setattr(settings, "llm_base_url", "http://127.0.0.1:1234/v1")
    monkeypatch.setattr(settings, "llm_model", "local-model-7b")


@pytest.mark.parametrize("status", [401, 403])
def test_refused_key(status: int) -> None:
    exc = ChatAuthRefused("refused", status)

    assert failure_message(exc) == CHAT_SERVER_REFUSED_AUTH
    assert "refused the API key" in CHAT_SERVER_REFUSED_AUTH


def test_missing_model_names_it_without_an_ollama_command() -> None:
    message = failure_message(ChatModelNotFound("local-model-7b"))

    assert "has no model named local-model-7b" in message
    assert "ollama" not in message.lower()


def test_unanswering_server() -> None:
    assert failure_message(ChatServerUnavailable("x", 500)) == CHAT_SERVER_UNAVAILABLE
    assert "not answering" in CHAT_SERVER_UNAVAILABLE


def test_ollama_404_names_both_models_on_ollama() -> None:
    message = failure_message(ResponseError("model not found", 404))

    assert f"ollama pull {settings.llm_model}" in message
    assert f"ollama pull {settings.embed_model}" in message


@pytest.mark.usefixtures("openai_style")
def test_ollama_404_names_only_the_embedding_model_on_another_provider() -> None:
    message = failure_message(ResponseError("model not found", 404))

    assert f"ollama pull {settings.embed_model}" in message
    assert "local-model-7b" not in message


def test_anything_else_keeps_the_generic_message() -> None:
    assert failure_message(RuntimeError("boom")) == MODEL_UNAVAILABLE
