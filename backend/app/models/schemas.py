"""Pydantic request/response schemas for the FastAPI surface.

These are the *contracts* between the React frontend and the FastAPI
backend. Every endpoint in ``app.main`` declares one of these as its
request and/or response model so FastAPI auto-generates an OpenAPI
schema and runtime-validates payloads at the edge.

When adding a field, also update:

* ``docs/api.md`` — the human-readable endpoint reference
* ``frontend/src/api/client.ts`` — the TypeScript mirror
"""

from typing import Literal

from pydantic import BaseModel, Field, field_validator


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
    question: str = Field(min_length=1)

    # Retrieval depth mode. The backend maps each mode to a fixed top_k,
    # num_ctx, and answer-style instruction so the frontend only needs one
    # knob. "fast" optimises for speed, "high" for depth.
    mode: Literal["fast", "medium", "high"] = "medium"

    # Explicit top_k override kept for API backwards compatibility and
    # test fixtures. When ``mode`` is set the per-mode default takes
    # precedence; this field is only honoured if mode is omitted entirely.
    top_k: int = Field(default=10, ge=1, le=50)

    # Recent chat/artifact hints from the frontend. These are used only
    # to improve retrieval for vague follow-ups like "who is that person?";
    # final answers must still come from retrieved document chunks.
    conversation_context: str | None = None
    artifact_files: list[str] = Field(default_factory=list)

    @field_validator("question")
    @classmethod
    def _reject_blank_question(cls, value: str) -> str:
        """Reject whitespace-only questions before expensive model calls."""
        stripped = value.strip()
        if not stripped:
            raise ValueError("question must not be blank")
        return stripped


class QuerySource(BaseModel):
    """One citation entry in a query response.

    Only ``file_path`` is currently surfaced. ``page_number`` /
    ``chunk_index`` / ``score`` will follow once the frontend has a
    place to show them; the backend already has them on
    :class:`~app.models.chunk.ChunkRecord`.
    """

    file_path: str
    page_number: int | None = None
    chunk_index: int | None = None
    score: float | None = None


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
