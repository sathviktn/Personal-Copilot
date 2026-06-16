# Personal Copilot

A local-first, Jarvis-style AI assistant that knows everything about *your* documents and answers questions grounded strictly in them. No hallucinations. No data leaves your machine.

![Status](https://img.shields.io/badge/phase%202-core-blue)
![License](https://img.shields.io/badge/license-MIT-blue)
[![Backend CI](https://github.com/sathviktn/personal-copilot/actions/workflows/ci-backend.yml/badge.svg)](https://github.com/sathviktn/personal-copilot/actions/workflows/ci-backend.yml)
[![Frontend CI](https://github.com/sathviktn/personal-copilot/actions/workflows/ci-frontend.yml/badge.svg)](https://github.com/sathviktn/personal-copilot/actions/workflows/ci-frontend.yml)

## Non-Technical Summary

Personal Copilot is a private AI assistant for your own files. You point it at a folder of notes, PDFs, and work documents, then ask questions in a chat interface. Instead of guessing from the internet or from generic model memory, it searches your documents, answers from the matching passages, and shows which files it used.

The important part: it runs locally. Your documents stay on your machine, the database is local, and the AI models run through Ollama. Phase 2 adds an opt-in folder watcher and an LLM Wiki layer: the assistant can pre-synthesise indexed notes into structured wiki pages, query those first, and fall back to raw document RAG when the wiki does not contain the answer.

## What it does

- Point it at a folder of Markdown notes and PDFs
- Ask questions in a chat UI
- Get answers grounded only in your content, with file-level citations
- If the answer isn't in your documents, it says so — it will not guess

Everything runs locally on a single machine. The vector store, embeddings, and LLM are all on-device.

## Technical Overview

The app implements a complete local RAG + wiki pipeline:

```text
Markdown/PDF files
  -> LocalFolderConnector
  -> LangChain document loaders
  -> RecursiveCharacterTextSplitter
  -> nomic-embed-text embeddings via Ollama
  -> PostgreSQL + pgvector
  -> raw namespace in PostgreSQL + pgvector
  -> optional LLM Wiki compile into wiki namespace
  -> wiki-first FastAPI retrieval endpoint
  -> qwen3:14b grounded answer via Ollama
  -> React chat UI with citations
```

The backend is intentionally small: a single FastAPI app, one connector abstraction, one local-folder connector, ingestion/retrieval/wiki services, and typed Pydantic request/response schemas. The frontend is a Vite/React TypeScript app with a chat surface, source cards, health polling, ingest progress, wiki compile controls, and watcher controls.

The grounding rule is enforced in code and prompt: if retrieved context is empty or does not contain the answer, the assistant must return `I don't have that information in your documents.`

## Current Scope

Included:
- Local Markdown and PDF ingestion
- Chunk metadata: file path, page number, chunk index, source type, timestamp
- Local embeddings and local LLM calls through Ollama
- pgvector similarity search
- FastAPI `/health`, `/ingest`, `/ingest/status`, `/wiki/compile`, `/wiki/status`, `/watcher/start`, `/watcher/stop`, `/watcher/status`, and `/query`
- Google Drive OAuth/token endpoints for the next connector slice
- React chat UI with citation cards and ingest progress
- Sidebar controls for manual wiki compile and opt-in watcher state
- Pytest coverage for parser, chunking, metadata, embeddings, retrieval, and API behavior
- GitHub Actions for backend and frontend checks

Deferred:
- Token-backed Google Drive document listing/loading
- Slack connector
- Auth, multi-user mode, hosted demo, Kubernetes, Terraform

## Tech Stack

| Layer | Technology |
|---|---|
| Backend | Python 3.11, FastAPI (async), SQLAlchemy 2.0 + asyncpg |
| Orchestration | LangChain v0.3 (loaders + LLM clients only — see [ADR-003](docs/adr/adr-003-langchain-scoped.md)) |
| Embeddings | `nomic-embed-text` (768-dim) via local Ollama |
| LLM | `qwen3:14b` via local Ollama |
| Vector store | PostgreSQL 16 + pgvector |
| Frontend | React 19, TypeScript, Vite, Tailwind v4 |
| Infra | Docker Compose (Phase 2 core) → K8s (Phase 3) → Terraform (Phase 4) |
| CI/CD | GitHub Actions |
| Tests | pytest (27 tests), ruff, mypy, ESLint, TypeScript build |

See [docs/architecture.md](docs/architecture.md) and the [ADRs](docs/adr/) for the why behind each choice.

## Quick Start

Start Ollama on the host first so Apple Silicon can use the local MLX-optimised runtime:

```bash
ollama serve
# (first run only)
ollama pull nomic-embed-text
ollama pull qwen3:14b
```

Then start the app:

```bash
docker compose -f infra/docker/docker-compose.yml up --build
```

Open the frontend at `http://localhost:3000`. The backend runs at `http://localhost:8000`.

Then in the UI:
1. The health dot top-right of the sidebar should be green (Ollama ✓ DB ✓).
2. Drop notes / PDFs into `./workspace/` (gitignored).
3. In **Ingest folder**, enter the absolute path to that folder and click **Ingest**.
4. Optionally click **Compile wiki** after ingest finishes.
5. Optionally click **Start watcher** to re-ingest raw docs after local file changes.
6. Ask a question. Citations appear under each answer.

### Local dev mode

```bash
make dev-postgres
# terminal 2
cd backend && uv sync && uv run uvicorn app.main:app --reload
# terminal 3
cd frontend && npm install && npm run dev
```

## Environment Variables

Copy `.env.example` to `.env` at the repo root. The backend reads from both `./.env` and `./backend/.env`.

| Variable | Default | Notes |
|---|---|---|
| `DATABASE_URL` | `postgresql://copilot:copilot@localhost:5432/copilot` | Async driver coerced at runtime |
| `OLLAMA_BASE_URL` | `http://localhost:11434` | Where Ollama serves |
| `EMBEDDING_MODEL` | `nomic-embed-text` | 768-dim; must match across ingest + query |
| `LLM_MODEL` | `qwen3:14b` | Any local Ollama model with strong instruction-following |
| `CHUNK_SIZE` | `400` | Tokens per chunk |
| `CHUNK_OVERLAP` | `50` | Chunk overlap |
| `DOCS_FOLDER` | `./workspace` | Convenience default for the ingest panel |
| `VITE_API_URL` | `http://localhost:8000` | Frontend API base URL |
| `VITE_DEFAULT_FOLDER` | `/absolute/path/to/workspace` | Optional ingest-panel prefill |
| `LOG_LEVEL` | `INFO` | |

Keep `.env` private. Personal documents belong in `workspace/`, which is gitignored.

## Project Layout

```
backend/        FastAPI app + async SQLAlchemy + tests
frontend/       React + Vite + Tailwind chat UI
infra/docker/   docker-compose.yml (postgres, backend, frontend)
docs/           architecture, api, ingestion-pipeline, ADRs
workspace/      your notes (gitignored)
```

## API

Core endpoints — see [docs/api.md](docs/api.md) for full request/response shapes.

- `GET  /health` — liveness + Ollama + DB probe
- `POST /ingest` — typed `{source: {type, ...}}` → background re-index
- `POST /wiki/compile` — manual LLM Wiki compile
- `GET  /wiki/status` — wiki compiler status
- `POST /watcher/start` / `POST /watcher/stop` / `GET /watcher/status`
- `POST /query`  — `{question, top_k}` → `{answer, sources[]}`

## GitHub Actions

CI runs backend lint/typecheck/tests and frontend lint/typecheck/build. The default backend workflow does **not** pull `qwen3:14b` in GitHub Actions; Ollama-dependent tests are written to skip when the local daemon is unavailable. Run the full end-to-end suite locally before a release by starting Ollama and Postgres first.

## GitHub Pages

Personal Copilot still depends on local FastAPI, Ollama, and Postgres, so GitHub Pages cannot host the working assistant itself. Use Pages only for static documentation or a portfolio shell; the actual app still runs locally with the quickstart above.

## Phase Roadmap

| Phase | What ships | Status |
|---|---|---|
| **1** | TDD ingestion + RAG + FastAPI + React + Docker + CI | ✅ shipped |
| **2** | LLM Wiki layer, opt-in watcher, connector base, single `docker compose up` start | ✅ core shipped |
| 3 | Kubernetes (local kind cluster) — StatefulSet for Postgres, CronJob for re-ingest, Ingress | ⏳ planned |
| 4 | Terraform IaC + DeepEval golden-set evals + LLM observability | ⏳ planned |
| 5 | Voice interface (Whisper STT + ElevenLabs TTS) — Jarvis UX | ⏳ planned |
| 6 | Upgrades: Qdrant swap, BGE-M3 embeddings, hosted demo deploy | ⏳ planned |

### Phase 2 note

The Google Drive source is typed but intentionally disabled until Phase 2.x adds OAuth and token handling. This keeps the public API honest while making the connector boundary ready.

## Docs

- [Architecture](docs/architecture.md) — overall system layout
- [API reference](docs/api.md) — endpoint shapes and curl examples
- [Ingestion pipeline](docs/ingestion-pipeline.md) — chunker, embedder, transactional re-ingest
- [Wiki compiler](docs/wiki-compiler.md) — LLM Wiki generation and query fallback
- [Connectors](docs/connectors.md) — current and planned source connectors
- [Development guide](docs/development-guide.md) — env vars, `uv` workflow, `make` targets
- [ADRs](docs/adr/) — the design decisions behind the current stack

## License

MIT
