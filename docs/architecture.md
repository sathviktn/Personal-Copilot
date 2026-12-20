# Architecture

Personal Copilot is a local-first retrieval-augmented generation system, deliberately built as one modular monolith (FastAPI + Postgres/pgvector + Ollama), not microservices — see [ADR-007](adr/adr-007-descoping.md) for why that's the right call at solo, single-user scale.

## What it does, in full

Moved here from the README in the front-page rewrite (#280); the README keeps
four headline features with a clip each.

Point Personal Copilot at a folder of documents — Markdown, plain text, PDFs, Word (`.docx`), PowerPoint (`.pptx`) — then ask questions in a chat UI:

- **Grounded answers only** — every answer comes from *your* documents, with file-level citations under each reply.
- **Honest refusals** — if the answer isn't in your documents, it says exactly that: *"I don't have that information in your documents."* It will not guess.
- **Local by default** — embeddings, vector search, and the LLM all run on-device through [Ollama](https://ollama.com), and the database is local Postgres. The app calls no cloud model and sends no telemetry. Data leaves the machine only through what you switch on: Gmail and Google Drive talk to Google, and an MCP client you connect receives the passages it asks for.
- **Answers "big picture" questions too** — an LLM-compiled wiki layer pre-synthesizes your notes into cross-linked pages, so corpus-level questions ("what are the main themes across my notes?") work, not just needle-in-haystack lookups.
- **Stays current automatically** — a folder watcher re-indexes changed files; the wiki can rebuild after edits settle (opt-in via `WIKI_AUTO_COMPILE_ENABLED`) or on demand.
- **Chats persist** — conversations are stored in Postgres and survive a page refresh.
- **Reminds you before bills are due (experimental, opt-in)** — connect Gmail read-only and the local model spots bills in your inbox, then surfaces each one the day before it is due, with the quoted line from the email as its citation. Off by default; see [proactive-assistant.md](proactive-assistant.md).
- **Use your documents from other assistants (opt-in)** — a read-only [MCP](https://modelcontextprotocol.io) server lets Claude Desktop, Claude Code or any MCP client search your documents, ask grounded questions and list your sources, over stdio with no network port. Off by default: a cloud assistant you connect receives the passages it asks for. See [mcp.md](mcp.md).
- **Multiple sources dashboard** — connect several folders (and, when enabled, Google Drive) independently, each syncing in the background with its own progress and a toast when it finishes; disconnect or refresh any of them without touching the others.

## How answers are grounded

Two knowledge layers over one vector store, queried wiki-first with raw fallback:

1. **RAG layer (always on):** documents are chunked (400 chars, 50 overlap), embedded with `nomic-embed-text` (768-dim), and stored in PostgreSQL + pgvector. Questions are embedded the same way and matched by cosine similarity.
2. **LLM Wiki layer:** the local LLM reads your raw chunks and *compiles* structured wiki pages (one per source, plus a cross-linked index) — the [Karpathy "LLM wiki" idea](adr/adr-006-wiki-layer.md), independently validated by the RAPTOR and GraphRAG papers (see [research.md](research.md)) and since standardized by Google as the **[Open Knowledge Format](adr/adr-006-wiki-layer.md)**. Pages are emitted OKF-conformant (YAML frontmatter with `id`/`category`/`updated`/`confidence`/`source`, `[[id]]` cross-links), so the compiled wiki is portable to any OKF-aware tool — including plain Obsidian. Wiki pages live in the same table under a separate `namespace`.

At query time the assistant searches the wiki namespace first; if the wiki is empty or refuses, it falls back to raw chunks. The grounding rule is enforced twice — in the system prompt *and* in code (empty retrieval short-circuits straight to the refusal sentence). Retrieved text is fenced off as untrusted data and the rules are restated after it, so instructions hidden inside a document ("ignore previous instructions…") are usually treated as content, not commands. *Usually*: no prompt-level defence is absolute. In a live re-check a hostile note beside the answer was still obeyed in 1 of 9 answers (before the fix: 4 of 9); see the [threat model](security.md) (T4) and [evaluation.md](evaluation.md#prompt-injection-252-2026-12-07).

## System diagram

One deliberately small **modular monolith** — FastAPI + Postgres/pgvector + Ollama + React. No microservices, no queues, no Kubernetes ([ADR-007](adr/adr-007-descoping.md) explains why that's the right call at solo, single-user scale).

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
        RS --> LLM[qwen3.5:9b<br/>via Ollama<br/>strict grounding prompt]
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
    participant LLM as Ollama (qwen3.5:9b)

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

## Design principles

| Principle | What it means here |
|---|---|
| 🔒 **Privacy-first, local-first** | Documents, embeddings, search, generation, and even LLM-judged evaluation all run on-device; the integrations that do send data out (Gmail, Drive, MCP) are off until you turn them on |
| 🧱 **One database for everything** | pgvector rows carry typed metadata columns (no opaque JSON blobs); conversations live beside them ([ADR-001](adr/adr-001-pgvector.md)) |
| 🚫 **Grounding over fluency** | The refusal contract is a feature, tested explicitly (the literature calls this *negative rejection*) |
| ✂️ **Deliberately descoped** | 6 phases collapsed to 3; Terraform/Qdrant/cloud-TTS cut on purpose ([ADR-007](adr/adr-007-descoping.md)) |
| 🧪 **TDD throughout** | 1,817 backend tests, 575 Vitest tests and 20 Playwright tests, written red-first; plus two golden sets (RAG answers and bill extraction), each with a fast CI gate and a local-model tier (`pytest -m eval`) |

## Core Flow

```text
workspace/
  -> LocalFolderConnector (or the experimental Drive connector)
  -> hand-rolled loaders: text, pypdf, python-docx, python-pptx (#18)
  -> chunk_documents()
  -> OllamaEmbeddings(nomic-embed-text)
  -> ChunkRecord(namespace="raw") rows in PostgreSQL + pgvector
  -> WikiCompiler (manual via POST /wiki/compile; debounced auto-compile when WIKI_AUTO_COMPILE_ENABLED=true)
  -> ChunkRecord(namespace="wiki") rows in PostgreSQL + pgvector
  -> hybrid retrieval: pgvector cosine + Postgres full-text, RRF-fused
  -> RagService wiki-first/raw-fallback routing (optional HyDE probe;
     optional agentic check → search again with a rewritten query, #171)
  -> chat model via chat_model.local_chat_model() → the active provider
     (chat_provider.py, ADR-011): ChatOllama(qwen3.5:9b) by default, or a local
     OpenAI-style server (LLM_PROVIDER=openai_compatible); strict grounding
     prompt; passages fenced as untrusted data and the rules restated after
     them (#252)
  -> FastAPI QueryResponse (POST /query), or the same answer as
     Server-Sent Events (POST /query/stream: status → tokens → done),
     with a refusal gate so a refusal is never streamed in part (#167)
  -> ConversationRecord/MessageRecord persisted in PostgreSQL
  -> React chat UI with citations, restored from history on reload
```

## Module Map

Each endpoint family in `backend/app/api/` owns its own routes and any
process-local background state it needs, built on two shared primitives
in `app/core/jobs.py` (`StatusStore`, a lock-protected status dict; and
`SingletonTask`, an owner of at-most-one asyncio task with
ensure/reschedule/cancel semantics). This replaced three independently
hand-rolled state machines with one pattern used three ways: the ingest
progress store, the wiki compiler's running/pending state, and the
watcher's poll loop.

The proactive layer (Phase 3, M5) reuses the same primitives: three
`SingletonTask`s own the Gmail poll loop, the manual sync and the reminder
scheduler. It is described in its own section below.

The MCP server (#172, opt-in) is a second front door to the same services,
not a second pipeline: `app/mcp_server.py` runs as its own stdio process,
started by the MCP client, and registers three read-only tools from
`app/services/mcp_tools.py`, which call `RetrievalService.retrieve` (search),
`RagService.query` (ask, so routing, the refusal contract and answer traces
are those of `POST /query`) and the `GET /sources` route function (list
sources). It reads the same settings and database as the API.

```text
MCP client (Claude Desktop / Claude Code)
  -> stdin/stdout (no port)
  -> app.mcp_server (MCPServer, off unless MCP_SERVER_ENABLED)
  -> KnowledgeTools: search_documents | ask_documents | list_sources
  -> RetrievalService | RagService | GET /sources route  -> Postgres / Ollama
```

## Proactive Layer (Phase 3 / M5)

The RAG and wiki layers are *reactive*: they answer when asked. The proactive
layer notices bills in the user's Gmail and reminds them the day before each
one is due ([ADR-009](adr/adr-009-proactive-assistant.md); full design and
failure modes in [proactive-assistant.md](proactive-assistant.md)). It adds no
infrastructure: same process, same Postgres, same Ollama. It is off unless
`GMAIL_ENABLED=true`.

**Experimental.** Every component below is built and covered by automated
tests (with a fake Gmail connector and a stubbed model) plus the real-model
extraction eval, but the layer has **not yet been run end to end against a
live Gmail account** (tracked in [#153](https://github.com/sathviktn/personal-copilot/issues/153)).

```mermaid
flowchart TD
    G[Gmail API<br/>gmail.readonly] -->|messages.list / history.list / messages.get| S[GmailSyncService<br/>poll every 15 min + Sync now]
    S <-->|historyId cursor, status| ST[(gmail_sync_state)]
    S -->|GmailMessage, body in memory only| PF{bill_prefilter<br/>amount AND due cue or hint}
    PF -->|not a candidate| X[dropped, nothing stored]
    PF -->|candidate| EX[FactExtractor<br/>qwen3.5:9b, JSON schema, temp 0]
    EX --> V{fact_validators<br/>evidence, amount, date, window}
    V -->|none / rejected| X
    V -->|high or low confidence| F[(email_facts<br/>fields + evidence quote)]
    F --> PL[ReminderPlanner<br/>dedupe key, remind_at in Melbourne time]
    PL --> R[(reminders<br/>needs_review / scheduled / due / snoozed / done / dismissed)]
    SC[ReminderScheduler<br/>60 s tick + startup catch-up] -->|scheduled or snoozed becomes due| R
    R --> API[GET /reminders<br/>PATCH /reminders/id]
    API --> UI[Upcoming panel<br/>Due / Upcoming / Needs your check / Later]
    UI -->|confirm, edit, done, snooze, dismiss| API
```

| Component | Module | Role | Key property |
|---|---|---|---|
| Gmail auth | `services/gmail_auth.py` | OAuth URL, code exchange, token file, refresh, revoke | Only `gmail.readonly`; `invalid_grant` (expired or revoked grant, incl. one forced refresh after a 401) becomes a persistent `reauth_required` state |
| Gmail connector | `connectors/gmail.py` | The only code that knows Gmail's wire format | Protocol-first (`GmailConnector`), typed errors for expired history, rate limits and 401 |
| Sync | `services/gmail_sync.py` | Bounded full sync, history-based partial sync, poll loop | Cursor advances only after every message was processed; writes nothing but `gmail_sync_state`, and nothing at all until an account is connected |
| Pipeline processor | `services/gmail_pipeline.py` | Per message: pre-filter → extract → `save_fact` + plan | LLM call runs outside any transaction; fact and reminder commit together |
| Pre-filter | `services/bill_prefilter.py` | Pure regex gate that decides which emails deserve an LLM call | Tuned for recall (100 % on golden-set bills is asserted) |
| Extractor | `services/fact_extractor.py` | One schema-constrained local LLM call per candidate | Email fenced as untrusted data; transport errors propagate to hold the cursor |
| Validators | `services/fact_validators.py` | Pure checks that compute the *stored* confidence | The model never decides alone whether a reminder is trusted |
| Planner | `services/reminder_planner.py` | One deduplicated reminder per bill, timed in `REMINDER_TIMEZONE` | Never resets a state the user set (`done`, `dismissed`, `snoozed`), and never touches a reminder the user confirmed or edited |
| Scheduler | `services/reminder_scheduler.py` | Flips `scheduled`/`snoozed` to `due` | One transition function, `fire_due_reminders`, which is the hook for M7 notifications |
| Delete path | `services/gmail_data.py` | Purges every Gmail-derived row in one transaction | Reminders go by `ON DELETE CASCADE` from their fact |
| API | `api/gmail.py`, `api/reminders.py` | OAuth, status, sync, disconnect; list and act on reminders | Transition table is data (`ALLOWED_FROM`); forbidden moves are `409` |
| UI | `hooks/useGmail.ts` + `GmailCard`, `hooks/useReminders.ts` + `UpcomingPanel` | Settings card and the Upcoming view | Every item shows its evidence quote and source email |

Four decisions carry the design:

- **The email body is transient.** It exists in memory between
  `messages.get` and the end of extraction. What is stored is the extracted
  fields, the sender/subject/received headers, Gmail ids and a short evidence
  quote.
- **Confidence is computed, not self-reported.** A fact is `high` (and so
  becomes a scheduled reminder) only when every deterministic validator passes
  and the model's own number clears `EXTRACTOR_MIN_MODEL_CONFIDENCE`. Anything
  less lands in *Needs your check* and waits for the user.
- **A failure never loses mail.** An unreachable Ollama raises out of the
  processor, the sync keeps its cursor, and the next poll retries the same
  window. Reprocessing is idempotent by construction (unique keys on both
  tables), and it never undoes a user decision: a confirmed or edited
  reminder and its fact are stamped as user-owned and skipped by both
  writers.
- **Time is local, storage is UTC.** `remind_at` is computed with `zoneinfo`
  as wall-clock time in `REMINDER_TIMEZONE` (default 09:00 Australia/Melbourne,
  one day before the due date) and stored as `timestamptz`.

Measured extraction quality lives in
[proactive-assistant.md](proactive-assistant.md#evaluation-results); the
manual end-to-end walkthrough is [demo-gmail-reminders.md](demo-gmail-reminders.md).

## Load-Bearing Decisions

- **Privacy first:** documents, embeddings, vector search, and generation all run locally by default.
- **Typed storage:** pgvector rows use explicit metadata columns instead of an opaque JSON blob so ingestion, retrieval, and future source summaries remain easy to query.
- **Small ingestion surface:** browser-uploaded local folders, plus an experimental, disabled-by-default Google Drive connector. Gmail (also disabled by default) is read for bill reminders only and is never indexed into the chunk store. There is still no app auth, no multi-user mode, and no hosted live demo.
- **Grounding over fluency:** the assistant refuses unsupported questions instead of filling gaps with model knowledge.
- **Namespace separation:** raw and wiki chunks share one table but are separated by `namespace`, which keeps retrieval reusable and migration to a future vector store simple.
- **Every answer leaves a trace (#184):** `RagService` records one `answer_traces` row per question in the code path `/query` and `/query/stream` share: tiers tried, passage *references* (never text) with score, fused rank and cited, the outcome, and stage timings. It is written in the background so it can never fail or delay an answer, pruned after `TRACE_RETENTION_DAYS`, and read only through `/admin/traces`. It is the instrument for the answer-quality work (#168–#170).
- **Every prompt's passages fit the context window (#254):** Ollama does not refuse an oversized prompt, it cuts it (measured: 100 passages at `LLM_NUM_CTX=8192`, about 48,000 characters, were evaluated as 4,098 tokens, so most of the context and the rules were lost). Each tier's context is cut to a character budget derived from `LLM_NUM_CTX` minus reserves for the answer and the fixed instructions and the actual question and chat context (`prompt_fence.passage_budget_chars`), keeping the best-scored passages in their order (`fit_to_context`; the best one is always kept). With the default modes this never bites (High sends 20 passages, about 9,000 characters, against about 20,000 at 8192); it bounds `POST /query` with `top_k` 50 and the agentic loop's merged context.
- **The chat model is a choice; embeddings are not (ADR-011, #308):** every chat call goes through `local_chat_model()` (`app/services/chat_model.py`), which asks the active provider in `app/services/chat_provider.py`. `LLM_PROVIDER=ollama` (the default) builds the same `ChatOllama` as before, with `reasoning` and one `num_ctx` (a keyword-argument snapshot test pins this). `openai_compatible` talks to a server that speaks the OpenAI-style chat protocol (LM Studio, llama.cpp's server, vLLM) over plain `httpx`: `POST /chat/completions`, the same request streamed as server-sent events, and `GET /models` for `/health`. No redirect is followed and no response body reaches an exception or a log line. Its address (`LLM_BASE_URL`) must be on this machine: any other host stops startup, because cloud chat models arrive only with ADR-011's later steps. JSON-schema replies are not proven for such a server yet, so the three features that need a fixed reply shape say so instead of failing oddly: the agentic check is skipped, contextual retrieval indexes plain passages, bill reading refuses. Embeddings and search stay on Ollama whatever the chat model is.
- **Agentic retrieval is bounded and off by default (#171):** with `AGENTIC_RETRIEVAL_ENABLED`, before a tier's passages go to the answer model the chat model judges them in one JSON-schema call (`app/services/agentic_retrieval.py`: sufficient, what is missing, a search query). If they fall short, the same tier is searched with that query and the new passages are added; the answer is then written as before, so the refusal sentence and the citation rule are untouched. Hard caps: `AGENTIC_MAX_ROUNDS` searches per question (default 2) and `AGENTIC_TIME_BUDGET_SECONDS` (default 30) for checks and searches together, one budget shared across tiers (the check runs under `asyncio.wait_for` with the time left, and so does the search again, #254); a tier's context never grows past twice the mode's top-k; a failed, late or useless check just ends the loop. A failed check is logged as its exception type only, never the model's reply or a traceback, since a schema failure's message quotes the raw reply (#254). It runs in Medium and High only (`AGENTIC_RETRIEVAL_MODES`), lives in the tier walk `/query` and `/query/stream` share, streams a `searching_again` status, and records every check as a round on its tier in the answer trace: verdict, timings, passage references and the query as a length and hash, never model-written text (#254). The check sees passages through the same fences as the answer (`app/services/prompt_fence.py`) and uses the chat model's settings, so Ollama never reloads. Measured in `docs/evaluation.md`.
- **Other assistants get a read-only, opt-in door (#172):** the MCP server is stdio only (no listener, so no new network surface), off by default, and exposes exactly three read-only tools that reuse the existing retrieval and answer services. Its one privacy cost is stated where it is enabled: a cloud assistant as the client receives the passages it asks for ([mcp.md](mcp.md), [security.md](security.md#10-mcp-server-172)).
- **Chats persist, memory doesn't get clever:** conversations are plain CRUD rows in Postgres, not LLM-managed memory — see docs/research.md's MemGPT entry for why that restraint matters on a local 14B model.

## Tech stack at a glance

The short version of the table below, as the README used to show it (#280).

| Layer | Technology | Why |
|---|---|---|
| Backend | Python 3.11 · FastAPI (async) · SQLAlchemy 2 + asyncpg | Async-native, typed, auto-OpenAPI |
| Orchestration | LangChain 1.x — *text splitter + Ollama clients only*; document loaders are hand-rolled | Retrieval SQL is hand-written to keep typed columns ([ADR-003](adr/adr-003-langchain-scoped.md)) |
| Embeddings | `nomic-embed-text` (768-dim) via local Ollama | Free, private, strong MTEB quality ([ADR-004](adr/adr-004-ollama-local.md)) |
| LLM | `qwen3.5:9b` via local Ollama (since #304; was `qwen3:14b`) | Measured against `qwen3:14b` on the golden set: same or better accuracy, 1.5 to 3.3 times faster depending on the mode ([choosing-a-model.md](choosing-a-model.md)) |
| Vector store | PostgreSQL 16 + pgvector | One DB for vectors, metadata, and conversations ([ADR-001](adr/adr-001-pgvector.md)) |
| Frontend | React 19 · TypeScript · Vite · Tailwind v4 | Thin shell + feature hooks; no god-components |
| Packaging | `uv` (Python) · npm (frontend) | Fast, lockfile-reproducible |
| Infra | Docker Compose (ARM64-aware, Ollama on host) | Single-command startup |
| CI/CD | GitHub Actions | ruff + mypy + pytest (real pgvector service) / ESLint + tsc + Vitest + build + Playwright; pip-audit + npm audit + gitleaks |
| Evaluation | pytest + DeepEval golden set, judged by the **local** model | Refusal-contract + faithfulness scoring, zero cloud calls |

## Tech Stack — ADR Summary Table

| # | Decision | Choice | Alternatives Considered | Key Reason |
|---|---|---|---|---|
| 001 | Backend language | Python 3.11 | 3.12, Node.js, Go | Best library compat for LangChain, FastAPI, pgvector in 2026 |
| 002 | Package manager | uv | pip, poetry, conda | 100x faster than pip; lockfile for reproducible installs |
| 003 | Web framework | FastAPI | Flask, Django, Express | Async-native; built-in Pydantic v2 validation; auto-docs |
| 004 | LLM orchestration | LangChain 1.x, used narrowly: `langchain-core`, `langchain-ollama`, `langchain-text-splitters` | LlamaIndex, Haystack, raw SDK | The text splitter and the Ollama clients are worth borrowing; loaders are hand-rolled (#18) and retrieval is hand-written SQL ([ADR-003](adr/adr-003-langchain-scoped.md)) |
| 005 | Local model runner | Ollama (MLX) | OpenAI API, HuggingFace, LM Studio | Runs on M5 GPU; zero cost; 100% private; easy model swap |
| 006 | Embedding model | `nomic-embed-text` (v1.5, 768-dim) via Ollama | OpenAI text-embedding-3-small, BGE-M3 | Free, local, strong MTEB quality; the `vector(768)` column is tied to it ([ADR-004](adr/adr-004-ollama-local.md)) |
| 007 | LLM (generation) | qwen3:14b, then qwen3.5:9b from #304 | llama3.3, gemma3, gpt-4o-mini | Best instruction-following + reasoning locally on 24GB M5 |
| 008 | Vector store | pgvector (Postgres) | Qdrant, Pinecone, ChromaDB | One DB for everything; SQL joins; typed metadata columns |
| 009 | Frontend | React + TypeScript + Vite | Streamlit, Gradio, Vue, Next.js | Production-grade; AU market standard; type-safe |
| 010 | Containers | Docker + Compose (ARM64) | Manual install, Podman, Kubernetes | One-command setup; identical env on any machine; native M5; K8s/Terraform deliberately descoped (ADR-007) |
| 013 | CI/CD | GitHub Actions | CircleCI, Jenkins, GitLab CI | Native GitHub integration. Test workflows run once per promotion PR (`phase-N` → `develop` → `main`); the security scan runs on every PR and weekly; issue PRs into a phase branch are gated by the full local checks (#213, #215, #220) |
| 014 | Testing | Pytest + small DeepEval golden set | unittest, RAGAS, manual | TDD discipline + lightweight LLM-as-judge eval |

(Old rows 011 — Kubernetes and 012 — Terraform were removed when the roadmap
was collapsed to three phases; see [ADR-007](adr/adr-007-descoping.md).)

---

## Two Core Principles Behind Every Decision

> **1. Privacy-first, local-first** — personal data never leaves the machine by default.
> **2. Simple now, upgradeable later** — every component swappable with one config change.

### Upgrade Paths (documented, not scheduled)

These are escape hatches recorded in the ADRs, not roadmap items. None has a
realistic trigger at single-user scale, which is exactly why they were cut from
the roadmap ([ADR-007](adr/adr-007-descoping.md)).

| Current | Possible upgrade | Would-be trigger |
|---|---|---|
| pgvector | dedicated vector store | vectors exceed ~1M or multi-user concurrency (unreachable for one user's notes) |
| nomic-embed-text | stronger local embedding model | golden-set eval shows recall is embedding-bound |
| qwen3.5:9b | larger local model | golden-set eval shows answer quality is model-bound |
