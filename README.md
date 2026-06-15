# Personal Copilot

A local-first, Jarvis-style AI assistant that knows everything about *your* documents and answers questions grounded strictly in them. No hallucinations. No data leaves your machine.

![Status](https://img.shields.io/badge/phase%201-shipped-brightgreen)
![License](https://img.shields.io/badge/license-MIT-blue)
[![Backend CI](https://github.com/sathviktn/personal-copilot/actions/workflows/ci-backend.yml/badge.svg)](https://github.com/sathviktn/personal-copilot/actions/workflows/ci-backend.yml)
[![Frontend CI](https://github.com/sathviktn/personal-copilot/actions/workflows/ci-frontend.yml/badge.svg)](https://github.com/sathviktn/personal-copilot/actions/workflows/ci-frontend.yml)

## Non-Technical Summary

Personal Copilot is a private AI assistant for your own files. You point it at a folder of notes, PDFs, and work documents, then ask questions in a chat interface. Instead of guessing from the internet or from generic model memory, it searches your documents, answers from the matching passages, and shows which files it used.

The important part: it runs locally. Your documents stay on your machine, the database is local, and the AI models run through Ollama. Phase 1 is the working foundation: ingest documents, store searchable chunks, retrieve relevant context, answer with citations, and refuse questions that are not supported by your files.

## What it does

- Point it at a folder of Markdown notes and PDFs
- Ask questions in a chat UI
- Get answers grounded only in your content, with file-level citations
- If the answer isn't in your documents, it says so — it will not guess

Everything runs locally on a single machine. The vector store, embeddings, and LLM are all on-device.

## Technical Overview

Phase 1 implements a complete local RAG pipeline:

```text
Browser folder picker or local folder path
  -> Markdown/PDF files
  -> LocalFolderConnector
  -> LangChain document loaders
  -> RecursiveCharacterTextSplitter
  -> nomic-embed-text embeddings via Ollama
  -> PostgreSQL + pgvector
  -> FastAPI retrieval endpoint
  -> qwen3:14b grounded answer via Ollama
  -> React chat UI with citations
```

The backend is intentionally small: a single FastAPI app, one local-folder connector, one ingestion service, one retrieval service, and typed Pydantic request/response schemas. The frontend is a Vite/React TypeScript app with a conversation rail, chat composer, per-chat artifacts panel, folder-picker ingest, health polling, and query depth controls.

The grounding rule is enforced in code and prompt: if retrieved context is empty or does not contain the answer, the assistant must return `I don't have that information in your documents.`

## Phase 1 Scope

Included:
- Local Markdown and PDF ingestion from host paths and browser folder uploads
- Per-file ingest reporting, with successful and failed artifacts shown in the UI
- Chunk metadata: file path, page number, chunk index, source type, timestamp
- Local embeddings and local LLM calls through Ollama
- pgvector similarity search
- FastAPI `/health`, `/ingest`, `/ingest/upload`, `/ingest/status`, and `/query`
- React chat UI with conversation list, citation cards, artifacts panel, ingest progress, and settings for ingest chunk size/overlap
- Query modes for fast, medium, and high-context answers
- Greeting fast path for simple chat openers without paying the RAG/LLM cost
- Split backend/frontend dev commands so logs and failures stay isolated
- Pytest coverage for parser, chunking, metadata, embeddings, retrieval, and API behavior
- GitHub Actions for backend and frontend checks

Deferred to Phase 2:
- LLM Wiki pre-synthesis layer
- Folder watcher / automatic re-indexing
- Google Drive connector
- Durable conversation persistence in PostgreSQL
- Backend Dockerfile and single-command full-stack `docker compose up`

## Tech Stack

| Layer | Technology |
|---|---|
| Backend | Python 3.11, FastAPI (async), SQLAlchemy 2.0 + asyncpg |
| Orchestration | LangChain v0.3 (loaders + LLM clients only — see [ADR-003](docs/adr/adr-003-langchain-scoped.md)) |
| Embeddings | `nomic-embed-text` (768-dim) via local Ollama |
| LLM | `qwen3:14b` via local Ollama |
| Vector store | PostgreSQL 16 + pgvector |
| Frontend | React 19, TypeScript, Vite, Tailwind v4 |
| Infra | Docker Compose (Phase 1) → K8s (Phase 3) → Terraform (Phase 4) |
| CI/CD | GitHub Actions |
| Tests | pytest, ruff, mypy, ESLint, TypeScript build |

See [docs/architecture.md](docs/architecture.md) and the [ADRs](docs/adr/) for the why behind each choice.

## Quick Start (Phase 1)

Run backend and frontend in separate terminals so logs stay readable:

```bash
# Terminal 1 — local LLM + embedding daemon
ollama serve
# (first run only)
ollama pull nomic-embed-text
ollama pull qwen3:14b

# Terminal 2 — backend checks, Postgres, FastAPI
cd backend
make dev

# Terminal 3 — frontend checks, Vite
cd frontend
make dev
```

From the repo root, the equivalent commands are `make dev-be` and
`make dev-fe`.

`backend && make dev` runs:
- `docker compose -f infra/docker/docker-compose.yml up postgres -d`
- `cd backend && uv sync && uv run ruff check . && uv run pytest tests/ -v`
- `cd backend && uv run uvicorn app.main:app --reload`

`frontend && make dev` runs:
- `cd frontend && npm install && npm run lint && npm run typecheck && npm run build`
- `cd frontend && npm run dev`

If you prefer the manual four-terminal flow:

```bash
# Terminal 1
ollama serve

# Terminal 2
docker compose -f infra/docker/docker-compose.yml up postgres -d

# Terminal 3
cd backend
uv sync
uv run uvicorn app.main:app --reload
# → http://localhost:8000

# Terminal 4
cd frontend
npm install
npm run dev
# → http://localhost:5173
```

Then in the UI:
1. The health dot in the left rail should be green.
2. Open a chat and click the folder button to the left of the message input, or use **Choose Folder** in the right artifacts panel.
3. Pick a folder from the native browser folder picker.
4. Ingested and failed files appear in the right artifacts panel for that chat.
5. Ask a question. Retrieval searches the shared local knowledge base, with the active chat's recent messages and artifacts used as retrieval hints.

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
| `MAX_UPLOAD_FILE_MB` | `10` | Per-file browser upload limit |
| `RETRIEVAL_MIN_SCORE` | `0.5` | Minimum cosine similarity for chunks sent to the LLM |
| `VITE_API_URL` | `http://localhost:8000` | Frontend API base URL |
| `LOG_LEVEL` | `INFO` | |

Keep `.env` private. Personal documents belong in `workspace/`, which is gitignored.

## Project Layout

```
backend/        FastAPI app + async SQLAlchemy + tests
frontend/       React + Vite + Tailwind chat UI
infra/docker/   docker-compose.yml (postgres for now)
docs/           architecture, api, ingestion-pipeline, ADRs 001–005
workspace/      your notes (gitignored)
```

## API

Core endpoints — see [docs/api.md](docs/api.md) for full request/response shapes.

- `GET  /health` — liveness + Ollama + DB probe
- `POST /ingest` — `{folder_path, source_type}` → background re-index
- `POST /ingest/upload` — browser folder-picker upload ingest
- `GET  /ingest/status` — progress plus per-file artifact rows
- `POST /query`  — `{question, mode, conversation_context, artifact_files}` → `{answer, sources[]}`

## GitHub Actions

CI runs backend lint/typecheck/tests and frontend lint/typecheck/build. The default backend workflow does **not** pull `qwen3:14b` in GitHub Actions; Ollama-dependent tests are written to skip when the local daemon is unavailable. Run the full end-to-end suite locally before a release by starting Ollama and Postgres first.

## GitHub Pages

Phase 1 is a local-first app that needs FastAPI, Ollama, and Postgres on the user's machine, so GitHub Pages cannot host the working assistant by itself. For Phase 1, use GitHub Pages only for project documentation or a static portfolio/demo page. The live app should be run locally with the quickstart above.

## Phase Roadmap

| Phase | What ships | Status |
|---|---|---|
| **1** | TDD ingestion + RAG + FastAPI + React + Docker + CI + chat/ingest UX polish | ✅ **shipped** |
| 2 | LLM Wiki pre-synthesis layer, folder watcher (watchdog), Google Drive connector, conversation persistence, single `docker compose up` start | 🔜 next |
| 3 | Kubernetes (local kind cluster) — StatefulSet for Postgres, CronJob for re-ingest, Ingress | ⏳ planned |
| 4 | Terraform IaC + DeepEval golden-set evals + LLM observability | ⏳ planned |
| 5 | Voice interface (Whisper STT + ElevenLabs TTS) — Jarvis UX | ⏳ planned |
| 6 | Upgrades: Qdrant swap, BGE-M3 embeddings, hosted demo deploy | ⏳ planned |

### Phase 2 preview

The Phase 1 build is intentionally small. Phase 2 layers on:
- A **Karpathy-style LLM Wiki** — the LLM pre-reads the corpus and writes cross-linked Markdown pages stored in a separate pgvector namespace; queries hit the wiki first and fall back to raw RAG. Better cross-document reasoning, slower to compile.
- A **folder watcher** (watchdog) that re-ingests on file change so the user never thinks about indexing.
- A second **`SourceConnector`** implementation (Google Drive) — at which point `connectors/base.py` finally earns its keep.

## Docs

- [Architecture](docs/architecture.md) — overall system layout
- [API reference](docs/api.md) — endpoint shapes and curl examples
- [Ingestion pipeline](docs/ingestion-pipeline.md) — chunker, embedder, per-file re-ingest
- [Connectors](docs/connectors.md) — current and planned source connectors
- [Development guide](docs/development-guide.md) — env vars, `uv` workflow, `make` targets
- [ADRs](docs/adr/) — the five Phase 1 decision records

## License

MIT
