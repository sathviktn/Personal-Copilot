"""The one entry point for a chat model (#255, ADR-011).

Every call to ``LLM_MODEL`` (answers, HyDE, wiki compile, contextual
retrieval, bill extraction, the agentic sufficiency check) gets its
``ChatOllama`` from :func:`local_chat_model`, so two settings that are easy
to forget hold everywhere:

* ``reasoning=False``: qwen3 otherwise writes a hidden chain of thought
  first; the ``/no_think`` prompt marker alone is ignored by current Ollama,
  and thinking cost ~25 s instead of ~2 s per answer (#155). For JSON
  calls the thinking would also precede the JSON.
* ``num_ctx=LLM_NUM_CTX``: Ollama keeps one loaded copy of a model per
  context size, so any call with its own size reloads the model the chat
  is using (#158).

Thinking for chat answers is opt-in (#291): ``LLM_THINKING`` sets the
server default, and :func:`answer_thinking` lets one request override it
(the chat's toggle). The override is a context variable rather than a
parameter so the tier walk, the agentic loop and every ``Answerer`` keep
their signatures; only :class:`app.services.rag_service.OllamaAnswerer`
reads it, through :func:`answer_thinking_enabled`. Every other call keeps
``reasoning=False``.

Since ADR-011 (#308) the model comes from the active provider in
:mod:`app.services.chat_provider` (``LLM_PROVIDER``); the Ollama adapter
there builds ``ChatOllama`` with exactly the arguments described above.
``tests/test_llm_reasoning_off.py`` fails if anything but ``chat_provider.py``
names ``ChatOllama``; tests replace ``chat_provider.ChatOllama`` to record or
fake every call. :func:`require_json_replies` is the capability check of the
features that need a fixed reply shape (ADR-011 D10).
"""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from app.core.config import settings
from app.services.chat_provider import (
    JsonRepliesUnsupported,
    OllamaProvider,
    active_provider,
    ollama_provider,
)

#: What each feature that needs a fixed reply shape says when the chat
#: server cannot promise one (ADR-011, "Capability gaps").
CONTEXT_NEEDS_JSON = "contextual lines need JSON replies; indexed as plain passages"
BILLS_NEED_JSON = "bill reading needs a local model that supports JSON replies"
CHECK_NEEDS_JSON = (
    "search again skipped: the chat model server cannot return JSON replies"
)

# One request's choice for its chat answer; ``None`` = follow LLM_THINKING.
_ANSWER_THINKING: ContextVar[bool | None] = ContextVar("answer_thinking", default=None)


@contextmanager
def answer_thinking(thinking: bool | None) -> Iterator[None]:
    """Within the block, chat answers think as ``thinking`` says.

    ``None`` leaves the choice to ``LLM_THINKING``. Used by the query
    routes around one request (#291).
    """
    token = _ANSWER_THINKING.set(thinking)
    try:
        yield
    finally:
        try:
            _ANSWER_THINKING.reset(token)
        except ValueError:
            # A streamed answer closed from another context (client gone):
            # that context is discarded anyway, so there is nothing to undo.
            pass


def answer_thinking_enabled() -> bool:
    """Whether the chat answer being built now should think."""
    chosen = _ANSWER_THINKING.get()
    return settings.llm_thinking if chosen is None else chosen


def local_chat_model(
    *,
    temperature: float = 0,
    json_schema: dict[str, Any] | None = None,
    chat_model: Any = None,
    thinking: bool = False,
) -> Any:
    """Build the configured chat model with the shared settings.

    A thin call into the active provider (ADR-011): with Ollama the same
    ``ChatOllama`` as before (``tests/test_llm_call_snapshot.py``); else an
    ``OpenAICompatibleChatModel`` with the same ``ainvoke`` / ``astream``.

    Args:
        temperature: Sampling temperature; 0 (deterministic) for everything
            except HyDE's hypothetical passage.
        json_schema: When given, the reply can only be JSON of that shape
            (Ollama's ``format=``). Callers check :func:`require_json_replies`
            first, since not every server can promise it.
        chat_model: A ``ChatOllama`` stand-in some services accept for
            tests; it always takes the Ollama path.
        thinking: Let the model reason before it answers. Only the chat
            answer passes ``True`` (from :func:`answer_thinking_enabled`).

    Returns:
        A LangChain-style chat model for ``LLM_MODEL``.
    """
    provider = active_provider()
    if chat_model is not None or isinstance(provider, OllamaProvider):
        # A test's ChatOllama stand-in always takes the Ollama path.
        ollama = provider if isinstance(provider, OllamaProvider) else ollama_provider()
        return ollama.build(
            temperature=temperature,
            thinking=thinking,
            json_schema=json_schema,
            stand_in=chat_model,
        )
    return provider.build(
        temperature=temperature, thinking=thinking, json_schema=json_schema
    )


def require_json_replies(needs: str) -> None:
    """Raise :class:`JsonRepliesUnsupported` unless JSON replies are known to work.

    Args:
        needs: The plain sentence the feature shows when they are not, e.g.
            :data:`BILLS_NEED_JSON` (ADR-011, "Capability gaps").
    """
    if not active_provider().supports_json_schema():
        raise JsonRepliesUnsupported(needs)
