"""What to tell the user when an answer fails (shared by the API and MCP).

``POST /query``, ``POST /query/stream`` and the MCP ``ask_documents`` /
``search_documents`` tools all hit the same two local models, so they share
one mapping from a failure to a message (moved out of ``api/query.py`` in
#255 so the MCP server no longer imports a private name from a route
module).

Ollama's 404 for a model that is not pulled gets the
``ollama pull`` commands that fix it (#204: ``/health`` reports Ollama up in
that case, so "ensure Ollama is running" sent users the wrong way);
the OpenAI-style chat adapter's typed errors (ADR-011, #308) get a refused
key, a missing model or an unanswering server; everything else gets
:data:`MODEL_UNAVAILABLE` (embeddings always need Ollama). The raw exception text is
never returned: it can name hosts or internals, and callers log it instead.
"""

from ollama import ResponseError

from app.core.config import settings
from app.services.chat_provider import (
    ChatAuthRefused,
    ChatModelNotFound,
    ChatProviderError,
)

MODEL_UNAVAILABLE = (
    "The local AI model service is currently unavailable. "
    "Please ensure Ollama is running."
)
#: An OpenAI-style chat server answered 401 or 403 (ADR-011).
CHAT_SERVER_REFUSED_AUTH = (
    "The chat model server refused the API key. Check the key it expects, "
    "then ask again."
)
#: An OpenAI-style chat server did not answer, or answered unusably.
CHAT_SERVER_UNAVAILABLE = (
    "The chat model server is not answering. Check that it is running at "
    "the address in LLM_BASE_URL, then ask again."
)

# Ollama answers a request for a model it does not have with HTTP 404.
OLLAMA_MODEL_NOT_FOUND = 404


def _chat_server_message(exc: ChatProviderError) -> str:
    """The sentence for one of the OpenAI-style adapter's typed errors."""
    if isinstance(exc, ChatAuthRefused):
        return CHAT_SERVER_REFUSED_AUTH
    if isinstance(exc, ChatModelNotFound):
        return (
            f"The chat model server has no model named {exc.model}. Load it "
            "on the server, or set LLM_MODEL to a model it lists, then ask again."
        )
    return CHAT_SERVER_UNAVAILABLE


def _ollama_pull_message() -> str:
    """The ``ollama pull`` commands for the models Ollama serves here.

    Both models are named while Ollama is the chat model too, because a 404
    from either looks the same here and pulling one that is already present
    is a no-op. With another chat provider Ollama serves only embeddings.
    """
    if settings.llm_provider != "ollama":
        return (
            "Ollama is running, but the embedding model is not pulled. "
            f"Run `ollama pull {settings.embed_model}`, then ask again."
        )
    return (
        "Ollama is running, but a model this app needs is not pulled. "
        f"Run `ollama pull {settings.llm_model}` and "
        f"`ollama pull {settings.embed_model}`, then ask again."
    )


def failure_message(exc: Exception) -> str:
    """What the user should be told to do about a failed answer or search.

    Args:
        exc: The exception retrieval (embedding) or generation raised.

    Returns:
        For an OpenAI-style chat server: a refused key, a missing model or
        an unanswering server (ADR-011). For Ollama's missing-model 404: the
        ``ollama pull`` commands. Else :data:`MODEL_UNAVAILABLE`.
    """
    if isinstance(exc, ChatProviderError):
        return _chat_server_message(exc)
    if isinstance(exc, ResponseError) and exc.status_code == OLLAMA_MODEL_NOT_FOUND:
        return _ollama_pull_message()
    return MODEL_UNAVAILABLE
