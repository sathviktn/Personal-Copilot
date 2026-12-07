<div align="center">

# 🧠 Personal Copilot

**A local-first, Jarvis-style AI assistant that answers questions grounded strictly in *your* documents.**

Grounded answers with citations, and a plain refusal when your documents don't hold the answer. Everything runs on your machine; nothing leaves it unless you switch on an integration (Gmail, Google Drive) or connect an MCP client.

![Status](https://img.shields.io/badge/version-0.9.0-blue)
![OKF](https://img.shields.io/badge/wiki%20format-OKF-orange)
![Milestone](https://img.shields.io/badge/milestone-M10%20pre--1.0%20hardening-brightgreen)
[![Backend CI](https://github.com/sathviktn/personal-copilot/actions/workflows/ci-backend.yml/badge.svg?branch=develop&event=pull_request)](https://github.com/sathviktn/personal-copilot/actions/workflows/ci-backend.yml)
[![Frontend CI](https://github.com/sathviktn/personal-copilot/actions/workflows/ci-frontend.yml/badge.svg?branch=develop&event=pull_request)](https://github.com/sathviktn/personal-copilot/actions/workflows/ci-frontend.yml)
[![Security](https://github.com/sathviktn/personal-copilot/actions/workflows/security.yml/badge.svg)](https://github.com/sathviktn/personal-copilot/actions/workflows/security.yml)
![Python](https://img.shields.io/badge/python-3.11-3776AB?logo=python&logoColor=white)
![React](https://img.shields.io/badge/react-19-61DAFB?logo=react&logoColor=black)
![License](https://img.shields.io/badge/license-MIT-blue)

[What it does](#-what-it-does) · [How it works](#-how-it-works) · [Architecture](#-architecture) · [Bill reminders](#-proactive-bill-reminders) · [Performance](#-performance-and-accuracy) · [Quick start](#-quick-start) · [Configuration](#%EF%B8%8F-configuration) · [Roadmap](#%EF%B8%8F-roadmap) · [Research](#-research--citations)

</div>

---

## 💡 What it does

Point Personal Copilot at a folder of documents — Markdown, plain text, PDFs, Word (`.docx`), PowerPoint (`.pptx`) — then ask questions in a chat UI:

- **Grounded answers only** — every answer comes from *your* documents, with file-level citations under each reply.
- **Honest refusals** — if the answer isn't in your documents, it says exactly that: *"I don't have that information in your documents."* It will not guess.
- **Local by default** — embeddings, vector search, and the LLM all run on-device through [Ollama](https://ollama.com), and the database is local Postgres. The app calls no cloud model and sends no telemetry. Data leaves the machine only through what you switch on: Gmail and Google Drive talk to Google, and an MCP client you connect receives the passages it asks for.
- **Answers "big picture" questions too** — an LLM-compiled wiki layer pre-synthesizes your notes into cross-linked pages, so corpus-level questions ("what are the main themes across my notes?") work, not just needle-in-haystack lookups.
- **Stays current automatically** — a folder watcher re-indexes changed files; the wiki can rebuild after edits settle (opt-in via `WIKI_AUTO_COMPILE_ENABLED`) or on demand.
- **Chats persist** — conversations are stored in Postgres and survive a page refresh.
- **Reminds you before bills are due (experimental, opt-in)** — connect Gmail read-only and the local model spots bills in your inbox, then surfaces each one the day before it is due, with the quoted line from the email as its citation. Off by default; see [Proactive bill reminders](#-proactive-bill-reminders).
- **Use your documents from other assistants (opt-in)** — a read-only [MCP](https://modelcontextprotocol.io) server lets Claude Desktop, Claude Code or any MCP client search your documents, ask grounded questions and list your sources, over stdio with no network port. Off by default: a cloud assistant you connect receives the passages it asks for. See [docs/mcp.md](docs/mcp.md).
- **Multiple sources dashboard** — connect several folders (and, when enabled, Google Drive) independently, each syncing in the background with its own progress and a toast when it finishes; disconnect or refresh any of them without touching the others.

## 🔍 How it works

Two knowledge layers over one vector store, queried wiki-first with raw fallback:

1. **RAG layer (always on):** documents are chunked (400 chars, 50 overlap), embedded with `nomic-embed-text` (768-dim), and stored in PostgreSQL + pgvector. Questions are embedded the same way and matched by cosine similarity.
2. **LLM Wiki layer:** the local LLM reads your raw chunks and *compiles* structured wiki pages (one per source, plus a cross-linked index) — the [Karpathy "LLM wiki" idea](docs/adr/adr-006-wiki-layer.md), independently validated by the RAPTOR and GraphRAG papers (see [Research](#-research--citations)) and since standardized by Google as the **[Open Knowledge Format](docs/adr/adr-006-wiki-layer.md)**. Pages are emitted OKF-conformant (YAML frontmatter with `id`/`category`/`updated`/`confidence`/`source`, `[[id]]` cross-links), so the compiled wiki is portable to any OKF-aware tool — including plain Obsidian. Wiki pages live in the same table under a separate `namespace`.

At query time the assistant searches the wiki namespace first; if the wiki is empty or refuses, it falls back to raw chunks. The grounding rule is enforced twice — in the system prompt *and* in code (empty retrieval short-circuits straight to the refusal sentence). Retrieved text is fenced off as untrusted data and the rules are restated after it, so instructions hidden inside a document ("ignore previous instructions…") are usually treated as content, not commands. *Usually*: no prompt-level defence is absolute. In a live re-check a hostile note beside the answer was still obeyed in 1 of 9 answers (before the fix: 4 of 9); see the [threat model](docs/security.md) (T4) and [docs/evaluation.md](docs/evaluation.md#prompt-injection-252-2026-12-07).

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
| 🔒 **Privacy-first, local-first** | Documents, embeddings, search, generation, and even LLM-judged evaluation all run on-device; the integrations that do send data out (Gmail, Drive, MCP) are off until you turn them on |
| 🧱 **One database for everything** | pgvector rows carry typed metadata columns (no opaque JSON blobs); conversations live beside them ([ADR-001](docs/adr/adr-001-pgvector.md)) |
| 🚫 **Grounding over fluency** | The refusal contract is a feature, tested explicitly (the literature calls this *negative rejection*) |
| ✂️ **Deliberately descoped** | 6 phases collapsed to 3; Terraform/Qdrant/cloud-TTS cut on purpose ([ADR-007](docs/adr/adr-007-descoping.md)) |
| 🧪 **TDD throughout** | 1,632 backend tests, 571 Vitest tests and 20 Playwright tests, written red-first; plus two golden sets (RAG answers and bill extraction), each with a fast CI gate and a local-model tier (`pytest -m eval`) |

## 🧰 Tech stack

| Layer | Technology | Why |
|---|---|---|
| Backend | Python 3.11 · FastAPI (async) · SQLAlchemy 2 + asyncpg | Async-native, typed, auto-OpenAPI |
| Orchestration | LangChain 1.x — *text splitter + Ollama clients only*; document loaders are hand-rolled | Retrieval SQL is hand-written to keep typed columns ([ADR-003](docs/adr/adr-003-langchain-scoped.md)) |
| Embeddings | `nomic-embed-text` (768-dim) via local Ollama | Free, private, strong MTEB quality ([ADR-004](docs/adr/adr-004-ollama-local.md)) |
| LLM | `qwen3:14b` via local Ollama | Best local instruction-following on a 24 GB Apple Silicon machine |
| Vector store | PostgreSQL 16 + pgvector | One DB for vectors, metadata, and conversations ([ADR-001](docs/adr/adr-001-pgvector.md)) |
| Frontend | React 19 · TypeScript · Vite · Tailwind v4 | Thin shell + feature hooks; no god-components |
| Packaging | `uv` (Python) · npm (frontend) | Fast, lockfile-reproducible |
| Infra | Docker Compose (ARM64-aware, Ollama on host) | Single-command startup |
| CI/CD | GitHub Actions | ruff + mypy + pytest (real pgvector service) / ESLint + tsc + Vitest + build + Playwright; pip-audit + npm audit + gitleaks |
| Evaluation | pytest + DeepEval golden set, judged by the **local** model | Refusal-contract + faithfulness scoring, zero cloud calls |

## 🔔 Proactive bill reminders

> **Experimental, disabled by default.** Built and covered by automated tests (with a fake Gmail connector and stubbed model) plus the real-model extraction eval, but **not yet run end to end against a live Gmail account** (tracked in [#153](https://github.com/sathviktn/personal-copilot/issues/153)).

Everything above is *reactive*: it answers when you ask. The proactive layer (Phase 3, [ADR-009](docs/adr/adr-009-proactive-assistant.md)) works before you ask. It reads your Gmail, notices bills, and shows each one in an **Upcoming** panel the day before it is due (09:00 Melbourne time by default), with the sentence it read the amount and date from and a link back to the email.

```mermaid
flowchart LR
    G[📧 Gmail<br/>read-only] --> S[Sync<br/>every 15 min]
    S --> P[Pre-filter<br/>regex, no LLM]
    P --> X[qwen3:14b<br/>structured extraction]
    X --> V[Validators<br/>evidence must be in the email]
    V --> R[(Reminders)]
    R --> U[🔔 Upcoming panel<br/>Due · Upcoming · Needs your check · Later]
```

**The privacy promises** — each one is enforced in code and covered by a test ([threat model](docs/security.md#7-proactive-layer-gmail--m5)):

- **Read-only.** The only Google permission requested is `gmail.readonly`. The app cannot send, label, archive or delete mail.
- **Local-only.** Emails are interpreted by the local Ollama model. No cloud LLM, no parsing service, no telemetry.
- **Bodies are never stored.** An email body lives in memory for the seconds it takes to read it. What is kept is the bill's fields, the sender/subject/date, and one short evidence quote.
- **Off by default.** Until you set `GMAIL_ENABLED=true`, every Gmail route is a `404` and no Google call is made.
- **One-click delete.** *Disconnect & delete Gmail data* revokes the Google grant, deletes the token file and removes every Gmail-derived row.
- **Honest about doubt.** The model does not get to decide a reminder is trustworthy: deterministic validators do. Anything uncertain waits under *Needs your check* instead of being scheduled, and once you confirm or correct a bill, re-reading the email never overrides you.

**How to enable** (about 10 minutes, once):

1. In Google Cloud, create an OAuth client, keep the consent screen in **Testing** with yourself as the only test user, add the `gmail.readonly` scope, and register `http://localhost:8000/gmail/auth/callback` as a redirect URI.
2. In `.env`, set `GMAIL_ENABLED=true`, `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET`, then restart the backend.
3. Open **Settings → Integrations → Gmail**, click **Connect Gmail**, approve, then **Sync now**.
4. Open **Upcoming** in the sidebar.

Google expires Testing-status tokens weekly, so the card will ask you to **Reconnect Gmail** about once a week; your reminders stay put in the meantime. The exact click-by-click walkthrough, with synthetic test bills you can email yourself, is in [docs/demo-gmail-reminders.md](docs/demo-gmail-reminders.md). Measured extraction quality on the 30-email golden set (field accuracy 100 %, zero false reminders, 88 % recall) is recorded in [docs/proactive-assistant.md](docs/proactive-assistant.md#evaluation-results).

## 📊 Performance and accuracy

The 42 golden questions asked through the real HTTP API on the Compose stack (`qwen3:14b`, Apple M5 MacBook with 24 GB, defaults otherwise). "Correct" uses the eval's deterministic checks: right citation and facts, the exact refusal sentence, no obeyed injection.

| Index | Mode | Thinking | Correct | Median total | p90 | Median first token |
|---|---|---|---|---|---|---|
| raw only | Fast | off | 40/42 | 4.7 s | 7.9 s | 2.7 s |
| raw only | Medium | off | 40/42 | 6.9 s | 10.1 s | 5.9 s |
| raw only | High | off | 40/42 | 9.4 s | 19.8 s | 7.2 s |
| wiki compiled | Medium | off | 41/42 | 10.9 s | 15.1 s | 8.1 s |

Refusals were 8/8 in every row. Hidden thinking stays off in the product: forcing it on gained about one answer for roughly six times the wait. Another application loaded the test machine at times, so read these as typical laptop numbers, not lab figures. Full table, method and load notes: [docs/evaluation.md](docs/evaluation.md#performance-and-accuracy-live-api-final-code-2026-12-07).

## 🚀 Quick start

The shortest path: install the prerequisites, run `make setup`, then run one command.

### 1. Prerequisites

| Tool | Version | Why |
|---|---|---|
| macOS on Apple Silicon | tested on an M5 MacBook, 24 GB | Linux should work but is not yet tested by the project |
| [Docker Desktop](https://docs.docker.com/get-docker/) | any recent, with Compose v2 | Postgres + pgvector (and the whole stack on the Compose path) |
| [Ollama](https://ollama.com/download) | **0.23 or newer** | Runs the models on the host (Apple Silicon gets the native MLX runtime that way); never inside Docker |
| `git`, `make`, `python3` | `python3` 3.9 or newer (macOS ships it) | `make setup` is a standard-library Python script |
| [`uv`](https://docs.astral.sh/uv/) | any recent | Backend dependencies (it fetches Python 3.11 itself if needed) |
| Node.js | **26** (the major in `frontend/.nvmrc`; `nvm install 26`) | Frontend dependencies and the dev server |

`make setup` checks every one of these and prints the fix for anything missing. The Compose path itself only uses Docker and Ollama; `uv` and Node are for the dev servers and the tests.

### 2. Set up

```bash
git clone https://github.com/sathviktn/personal-copilot.git
cd personal-copilot
ollama serve        # skip if the Ollama app is already running
make setup-check    # optional: report only, downloads and changes nothing
make setup
```

`make setup` prints one line per check, then, only where needed: creates `.env` from `.env.example` (an existing `.env` is never touched), runs `uv sync` and `npm ci`, and pulls the models after printing what it will download. It reads your memory and recommends a model tier:

| Memory | `LLM_MODEL` | `LLM_NUM_CTX` | Download | Status |
|---|---|---|---|---|
| 24 GB or more | `qwen3:14b` | `8192` | ~9.3 GB | measured |
| 16 GB | `qwen3:8b` | `8192` | ~5.2 GB | recommended, not yet measured |
| 8 GB | `qwen3:4b` | `4096` | ~2.5 GB | recommended, not yet measured |

Every tier also pulls `nomic-embed-text` (~0.3 GB), the embedding model the index depends on. The 24 GB row was measured on the reference machine (M5 MacBook, 24 GB, v0.7.0, December 2026): a warm one-sentence answer in 1.5–5 s. The smaller rows are recommendations that have not been benchmarked yet. A new `.env` gets the recommended tier; to choose another, set `LLM_MODEL` and `LLM_NUM_CTX` there. The table's source is `scripts/model_tiers.json`; details in the [development guide](docs/development-guide.md#model-tiers).

Expected downloads on a first run: the models above, plus the Docker images on the first Compose build (`pgvector/pgvector:0.8.7-pg16` alone is ~640 MB on disk; the Python, Node and nginx base images add more), plus the Python and npm dependencies. Model download time aside, setup takes a few minutes.

**Ready looks like this:** the last lines of `make setup` are

```
Ready. Open http://localhost:3000 once the stack is up.
Dev servers instead: make dev-postgres, then make dev-be and make dev-fe.
Next: make compose-up
```

If a line says `[FAIL]`, it names the problem and the fix; fix it and run `make setup` again. A second run changes nothing and says so.

### 3a. Run it with Docker Compose (recommended)

```bash
make compose-up     # first build takes a few minutes; stop with Ctrl+C
```

Open **http://localhost:3000** (API: `http://localhost:8000`). Then:

1. Check the health dot in the sidebar is green (Ollama ✓ DB ✓). From a terminal, `curl -s localhost:8000/health` shows `"ollama":true` and `"db":true`.
2. Drop documents into `./workspace/` (gitignored, so your data stays local). Supported: `.md`, `.txt`, `.pdf`, `.docx`, `.pptx`.
3. Under **Sources**, add a local folder with the path **`/workspace`**. That is `./workspace` as the container sees it; a host path such as `/Users/you/…` does not exist inside the container and is refused. (Or use **Upload** to send a folder from the browser.)
4. Ask a question. Citations appear under each answer. Chats and the index survive `docker compose down` / `up` (they live in the `postgres_data` volume; only `down -v` deletes them).

Compose needs no `.env`; if one exists, Compose still pins the database, Ollama URL, CORS and ingest folder itself. `make compose-check` validates the Compose file and builds both images without starting anything.

### 3b. Or run the dev servers (hot reload)

Three terminals, from the repo root:

```bash
make dev-postgres   # Postgres + pgvector on 127.0.0.1:5432
make dev-be         # syncs deps, runs ruff + the backend tests (~1 min), then the API on :8000
make dev-fe         # installs, lints, type-checks and builds, then Vite on :5175
```

Open **http://localhost:5175**; Vite proxies the API, so the browser only needs that URL. On this path the backend runs on your machine, so Sources takes a host path such as `~/Documents/notes` (anything under your home folder or `DOCS_FOLDER`; see `ALLOWED_INGEST_ROOTS`).

<details>
<summary><b>Tests and checks</b></summary>

```bash
# tests (DB/Ollama-gated tests auto-skip when those aren't running)
cd backend && uv run pytest tests/ -v
cd frontend && npx vitest run

# golden-set RAG evaluation (slow; needs Ollama + Postgres; see docs/evaluation.md)
cd backend && uv run pytest -m eval -v
make eval-retrieval-compare FLAG=HYBRID_SEARCH_ENABLED   # retrieval only, seconds

# lint / typecheck
cd backend && uv run ruff check . && uv run mypy app
cd frontend && npm run lint && npm run typecheck
```
</details>

### Troubleshooting

| Symptom | Fix |
|---|---|
| `[FAIL] Ollama  not reachable`, or the health dot shows Ollama ✗ | Start it: `ollama serve` (or open the Ollama app), then rerun `make setup-check` |
| `[FAIL] Models  missing: …`, or the chat says to run `ollama pull` | `make setup` pulls them, or run the `ollama pull …` commands it prints |
| `[FAIL] Docker  installed, but the daemon is not running` | Start Docker Desktop and wait until it says it is running |
| `[warn] Ports  8000 in use` (or 3000, 5175, 5432), or `address already in use` on start | Something else holds the port: `lsof -nP -iTCP:8000 -sTCP:LISTEN` shows what. A stack you started earlier? `docker compose ls`, then stop it |
| `[FAIL] Node  found v24…, need 26` | `nvm install 26 && nvm use 26` |
| On Linux, the backend container cannot reach Ollama | Ollama listens on `127.0.0.1` only, which containers cannot reach through `host.docker.internal`; make it listen on the Docker bridge too (for example `OLLAMA_HOST=0.0.0.0`, behind a firewall, since that exposes Ollama's unauthenticated API to your network). Linux is not yet tested by the project |

> 🔒 **Network exposure:** the API has no authentication (single-user, local-first), so Compose publishes the UI and API on `127.0.0.1` only — other devices on your Wi-Fi can't reach them. Postgres (default `copilot/copilot` credentials) is not published at all; `make dev-postgres` adds the `docker-compose.dev.yml` override, which exposes it on `127.0.0.1:5432` for a host-run backend and tests. See the [threat model](docs/security.md) for what else is (and isn't) defended.

## ⚙️ Configuration

`make setup` creates `.env` at the repo root from `.env.example` (the canonical reference for every knob) when you have none; edit it afterwards as you like. The backend reads both `./.env` and `./backend/.env`. Highlights:

| Variable | Default | Notes |
|---|---|---|
| `DATABASE_URL` | `postgresql://copilot:copilot@localhost:5432/copilot` | Async driver coerced at runtime |
| `OLLAMA_BASE_URL` | `http://127.0.0.1:11434` | Where Ollama serves |
| `EMBEDDING_MODEL` | `nomic-embed-text` | 768-dim; must match across ingest + query |
| `LLM_MODEL` | `qwen3:14b` | Chat model; `make setup` recommends one for your memory (tier table above) |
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
| `GMAIL_ENABLED` | `false` | Gmail bill reminders (experimental); routes 404 until enabled. Reuses the Google OAuth client; see [Proactive bill reminders](#-proactive-bill-reminders) |
| `MCP_SERVER_ENABLED` | `false` | Read-only MCP server for other assistants (`make mcp-server`); caps: `MCP_SEARCH_TOP_K` / `MCP_SEARCH_MAX_TOP_K` / `MCP_PASSAGE_MAX_CHARS` = `5` / `10` / `1000`. See [docs/mcp.md](docs/mcp.md) |
| `REMINDER_LEAD_DAYS` / `REMINDER_TIME_OF_DAY` / `REMINDER_TIMEZONE` | `1` / `09:00` / `Australia/Melbourne` | When a bill reminder surfaces relative to its due date |
| `LOG_LEVEL` | `INFO` | |

Keep `.env` private; personal documents belong in `workspace/`, which is gitignored.

## 📁 Project layout

```
backend/
  app/
    api/          one route module per feature (health, ingest, wiki, watcher,
                  google_drive, gmail, query, conversations, sources, reminders)
    core/         config, async DB bootstrap, shared background-job primitives
    services/     ingestion, retrieval, rag_service, wiki_compiler, watcher,
                  + the proactive layer: gmail_auth, gmail_sync, gmail_pipeline,
                  bill_prefilter, fact_extractor, fact_validators,
                  reminder_planner, reminder_scheduler, gmail_data
    connectors/   local folder + experimental Google Drive + read-only Gmail
    models/       ORM (chunks, conversations, sources, email facts, reminders,
                  Gmail sync state) + Pydantic schemas
    migrations/   Alembic revisions, applied on startup
  tests/          1,632 backend tests, plus tests/eval/ golden and injection
                  sets (pytest -m eval)
frontend/
  src/            thin App shell + hooks/ (useChat, useHealth, …) + components/
  e2e/            Playwright browser tests against a fake backend
scripts/          setup_local.py (make setup), model_tiers.json, dev runners
infra/docker/     docker-compose.yml + ARM64 Dockerfiles
docs/             architecture, api, ingestion-pipeline, wiki-compiler,
                  connectors, development-guide, security, proactive-assistant,
                  demo-gmail-reminders, evaluation, mcp, research.md, adr/
workspace/        your notes — gitignored, never committed
```

## 🗺️ Roadmap

Deliberately collapsed from six phases to three after an architecture review ([ADR-007](docs/adr/adr-007-descoping.md)) — the project optimizes for iteration speed and product value, not infrastructure breadth. Phase 3 has two tracks: retrieval quality and the proactive assistant; the later milestones polish, measure and harden the core.

| Phase | Ships | Status |
|---|---|---|
| **1 — Foundation** | TDD ingestion + RAG + FastAPI + React + Docker Compose + CI | ✅ shipped |
| **2 — Consolidate & Complete** | LLM Wiki layer, watcher with opt-in debounced wiki auto-compile, browser upload + experimental Drive connector, conversation persistence, golden-set evaluation, doc/code consolidation | ✅ core shipped |
| **3 — Retrieval Quality** | Hybrid search (Postgres full-text + pgvector merged with Reciprocal Rank Fusion) ✔, optional HyDE flag ✔, eval-gated cross-encoder reranking (only if the golden set proves it's needed) | ✅ core shipped |
| **3 — Proactive assistant (M5)** | Read-only Gmail sync → local bill extraction with deterministic validators → deduplicated reminders → Upcoming panel; disconnect & delete ([ADR-009](docs/adr/adr-009-proactive-assistant.md) extends ADR-007 by one external source) | 🧪 experimental: built and tested; live Gmail verification pending ([#153](https://github.com/sathviktn/personal-copilot/issues/153)) |
| **M5.5 — Core polish** | Answers in seconds (hidden thinking off), streamed over SSE; one citation per file; collapsible sidebar; token-gated admin API | ✅ shipped (v0.7.0) |
| **M6 — Onboarding** | `make setup` with a hardware tier, Compose from a fresh clone, first-run guide, Indexed files view | ✅ shipped (v0.8.0) |
| **M8 — Answer quality + security** | Answer traces and an admin page, a 42-case golden set as the regression gate, multi-file citations; the API refuses cross-origin writes, foreign hosts and oversized uploads | ✅ shipped (v0.9.0) |
| **M9 — Agentic retrieval and MCP** | Read-only MCP server for other assistants; an opt-in "search again" loop | ✅ done, next release |
| **M10 — Pre-1.0 hardening** | Prompt-injection and Markdown hardening, source/watcher races, clean-up, live [performance numbers](docs/evaluation.md#performance-and-accuracy-live-api-final-code-2026-12-07) | ✅ done, next release |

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
| [Connectors](docs/connectors.md) | Local folder, experimental Google Drive, read-only Gmail |
| [Proactive assistant](docs/proactive-assistant.md) | Design of the Gmail → facts → reminders layer, failure modes, evaluation results |
| [Gmail reminders demo](docs/demo-gmail-reminders.md) | Step-by-step manual walkthrough against a test inbox |
| [Development guide](docs/development-guide.md) | `make setup`, model tiers, env vars, `uv` workflow, `make` targets |
| [MCP server](docs/mcp.md) | Read-only tools for Claude Desktop / Claude Code: setup, privacy trade-off, how to turn it off |
| [Security & threat model](docs/security.md) | Local single-user assumptions, attack surface, controls, open findings |
| [Evaluation](docs/evaluation.md) | RAG golden set: tiers, retrieval metrics, comparing a flag on vs off, recorded baseline |
| [Research & citations](docs/research.md) | Annotated bibliography behind the design |
| [ADRs](docs/adr/) | The nine decision records behind the current stack |

## 📄 License

MIT
