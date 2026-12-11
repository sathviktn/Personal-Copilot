"""The one place a local chat model is built (#255).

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

``tests/test_llm_reasoning_off.py`` fails if anything else in ``app/``
names ``ChatOllama``. ``ChatOllama`` is looked up from this module when the
model is built, so tests replace that one name to record or fake every call.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from langchain_ollama import ChatOllama

from app.core.config import settings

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
    """Build the configured local chat model with the shared settings.

    Args:
        temperature: Sampling temperature; 0 (deterministic) for everything
            except HyDE's hypothetical passage.
        json_schema: When given, sent as Ollama's ``format=`` so the reply
            can only be JSON of that shape.
        chat_model: A ``ChatOllama`` stand-in some services accept for
            tests; ``None`` means ``ChatOllama`` itself.
        thinking: Let the model reason before it answers. Only the chat
            answer passes ``True`` (from :func:`answer_thinking_enabled`).

    Returns:
        A ``ChatOllama`` (or the stand-in) for ``LLM_MODEL`` at
        ``OLLAMA_BASE_URL``, thinking as asked (off unless told), context
        size ``LLM_NUM_CTX``.
    """
    kwargs: dict[str, Any] = {
        "model": settings.llm_model,
        "base_url": settings.ollama_base_url,
        "temperature": temperature,
        "num_ctx": settings.llm_num_ctx,  # one size for every call (#158)
        "reasoning": thinking,  # the API switch, not /no_think (#155, #291)
    }
    if json_schema is not None:
        kwargs["format"] = json_schema
    return (chat_model or ChatOllama)(**kwargs)
