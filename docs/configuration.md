# Configuration
> Last Updated: 2026-12-07
> Status: Active

The settings you are most likely to change, and how the backend reads them.
The example env file at the repo root (`.env.example`) is the canonical list
of every knob. Moved here from the README
and the development guide in the front-page rewrite (#280).

## The settings you are most likely to change

`make setup` creates `.env` at the repo root from `.env.example` (the canonical reference for every knob) when you have none; edit it afterwards as you like. The backend reads both `./.env` and `./backend/.env`. Highlights:

| Variable | Default | Notes |
|---|---|---|
| `DATABASE_URL` | `postgresql://copilot:copilot@localhost:5432/copilot` | Async driver coerced at runtime |
| `OLLAMA_BASE_URL` | `http://127.0.0.1:11434` | Where Ollama serves |
| `EMBEDDING_MODEL` | `nomic-embed-text` | 768-dim; must match across ingest + query |
| `LLM_PROVIDER` | `ollama` | Which kind of server answers chat calls: `ollama`, or `openai_compatible` for a server that speaks the OpenAI-style chat protocol (LM Studio, llama.cpp's server, vLLM). Any other value stops startup. Embeddings always stay on Ollama ([ADR-011](adr/adr-011-bring-your-own-model.md)) |
| `LLM_BASE_URL` | *(empty → `OLLAMA_BASE_URL`)* | Address of the chat server, for example `http://127.0.0.1:1234/v1`; required with `openai_compatible`. Only `localhost`, `127.0.0.1`, `[::1]` or `host.docker.internal`: any other host stops startup, because cloud chat models are not available yet. With an OpenAI-style server, JSON-schema replies are treated as unsupported for now, so the agentic check is skipped, contextual retrieval indexes plain passages, and bill reading refuses; nothing about answer quality is measured for other servers |
| `LLM_MODEL` | `qwen3.5:9b` | Chat model; `make setup` recommends one for your memory ([model tiers](development-guide.md#model-tiers)); measured alternatives in [choosing-a-model.md](choosing-a-model.md) |
| `LLM_THINKING` | `false` | Hidden reasoning before each chat answer; the chat's Thinking switch overrides it per question. About 7 times slower with `qwen3:14b`. With `qwen3.5:9b`, the default, thinking often runs for minutes without an answer: leave it off (the switch is still shown; [choosing-a-model.md](choosing-a-model.md#thinking)) |
| `LLM_NUM_CTX` | `8192` | One context size for every chat-model call; lower on small machines |
| `CHUNK_SIZE` / `CHUNK_OVERLAP` | `400` / `50` | **Characters** (RecursiveCharacterTextSplitter, `len` measure) |
| `RETRIEVAL_MIN_SCORE` | `0.5` | Cosine-similarity floor for retrieved chunks |
| `HYBRID_SEARCH_ENABLED` | `true` | Fuse pgvector + Postgres full-text rankings with RRF (k = `RRF_K`, default 60) |
| `HYDE_ENABLED` | `false` | Embed an LLM-generated hypothetical answer instead of the question (adds one local-LLM round-trip) |
| `DOCS_FOLDER` | `./workspace` | Ingest-panel default |
| `ALLOWED_INGEST_ROOTS` | *(empty → `DOCS_FOLDER` + your home dir)* | JSON list of folders `/ingest` and `/sources` may read; anything else (incl. symlink escapes) is `403`. Set it to ingest from e.g. an external drive |
| `ALLOWED_HOSTS` | `["localhost","127.0.0.1","[::1]"]` | JSON list of host names the API answers to (any port); any other `Host` is `400` (blocks DNS rebinding) |
| `CORS_ORIGINS` | Vite `:5175` and Compose `:3000`, on `localhost` and `127.0.0.1` | Browser origins allowed to call the API; a write (`POST`/`PUT`/`PATCH`/`DELETE`) from any other `Origin` is `403`. To add an origin, set a JSON list that repeats these four and names the extra one |
| `MAX_UPLOAD_FILE_MB` / `MAX_UPLOAD_FILES` / `MAX_UPLOAD_TOTAL_MB` | `10` / `1000` / `200` | Per file, files per upload, and whole upload request; over the last two is `413`. Bigger folders: add them as a source by path |
| `GOOGLE_DRIVE_ENABLED` | `false` | Drive routes 404 until you supply your own OAuth app credentials |
| `GMAIL_ENABLED` | `false` | Gmail bill reminders (experimental); routes 404 until enabled. Reuses the Google OAuth client; see [proactive-assistant.md](proactive-assistant.md) |
| `MCP_SERVER_ENABLED` | `false` | Read-only MCP server for other assistants (`make mcp-server`); caps: `MCP_SEARCH_TOP_K` / `MCP_SEARCH_MAX_TOP_K` / `MCP_PASSAGE_MAX_CHARS` = `5` / `10` / `1000`. See [mcp.md](mcp.md) |
| `REMINDER_LEAD_DAYS` / `REMINDER_TIME_OF_DAY` / `REMINDER_TIMEZONE` | `1` / `09:00` / `Australia/Melbourne` | When a bill reminder surfaces relative to its due date |
| `LOG_LEVEL` | `INFO` | |


## How the backend reads them

`backend/app/core/config.py` defines a Pydantic `Settings` singleton. It reads `../.env` and `.env`, so the same repo-root file works whether commands are launched from the repo root or from `backend/`.

| Field | Default | Notes |
|---|---|---|
| `chunk_size` | `400` | Characters per chunk (LangChain `len` measure) |
| `chunk_overlap` | `50` | Characters of overlap between adjacent chunks |
| `ollama_base_url` | `http://localhost:11434` | Local Ollama daemon — **minimum version 0.23** (tested; check with `ollama --version` or `ollama_version` in `GET /health`) |
| `embed_model` | `nomic-embed-text` | Pulled via `ollama pull nomic-embed-text` (768-dim) |
| `llm_model` | `qwen3.5:9b` | Pulled via `ollama pull qwen3.5:9b` (default since #304; set `LLM_MODEL=qwen3:14b` to keep the old one). A reasoning model: every call site passes `reasoning=False` (Ollama's `think` parameter) so it answers directly; the `/no_think` prompt marker alone is ignored by current Ollama and costs ~20 s per answer (#155) |
| `llm_provider` / `llm_base_url` | `ollama` / empty | ADR-011 (#308). `chat_base_url` is the address chat calls use (`llm_base_url`, else `ollama_base_url`); a non-local `llm_base_url` fails validation, so the API and the MCP server stop at startup. Only `chat_provider.py` talks to that address |
| `llm_num_ctx` | `8192` | One context size for every chat-model call (#158); the model tiers above lower it on small machines |
| `postgres_dsn` | `postgresql://copilot:copilot@localhost:5432/copilot` | Docker-compose default |
| `hybrid_search_enabled` | `true` | Fuse pgvector + Postgres full-text rankings with RRF |
| `rrf_k` | `60` | RRF constant (Cormack et al., SIGIR 2009) |
| `hyde_enabled` | `false` | Embed an LLM-written hypothetical answer instead of the question |
| `contextual_retrieval_enabled` | `false` | At ingest, the chat model writes a situating line per raw chunk, used for retrieval only (#169); sync each source after flipping ([ingestion-pipeline.md](ingestion-pipeline.md#contextual-retrieval-169-off-by-default)) |

Pydantic Settings is **case-insensitive** and uses `AliasChoices` for repo-friendly env names, so `EMBEDDING_MODEL`, `DATABASE_URL`, `CHUNK_SIZE`, and `CHUNK_OVERLAP` from `.env.example` bind to the internal field names.

## Related

- [Development guide](development-guide.md): first run, model tiers, run commands
- [MCP server](mcp.md): the `MCP_*` settings
- [Proactive assistant](proactive-assistant.md): the Gmail and reminder settings
- [Security](security.md): what `ALLOWED_HOSTS`, `CORS_ORIGINS` and the upload limits defend against
