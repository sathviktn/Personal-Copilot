"""Pydantic request/response schemas for the FastAPI surface.

These are the *contracts* between the React frontend and the FastAPI
backend. Every endpoint in ``app.main`` declares one of these as its
request and/or response model so FastAPI auto-generates an OpenAPI
schema and runtime-validates payloads at the edge.

When adding a field, also update:

* ``docs/api.md`` — the human-readable endpoint reference
* ``frontend/src/api/client.ts`` — the TypeScript mirror
"""

from typing import Annotated, Literal

from pydantic import BaseModel, Field, model_validator


class LocalSourceConfig(BaseModel):
    """Typed config for the local-folder connector."""

    type: Literal["local"] = "local"
    folder_path: str


class GoogleDriveSourceConfig(BaseModel):
    """Typed config for the planned Google Drive connector.

    Phase 2 defines the public shape but intentionally keeps connector
    construction disabled until OAuth/token storage lands in Phase 2.x.
    """

    type: Literal["google_drive"] = "google_drive"
    folder_id: str


SourceConfig = Annotated[
    LocalSourceConfig | GoogleDriveSourceConfig,
    Field(discriminator="type"),
]


class IngestRequest(BaseModel):
    """Body of ``POST /ingest``."""

    source: SourceConfig

    @model_validator(mode="before")
    @classmethod
    def coerce_legacy_local_payload(cls, data):
        """Keep legacy `{folder_path, source_type}` clients working."""
        if isinstance(data, dict) and "source" not in data and "folder_path" in data:
            source_type = data.get("source_type", "local")
            if source_type == "local":
                data = {
                    **data,
                    "source": {"type": "local", "folder_path": data["folder_path"]},
                }
        return data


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

    Phase 2 includes the namespace and optional row metadata so the UI
    can distinguish wiki citations from raw document citations.
    """

    file_path: str
    namespace: str = "raw"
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


class GoogleDriveAuthUrlResponse(BaseModel):
    """Response from `GET /google-drive/auth/url`."""

    authorization_url: str


class GoogleDriveAuthCallbackResponse(BaseModel):
    """Response from the Google Drive OAuth callback endpoint."""

    status: str
    token_saved: bool
    token_path: str


class WikiCompileResponse(BaseModel):
    """Response from `POST /wiki/compile`."""

    status: str
    pages: int = 0
    chunks: int = 0


class WikiStatusResponse(BaseModel):
    """Snapshot of the current wiki compiler lifecycle state."""

    state: str
    pages: int
    chunks: int
    last_compiled_at: str | None = None
    error: str | None = None


class WatcherStatusResponse(BaseModel):
    """Snapshot of the opt-in folder watcher state."""

    state: str
    folder_path: str | None = None
    last_event_path: str | None = None
    error: str | None = None
