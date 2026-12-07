"""Every local-LLM call site must disable model "thinking" via the API (#155).

``qwen3`` is a reasoning model: unless told otherwise it writes a hidden
chain of thought before the visible answer. The prompts carry a
``/no_think`` marker, but current Ollama ignores that soft switch; thinking
is controlled by the ``think`` request parameter, which ``ChatOllama``
exposes as ``reasoning``. Measured on the reference machine, the same
one-sentence grounded answer took 26.6 s with the parameter unset and 2.3 s
with it ``False`` — so a missing kwarg here is a tenfold latency regression
that no functional test would notice.

These tests pin the kwarg at each construction site without touching
Ollama: a recording stand-in captures what ``ChatOllama`` would be built
with.
"""

from typing import Any

import pytest
from langchain_core.documents import Document
from langchain_core.messages import HumanMessage

from app.services import wiki_compiler
from app.services.rag_service import OllamaAnswerer, OllamaHyde
from app.services.wiki_compiler import OllamaWikiLLM


class _FakeResponse:
    """Minimal stand-in for the message object ``ainvoke`` returns."""

    content = "ok"


def _recording_chat_model() -> tuple[type, list[dict[str, Any]]]:
    """Build a ``ChatOllama`` stand-in plus the list its kwargs land in."""
    constructed: list[dict[str, Any]] = []

    class _RecordingChatModel:
        """Records constructor kwargs; answers every call with ``ok``."""

        def __init__(self, **kwargs: Any) -> None:
            constructed.append(kwargs)

        async def ainvoke(self, _messages: Any) -> _FakeResponse:
            return _FakeResponse()

    return _RecordingChatModel, constructed


@pytest.mark.parametrize("mode", ["fast", "medium", "high"])
async def test_answerer_disables_reasoning_in_every_mode(mode: str) -> None:
    """The chat answer path never lets the model think, whatever the mode."""
    chat_model, constructed = _recording_chat_model()
    docs = [Document(page_content="Alpha.", metadata={"file_path": "a.md"})]

    await OllamaAnswerer(chat_model=chat_model).answer("What is alpha?", docs, mode)

    assert len(constructed) == 1
    assert constructed[0]["reasoning"] is False


async def test_hyde_disables_reasoning() -> None:
    """HyDE adds one LLM call per query; it must not also add thinking time."""
    chat_model, constructed = _recording_chat_model()

    await OllamaHyde(chat_model=chat_model).generate("What is alpha?")

    assert constructed[0]["reasoning"] is False


async def test_wiki_compiler_disables_reasoning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Wiki compile fans out one call per file, so thinking multiplies there."""
    chat_model, constructed = _recording_chat_model()
    monkeypatch.setattr(wiki_compiler, "ChatOllama", chat_model)

    await OllamaWikiLLM().ainvoke([HumanMessage(content="Summarise this file.")])

    assert constructed[0]["reasoning"] is False
