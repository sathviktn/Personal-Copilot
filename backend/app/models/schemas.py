"""Pydantic request/response schemas for the FastAPI surface.

These are the *contracts* between the React frontend and the FastAPI
backend. Every endpoint in ``app.main`` declares one of these as its
request and/or response model so FastAPI auto-generates an OpenAPI
schema and runtime-validates payloads at the edge.

When adding a field, also update:

* ``docs/api.md`` — the human-readable endpoint reference
* ``frontend/src/api/client.ts`` — the TypeScript mirror
"""

from pydantic import BaseModel, Field


class IngestRequest(BaseModel):
    """Body of ``POST /ingest``."""

    # Absolute path on the host running the API. Browsers can't see
    # absolute paths, so the frontend's IngestPanel asks the user to
    # type/correct this themselves.
    folder_path: str

    # Which connector to use. Phase 1 only ships ``"local"``; the others
    # are reserved for Phase 2 to keep the contract stable.
    source_type: str = "local"


class IngestResponse(BaseModel):
    """Body of ``POST /ingest`` when ingestion runs synchronously.

    The current implementation kicks ingestion off as a FastAPI
    ``BackgroundTask`` and returns ``{"status": "started"}`` immediately,
    leaving this schema as a forward-compatible shape for a future
    synchronous mode.
    """

    status: str
    documents: int = 0
    chunks: int = 0


class QueryRequest(BaseModel):
    """Body of ``POST /query``."""

    # The user's natural-language question. No length cap server-side;
    # context-window limits are enforced implicitly by retrieval.
    question: str

    # Number of chunks to retrieve and feed to the LLM. Lower bound 1
    # (zero would always trigger the refusal path); upper bound 50 caps
    # context size at well under qwen3:14b's 128k window even with long
    # chunks.
    top_k: int = Field(default=5, ge=1, le=50)


class QuerySource(BaseModel):
    """One citation entry in a query response.

    Only ``file_path`` is currently surfaced. ``page_number`` /
    ``chunk_index`` / ``score`` will follow once the frontend has a
    place to show them; the backend already has them on
    :class:`~app.models.chunk.ChunkRecord`.
    """

    file_path: str


class QueryResponse(BaseModel):
    """Body of ``POST /query``."""

    # LLM-generated answer, or the verbatim refusal sentence if the
    # retrieved context didn't contain the answer.
    answer: str

    # Cited sources in retrieval order (most relevant first).
    sources: list[QuerySource]


class HealthResponse(BaseModel):
    """Body of ``GET /health``.

    All four fields are always present; bools indicate live status of
    each dependency. ``status`` is always ``"ok"`` if the API process
    is responding at all (this endpoint never raises).
    """

    status: str
    version: str
    ollama: bool
    db: bool
