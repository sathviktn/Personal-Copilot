"""Features that need a fixed reply shape check the chat server first (ADR-011 D10).

The agentic check, contextual retrieval and bill extraction all rely on
Ollama's ``format=`` today. With an OpenAI-style server, JSON-schema replies
are not proven until Test connection (step b), so each feature says plainly
that it cannot run, in the words of ADR-011's "Capability gaps" table,
instead of failing oddly on a reply of the wrong shape. No request reaches
the server in any of these cases.
"""

import logging

import pytest
from langchain_core.documents import Document

from app.core.config import settings
from app.services import agentic_retrieval, chat_provider
from app.services.agentic_retrieval import OllamaSufficiencyJudge, loop_enabled
from app.services.chat_model import (
    BILLS_NEED_JSON,
    CHECK_NEEDS_JSON,
    CONTEXT_NEEDS_JSON,
    local_chat_model,
    require_json_replies,
)
from app.services.chat_provider import (
    JsonRepliesUnsupported,
    OpenAICompatibleChatModel,
)
from app.services.chunk_context import OllamaContextLLM, situate_chunks
from app.services.fact_extractor import OllamaFactLLM


@pytest.fixture
def openai_style(monkeypatch: pytest.MonkeyPatch) -> None:
    """Point the chat model at a local OpenAI-style server that must not be called."""
    monkeypatch.setattr(settings, "llm_provider", "openai_compatible")
    monkeypatch.setattr(settings, "llm_base_url", "http://127.0.0.1:1234/v1")

    def no_client(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("no request may reach the chat server")

    monkeypatch.setattr(chat_provider.OpenAICompatibleProvider, "client", no_client)


def test_the_messages_are_the_adrs_words() -> None:
    assert CONTEXT_NEEDS_JSON == (
        "contextual lines need JSON replies; indexed as plain passages"
    )
    assert BILLS_NEED_JSON == (
        "bill reading needs a local model that supports JSON replies"
    )


def test_ollama_always_has_json_replies() -> None:
    require_json_replies(BILLS_NEED_JSON)  # does not raise


@pytest.mark.usefixtures("openai_style")
def test_openai_style_server_has_no_proven_json_replies() -> None:
    with pytest.raises(JsonRepliesUnsupported, match="bill reading"):
        require_json_replies(BILLS_NEED_JSON)


@pytest.mark.usefixtures("openai_style")
def test_factory_returns_the_openai_style_model() -> None:
    assert isinstance(local_chat_model(), OpenAICompatibleChatModel)


@pytest.mark.usefixtures("openai_style")
async def test_bill_extraction_refuses_plainly() -> None:
    with pytest.raises(JsonRepliesUnsupported) as caught:
        await OllamaFactLLM().generate("system", "email")

    assert str(caught.value) == BILLS_NEED_JSON


@pytest.mark.usefixtures("openai_style")
async def test_contextual_retrieval_indexes_plain_passages_and_says_why(
    caplog: pytest.LogCaptureFixture,
) -> None:
    passages = ["one", "two", "three"]

    with caplog.at_level(logging.WARNING, logger="app.services.chunk_context"):
        lines = await situate_chunks("a.md", "text", passages, OllamaContextLLM())

    assert lines == [None, None, None]
    assert CONTEXT_NEEDS_JSON in caplog.text


@pytest.mark.usefixtures("openai_style")
async def test_agentic_judge_refuses_plainly() -> None:
    docs = [Document(page_content="x", metadata={"file_path": "a.md"})]

    with pytest.raises(JsonRepliesUnsupported, match="search again skipped"):
        await OllamaSufficiencyJudge().judge("q", docs)


@pytest.mark.usefixtures("openai_style")
def test_agentic_loop_is_skipped_with_one_log_line(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(settings, "agentic_retrieval_enabled", True)
    monkeypatch.setattr(settings, "agentic_retrieval_modes", ["medium"])
    monkeypatch.setattr(settings, "agentic_max_rounds", 2)
    monkeypatch.setattr(agentic_retrieval, "_skip_logged", False)

    with caplog.at_level(logging.INFO, logger="app.services.agentic_retrieval"):
        assert loop_enabled("medium") is False
        assert loop_enabled("medium") is False

    assert caplog.text.count(CHECK_NEEDS_JSON) == 1


def test_agentic_loop_still_runs_on_ollama(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "agentic_retrieval_enabled", True)
    monkeypatch.setattr(settings, "agentic_retrieval_modes", ["medium"])
    monkeypatch.setattr(settings, "agentic_max_rounds", 2)

    assert loop_enabled("medium") is True
