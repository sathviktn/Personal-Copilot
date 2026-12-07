"""Every local-LLM call site uses one context size, ``LLM_NUM_CTX`` (#158).

Ollama keeps one loaded instance of a model per ``num_ctx``: a request with
a different context size unloads and reloads the model. With per-mode
sizes (4096 / 8192 / 32768) the first answer after switching Fast / Medium
/ High took 7.6 s and 14.2 s instead of ~3 s warm, and a HyDE call (2048)
or a wiki compile (Ollama's default) in between forced another reload.

These tests pin the kwarg at each construction site without Ollama: a
recording stand-in captures what ``ChatOllama`` would be built with. The
setting is overridden to an unusual value so a hard-coded 8192 that merely
equals the default cannot pass.
"""

from typing import Any

import pytest
from langchain_core.documents import Document
from langchain_core.messages import HumanMessage

from app.core.config import Settings, settings
from app.services import fact_extractor, wiki_compiler
from app.services.rag_service import MODE_CONFIGS, OllamaAnswerer, OllamaHyde

PINNED_NUM_CTX = 12288


class _FakeResponse:
    """Minimal stand-in for the message object ``ainvoke`` returns."""

    content = "{}"


def _recording_chat_model() -> tuple[type, list[dict[str, Any]]]:
    """Build a ``ChatOllama`` stand-in plus the list its kwargs land in."""
    constructed: list[dict[str, Any]] = []

    class _RecordingChatModel:
        """Records constructor kwargs; answers every call with ``{}``."""

        def __init__(self, **kwargs: Any) -> None:
            constructed.append(kwargs)

        async def ainvoke(self, _messages: Any) -> _FakeResponse:
            return _FakeResponse()

    return _RecordingChatModel, constructed


@pytest.fixture(autouse=True)
def _pin_num_ctx(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "llm_num_ctx", PINNED_NUM_CTX)


def test_default_context_size_is_8192() -> None:
    """Sized for High (top-k 20) plus prompt, chat history and the answer."""
    assert Settings().llm_num_ctx == 8192


def test_modes_differ_only_in_top_k_and_style() -> None:
    for name, config in MODE_CONFIGS.items():
        assert set(config) == {"top_k", "style"}, name


async def test_every_mode_builds_the_chat_model_with_the_same_num_ctx() -> None:
    chat_model, constructed = _recording_chat_model()
    docs = [Document(page_content="Alpha.", metadata={"file_path": "a.md"})]
    answerer = OllamaAnswerer(chat_model=chat_model)

    for mode in ("fast", "medium", "high"):
        await answerer.answer("What is alpha?", docs, mode)

    assert [kwargs["num_ctx"] for kwargs in constructed] == [PINNED_NUM_CTX] * 3


async def test_hyde_uses_the_shared_num_ctx() -> None:
    chat_model, constructed = _recording_chat_model()

    await OllamaHyde(chat_model=chat_model).generate("What is alpha?")

    assert constructed[0]["num_ctx"] == PINNED_NUM_CTX


async def test_wiki_compiler_uses_the_shared_num_ctx(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chat_model, constructed = _recording_chat_model()
    monkeypatch.setattr(wiki_compiler, "ChatOllama", chat_model)

    await wiki_compiler.OllamaWikiLLM().ainvoke(
        [HumanMessage(content="Summarise this file.")]
    )

    assert constructed[0]["num_ctx"] == PINNED_NUM_CTX


async def test_bill_extractor_uses_the_shared_num_ctx(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Same model, so a different size here would reload it mid-chat too."""
    chat_model, constructed = _recording_chat_model()
    monkeypatch.setattr(fact_extractor, "ChatOllama", chat_model)

    await fact_extractor.OllamaFactLLM().generate("system", "email")

    assert constructed[0]["num_ctx"] == PINNED_NUM_CTX
