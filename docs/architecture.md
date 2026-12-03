# Architecture

Personal Copilot is a local-first retrieval-augmented generation system, deliberately built as one modular monolith (FastAPI + Postgres/pgvector + Ollama), not microservices — see [ADR-007](adr/adr-007-descoping.md) for why that's the right call at solo, single-user scale.

## Phase 2 Core Flow

```text
workspace/
  -> SourceConnector / LocalFolderConnector
  -> Markdown/PDF loaders
  -> chunk_documents()
  -> OllamaEmbeddings(nomic-embed-text)
  -> ChunkRecord(namespace="raw") rows in PostgreSQL + pgvector
  -> WikiCompiler (manual via POST /wiki/compile; debounced auto-compile when WIKI_AUTO_COMPILE_ENABLED=true)
  -> ChunkRecord(namespace="wiki") rows in PostgreSQL + pgvector
  -> hybrid retrieval: pgvector cosine + Postgres full-text, RRF-fused
  -> RagService wiki-first/raw-fallback routing (optional HyDE probe)
  -> ChatOllama(qwen3:14b) with strict grounding prompt
  -> FastAPI QueryResponse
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

The proactive layer (Phase 3, M5) adds `app/api/gmail.py` on the same
pattern: `SingletonTask`s own the Gmail poll loop and the manual sync.
The service chain behind it is `services/gmail_sync.py` (cursor-based
sync) → `services/gmail_pipeline.py` (**#132**, the per-message
processor: `bill_prefilter` → `fact_extractor` → `reminder_planner` in one
transaction) → `services/reminder_scheduler.py` (flips reminders to
`due`). See `docs/proactive-assistant.md` and ADR-009.

## Load-Bearing Decisions

- **Privacy first:** documents, embeddings, vector search, and generation all run locally by default.
- **Typed storage:** pgvector rows use explicit metadata columns instead of an opaque JSON blob so ingestion, retrieval, and future source summaries remain easy to query.
- **Small ingestion surface:** browser-uploaded local folders, plus an experimental, disabled-by-default Google Drive connector. There is still no app auth, no multi-user mode, and no hosted live demo.
- **Grounding over fluency:** the assistant refuses unsupported questions instead of filling gaps with model knowledge.
- **Namespace separation:** raw and wiki chunks share one table but are separated by `namespace`, which keeps retrieval reusable and migration to a future vector store simple.
- **Chats persist, memory doesn't get clever:** conversations are plain CRUD rows in Postgres, not LLM-managed memory — see docs/research.md's MemGPT entry for why that restraint matters on a local 14B model.

## Tech Stack — ADR Summary Table

| # | Decision | Choice | Alternatives Considered | Key Reason |
|---|---|---|---|---|
| 001 | Backend language | Python 3.11 | 3.12, Node.js, Go | Best library compat for LangChain, FastAPI, pgvector in 2026 |
| 002 | Package manager | uv | pip, poetry, conda | 100x faster than pip; lockfile for reproducible installs |
| 003 | Web framework | FastAPI | Flask, Django, Express | Async-native; built-in Pydantic v2 validation; auto-docs |
| 004 | LLM orchestration | LangChain v0.3+ | LlamaIndex, Haystack, raw SDK | Ready-made RAG building blocks; best connector ecosystem |
| 005 | Local model runner | Ollama (MLX) | OpenAI API, HuggingFace, LM Studio | Runs on M5 GPU; zero cost; 100% private; easy model swap |
| 006 | Embedding model | Nomic Embed v2 | OpenAI text-embedding-3-small, BGE-M3 | Free, local, top-10 MTEB quality, 8K context, runs on CPU |
| 007 | LLM (generation) | qwen3:14b | llama3.3, gemma3, gpt-4o-mini | Best instruction-following + reasoning locally on 24GB M5 |
| 008 | Vector store | pgvector (Postgres) | Qdrant, Pinecone, ChromaDB | One DB for everything; SQL joins; typed metadata columns |
| 009 | Frontend | React + TypeScript + Vite | Streamlit, Gradio, Vue, Next.js | Production-grade; AU market standard; type-safe |
| 010 | Containers | Docker + Compose (ARM64) | Manual install, Podman, Kubernetes | One-command setup; identical env on any machine; native M5; K8s/Terraform deliberately descoped (ADR-007) |
| 013 | CI/CD | GitHub Actions | CircleCI, Jenkins, GitLab CI | Free for public repos; native GitHub integration; badges |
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
| qwen3:14b | larger local model | golden-set eval shows answer quality is model-bound |
