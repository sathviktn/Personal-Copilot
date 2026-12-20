"""Application configuration loaded from environment / .env via Pydantic.

This module exposes a singleton `settings` (an instance of :class:`Settings`)
that the rest of the codebase imports for every tunable value — embedding
model name, Ollama URL, Postgres DSN, chunking parameters, etc.

Two non-obvious design choices live here:

1. ``env_file`` is a *tuple* of two relative paths. Pydantic walks them in
   order and stops at the first existing file. This lets the same
   ``Settings`` class work both when pytest is launched from ``backend/``
   (where ``../.env`` resolves to the repo-root ``.env``) and when the app
   is launched from the repo root (where ``.env`` resolves locally). Without
   this, the test runner would silently fall back to defaults and quietly
   point at a different database than the dev process.

2. Each field uses ``AliasChoices`` to accept *multiple* environment-variable
   names. This avoids a churning rename: the project's ``.env`` ships keys
   like ``EMBEDDING_MODEL`` and ``DATABASE_URL`` (industry-standard names),
   while the Python code uses shorter snake_case (``embed_model``,
   ``postgres_dsn``). Both bind to the same field; neither has to change.
   Two fields also accept an older spelling, kept so an existing env file
   keeps working (#255): ``EMBED_MODEL`` for ``EMBEDDING_MODEL`` and
   ``POSTGRES_DSN`` for ``DATABASE_URL``. The documented names are the
   second ones; when both are set, the first name in ``AliasChoices`` wins.
"""

import tomllib
from datetime import time
from pathlib import Path
from typing import Literal, Self
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import AliasChoices, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

#: Chat modes the agentic retrieval loop may run in (#171); never ``fast``.
AgenticMode = Literal["medium", "high"]
AGENTIC_MODES: tuple[AgenticMode, ...] = ("medium", "high")

#: Kinds of chat-model server the app can talk to (ADR-011).
LlmProvider = Literal["ollama", "openai_compatible"]
LLM_PROVIDERS: tuple[LlmProvider, ...] = ("ollama", "openai_compatible")

#: Host names that count as "this computer" for a chat-model address
#: (ADR-011, "What counts as local"). ``host.docker.internal`` is how the
#: Compose stack reaches the host. Another computer on the home network is
#: *not* local: passages would cross the network (resolved question 2).
LOCAL_CHAT_HOSTS: frozenset[str] = frozenset(
    {"localhost", "127.0.0.1", "::1", "host.docker.internal"}
)


def is_local_address(url: str) -> bool:
    """Whether ``url``'s host is one of :data:`LOCAL_CHAT_HOSTS`.

    ``urlsplit`` lowercases the host and strips IPv6 brackets, so
    ``http://[::1]:1234`` and ``http://LOCALHOST`` both match. Anything that
    does not parse to a host (``not a url``) is not local.
    """
    try:
        host = urlsplit(url.strip()).hostname
    except ValueError:  # e.g. an unbalanced IPv6 bracket
        return False
    return host in LOCAL_CHAT_HOSTS


def _read_project_version() -> str:
    """Return ``[project].version`` from ``backend/pyproject.toml`` (#37).

    ``pyproject.toml`` is the single source of truth for the app version;
    ``frontend/package.json`` and the README badge must match it (a test
    enforces this). Read with the stdlib ``tomllib`` rather than
    ``importlib.metadata`` because this is a uv *virtual* project — it is
    never installed as a distribution, so no package metadata exists. The
    Dockerfile copies ``pyproject.toml`` next to ``app/`` for this reason.
    """
    pyproject = Path(__file__).resolve().parents[2] / "pyproject.toml"
    with pyproject.open("rb") as handle:
        return tomllib.load(handle)["project"]["version"]


# Surfaced in ``/health`` so the frontend can warn when API and UI fall
# out of sync after a deploy. See docs/releasing.md for the bump procedure.
APP_VERSION = _read_project_version()


class Settings(BaseSettings):
    """Strongly-typed settings object, populated from env vars / .env.

    Field defaults are tuned for local development on an M5 MacBook with
    Ollama running on the loopback interface. Production deployments
    override every field via environment variables — the defaults are
    intentionally never deployment-correct so a misconfigured prod box
    crashes loudly rather than silently using dev settings.
    """

    # Pydantic v2 settings configuration. ``extra="ignore"`` is the
    # important one: it lets unrelated env vars (HOME, PATH, etc.) coexist
    # with our config without raising.
    model_config = SettingsConfigDict(
        env_file=("../.env", ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Characters per chunk fed into LangChain's character splitter. The
    # default is intentionally small for local demos; larger corpora can
    # raise CHUNK_SIZE without changing code.
    chunk_size: int = Field(
        default=400,
        gt=0,
        validation_alias=AliasChoices("CHUNK_SIZE", "chunk_size"),
    )

    # Character overlap between adjacent chunks. The overlap is what
    # stops a sentence at a chunk boundary from being unfindable.
    chunk_overlap: int = Field(
        default=50,
        ge=0,
        validation_alias=AliasChoices("CHUNK_OVERLAP", "chunk_overlap"),
    )

    # Maximum size for each browser-uploaded file. The upload endpoint
    # streams files to disk and rejects anything over this limit before
    # ingestion so one huge PDF cannot exhaust local memory or disk.
    max_upload_file_mb: int = Field(
        default=10,
        gt=0,
        validation_alias=AliasChoices("MAX_UPLOAD_FILE_MB", "max_upload_file_mb"),
    )

    # Caps on one ``POST /ingest/upload`` request as a whole (#101, S4): the
    # per-file cap above alone let one request stage any number of files.
    # The browser's folder picker sends *every* file in the folder (images
    # and hidden files included; unsupported ones become "skipped" rows), so
    # the defaults leave room for a real notes folder: 1,000 files is what
    # the form parser allowed before (its own default limit), and 200 MB is
    # twenty files at the per-file cap. The total is the whole request body,
    # form overhead included. Both answer 413 before anything is staged
    # (``app.core.request_guards`` and ``app.api.ingest``). For a bigger
    # folder, add it as a Source by path instead: that path is not uploaded.
    max_upload_files: int = Field(
        default=1000,
        ge=1,
        le=10_000,
        validation_alias=AliasChoices("MAX_UPLOAD_FILES", "max_upload_files"),
    )
    max_upload_total_mb: int = Field(
        default=200,
        gt=0,
        validation_alias=AliasChoices("MAX_UPLOAD_TOTAL_MB", "max_upload_total_mb"),
    )

    # Minimum cosine similarity required for a retrieved chunk to reach
    # the LLM context. Keeps irrelevant nearest-neighbour rows from
    # making the "no results" path unreachable on non-empty databases.
    retrieval_min_score: float = Field(
        default=0.5,
        ge=-1.0,
        le=1.0,
        validation_alias=AliasChoices("RETRIEVAL_MIN_SCORE", "retrieval_min_score"),
    )

    # Citation display rule (#157), applied per file after deduplication:
    # a cited file is dropped when its best cosine score is below
    # RETRIEVAL_MIN_SCORE or more than this margin under the best cited
    # file's score. The first-ranked file is always kept. Only what the UI shows as a
    # citation is filtered; the model's context is unchanged.
    citation_score_margin: float = Field(
        default=0.15,
        ge=0.0,
        le=2.0,
        validation_alias=AliasChoices("CITATION_SCORE_MARGIN", "citation_score_margin"),
    )

    # Phase 3 hybrid search: run a Postgres full-text ranking beside the
    # pgvector ranking and merge with Reciprocal Rank Fusion. On by
    # default — exact identifiers (project names, acronyms) are common in
    # personal corpora and dense embeddings alone miss them.
    hybrid_search_enabled: bool = Field(
        default=True,
        validation_alias=AliasChoices("HYBRID_SEARCH_ENABLED", "hybrid_search_enabled"),
    )

    # RRF constant from Cormack et al. (SIGIR 2009). 60 is the published
    # default and needs no tuning at personal-corpus scale.
    rrf_k: int = Field(
        default=60,
        ge=1,
        validation_alias=AliasChoices("RRF_K", "rrf_k"),
    )

    # Phase 3 HyDE (Gao et al., ACL 2023): embed an LLM-generated
    # hypothetical answer instead of the raw question. Off by default —
    # it adds one full LLM round-trip per query, which is a real latency
    # cost on a local 14B model. Flip on to trade speed for recall.
    hyde_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices("HYDE_ENABLED", "hyde_enabled"),
    )

    # Contextual retrieval (#169): at ingest, the chat model writes one line
    # situating each raw chunk in its document; the line is embedded and
    # searched with the chunk, never shown. Off by default: it costs one model
    # call per document (batched) at ingest, and it applies to files indexed
    # while it is on, so after flipping it, sync each source to rebuild
    # (GET /knowledge/summary reports how many files carry context).
    contextual_retrieval_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "CONTEXTUAL_RETRIEVAL_ENABLED", "contextual_retrieval_enabled"
        ),
    )

    # Agentic retrieval (#171): before answering, the chat model judges
    # whether the retrieved passages are enough; if not, it writes a new
    # search query and the tier is searched again, the new passages added
    # to the context. Off by default until the golden set shows a gain
    # (docs/evaluation.md). Never runs in Fast mode.
    agentic_retrieval_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "AGENTIC_RETRIEVAL_ENABLED", "agentic_retrieval_enabled"
        ),
    )
    # Searches per question, the first one included: 2 = at most one search
    # again. Each round past the first costs one model call (the check)
    # plus one retrieval, so the cap is low and hard.
    agentic_max_rounds: int = Field(
        default=2,
        ge=1,
        le=5,
        validation_alias=AliasChoices("AGENTIC_MAX_ROUNDS", "agentic_max_rounds"),
    )
    # Wall-clock cap on the loop (checks + searches again), in seconds. A
    # check still running when it runs out is abandoned and the answer is
    # written from the passages found so far.
    agentic_time_budget_seconds: float = Field(
        default=30.0,
        gt=0,
        le=600,
        validation_alias=AliasChoices(
            "AGENTIC_TIME_BUDGET_SECONDS", "agentic_time_budget_seconds"
        ),
    )
    # Chat modes the loop runs in when enabled. Fast is never allowed: its
    # point is one search and one short answer.
    agentic_retrieval_modes: list[AgenticMode] = Field(
        default_factory=lambda: list(AGENTIC_MODES),
        validation_alias=AliasChoices(
            "AGENTIC_RETRIEVAL_MODES", "agentic_retrieval_modes"
        ),
    )

    # Maximum number of files embedded at the same time during folder
    # ingestion. Ollama runs locally, so a small cap improves throughput
    # without swamping the model server or opening too many DB sessions.
    ingest_concurrency: int = Field(
        default=4,
        ge=1,
        validation_alias=AliasChoices("INGEST_CONCURRENCY", "ingest_concurrency"),
    )

    # Maximum number of wiki pages generated against Ollama at once. Wiki
    # compilation fans out per source file, so this cap prevents one large
    # corpus from flooding the local model server.
    wiki_compile_concurrency: int = Field(
        default=2,
        ge=1,
        validation_alias=AliasChoices(
            "WIKI_COMPILE_CONCURRENCY", "wiki_compile_concurrency"
        ),
    )

    # Off by default: an automatic wiki recompile after every ingest/watcher
    # change queues chat prompts behind a local LLM job (wiki compilation
    # fans out one generation call per source file against the chat model).
    # Raw-document RAG ingestion is unaffected either way; flip this on to
    # get the old auto-refresh behaviour, or compile explicitly via
    # ``POST /wiki/compile``.
    wiki_auto_compile_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "WIKI_AUTO_COMPILE_ENABLED", "wiki_auto_compile_enabled"
        ),
    )

    # Base URL of the Ollama HTTP server (model serving + embeddings).
    ollama_base_url: str = Field(
        default="http://127.0.0.1:11434",
        validation_alias=AliasChoices("OLLAMA_BASE_URL", "ollama_base_url"),
    )

    # Embedding model. MUST be 768-dim to match the ``vector(768)`` column
    # on ``chunks.embedding``. Swapping models means a re-ingest of every
    # document — query vectors and stored vectors must come from the same
    # model.
    embed_model: str = Field(
        default="nomic-embed-text",
        validation_alias=AliasChoices("EMBED_MODEL", "EMBEDDING_MODEL", "embed_model"),
    )

    # Generation model for answers, the wiki compiler, agentic checks and bill
    # extraction. qwen3.5:9b since #304: on the 42-question golden set it
    # matched or beat qwen3:14b in every mode at 1.5 to 3.3 times the speed,
    # depending on the mode (docs/evaluation.md, "Chat models (#291)"). The
    # prompts were written against qwen3:14b; other models may need prompt
    # tweaks.
    llm_model: str = Field(
        default="qwen3.5:9b",
        validation_alias=AliasChoices("LLM_MODEL", "llm_model"),
    )

    # Which kind of server answers chat calls (ADR-011, #308). ``ollama``
    # keeps every call exactly as before; ``openai_compatible`` speaks the
    # OpenAI-style chat protocol (LM Studio, llama.cpp's server, vLLM).
    # Strict: any other value stops startup, so an old ``LLM_PROVIDER=openai``
    # line never quietly picks a provider. Embeddings stay on Ollama always.
    llm_provider: LlmProvider = Field(
        default="ollama",
        validation_alias=AliasChoices("LLM_PROVIDER", "llm_provider"),
    )

    # Address of the chat-model server. Empty with ``ollama`` means
    # ``OLLAMA_BASE_URL``; ``openai_compatible`` needs one (for example
    # ``http://127.0.0.1:1234/v1``). Local hosts only until ADR-011 step (c)
    # adds the cloud opt-in: anything else stops startup.
    llm_base_url: str = Field(
        default="",
        validation_alias=AliasChoices("LLM_BASE_URL", "llm_base_url"),
    )

    # Hidden model "thinking" for chat answers (#291). Off by default: it
    # made each answer about ten times slower on the reference machine
    # (#155). On, the answer model reasons before it writes; one question
    # can still override this from the chat (``thinking`` on /query). The
    # JSON calls, HyDE, contextual retrieval and wiki compile never think.
    llm_thinking: bool = Field(
        default=False,
        validation_alias=AliasChoices("LLM_THINKING", "llm_thinking"),
    )

    # One context window (tokens) for EVERY call to ``llm_model``: chat in
    # all three modes, HyDE, wiki compile and bill extraction (#158).
    # Ollama keeps one loaded instance per ``num_ctx``, so any call with a
    # different size unloads and reloads the 9 GB model (7-14 s). Sizing
    # for the largest request, High mode: 20 chunks x 400 characters is
    # ~2,000 tokens at ~4 chars/token; allow 1.5x for splitter overshoot
    # plus ~25 tokens of <document> wrapper each (~3,500), system prompt
    # and style (~300), the last 6 chat turns (~1,500) and a long answer
    # (~1,500): ~6,800, so 8,192 fits with headroom. 32k (the old High
    # size) needed 14.4 GB of VRAM and slowed every token.
    llm_num_ctx: int = Field(
        default=8192,
        ge=2048,
        le=131072,
        validation_alias=AliasChoices("LLM_NUM_CTX", "llm_num_ctx"),
    )

    # Postgres DSN in sync form (``postgresql://...``). ``core.database``
    # rewrites this to ``postgresql+asyncpg://...`` at engine-creation
    # time so the same env var works for ``psql`` from a shell and the
    # async engine in the FastAPI process.
    postgres_dsn: str = Field(
        default="postgresql://copilot:copilot@localhost:5432/copilot",
        validation_alias=AliasChoices("POSTGRES_DSN", "DATABASE_URL", "postgres_dsn"),
    )

    # Default local document root used by watcher/wiki endpoints when the
    # caller does not supply a path. The frontend still sends explicit
    # absolute paths for ingestion because browsers cannot reveal them.
    docs_folder: str = Field(
        default="./workspace",
        validation_alias=AliasChoices("DOCS_FOLDER", "docs_folder"),
    )

    # Folder allowlist for ``POST /ingest`` and ``POST /sources`` (#25).
    # The API is unauthenticated, so without this any client could make
    # the backend read any folder the OS user can read. Empty (the default)
    # means "DOCS_FOLDER + the user's home directory"; a non-empty JSON list
    # *replaces* those defaults. Enforced in ``app.core.path_policy`` after
    # resolving symlinks and ``..``.
    allowed_ingest_roots: list[str] = Field(
        default=[],
        validation_alias=AliasChoices("ALLOWED_INGEST_ROOTS", "allowed_ingest_roots"),
    )

    # Google Drive OAuth stays opt-in for Phase 2.x. Empty credentials
    # keep the connector disabled while still allowing deterministic
    # auth-service tests with explicitly injected values.
    google_drive_client_id: str = Field(
        default="",
        validation_alias=AliasChoices("GOOGLE_CLIENT_ID", "google_drive_client_id"),
    )
    google_drive_client_secret: str = Field(
        default="",
        validation_alias=AliasChoices(
            "GOOGLE_CLIENT_SECRET", "google_drive_client_secret"
        ),
    )
    google_drive_redirect_uri: str = Field(
        default="http://localhost:8000/google-drive/auth/callback",
        validation_alias=AliasChoices(
            "GOOGLE_REDIRECT_URI", "google_drive_redirect_uri"
        ),
    )
    google_drive_token_path: str = Field(
        default="./workspace/.google-drive-token.json",
        validation_alias=AliasChoices(
            "GOOGLE_DRIVE_TOKEN_PATH", "google_drive_token_path"
        ),
    )
    google_drive_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices("GOOGLE_DRIVE_ENABLED", "google_drive_enabled"),
    )

    # Gmail (#72, Phase 3). Off by default; every /gmail/* route 404s until
    # enabled. Reuses GOOGLE_CLIENT_ID/SECRET; separate token file and
    # redirect URI so Drive and Gmail never share a token.
    gmail_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices("GMAIL_ENABLED", "gmail_enabled"),
    )
    gmail_redirect_uri: str = Field(
        default="http://localhost:8000/gmail/auth/callback",
        validation_alias=AliasChoices("GMAIL_REDIRECT_URI", "gmail_redirect_uri"),
    )
    gmail_token_path: str = Field(
        default=".local/gmail-token.json",
        validation_alias=AliasChoices("GMAIL_TOKEN_PATH", "gmail_token_path"),
    )

    # Gmail sync (#73, docs/proactive-assistant.md §2). The first full sync
    # is bounded to a lookback window (decision 3: 60 days); after that the
    # loop polls ``users.history.list`` every N minutes. ``messages.get``
    # with ``format=full`` costs 60 quota units against a 6,000/user/minute
    # budget, so the full sync is throttled well under that (90 × 60 = 5,400).
    gmail_initial_lookback_days: int = Field(
        default=60,
        ge=1,
        validation_alias=AliasChoices(
            "GMAIL_INITIAL_LOOKBACK_DAYS", "gmail_initial_lookback_days"
        ),
    )
    gmail_poll_interval_minutes: int = Field(
        default=15,
        ge=1,
        validation_alias=AliasChoices(
            "GMAIL_POLL_INTERVAL_MINUTES", "gmail_poll_interval_minutes"
        ),
    )
    gmail_max_gets_per_minute: int = Field(
        default=90,
        ge=1,
        validation_alias=AliasChoices(
            "GMAIL_MAX_GETS_PER_MINUTE", "gmail_max_gets_per_minute"
        ),
    )

    # Bill extraction (#76). The model's self-reported confidence is
    # advisory: a fact is stored as "high" (→ scheduled reminder) only when
    # every deterministic validator passes AND the model reports at least
    # this much. Below it the fact lands in "needs review". The extractor
    # version is derived (model + prompt/schema hash), not configured.
    extractor_min_model_confidence: float = Field(
        default=0.7,
        ge=0.0,
        le=1.0,
        validation_alias=AliasChoices(
            "EXTRACTOR_MIN_MODEL_CONFIDENCE", "extractor_min_model_confidence"
        ),
    )

    # Reminder timing (#77, decision 4 in docs/proactive-assistant.md): ONE
    # global setting — remind ``REMINDER_LEAD_DAYS`` before the due date at
    # ``REMINDER_TIME_OF_DAY`` wall-clock time in ``REMINDER_TIMEZONE``. The
    # planner converts that local instant to UTC with ``zoneinfo`` so DST
    # transitions are handled. Per-reminder overrides are out of scope (M5).
    reminder_lead_days: int = Field(
        default=1,
        ge=0,
        validation_alias=AliasChoices("REMINDER_LEAD_DAYS", "reminder_lead_days"),
    )
    reminder_time_of_day: time = Field(
        default=time(9, 0),
        validation_alias=AliasChoices("REMINDER_TIME_OF_DAY", "reminder_time_of_day"),
    )
    reminder_timezone: str = Field(
        default="Australia/Melbourne",
        validation_alias=AliasChoices("REMINDER_TIMEZONE", "reminder_timezone"),
    )

    # Reminder scheduler (#78): how often the loop flips ``scheduled → due``
    # and ``snoozed → due``. 60 s keeps "fires at 09:00" accurate to the
    # minute at negligible cost (one indexed UPDATE per tick). The first
    # tick runs immediately at startup regardless of this value.
    reminder_scheduler_interval_seconds: int = Field(
        default=60,
        ge=1,
        validation_alias=AliasChoices(
            "REMINDER_SCHEDULER_INTERVAL_SECONDS",
            "reminder_scheduler_interval_seconds",
        ),
    )

    # Answer traces (#184): one row per question recording why the answer
    # came out the way it did (tier, passage references, stage timings).
    # Kept this many days; ``0`` turns tracing off and the next prune
    # removes every stored trace. The prune runs at startup and then every
    # ``TRACE_PRUNE_INTERVAL_MINUTES``.
    trace_retention_days: int = Field(
        default=30,
        ge=0,
        le=3650,
        validation_alias=AliasChoices("TRACE_RETENTION_DAYS", "trace_retention_days"),
    )
    trace_prune_interval_minutes: int = Field(
        default=60,
        ge=1,
        validation_alias=AliasChoices(
            "TRACE_PRUNE_INTERVAL_MINUTES", "trace_prune_interval_minutes"
        ),
    )

    # System/admin API (#161): inspect, clear and reset routes under
    # ``/admin/*`` for testing and operations. Off by default: every admin
    # route 404s, exactly like the Gmail and Drive routes. Turning it on
    # also requires a token of at least ``ADMIN_TOKEN_MIN_LENGTH`` characters
    # (see ``app/api/admin.py``); a shorter one keeps the routes hidden
    # rather than exposing a guessable door. The token is needed even on
    # localhost because a web page in the user's browser can send requests
    # to 127.0.0.1 (docs/security.md, #98/#99).
    admin_api_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices("ADMIN_API_ENABLED", "admin_api_enabled"),
    )
    admin_api_token: str = Field(
        default="",
        validation_alias=AliasChoices("ADMIN_API_TOKEN", "admin_api_token"),
    )

    # MCP server (#172): read-only search / ask / list-sources tools for MCP
    # clients such as Claude Desktop and Claude Code, over stdio only (the
    # client starts ``python -m app.mcp_server``; nothing listens on the
    # network). Off by default because whatever client the user connects
    # receives passages of their documents, and a cloud assistant as the
    # client takes them off the machine (docs/mcp.md, docs/security.md).
    # While off, the entry point exits before serving anything.
    mcp_server_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices("MCP_SERVER_ENABLED", "mcp_server_enabled"),
    )
    # Size caps on what one tool call can return to the client's model:
    # the search hit count when the client asks for none, the most it may
    # ask for, and the longest passage text per hit (characters; longer
    # passages are cut and flagged ``truncated``). Chunks are CHUNK_SIZE
    # characters, so the passage cap only bites on unusually long chunks.
    mcp_search_top_k: int = Field(
        default=5,
        ge=1,
        validation_alias=AliasChoices("MCP_SEARCH_TOP_K", "mcp_search_top_k"),
    )
    mcp_search_max_top_k: int = Field(
        default=10,
        ge=1,
        le=50,  # the same ceiling POST /query puts on top_k
        validation_alias=AliasChoices("MCP_SEARCH_MAX_TOP_K", "mcp_search_max_top_k"),
    )
    mcp_passage_max_chars: int = Field(
        default=1000,
        ge=100,
        validation_alias=AliasChoices("MCP_PASSAGE_MAX_CHARS", "mcp_passage_max_chars"),
    )

    # Root log level, applied at startup by the API lifespan and the MCP
    # server (app.core.log_config, #255). Case-insensitive; anything else
    # fails at startup instead of silently logging at the wrong level.
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = Field(
        default="INFO",
        validation_alias=AliasChoices("LOG_LEVEL", "log_level"),
    )

    # CORS origins allowed to call the local API. The default is exactly the
    # two frontends the project serves (#258): the Vite dev server (:5175,
    # vite.config.ts) and the Docker Compose nginx build (:3000, see
    # infra/docker/docker-compose.yml), each on localhost and loopback. The
    # Origin guard on writes uses the same list, so any other local dev
    # server is refused; to add one, set ``CORS_ORIGINS`` to a JSON list that
    # repeats these and names the extra origin.
    cors_origins: list[str] = Field(
        default=[
            "http://localhost:5175",
            "http://127.0.0.1:5175",
            "http://localhost:3000",
            "http://127.0.0.1:3000",
        ],
        validation_alias=AliasChoices("CORS_ORIGINS", "cors_origins"),
    )

    # Host names the API answers to (#99, S2: DNS rebinding). A page that
    # rebinds its own hostname to 127.0.0.1 still sends that hostname as
    # ``Host``, so anything outside this list gets 400. Compared without the
    # port and case-insensitively (``localhost:8000`` passes). Loopback names
    # only (#258): the Compose service name ``backend`` is not needed, since
    # nginx never proxies the API and the browser calls localhost:8000
    # directly. ``["*"]`` switches the check off. Enforced in
    # ``app.core.request_guards``.
    allowed_hosts: list[str] = Field(
        default=["localhost", "127.0.0.1", "[::1]"],
        validation_alias=AliasChoices("ALLOWED_HOSTS", "allowed_hosts"),
    )

    @field_validator("log_level", mode="before")
    @classmethod
    def _normalise_log_level(cls, value: object) -> object:
        """Accept ``debug`` / `` Info `` the way the logging module spells them."""
        return value.strip().upper() if isinstance(value, str) else value

    @field_validator("llm_provider", mode="before")
    @classmethod
    def _validate_llm_provider(cls, value: object) -> object:
        """Fail at startup on any provider but the two, naming both (ADR-011)."""
        chosen = value.strip().lower() if isinstance(value, str) else value
        if chosen not in LLM_PROVIDERS:
            raise ValueError(
                f"LLM_PROVIDER={value!r} is not supported: use "
                + " or ".join(LLM_PROVIDERS)
            )
        return chosen

    @field_validator("reminder_timezone")
    @classmethod
    def _validate_reminder_timezone(cls, value: str) -> str:
        """Fail at startup on an unknown IANA zone, not at the first reminder."""
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"unknown IANA timezone: {value!r}") from exc
        return value

    @model_validator(mode="after")
    def _validate_chunk_window(self) -> Self:
        """Ensure user-provided chunk settings cannot crash the splitter."""
        if self.chunk_overlap >= self.chunk_size:
            raise ValueError("chunk_overlap must be smaller than chunk_size")
        return self

    @model_validator(mode="after")
    def _validate_chat_address(self) -> Self:
        """Refuse a chat-model address off this computer (ADR-011 step a).

        Only ``LLM_BASE_URL`` is checked: ``OLLAMA_BASE_URL`` keeps working
        as before (the Ollama path does not change in step a).
        """
        if self.llm_provider == "openai_compatible" and not self.llm_base_url:
            raise ValueError(
                "LLM_PROVIDER=openai_compatible needs LLM_BASE_URL, the "
                "server's address (for example http://127.0.0.1:1234/v1)"
            )
        if self.llm_base_url and not is_local_address(self.llm_base_url):
            raise ValueError(
                f"LLM_BASE_URL={self.llm_base_url!r} is not on this computer; "
                "cloud chat models are not available yet. Use localhost, "
                "127.0.0.1, [::1] or host.docker.internal."
            )
        return self

    @property
    def chat_base_url(self) -> str:
        """Where chat calls go: ``LLM_BASE_URL``, else ``OLLAMA_BASE_URL``."""
        return self.llm_base_url or self.ollama_base_url


# Module-level singleton. Importing ``settings`` from anywhere in the app
# triggers ``.env`` parsing at most once per process.
settings = Settings()
