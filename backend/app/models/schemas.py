"""Pydantic request/response schemas for the FastAPI surface.

These are the *contracts* between the React frontend and the FastAPI
backend. Every endpoint in ``app.main`` declares one of these as its
request and/or response model so FastAPI auto-generates an OpenAPI
schema and runtime-validates payloads at the edge.

When adding a field, also update:

* ``docs/api.md`` — the human-readable endpoint reference
* ``frontend/src/api/client.ts`` — the TypeScript mirror
"""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field, field_validator, model_validator


class LocalSourceConfig(BaseModel):
    """Typed config for the local-folder connector."""

    type: Literal["local"] = "local"
    folder_path: str


class GoogleDriveSourceConfig(BaseModel):
    """Typed config for the Google Drive connector."""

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


class QueryRequest(BaseModel):
    """Body of ``POST /query``."""

    # The user's natural-language question. Context-window limits are
    # enforced implicitly by retrieval.
    question: str = Field(min_length=1)

    # Retrieval depth mode. Phase 2 still sends this through RagService,
    # which maps it to top-k/context-window behavior internally.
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

    All fields are always present; bools indicate live status of
    each dependency. ``status`` is always ``"ok"`` if the API process
    is responding at all (this endpoint never raises). ``ollama_version``
    is the server's ``/api/version`` string, or ``None`` when unreachable.
    """

    status: str
    version: str
    ollama: bool
    ollama_version: str | None = None
    db: bool


class SourceCreateRequest(BaseModel):
    """Body of ``POST /sources``: a durable, named connection to add."""

    label: str = Field(min_length=1, max_length=255)
    source: SourceConfig


class SourceSummary(BaseModel):
    """One row in the Sources dashboard."""

    id: str
    type: str
    label: str
    detail: str
    status: str
    progress: int = 0
    documents: int = 0
    chunks: int = 0
    error: str | None = None
    last_synced_at: str | None = None
    created_at: str


class SourceListResponse(BaseModel):
    """Body of ``GET /sources``."""

    sources: list[SourceSummary]


class ConversationCreateRequest(BaseModel):
    """Body of ``POST /conversations``."""

    # Optional explicit title; untitled chats get "New chat" and are
    # auto-titled from the first user message.
    title: str | None = None


class MessageCreateRequest(BaseModel):
    """Body of ``POST /conversations/{id}/messages``."""

    # Only end-user-visible turns are persisted; system prompts are
    # rebuilt per query and never stored.
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1)
    sources: list[QuerySource] = Field(default_factory=list)


class MessageOut(BaseModel):
    """One persisted message in a conversation detail response."""

    id: str
    role: str
    content: str
    sources: list[QuerySource] = Field(default_factory=list)
    created_at: str


class ConversationSummary(BaseModel):
    """Sidebar row for one conversation."""

    id: str
    title: str
    updated_at: str
    message_count: int


class ConversationListResponse(BaseModel):
    """Body of ``GET /conversations``."""

    conversations: list[ConversationSummary]


class ConversationDetail(BaseModel):
    """Body of ``GET /conversations/{id}`` — the full message history."""

    id: str
    title: str
    created_at: str
    messages: list[MessageOut]


class GoogleDriveAuthUrlResponse(BaseModel):
    """Response from `GET /google-drive/auth/url`."""

    authorization_url: str


class GoogleDriveAuthCallbackResponse(BaseModel):
    """Response from the Google Drive OAuth callback endpoint."""

    status: str
    token_saved: bool
    token_path: str


class GoogleDriveStatusResponse(BaseModel):
    """Response from `GET /google-drive/status`."""

    connected: bool
    token_path: str


class WikiCompileResponse(BaseModel):
    """Response from `POST /wiki/compile`."""

    status: str
    pages: int = 0
    chunks: int = 0


class WikiStatusResponse(BaseModel):
    """Snapshot of the current wiki compiler lifecycle state.

    Staleness (#52) is derived from the chunks table, so it survives a
    restart: ``raw_updated_at`` / ``wiki_updated_at`` are the newest
    ``indexed_at`` per namespace, and ``stale`` is true when raw documents
    exist and changed after the last compile (or the wiki was never built).
    ``stale`` is ``None`` when the database could not be read.
    """

    state: str
    pages: int
    chunks: int
    last_compiled_at: str | None = None
    error: str | None = None
    stale: bool | None = None
    raw_updated_at: datetime | None = None
    wiki_updated_at: datetime | None = None


class WatcherStatusResponse(BaseModel):
    """Snapshot of the opt-in folder watcher state."""

    state: str
    folder_path: str | None = None
    last_event_path: str | None = None
    error: str | None = None
