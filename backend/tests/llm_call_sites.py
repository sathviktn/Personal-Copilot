"""Every local chat-model call site, for the one-setting tests (#155, #158, #255).

All of them build their model through
:func:`app.services.chat_model.local_chat_model`; with the Ollama provider
that resolves ``ChatOllama`` from :mod:`app.services.chat_provider` at call
time (ADR-011). :func:`record_chat_models`
replaces that one name with a stand-in that records constructor kwargs, so
a test can run every site in :data:`CALL_SITES` and check what each one
would have sent to Ollama, without Ollama.

Not a test module (no ``test_`` prefix): ``test_llm_reasoning_off.py`` and
``test_llm_context_size.py`` import it.
"""

from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import pytest
from langchain_core.documents import Document
from langchain_core.messages import HumanMessage

from app.services import chat_provider
from app.services.agentic_retrieval import OllamaSufficiencyJudge
from app.services.chunk_context import OllamaContextLLM
from app.services.fact_extractor import OllamaFactLLM
from app.services.rag_service import OllamaAnswerer, OllamaHyde
from app.services.wiki_compiler import OllamaWikiLLM

_DOCS = [Document(page_content="Alpha.", metadata={"file_path": "a.md"})]

# One reply every caller accepts: the sufficiency check parses it as a
# Verdict, the others return the text as it is.
_REPLY = '{"sufficient": true, "missing": "", "search_query": ""}'

#: Site name → a coroutine that makes that site's one model call.
CALL_SITES: dict[str, Callable[[], Awaitable[Any]]] = {
    "answer-fast": lambda: OllamaAnswerer().answer("q", _DOCS, "fast"),
    "answer-medium": lambda: OllamaAnswerer().answer("q", _DOCS, "medium"),
    "answer-high": lambda: OllamaAnswerer().answer("q", _DOCS, "high"),
    "hyde": lambda: OllamaHyde().generate("q"),
    "wiki-compile": lambda: OllamaWikiLLM().ainvoke([HumanMessage(content="x")]),
    "chunk-context": lambda: OllamaContextLLM().generate("system", "user"),
    "bill-extract": lambda: OllamaFactLLM().generate("system", "email"),
    "sufficiency-check": lambda: OllamaSufficiencyJudge().judge("q", _DOCS),
}


def record_chat_models(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Swap ``ChatOllama`` for a recorder; return the list its kwargs land in."""
    constructed: list[dict[str, Any]] = []

    class _Response:
        content = _REPLY

    class _RecordingChatModel:
        """Records constructor kwargs; answers every call with :data:`_REPLY`."""

        def __init__(self, **kwargs: Any) -> None:
            constructed.append(kwargs)

        async def ainvoke(self, _messages: Any) -> _Response:
            return _Response()

        async def astream(self, _messages: Any) -> AsyncIterator[_Response]:
            yield _Response()

    monkeypatch.setattr(chat_provider, "ChatOllama", _RecordingChatModel)
    return constructed
