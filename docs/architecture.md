# Architecture

Personal Copilot is a local-first retrieval-augmented generation system. Phase 2 keeps the architecture local and private while adding an LLM Wiki layer, auto local-folder watching, connector abstraction, and single-command Docker startup.

## Phase 2 Core Flow

```text
workspace/
  -> SourceConnector / LocalFolderConnector
  -> Markdown/PDF loaders
  -> chunk_documents()
  -> OllamaEmbeddings(nomic-embed-text)
  -> ChunkRecord(namespace="raw") rows in PostgreSQL + pgvector
  -> optional WikiCompiler
  -> ChunkRecord(namespace="wiki") rows in PostgreSQL + pgvector
  -> RagService wiki-first/raw-fallback search
  -> ChatOllama(qwen3:14b) with strict grounding prompt
  -> FastAPI QueryResponse
  -> React chat UI with citations
```

## Load-Bearing Decisions

- **Privacy first:** documents, embeddings, vector search, and generation all run locally by default.
- **Typed storage:** pgvector rows use explicit metadata columns instead of an opaque JSON blob so ingestion, retrieval, and future source summaries remain easy to query.
- **Small Phase 2 surface:** ingestion stays intentionally narrow: browser-uploaded local folders and token-backed Google Drive folders only. There is still no app auth, no multi-user mode, and no hosted live demo.
- **Grounding over fluency:** the assistant refuses unsupported questions instead of filling gaps with model knowledge.
- **Namespace separation:** raw and wiki chunks share one table but are separated by `namespace`, which keeps retrieval reusable and migration to a future vector store simple.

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
