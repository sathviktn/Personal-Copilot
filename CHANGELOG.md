# Changelog

All notable changes to Personal Copilot are documented here.
Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/);
this project adheres to [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added
- **Phase 2 LLM Wiki core** — manual `/wiki/compile` and `/wiki/status` endpoints generate structured wiki pages from raw indexed chunks and store them as `namespace="wiki"` chunks.
- **Wiki-first query routing** — `/query` now tries wiki context first and falls back to raw RAG when the wiki layer is empty or returns the exact refusal sentence.
- **Connector abstraction** — `SourceConnector` protocol plus typed Pydantic source configs. Google Drive is typed but intentionally disabled until OAuth lands in Phase 2.x.
- **Chunk namespaces and hashes** — `ChunkRecord` now stores `namespace` and `file_hash` so raw and wiki content share one table without losing separation.
- **Opt-in watcher controls** — `/watcher/start`, `/watcher/stop`, and `/watcher/status` expose watcher lifecycle state; watcher-triggered changes re-ingest raw docs only.
- **Phase 2 sidebar controls** — React sidebar now includes manual wiki compile and watcher start/stop/status controls.
- **Single-command Docker stack** — ARM64-aware backend/frontend Dockerfiles and Compose startup with host Ollama for Apple Silicon performance.
- **Local reset helper** — `make reset-db` drops/recreates local app tables after schema changes.

## [0.1.0] - 2026-06-09

### Added
- **Native folder picker in `IngestPanel`** — replaces the freeform path text input with `<input type="file" webkitdirectory>`. The picker surfaces the chosen folder name (browsers strip absolute paths for security) and pre-fills an editable "Absolute path" field below for the user to correct to a full path before submission.
- **`GET /ingest/status` endpoint** — module-global `_ingest_status` dict (`state`, `progress`, `documents`, `documents_done`, `chunks`, `error`) updated by a `ProgressCallback` plumbed into `IngestService.ingest_folder`. Progress maps post-scan → 5%, embed pass → 5–95% linear in files-done, DB-write commit → 100%.
- **Per-file progress callback in `IngestService.ingest_folder`** — `Callable[[str, int, int], None]` with a sentinel `"scanned"` first event carrying the total file count. Trades slightly more Ollama round-trips for per-file UI granularity.
- **`api.ingestStatus()` in `frontend/src/api/client.ts`** — typed wrapper plus `IngestStatus` / `IngestState` interfaces mirroring the backend dict.
- **Progress-bar UI in `IngestPanel`** — Tailwind track + fill with state-conditional colours (green-pulse running, solid green done, red error), Lucide `Loader2` / `CheckCircle2` / `XCircle` status row, 1 s polling via `setInterval`, 10-minute safety timeout that surfaces a synthetic error rather than polling forever, one-shot `onIngestComplete` guard via ref.
- **Comprehensive docstring + inline-comment pass across 13 files** — every module, class, function, and Pydantic/TypeScript interface in [backend/app/](backend/app/) and the five frontend source files now carries documentation. CLAUDE.md's commenting rule was flipped to match (see *Changed*).

### Added (initial Phase 1)
- **`docs/adr/adr-001-pgvector.md`** — decision record for using pgvector on Postgres 16 over Pinecone/Weaviate/Qdrant/ChromaDB/FAISS. Context: one user, 10³–10⁵ chunks, local-first; one container beats many.
- **`docs/adr/adr-002-asyncpg-nullpool.md`** — decision record for the three coupled choices (asyncpg driver, `poolclass=NullPool`, session-scoped pytest event loop) that solved the `cannot perform operation: another operation is in progress` errors across pytest's loop and TestClient's anyio portal.
- **`docs/adr/adr-003-langchain-scoped.md`** — decision record for using LangChain only for document loaders / chunker / LLM clients, not its `PGVector` wrapper. Protects the typed `ChunkRecord` schema and lets per-file deletes stay a simple `WHERE file_path = ANY(...)`.
- **`docs/adr/adr-004-ollama-local.md`** — decision record for routing both embeddings (`nomic-embed-text`) and generation (`qwen3:14b`) through a local Ollama daemon. Ties the "no data leaves the machine" rule to the actual model surfaces.
- **`docs/adr/adr-005-tdd-sequence.md`** — decision record for the full red-first TDD sweep (27 tests red before File 8). Documents why this discipline is right for a portfolio-scoped Phase 1 and where it would over-constrain.
- **`frontend/src/App.tsx`** — Phase 1 chat shell. Two-pane layout: sidebar (sparkle logo + `IngestPanel` + health dot polled every 30 s with `Ollama ✓ DB ✓` tooltip) and main pane (scrollable message list + pinned input bar). `Message` state uses `crypto.randomUUID()`; Enter sends, Shift+Enter newlines; loading state renders a `"..."` assistant placeholder; auto-scrolls on `messages.length` or `loading` change; `ApiError`s appear inline in chat (no toasts); empty state shows centred `MessageSquareText` icon and prompt.
- **`frontend/index.html`** — `<title>` set to "Personal Copilot" (was "frontend"). Viewport meta + `StrictMode` already correct.
- **`frontend/src/components/SourceCard.tsx`** — citation card showing basename + relative path + `{score*100}% match` badge. Renders as a `<button>` when `onClick` is provided (cursor-pointer + hover), otherwise as a static `<div>`. Tailwind styling.
- **`frontend/src/components/ChatMessage.tsx`** — chat bubble. User: right-aligned dark bubble with `whitespace-pre-wrap`. Assistant: left-aligned bubble with Lucide `Bot` avatar; `react-markdown` renders the answer; `sources` array renders as a responsive grid of `SourceCard`s below.
- **`frontend/src/components/IngestPanel.tsx`** — form with folder-path input + source-type chip selector (drive/slack disabled with "coming soon" tooltip) + submit button. Calls `api.ingest()`; states are `idle | loading | success | error`; Lucide `Loader2` spinner during the request; "Ingestion started" confirmation on success; surfaces `ApiError` detail on failure. Fires `onIngestComplete` after success.
- **Tailwind v4** wired via `@tailwindcss/vite` plugin in `vite.config.ts` and `@import "tailwindcss";` at the top of `src/index.css`. Added `react-markdown` and `lucide-react` to `package.json`. `npm run typecheck` and `npm run lint` both pass.
- **`frontend/src/api/client.ts`** — typed fetch wrapper around the FastAPI backend. Exports `api.health()`, `api.ingest()`, `api.ingestStatus()`, `api.query()`, request/response interfaces matching `app/models/schemas.py`, and an `ApiError` class that surfaces FastAPI's `detail` field. Base URL from `VITE_API_URL`, default `http://localhost:8000`. `npm run typecheck` clean.
- **`backend/tests/test_parser.py`** — 4 tests for Markdown / PDF document loading, hidden-folder skipping, and source metadata preservation. Includes a hand-rolled minimal-PDF builder so the suite needs no PDF-writing dependency.
- **`backend/tests/test_chunking.py`** — 4 tests for `RecursiveCharacterTextSplitter`-based chunking: max-size, overlap, heading preservation, empty-doc handling.
- **`backend/tests/test_embedding.py`** — 4 Ollama-gated tests for embedding generation (connectivity, vector shape, 768-dim check, semantic similarity).
- **`backend/tests/test_metadata.py`** — 5 tests verifying each chunk carries `file_path`, `page_number`, `indexed_at`, `chunk_index`, `source_type`.
- **`backend/tests/test_retrieval.py`** — 5 Ollama + Postgres-gated tests for pgvector cosine retrieval (top-k, similarity threshold, grounded vocabulary, irrelevant-query handling).
- **`backend/tests/test_api.py`** — 5 tests for the FastAPI surface: `/health`, `/ingest`, and three `/query` grounded-answer scenarios.
- **`backend/app/core/config.py`** — Pydantic `Settings` singleton exposing `chunk_size`, `chunk_overlap`, `ollama_base_url`, `embed_model`, `llm_model`, `postgres_dsn`. Reads from `.env` if present.
- **`backend/app/connectors/local_folder.py`** — `LocalFolderConnector` that recursively walks a vault, loads `.md` via TextLoader and `.pdf` via PyPDFLoader, skips folders whose name starts with `.`, and sets `Document.metadata["source"]` to the path relative to the vault root.
- **`backend/app/services/ingestion.py`** — `chunk_documents()` (RecursiveCharacterTextSplitter + metadata enrichment with `file_path`, `page_number`, `chunk_index`, `indexed_at`, `source_type`) and `get_embeddings()` (OllamaEmbeddings factory wired to settings). Full `IngestService` deferred until `core/database.py` lands.
- **`docs/development-guide.md`** — env-vars table and `uv` run commands.
- **`docs/connectors.md`** — `SourceConnector` interface notes and `LocalFolderConnector` behaviour.
- **`docs/ingestion-pipeline.md`** — Mermaid flow diagram and field-level documentation for the chunking + embedding stages.
- **`backend/app/core/database.py`** — Async SQLAlchemy engine over `settings.postgres_dsn` (rewritten to `postgresql+asyncpg://` driver form), `AsyncSessionLocal` factory, `Base = DeclarativeBase`, `get_db()` FastAPI dependency, `init_db()` that runs `CREATE EXTENSION IF NOT EXISTS vector` and creates all tables.
- **`backend/app/models/chunk.py`** + **`backend/app/models/__init__.py`** — `ChunkRecord` ORM model with `id (UUID pk)`, `file_path`, `page_number`, `chunk_index`, `source_type`, `indexed_at`, `content`, `embedding (Vector(768))`. btree index on `file_path` for fast per-file deletes.
- **`backend/app/services/ingestion.py`** — `IngestService.ingest_folder(folder_path, source_type)` (async): walks vault via `LocalFolderConnector`, chunks + embeds, then atomically deletes existing rows for each touched `file_path` and re-inserts the new chunks. Idempotent re-ingestion verified end-to-end against pgvector.
- **`backend/app/services/retrieval.py`** — `RetrievalService.retrieve(question, top_k)` (async): embeds query via `get_embeddings()`, runs `ORDER BY embedding <=> :q LIMIT k` against `chunks` via SQLAlchemy + `pgvector.sqlalchemy.Vector.cosine_distance`, returns LangChain Documents with `metadata["score"] = 1 - distance` plus `file_path`, `chunk_index`, `page_number`, `source_type`.
- **`backend/app/models/schemas.py`** — Pydantic request/response models: `IngestRequest`, `IngestResponse`, `QueryRequest`, `QuerySource`, `QueryResponse`, `HealthResponse`.
- **`backend/app/main.py`** — FastAPI app with lifespan calling `init_db()`. Endpoints: `GET /health` (returns `HealthResponse` with live Ollama + DB probes), `POST /ingest` (queues `IngestService.ingest_folder` via `BackgroundTasks`, returns `{"status": "started"}`), `POST /query` (retrieves top-k chunks, calls `ChatOllama(model=settings.llm_model)` with the strict-grounding system prompt, returns `QueryResponse` with answer + sources). Off-topic queries trigger the exact refusal sentence.
- **`docs/api.md`** — endpoint reference with curl examples and request/response shapes.
- **`Makefile`** — `lint`, `test`, `dev-postgres`, `dev-ollama` targets so the mandated `ruff check` is one command.
- **`backend/pyproject.toml`** — added `ruff` (dev), `asyncpg` (runtime — async Postgres driver), `greenlet` (runtime — required by SQLAlchemy async on Python 3.11).

### Changed
- **`backend/tests/conftest.py`** — replaced the import-time `skip_if_no_ollama` mark with lazy session-scoped fixtures `require_ollama` and `require_db`. Probes run on first test use, not at conftest import, so a transient probe miss no longer permanently skips the suite.
- **`backend/pyproject.toml`** — added `pythonpath = ["."]` under `[tool.pytest.ini_options]` so `from app.x import y` resolves with the test runner.
- Test files (`test_embedding.py`, `test_retrieval.py`, `test_api.py`) now consume `require_ollama` / `require_db` as fixture parameters instead of decorators.
- **`backend/app/core/config.py`** — fields now use `AliasChoices` so `EMBEDDING_MODEL`, `DATABASE_URL`, `CHUNK_SIZE`, etc. from the repo-root `.env` bind to `embed_model`, `postgres_dsn`, `chunk_size` without renaming `.env`. `env_file` is a tuple (`"../.env", ".env"`) so the same config works whether the runner is launched from `backend/` or repo root. Verified loading the repo-root `.env` end-to-end.
- **`backend/tests/test_retrieval.py`** — `seeded_retrieval` is now a `pytest_asyncio.fixture` since `IngestService.ingest_folder` is `async`. All 5 test functions converted to `async def` + `await`.
- **`backend/tests/test_api.py`** — added session-scoped `seeded_db` fixture so the grounded-answer test has chunks to cite; `/query` tests now depend on `(require_ollama, seeded_db, client)`.
- **`backend/pyproject.toml`** — `asyncio_default_fixture_loop_scope = "session"` and `asyncio_default_test_loop_scope = "session"` so async fixtures and tests share one event loop.
- **`backend/app/core/database.py`** — engine now uses `poolclass=NullPool`. Reason: SQLAlchemy's pooled asyncpg connections become unusable when the engine is touched from FastAPI TestClient's anyio portal as well as from pytest's own event loop. Each session opens its own connection and closes it on exit; sufficient for Phase 1 traffic.
