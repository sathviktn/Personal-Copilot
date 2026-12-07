"""What to tell the user when an answer fails (shared by the API and MCP).

``POST /query``, ``POST /query/stream`` and the MCP ``ask_documents`` /
``search_documents`` tools all hit the same two local models, so they share
one mapping from a failure to a message (moved out of ``api/query.py`` in
#255 so the MCP server no longer imports a private name from a route
module).

Two outcomes only: Ollama's 404 for a model that is not pulled gets the
``ollama pull`` commands that fix it (#204: ``/health`` reports Ollama up in
that case, so "ensure Ollama is running" sent users the wrong way);
everything else gets :data:`MODEL_UNAVAILABLE`. The raw exception text is
never returned: it can name hosts or internals, and callers log it instead.
"""

from ollama import ResponseError

from app.core.config import settings

MODEL_UNAVAILABLE = (
    "The local AI model service is currently unavailable. "
    "Please ensure Ollama is running."
)

# Ollama answers a request for a model it does not have with HTTP 404.
OLLAMA_MODEL_NOT_FOUND = 404


def failure_message(exc: Exception) -> str:
    """What the user should be told to do about a failed answer or search.

    Args:
        exc: The exception retrieval (embedding) or generation raised.

    Returns:
        The ``ollama pull`` commands for both configured models when Ollama
        reported a missing model, else :data:`MODEL_UNAVAILABLE`. Both
        models are named because a 404 from either one looks the same here
        and pulling one that is already present is a no-op.
    """
    if isinstance(exc, ResponseError) and exc.status_code == OLLAMA_MODEL_NOT_FOUND:
        return (
            "Ollama is running, but a model this app needs is not pulled. "
            f"Run `ollama pull {settings.llm_model}` and "
            f"`ollama pull {settings.embed_model}`, then ask again."
        )
    return MODEL_UNAVAILABLE
