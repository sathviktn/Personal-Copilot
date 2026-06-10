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
"""

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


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

    # Tokens per chunk fed into the embedding model. 512 is the sweet spot
    # for nomic-embed-text — large enough to carry a paragraph's worth of
    # context, small enough that the model doesn't truncate.
    chunk_size: int = Field(
        default=512,
        validation_alias=AliasChoices("CHUNK_SIZE", "chunk_size"),
    )

    # Token overlap between adjacent chunks. The overlap is what stops a
    # sentence at a chunk boundary from being unfindable; ~12% of chunk
    # size is the conventional default.
    chunk_overlap: int = Field(
        default=64,
        validation_alias=AliasChoices("CHUNK_OVERLAP", "chunk_overlap"),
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
        validation_alias=AliasChoices(
            "EMBED_MODEL", "EMBEDDING_MODEL", "embed_model"
        ),
    )

    # Generation model used by ``POST /query``. The strict-grounding prompt
    # in ``main.py`` was tuned against qwen3:14b's behaviour; other models
    # may need prompt tweaks.
    llm_model: str = Field(
        default="qwen3:14b",
        validation_alias=AliasChoices("LLM_MODEL", "llm_model"),
    )

    # Postgres DSN in sync form (``postgresql://...``). ``core.database``
    # rewrites this to ``postgresql+asyncpg://...`` at engine-creation
    # time so the same env var works for ``psql`` from a shell and the
    # async engine in the FastAPI process.
    postgres_dsn: str = Field(
        default="postgresql://copilot:copilot@localhost:5432/copilot",
        validation_alias=AliasChoices(
            "POSTGRES_DSN", "DATABASE_URL", "postgres_dsn"
        ),
    )

    # Default local document root used by watcher/wiki endpoints when the
    # caller does not supply a path. The frontend still sends explicit
    # absolute paths for ingestion because browsers cannot reveal them.
    docs_folder: str = Field(
        default="./workspace",
        validation_alias=AliasChoices("DOCS_FOLDER", "docs_folder"),
    )


# Module-level singleton. Importing ``settings`` from anywhere in the app
# triggers ``.env`` parsing at most once per process.
settings = Settings()
