<div align="center">

# 🧠 Personal Copilot

**A local-first, Jarvis-style AI assistant that answers questions grounded strictly in *your* documents.**

No hallucinations. No cloud. No data leaves your machine.

![Status](https://img.shields.io/badge/version-0.5.0-blue)
![OKF](https://img.shields.io/badge/wiki%20format-OKF-orange)
![Phase](https://img.shields.io/badge/phase-3%20retrieval%20quality-brightgreen)
[![Backend CI](https://github.com/sathviktn/personal-copilot/actions/workflows/ci-backend.yml/badge.svg)](https://github.com/sathviktn/personal-copilot/actions/workflows/ci-backend.yml)
[![Frontend CI](https://github.com/sathviktn/personal-copilot/actions/workflows/ci-frontend.yml/badge.svg)](https://github.com/sathviktn/personal-copilot/actions/workflows/ci-frontend.yml)
[![Security](https://github.com/sathviktn/personal-copilot/actions/workflows/security.yml/badge.svg)](https://github.com/sathviktn/personal-copilot/actions/workflows/security.yml)
![Python](https://img.shields.io/badge/python-3.11-3776AB?logo=python&logoColor=white)
![React](https://img.shields.io/badge/react-19-61DAFB?logo=react&logoColor=black)
![License](https://img.shields.io/badge/license-MIT-blue)

[What it does](#-what-it-does) · [How it works](#-how-it-works) · [Architecture](#-architecture) · [Quick start](#-quick-start) · [Configuration](#%EF%B8%8F-configuration) · [Roadmap](#%EF%B8%8F-roadmap) · [Research](#-research--citations)

</div>

---

## 💡 What it does

Point Personal Copilot at a folder of documents — Markdown, plain text, PDFs, Word (`.docx`), PowerPoint (`.pptx`) — then ask questions in a chat UI:

- **Grounded answers only** — every answer comes from *your* documents, with file-level citations under each reply.
- **Honest refusals** — if the answer isn't in your documents, it says exactly that: *"I don't have that information in your documents."* It will not guess.
- **100% local** — embeddings, vector search, and the LLM all run on-device through [Ollama](https://ollama.com). The database is local Postgres. Nothing is sent to any cloud API.
- **Answers "big picture" questions too** — an LLM-compiled wiki layer pre-synthesizes your notes into cross-linked pages, so corpus-level questions ("what are the main themes across my notes?") work, not just needle-in-haystack lookups.
- **Stays current automatically** — a folder watcher re-indexes changed files; the wiki can rebuild after edits settle (opt-in via `WIKI_AUTO_COMPILE_ENABLED`) or on demand.
- **Chats persist** — conversations are stored in Postgres and survive a page refresh.
- **Multiple sources dashboard** — connect several folders (and, when enabled, Google Drive) independently, each syncing in the background with its own progress and a toast when it finishes; disconnect or refresh any of them without touching the others.

## 🔍 How it works

Two knowledge layers over one vector store, queried wiki-first with raw fallback:

1. **RAG layer (always on):** documents are chunked (400 chars, 50 overlap), embedded with `nomic-embed-text` (768-dim), and stored in PostgreSQL + pgvector. Questions are embedded the same way and matched by cosine similarity.
2. **LLM Wiki layer:** the local LLM reads your raw chunks and *compiles* structured wiki pages (one per source, plus a cross-linked index) — the [Karpathy "LLM wiki" idea](docs/adr/adr-006-wiki-layer.md), independently validated by the RAPTOR and GraphRAG papers (see [Research](#-research--citations)) and since standardized by Google as the **[Open Knowledge Format](docs/adr/adr-006-wiki-layer.md)**. Pages are emitted OKF-conformant (YAML frontmatter with `id`/`category`/`updated`/`confidence`/`source`, `[[id]]` cross-links), so the compiled wiki is portable to any OKF-aware tool — including plain Obsidian. Wiki pages live in the same table under a separate `namespace`.

At query time the assistant searches the wiki namespace first; if the wiki is empty or refuses, it falls back to raw chunks. The grounding rule is enforced twice — in the system prompt *and* in code (empty retrieval short-circuits straight to the refusal sentence). Retrieved text is fenced off as untrusted data, so instructions hidden inside a document ("ignore previous instructions…") are treated as content, not commands — the golden-set eval plants exactly such a document to prove it.

## 🏗 Architecture

One deliberately small **modular monolith** — FastAPI + Postgres/pgvector + Ollama + React. No microservices, no queues, no Kubernetes ([ADR-007](docs/adr/adr-007-descoping.md) explains why that's the right call at solo, single-user scale).

```mermaid
flowchart LR
    subgraph Sources
        W[📁 workspace/<br/>.md + .pdf]
        U[🌐 Browser folder upload]
        G[☁️ Google Drive<br/><i>experimental, off by default</i>]
    end

    subgraph Backend[FastAPI monolith]
        C[Connectors] --> CH[Chunker<br/>400 chars / 50 overlap]
        CH --> E[nomic-embed-text<br/>via Ollama]
        WC[🪄 Wiki Compiler<br/>on demand / opt-in auto-compile]
        R[Retrieval<br/>cosine top-k] --> RS[RagService<br/>wiki-first → raw fallback]
        RS --> LLM[qwen3:14b<br/>via Ollama<br/>strict grounding prompt]
        FW[👁 Folder watcher<br/>mtime polling] -.re-ingest.-> C
        FW -.schedule.-> WC
    end

    subgraph Storage[PostgreSQL 16]
        PV[(chunks table<br/>pgvector 768-dim<br/>namespace: raw / wiki)]
        CV[(conversations +<br/>messages)]
    end

    W & U & G --> C
    E --> PV
    PV --> WC --> PV
    PV --> R
    LLM --> API[/query + citations/]
    API --> UI[⚛️ React chat UI]
    UI <--> CV
```

### Query flow

```mermaid
sequenceDiagram
    participant User
    participant API as FastAPI /query
    participant RAG as RagService
    participant PG as pgvector
    participant LLM as Ollama (qwen3:14b)

    User->>API: question
    API->>RAG: query(question, mode)
    RAG->>PG: search namespace="wiki"
    alt wiki has relevant context
        RAG->>LLM: grounded prompt + wiki chunks
        LLM-->>RAG: answer (or refusal)
    end
    opt wiki empty or refused
        RAG->>PG: search namespace="raw"
        RAG->>LLM: grounded prompt + raw chunks
        LLM-->>RAG: answer (or refusal)
    end
    RAG-->>API: answer + cited sources
    API-->>User: answer + file-level citations
```

### Design principles

| Principle | What it means here |
|---|---|
| 🔒 **Privacy-first, local-first** | Documents, embeddings, search, generation, and even LLM-judged evaluation all run on-device |
| 🧱 **One database for everything** | pgvector rows carry typed metadata columns (no opaque JSON blobs); conversations live beside them ([ADR-001](docs/adr/adr-001-pgvector.md)) |
| 🚫 **Grounding over fluency** | The refusal contract is a feature, tested explicitly (the literature calls this *negative rejection*) |
| ✂️ **Deliberately descoped** | 6 phases collapsed to 3; Terraform/Qdrant/cloud-TTS cut on purpose ([ADR-007](docs/adr/adr-007-descoping.md)) |
| 🧪 **TDD throughout** | 220+ backend tests + frontend Vitest suites, written red-first; plus a golden-set RAG eval (`pytest -m eval`) |

## 🧰 Tech stack

| Layer | Technology | Why |
|---|---|---|
| Backend | Python 3.11 · FastAPI (async) · SQLAlchemy 2 + asyncpg | Async-native, typed, auto-OpenAPI |
| Orchestration | LangChain v0.3 — *loaders + splitter + LLM clients only* | Retrieval SQL is hand-written to keep typed columns ([ADR-003](docs/adr/adr-003-langchain-scoped.md)) |
| Embeddings | `nomic-embed-text` (768-dim) via local Ollama | Free, private, strong MTEB quality ([ADR-004](docs/adr/adr-004-ollama-local.md)) |
| LLM | `qwen3:14b` via local Ollama | Best local instruction-following on a 24 GB Apple Silicon machine |
| Vector store | PostgreSQL 16 + pgvector | One DB for vectors, metadata, and conversations ([ADR-001](docs/adr/adr-001-pgvector.md)) |
| Frontend | React 19 · TypeScript · Vite · Tailwind v4 | Thin shell + feature hooks; no god-components |
| Packaging | `uv` (Python) · npm (frontend) | Fast, lockfile-reproducible |
| Infra | Docker Compose (ARM64-aware, Ollama on host) | Single-command startup |
| CI/CD | GitHub Actions | ruff + mypy + pytest (real pgvector service) / ESLint + tsc + Vitest + build |
| Evaluation | pytest + DeepEval golden set, judged by the **local** model | Refusal-contract + faithfulness scoring, zero cloud calls |

## 🚀 Quick start

**Prerequisites:** Docker, and [Ollama](https://ollama.com) **0.23 or newer** (the oldest version this project is tested on; `GET /health` reports yours as `ollama_version`) running on the host (Apple Silicon uses the native MLX runtime that way):

```bash
ollama serve
# first run only
ollama pull nomic-embed-text
ollama pull qwen3:14b
```

**Start everything:**

```bash
docker compose -f infra/docker/docker-compose.yml up --build
```

Open **http://localhost:3000** (backend: `http://localhost:8000`). Then:

1. Check the health dot in the sidebar is green (Ollama ✓ DB ✓).
2. Drop documents into `./workspace/` (gitignored — your data stays local). Supported today: `.md`, `.txt`, `.pdf`, `.docx`, `.pptx`.
3. Use **Upload** to ingest the folder. Local ingests auto-start the watcher and schedule wiki refreshes after changes settle.
4. Ask a question. Citations appear under each answer, and your chats persist across refreshes.

> 🔒 **Network exposure:** the API has no authentication (single-user, local-first), so Compose publishes the UI and API on `127.0.0.1` only — other devices on your Wi-Fi can't reach them. Postgres (default `copilot/copilot` credentials) is not published at all; `make dev-postgres` adds the `docker-compose.dev.yml` override, which exposes it on `127.0.0.1:5432` for a host-run backend and tests. See the [threat model](docs/security.md) for what else is (and isn't) defended.

<details>
<summary><b>Local dev mode (hot reload)</b></summary>

```bash
make dev-postgres
# terminal 2
cd backend && uv sync && uv run uvicorn app.main:app --reload
# terminal 3
cd frontend && npm install && npm run dev
```

Vite serves the UI on `http://localhost:5175` and proxies API requests to the backend, so the browser only needs the frontend URL.

```bash
# tests (DB/Ollama-gated tests auto-skip when those aren't running)
cd backend && uv run pytest tests/ -v
cd frontend && npx vitest run

# golden-set RAG evaluation (slow; needs Ollama + Postgres)
cd backend && uv run pytest -m eval -v

# lint / typecheck
cd backend && uv run ruff check . && uv run mypy app
cd frontend && npm run lint && npm run typecheck
```
</details>

## ⚙️ Configuration

Copy `.env.example` to `.env` at the repo root — it is the canonical reference for every knob. The backend reads both `./.env` and `./backend/.env`. Highlights:

| Variable | Default | Notes |
|---|---|---|
| `DATABASE_URL` | `postgresql://copilot:copilot@localhost:5432/copilot` | Async driver coerced at runtime |
| `OLLAMA_BASE_URL` | `http://localhost:11434` | Where Ollama serves |
| `EMBEDDING_MODEL` | `nomic-embed-text` | 768-dim; must match across ingest + query |
| `LLM_MODEL` | `qwen3:14b` | Any local Ollama model with strong instruction-following |
| `CHUNK_SIZE` / `CHUNK_OVERLAP` | `400` / `50` | **Characters** (RecursiveCharacterTextSplitter, `len` measure) |
| `RETRIEVAL_MIN_SCORE` | `0.5` | Cosine-similarity floor for retrieved chunks |
| `HYBRID_SEARCH_ENABLED` | `true` | Fuse pgvector + Postgres full-text rankings with RRF (k = `RRF_K`, default 60) |
| `HYDE_ENABLED` | `false` | Embed an LLM-generated hypothetical answer instead of the question (adds one local-LLM round-trip) |
| `DOCS_FOLDER` | `./workspace` | Ingest-panel default |
| `ALLOWED_INGEST_ROOTS` | *(empty → `DOCS_FOLDER` + your home dir)* | JSON list of folders `/ingest` and `/sources` may read; anything else (incl. symlink escapes) is `403`. Set it to ingest from e.g. an external drive |
| `GOOGLE_DRIVE_ENABLED` | `false` | Drive routes 404 until you supply your own OAuth app credentials |
| `LOG_LEVEL` | `INFO` | |

Keep `.env` private; personal documents belong in `workspace/`, which is gitignored.

## 📁 Project layout

```
backend/
  app/
    api/          one route module per feature (health, ingest, wiki, watcher,
                  google_drive, query, conversations)
    core/         config, async DB bootstrap, shared background-job primitives
    services/     ingestion, retrieval, rag_service, wiki_compiler, watcher
    connectors/   local folder + experimental Google Drive
    models/       ORM (chunks, conversations) + Pydantic schemas
  tests/          220+ tests incl. tests/eval/ golden set (pytest -m eval)
frontend/
  src/            thin App shell + hooks/ (useChat, useHealth, …) + components/
infra/docker/     docker-compose.yml + ARM64 Dockerfiles
docs/             architecture, api, ingestion-pipeline, wiki-compiler,
                  connectors, development-guide, security, research.md, adr/
workspace/        your notes — gitignored, never committed
```

## 🗺️ Roadmap

Deliberately collapsed from six phases to three after an architecture review ([ADR-007](docs/adr/adr-007-descoping.md)) — the project optimizes for iteration speed and retrieval quality, not infrastructure breadth.

| Phase | Ships | Status |
|---|---|---|
| **1 — Foundation** | TDD ingestion + RAG + FastAPI + React + Docker Compose + CI | ✅ shipped |
| **2 — Consolidate & Complete** | LLM Wiki layer, watcher with opt-in debounced wiki auto-compile, browser upload + experimental Drive connector, conversation persistence, golden-set evaluation, doc/code consolidation | ✅ core shipped |
| **3 — Retrieval Quality** | Hybrid search (Postgres full-text + pgvector merged with Reciprocal Rank Fusion) ✔, optional HyDE flag ✔, eval-gated cross-encoder reranking (only if the golden set proves it's needed) | ✅ core shipped |

Cut on purpose: Terraform, Qdrant/BGE-M3 migration, ElevenLabs TTS (cloud TTS contradicts local-first; any future voice will be local-only). Kubernetes survives only as a possible one-weekend portfolio demo, never a phase.

## 📚 Research & citations

The architecture is grounded in the RAG literature — full annotated bibliography with each paper's limitations and how they shaped this roadmap in **[docs/research.md](docs/research.md)**. Cornerstones:

| Paper | What it contributes here |
|---|---|
| Lewis et al., *Retrieval-Augmented Generation* (NeurIPS 2020) — [arXiv:2005.11401](https://arxiv.org/abs/2005.11401) | The foundational retrieve-then-generate pattern; its index-freshness framing motivates the watcher |
| Gao et al., *RAG for LLMs: A Survey* (2024) — [arXiv:2312.10997](https://arxiv.org/abs/2312.10997) | The Naive→Advanced→Modular taxonomy this project's phases map onto; names *negative rejection*, which the refusal contract implements |
| Sarthi et al., *RAPTOR* (ICLR 2024) — [arXiv:2401.18059](https://arxiv.org/abs/2401.18059) | Peer-reviewed validation of storing LLM-written abstractions beside raw chunks — the wiki layer's design |
| Edge et al., *GraphRAG* (Microsoft, 2024) — [arXiv:2404.16130](https://arxiv.org/abs/2404.16130) | Pre-synthesized summaries answering corpus-level questions raw RAG can't |
| Cormack et al., *Reciprocal Rank Fusion* (SIGIR 2009) — [DOI:10.1145/1571941.1572114](https://dl.acm.org/doi/10.1145/1571941.1572114) | The Phase 3 fusion algorithm for hybrid keyword + vector search |
| Es et al., *RAGAS* (EACL 2024) — [arXiv:2309.15217](https://arxiv.org/abs/2309.15217) | Reference-free faithfulness metrics behind the golden-set eval |
| Packer et al., *MemGPT* (2023) — [arXiv:2310.08560](https://arxiv.org/abs/2310.08560) | A deliberate *anti*-influence: why conversation memory here is plain CRUD, not LLM-managed |

## 📖 Docs

| Doc | Contents |
|---|---|
| [Architecture](docs/architecture.md) | System layout, module map, ADR summary table |
| [API reference](docs/api.md) | Every endpoint with request/response shapes and curl examples |
| [Ingestion pipeline](docs/ingestion-pipeline.md) | Chunker, embedder, transactional re-ingest |
| [Wiki compiler](docs/wiki-compiler.md) | LLM Wiki generation, auto-compile triggering, query fallback |
| [Connectors](docs/connectors.md) | Local folder + experimental Google Drive |
| [Development guide](docs/development-guide.md) | Env vars, `uv` workflow, `make` targets |
| [Security & threat model](docs/security.md) | Local single-user assumptions, attack surface, controls, open findings |
| [Research & citations](docs/research.md) | Annotated bibliography behind the design |
| [ADRs](docs/adr/) | The seven decision records behind the current stack |

## 📄 License

MIT
