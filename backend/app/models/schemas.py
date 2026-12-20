"""Pydantic request/response schemas for the FastAPI surface.

These are the *contracts* between the React frontend and the FastAPI
backend. Every endpoint in ``app.main`` declares one of these as its
request and/or response model so FastAPI auto-generates an OpenAPI
schema and runtime-validates payloads at the edge.

When adding a field, also update:

* ``docs/api.md`` — the human-readable endpoint reference
* ``frontend/src/api/client.ts`` — the TypeScript mirror
"""

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    field_serializer,
    field_validator,
    model_validator,
)


def reject_nul(value: str) -> str:
    """Refuse U+0000 in text that may be stored in Postgres (#258).

    Postgres ``text`` cannot hold a NUL byte: the INSERT fails, so a trace
    or chat message carrying one would be lost after the answer was sent.
    No user types a NUL, so refusing it with a 422 loses nothing.
    """
    if "\x00" in value:
        raise ValueError("must not contain a NUL character")
    return value


#: Request text that is stored, or may be: refuses NUL at the boundary.
NulFreeStr = Annotated[str, AfterValidator(reject_nul)]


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


class QueryRequest(BaseModel):
    """Body of ``POST /query``."""

    # The user's natural-language question. Context-window limits are
    # enforced implicitly by retrieval.
    question: NulFreeStr = Field(min_length=1)

    # Retrieval depth mode. Phase 2 still sends this through RagService,
    # which maps it to top-k/context-window behavior internally.
    mode: Literal["fast", "medium", "high"] = "medium"

    # Let the model think before this answer (#291): ``True``/``False``
    # override ``LLM_THINKING`` for this one question; ``None`` follows it.
    # Thinking makes the first word arrive much later.
    thinking: bool | None = None

    # Recent chat/artifact hints from the frontend. These are used only
    # to improve retrieval for vague follow-ups like "who is that person?";
    # final answers must still come from retrieved document chunks.
    conversation_context: NulFreeStr | None = None
    artifact_files: list[NulFreeStr] = Field(default_factory=list)

    @field_validator("question")
    @classmethod
    def _reject_blank_question(cls, value: str) -> str:
        """Reject whitespace-only questions before expensive model calls."""
        stripped = value.strip()
        if not stripped:
            raise ValueError("question must not be blank")
        return stripped


class QuerySource(BaseModel):
    """One cited file in a query response.

    Since #157 a source is a *file*, not a chunk: retrieved chunks are
    grouped per file by ``app.services.citations``, weak files are dropped,
    and wiki pages are mapped back to the user's original document. The
    row fields describe the file's best-scoring passage.
    """

    # The user's document path. For a wiki-routed answer this is the raw
    # file the wiki page was compiled from; ``wiki/...`` only appears when
    # a page has no single origin (the corpus index) and nothing else is cited.
    file_path: str
    # Retrieval namespace of the best passage: ``raw`` or ``wiki``.
    namespace: str = "raw"
    # Location of the best passage in ``file_path``. ``None`` when that
    # passage came from a wiki page, whose numbering is not the user's file's.
    page_number: int | None = None
    chunk_index: int | None = None
    # Cosine similarity of the best passage, in [-1, 1].
    score: float | None = None
    # How many retrieved passages came from this file. Default 1 keeps
    # sources persisted before #157 valid.
    passages: int = Field(default=1, ge=1)


class QueryResponse(BaseModel):
    """Body of ``POST /query``."""

    # LLM-generated answer, or the verbatim refusal sentence if the
    # retrieved context didn't contain the answer.
    answer: str

    # Cited files in retrieval order; one entry per file (#157).
    sources: list[QuerySource]

    # Id of this answer's trace (#184), or ``None`` when tracing is off
    # (``TRACE_RETENTION_DAYS=0``). Sending it back with the saved assistant
    # message links the trace to that message. A string, not a UUID, so the
    # streamed ``done`` event can JSON-encode ``model_dump()`` as is.
    trace_id: str | None = None


class BackgroundErrorInfo(BaseModel):
    """Most recent background-job failure captured since startup (#32)."""

    # Logger name of the failing module, e.g. ``app.api.ingest``.
    source: str
    # ``"<log message>: <ExcType>: <exc message>"``, truncated to 300 chars.
    message: str
    # When it was logged (UTC, ISO-8601 on the wire).
    at: datetime


class IngestDefaultsResponse(BaseModel):
    """Body of ``GET /ingest/defaults``: the server's chunking defaults (#160).

    Both values are in **characters** (the splitter is character-based), and
    they apply to every ingest that does not pass its own values: folders
    added under Sources, the folder watcher, ``POST /ingest``, and chat
    uploads whose user never customised chunking.
    """

    chunk_size: int
    chunk_overlap: int


class ModelStatus(BaseModel):
    """Whether one configured Ollama model is pulled (#207).

    ``present`` is ``None`` when Ollama could not be asked (down, or an
    answer that is not a model list), so the UI can tell "waiting for
    Ollama" apart from "run ``ollama pull``".
    """

    role: Literal["embedding", "chat"]
    # The configured name (``EMBEDDING_MODEL`` / ``LLM_MODEL``), as the
    # user would type it after ``ollama pull``.
    name: str
    present: bool | None


class ChatStatus(BaseModel):
    """Which server answers chat calls, and whether it has the model (ADR-011).

    ``model_present`` is ``None`` when the server could not be asked or
    could not list its models; the first-run guide then says "could not
    check" instead of offering a fix. ``host`` names a cloud provider only
    (ADR-011 step c), so it is always ``None`` today. Never a key, never the
    full address of a local server.
    """

    provider: Literal["ollama", "openai_compatible"]
    is_local: bool
    host: str | None = None
    model: str
    model_present: bool | None


class FeatureFlags(BaseModel):
    """Optional features that are switched on (#256).

    The UI reads these from ``/health`` so it never polls a route that
    404s because its feature is off. Flags only: no credentials or paths.
    """

    gmail: bool = False
    google_drive: bool = False


class HealthResponse(BaseModel):
    """Body of ``GET /health``.

    All fields are always present; bools indicate live status of
    each dependency. ``status`` is always ``"ok"`` if the API process
    is responding at all (this endpoint never raises). ``ollama_version``
    is the server's ``/api/version`` string, or ``None`` when unreachable.

    Degraded-state fields (#32): ``hybrid_search`` is ``"degraded"`` when
    the last full-text leg failed (queries silently fell back to
    vector-only), ``"disabled"`` when turned off by config.
    ``last_background_error`` is the latest ingest/sync/watcher/wiki
    failure since startup. ``degraded`` is the single flag the UI uses:
    hybrid degraded, or a background error within the last 15 minutes.

    ``models`` (#207) lists the embedding and chat model with whether each
    is pulled; the first-run guide turns a missing one into its
    ``ollama pull`` command. Empty only for a caller that skips the probe.

    ``llm_model`` / ``llm_num_ctx`` (#206) echo the configured chat model and
    its context size, so the UI can show which hardware tier is in use.

    ``chat`` (ADR-011, #308) names the chat model's provider and whether it
    has the model. With a provider other than Ollama, ``models`` lists only
    the embedding model: Ollama serves nothing else then.
    """

    status: str
    version: str
    ollama: bool
    ollama_version: str | None = None
    db: bool
    llm_model: str = ""
    llm_num_ctx: int = 0
    hybrid_search: Literal["ok", "degraded", "disabled"] = "ok"
    hybrid_search_error: str | None = None
    last_background_error: BackgroundErrorInfo | None = None
    degraded: bool = False
    models: list[ModelStatus] = Field(default_factory=list)
    chat: ChatStatus | None = None
    # Which optional features exist on this server (#256).
    features: FeatureFlags = Field(default_factory=FeatureFlags)


class SourceCreateRequest(BaseModel):
    """Body of ``POST /sources``: a durable, named connection to add."""

    label: NulFreeStr = Field(min_length=1, max_length=255)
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
    title: NulFreeStr | None = None


class MessageCreateRequest(BaseModel):
    """Body of ``POST /conversations/{id}/messages``."""

    # Only end-user-visible turns are persisted; system prompts are
    # rebuilt per query and never stored.
    role: Literal["user", "assistant"]
    content: NulFreeStr = Field(min_length=1)
    sources: list[QuerySource] = Field(default_factory=list)
    # The ``trace_id`` the answer came back with (#184). On an assistant
    # message it links that trace to this message and its conversation, so
    # deleting the chat deletes the trace. Unknown ids are ignored.
    trace_id: UUID | None = None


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


class GmailAuthUrlResponse(BaseModel):
    """Response from `GET /gmail/auth/url`."""

    authorization_url: str


class GmailAuthCallbackResponse(BaseModel):
    """Response from the Gmail OAuth callback endpoint (no tokens inside)."""

    status: str
    token_saved: bool
    token_path: str


class GmailSyncStatus(BaseModel):
    """Sync half of `GET /gmail/status` (#73): the ``gmail_sync_state`` row.

    ``status`` is ``idle`` / ``syncing`` / ``error``; ``last_error`` is
    ``"reauth_required"`` while the loop is paused for a reconnect. The
    cursor itself is not exposed, only whether one exists.
    """

    status: str
    history_id_present: bool
    last_full_sync_at: datetime | None
    last_partial_sync_at: datetime | None
    last_error: str | None
    # #82: live "a sync is running right now" (poll loop or manual), from
    # the in-process lock rather than the row, which can be stale after a
    # crash mid-sync. The Gmail card disables "Sync now" while it is true.
    is_syncing: bool = False


class GmailStatusResponse(BaseModel):
    """Response from `GET /gmail/status` (#72, extended by #73).

    ``reason`` is ``None`` when connected, else ``"not_connected"`` or
    ``"reauth_required"`` (refresh token rejected — weekly in Google's
    "Testing" status; the UI should offer *Reconnect Gmail*).
    """

    connected: bool
    reason: str | None
    token_path: str
    sync: GmailSyncStatus


class GmailDisconnectResponse(BaseModel):
    """Response from `DELETE /gmail` (#82): what "Disconnect & delete" did.

    Local deletion always happens; ``revoked`` / ``revoke_error`` report the
    best-effort Google-side revocation separately so an offline disconnect
    still succeeds and tells the user to revoke access manually.
    """

    revoked: bool
    revoke_error: str | None
    facts_deleted: int
    reminders_deleted: int
    token_deleted: bool


class GmailSyncTriggerResponse(BaseModel):
    """Response from `POST /gmail/sync` (#73): sync started in the background."""

    status: str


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


# --- Reminders (#79) --------------------------------------------------------
#
# ``GET /reminders`` returns ``ReminderOut`` rows (a reminder joined with the
# email fact that grounds it); ``PATCH /reminders/{id}`` takes one of the
# ``Reminder*Action`` bodies, discriminated on ``action`` (CLAUDE.md rule 12).

ReminderState = Literal[
    "needs_review", "scheduled", "due", "done", "dismissed", "snoozed"
]


class ReminderOut(BaseModel):
    """One reminder for the Upcoming panel, with its citation.

    The bill fields (``payee``, ``amount``, ``currency``, ``is_autopay``,
    ``confidence``) and the citation (``evidence``, ``sender``, ``subject``,
    ``received_at``, Gmail ids) come from the reminder's ``email_facts`` row;
    the rest are the reminder's own columns. ``amount`` is a decimal *string*
    (``"184.20"``) so money is never rounded through a JSON float.

    ``user_confirmed_at`` / ``user_edited_at`` (#145) are ``null`` until the
    user confirms or edits the reminder; once either is set, re-extraction
    of the email no longer changes it.
    """

    id: UUID
    fact_id: UUID
    title: str
    state: ReminderState
    due_date: date
    remind_at: datetime
    snooze_until: datetime | None
    overdue: bool
    is_autopay: bool
    payee: str | None
    amount: Decimal | None
    currency: str | None
    confidence: Literal["high", "low"]
    evidence: str
    sender: str
    subject: str
    received_at: datetime
    gmail_message_id: str
    gmail_thread_id: str
    user_confirmed_at: datetime | None = None
    user_edited_at: datetime | None = None
    created_at: datetime
    updated_at: datetime

    @field_serializer("amount")
    def _amount_as_string(self, amount: Decimal | None) -> str | None:
        """Serialise money with exactly two decimals, as a string."""
        return None if amount is None else str(amount.quantize(Decimal("0.01")))


class ReminderListResponse(BaseModel):
    """Response of ``GET /reminders``: rows ordered by ``remind_at``."""

    reminders: list[ReminderOut]


class _ReminderAction(BaseModel):
    """Base for PATCH bodies: unknown fields are rejected, not ignored."""

    model_config = ConfigDict(extra="forbid")


class ReminderConfirmAction(_ReminderAction):
    """``needs_review → scheduled | due`` using the planner's timing rule."""

    action: Literal["confirm"]


class ReminderEditAction(_ReminderAction):
    """Correct the extracted bill; ``None``/omitted fields stay unchanged.

    Edits are written to the reminder's email fact (the reminder has no
    payee/amount/currency columns); the reminder's title, ``dedupe_key``,
    ``remind_at`` and ``overdue`` are then recomputed.
    """

    action: Literal["edit"]
    payee: str | None = Field(default=None, min_length=1, max_length=200)
    amount: Decimal | None = Field(default=None, ge=0, max_digits=12, decimal_places=2)
    currency: str | None = Field(default=None, pattern=r"^[A-Za-z]{3}$")
    due_date: date | None = None

    @field_validator("payee")
    @classmethod
    def _strip_payee(cls, payee: str | None) -> str | None:
        """Trim whitespace; a blank payee is a 422, not an empty name."""
        if payee is None:
            return None
        if not payee.strip():
            raise ValueError("payee must not be blank")
        return payee.strip()

    @field_validator("currency")
    @classmethod
    def _upper_currency(cls, currency: str | None) -> str | None:
        """ISO 4217 codes are stored upper-case (``aud`` → ``AUD``)."""
        return currency.upper() if currency else currency

    @model_validator(mode="after")
    def _at_least_one_field(self) -> "ReminderEditAction":
        """An edit with nothing to change is a client bug → 422."""
        if all(
            v is None for v in (self.payee, self.amount, self.currency, self.due_date)
        ):
            raise ValueError(
                "edit needs at least one of payee/amount/currency/due_date"
            )
        return self


class ReminderDoneAction(_ReminderAction):
    """Mark the bill handled (paid). Terminal."""

    action: Literal["done"]


class ReminderDismissAction(_ReminderAction):
    """Hide the reminder (not a bill, or not wanted). Terminal."""

    action: Literal["dismiss"]


class ReminderSnoozeAction(_ReminderAction):
    """Hide until ``snooze_until``; the scheduler then flips it back to ``due``.

    ``snooze_until`` must carry a UTC offset (naive → 422); "must be in the
    future" is checked by the route against the planner's clock.
    """

    action: Literal["snooze"]
    snooze_until: AwareDatetime


ReminderUpdateRequest = Annotated[
    ReminderConfirmAction
    | ReminderEditAction
    | ReminderDoneAction
    | ReminderDismissAction
    | ReminderSnoozeAction,
    Field(discriminator="action"),
]


# ---------------------------------------------------------------------------
# Indexed files (#183)
#
# Response models for the user-facing, read-only ``/knowledge/*`` routes
# (``app/api/knowledge.py``). Documents are named by the path a citation
# uses; no model here carries an id, source id or embedding.
# ---------------------------------------------------------------------------


class KnowledgeWikiSummary(BaseModel):
    """Whether the compiled wiki matches the documents.

    ``state`` follows the ``/wiki/status`` staleness rule (#52, #175), with
    ``not_compiled`` split out for display. ``pages`` excludes the corpus
    index; ``compiled_at`` is the last compile, ``None`` if never.
    """

    state: Literal["not_compiled", "stale", "up_to_date"]
    pages: int
    compiled_at: datetime | None = None


class KnowledgeContextualSummary(BaseModel):
    """Contextual retrieval (#169) as indexed: the flag and its coverage."""

    # ``CONTEXTUAL_RETRIEVAL_ENABLED`` now; applies to the next ingest.
    enabled: bool
    # Documents with at least one situating line. Below ``files`` while the
    # flag is on means some files were indexed before it (sync to rebuild).
    files_with_context: int


class KnowledgeSummaryResponse(BaseModel):
    """Body of ``GET /knowledge/summary``: one line of "what is indexed"."""

    # Distinct documents and their passages (``raw`` chunks only).
    files: int
    passages: int
    wiki: KnowledgeWikiSummary
    contextual_retrieval: KnowledgeContextualSummary


class KnowledgeFile(BaseModel):
    """One indexed document: path, passage count, last indexed, wiki flag."""

    file_path: str
    passages: int
    # Newest passage's ``indexed_at``: when the file was last (re-)indexed.
    indexed_at: datetime
    has_wiki_page: bool


class KnowledgeFilesResponse(BaseModel):
    """Body of ``GET /knowledge/files``, ordered by path."""

    files: list[KnowledgeFile]


class KnowledgePassage(BaseModel):
    """One passage of a document as the retriever sees it."""

    page_number: int
    chunk_index: int
    text: str


class KnowledgePassagesResponse(BaseModel):
    """Body of ``GET /knowledge/files/passages``: one page, in reading order.

    ``total`` counts every passage of the file, so a client knows whether
    another page exists (``offset + len(passages) < total``).
    """

    file_path: str
    total: int
    offset: int
    limit: int
    passages: list[KnowledgePassage]


# ---------------------------------------------------------------------------
# Admin / system API (#161)
#
# Response models for ``/admin/*`` (see ``app/api/admin.py``). Kept as their
# own block so the system API's contract is readable in one place and is
# never mistaken for something the frontend consumes.
# ---------------------------------------------------------------------------


class AdminStatsResponse(BaseModel):
    """Body of ``GET /admin/stats``: what this install currently holds."""

    conversations: int
    messages: int
    sources: int
    # Keyed by chunk namespace (``raw`` = the user's documents, ``wiki`` =
    # compiled pages); both keys are always present, zero when empty.
    chunks: dict[str, int]
    files: dict[str, int]
    email_facts: int
    reminders: int
    # Stored answer traces (#184).
    traces: int
    # Live state of the background jobs: ``ingest``, ``wiki``, ``watcher``.
    jobs: dict[str, str]


class AdminIndexedFile(BaseModel):
    """One searchable file (or compiled wiki page) and its chunk count."""

    file_path: str
    namespace: str
    chunks: int


class AdminFilesResponse(BaseModel):
    """Body of ``GET /admin/files``."""

    files: list[AdminIndexedFile]


class AdminChunk(BaseModel):
    """One indexed chunk: its text and metadata, never its embedding."""

    file_path: str
    namespace: str
    page_number: int
    chunk_index: int
    source_type: str
    indexed_at: datetime
    content: str


class AdminChunksResponse(BaseModel):
    """Body of ``GET /admin/chunks``, in reading order."""

    chunks: list[AdminChunk]


class AdminClearConversationsResponse(BaseModel):
    """Rows removed by ``DELETE /admin/conversations``."""

    conversations: int
    messages: int
    # Every answer trace goes too, linked to a chat or not (#184).
    traces: int


class AdminClearIndexResponse(BaseModel):
    """Rows removed by ``DELETE /admin/index``; ``sources`` is 0 unless ``all``."""

    chunks: int
    sources: int


class AdminClearRemindersResponse(BaseModel):
    """Rows removed by ``DELETE /admin/reminders``."""

    email_facts: int
    reminders: int


class AdminResetResponse(BaseModel):
    """Rows removed by ``POST /admin/reset``, across every data table."""

    conversations: int
    messages: int
    chunks: int
    sources: int
    email_facts: int
    reminders: int
    traces: int


# ---------------------------------------------------------------------------
# Answer traces (#184)
# ---------------------------------------------------------------------------

#: How an answer ended. ``greeting`` is the canned small-talk reply (no
#: retrieval); ``stopped`` is a stream the client closed before ``done``.
TraceOutcome = Literal["answered", "refused", "greeting", "error", "stopped"]
#: Routing tiers in the order they are tried (``RagService._context_tiers``):
#: this chat's uploaded files, compiled wiki pages, then raw documents.
TraceTierName = Literal["artifact", "wiki", "raw"]
#: What happened in one tier: ``empty`` (nothing retrieved, no model call),
#: ``refused`` (the model said the refusal sentence; the next tier was
#: tried), ``answered``, or ``unfinished`` (the answer failed or the stream
#: was closed while the model was still writing from this tier).
TraceTierResult = Literal["empty", "refused", "answered", "unfinished"]


#: The agentic check's verdict on one round (#171): ``sufficient`` or
#: ``insufficient`` from the model, ``failed`` when its reply was unusable or
#: the call raised, ``timeout`` when ``AGENTIC_TIME_BUDGET_SECONDS`` ran out.
TraceVerdict = Literal["sufficient", "insufficient", "failed", "timeout"]


class TraceRound(BaseModel):
    """One agentic check of a tier's passages and what followed it (#171).

    Stored inside its tier in the ``tiers`` JSONB column, so traces written
    before #171 (no rounds) still read back.

    References only (#254), like the rest of the trace: the model's
    "what is missing" sentence is not kept, and the query it wrote is kept
    as a length and a short hash, never as text. Both are written by the
    model while reading the passages and can restate document content. The
    fingerprint still shows whether a search happened, roughly how long the
    query was, and whether two rounds searched the same thing.
    """

    # The round whose passages were judged; round 1 is the ordinary search.
    round: int
    verdict: TraceVerdict
    # Characters in the query searched next, after cleaning; ``None`` if no
    # search followed.
    search_query_chars: int | None = None
    # First 12 hex digits of that query's SHA-256; ``None`` if no search.
    search_query_hash: str | None = None
    # The search after this check was cut off by AGENTIC_TIME_BUDGET_SECONDS.
    search_timed_out: bool = False
    # Passages that search added that the context did not have yet.
    added_passages: int = 0
    # Wall-clock time of the check call.
    check_ms: float


class TraceTier(BaseModel):
    """One routing tier that was retrieved for a question, and what it did."""

    tier: TraceTierName
    # Passages it retrieved, over every round; 0 means the tier was empty.
    passages: int
    result: TraceTierResult
    # Agentic checks run on this tier, in order (#171); empty when off.
    rounds: list[TraceRound] = Field(default_factory=list)


class TracePassage(BaseModel):
    """A *reference* to one retrieved passage; its text is never stored.

    Enough to find the chunk again (``namespace``, ``file_path``,
    ``page_number``, ``chunk_index``) while it is still indexed; once the
    file is deleted from its source the reference simply stops resolving.
    """

    tier: TraceTierName
    namespace: str
    file_path: str
    page_number: int | None = None
    chunk_index: int | None = None
    # Cosine similarity of the passage (higher is better); ``None`` if the
    # retriever gave none.
    score: float | None = None
    # 1-based position in the tier's context list: the RRF-fused rank when
    # hybrid search is on, the cosine rank when it is off.
    rank: int
    # Whether the passage's file is among the answer's citations.
    cited: bool
    # The agentic round whose search found it (#171); 1 = the first search.
    round: int = 1


class TraceTimings(BaseModel):
    """Milliseconds per stage of one answer.

    ``hyde_ms``, ``embed_ms``, ``retrieve_ms`` and ``generate_ms`` are
    exclusive (embedding inside retrieval is counted once, as ``embed_ms``)
    so they add up to ``total_ms`` apart from a little bookkeeping time.
    ``first_token_ms`` is a point in time, not a stage: how long the user
    waited for the first visible token of a streamed answer.
    """

    hyde_ms: float | None = None
    embed_ms: float = 0.0
    retrieve_ms: float = 0.0
    generate_ms: float = 0.0
    first_token_ms: float | None = None
    total_ms: float = 0.0


class AnswerTrace(BaseModel):
    """Why one answer came out the way it did: the full trace record."""

    id: UUID
    created_at: datetime
    question: str
    mode: str
    top_k: int
    # ``True`` for ``POST /query/stream``, ``False`` for ``POST /query``.
    streamed: bool
    outcome: TraceOutcome
    # Tier whose context produced the answer; ``None`` unless answered.
    answer_tier: TraceTierName | None = None
    refused: bool
    # The wiki tier was tried and the model refused from it.
    wiki_refused: bool
    # Exception type name when ``outcome`` is ``error`` (never its message).
    error: str | None = None
    tiers: list[TraceTier] = Field(default_factory=list)
    passages: list[TracePassage] = Field(default_factory=list)
    timings: TraceTimings
    # Retrieval switches and models in force, e.g. ``hybrid_search``, ``hyde``.
    config: dict[str, Any] = Field(default_factory=dict)


class AdminTrace(AnswerTrace):
    """Body of ``GET /admin/traces/{id}``: the trace plus its chat links."""

    # Set once the answer was saved to a conversation with its ``trace_id``.
    conversation_id: UUID | None = None
    message_id: UUID | None = None


class AdminTraceSummary(BaseModel):
    """One row of ``GET /admin/traces``: enough to pick a trace to open."""

    id: UUID
    created_at: datetime
    question: str
    mode: str
    streamed: bool
    outcome: TraceOutcome
    answer_tier: TraceTierName | None = None
    refused: bool
    wiki_refused: bool
    total_ms: float
    first_token_ms: float | None = None
    # Passages retrieved across all tiers, and how many of them were cited.
    passages: int
    cited: int
    conversation_id: UUID | None = None
    message_id: UUID | None = None


class AdminTracesResponse(BaseModel):
    """Body of ``GET /admin/traces``, newest first."""

    traces: list[AdminTraceSummary]


# ---------------------------------------------------------------------------
# Admin page: conversations (#185)
# ---------------------------------------------------------------------------


class AdminConversationSummary(BaseModel):
    """One row of ``GET /admin/conversations``."""

    id: UUID
    title: str
    created_at: datetime
    # Bumped by every saved turn; the list is ordered by it, newest first.
    updated_at: datetime
    message_count: int
    # When the newest message was saved; ``None`` for an empty chat.
    last_message_at: datetime | None = None


class AdminConversationsResponse(BaseModel):
    """Body of ``GET /admin/conversations``: one page plus the overall count."""

    conversations: list[AdminConversationSummary]
    # Every conversation, not just this page, so the page can offer "more".
    total: int


class AdminMessage(BaseModel):
    """One stored turn, with the citations saved in ``messages.sources``."""

    id: UUID
    role: str
    content: str
    sources: list[QuerySource] = Field(default_factory=list)
    created_at: datetime
    # The answer trace linked to this message (#184, #227), if there is one.
    trace_id: UUID | None = None


class AdminConversationDetail(BaseModel):
    """Body of ``GET /admin/conversations/{id}``: every turn, oldest first."""

    id: UUID
    title: str
    created_at: datetime
    updated_at: datetime
    messages: list[AdminMessage]
