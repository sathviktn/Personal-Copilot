# Architecture

Personal Copilot is a local-first retrieval-augmented generation system. Phase 1 keeps the architecture deliberately narrow: one local document source, one vector database, one FastAPI backend, and one React frontend. The goal is to prove the full private RAG loop end-to-end before adding automation, cloud connectors, durable conversations, or orchestration complexity.

## Phase 1 System Flow

```text
Browser folder picker or workspace/
  -> LocalFolderConnector
  -> Markdown/PDF loaders
  -> chunk_documents()
  -> OllamaEmbeddings(nomic-embed-text)
  -> ChunkRecord rows in PostgreSQL + pgvector
  -> RetrievalService cosine search
  -> ChatOllama(qwen3:14b) with strict grounding prompt
  -> FastAPI QueryResponse
  -> React chat UI with conversations, citations, and artifacts
```

## Runtime Surfaces

| Surface | Responsibility |
|---|---|
| FastAPI `/health` | Dependency probe for Ollama and Postgres |
| FastAPI `/ingest` | Host-path ingest for scripts and tests |
| FastAPI `/ingest/upload` | Browser folder-picker ingest using multipart uploads |
| FastAPI `/ingest/status` | Single-user ingest progress plus per-file artifact rows |
| FastAPI `/query` | Greeting fast path, retrieval, strict-grounded local generation, and citations |
| React left rail | New chat, conversation switching, health status, settings |
| React chat pane | Message history, query mode, composer, folder button beside input |
| React artifacts pane | Current chat folder label, ingested files, failed files |
| React settings page | Chunk size and overlap overrides for the next folder ingest |

## Load-Bearing Decisions

- **Privacy first:** documents, embeddings, vector search, and generation all run locally by default.
- **Typed storage:** pgvector rows use explicit metadata columns instead of an opaque JSON blob so ingestion, retrieval, and future source summaries remain easy to query.
- **Small Phase 1 surface:** local folders only, no auth, no cloud, no durable conversation persistence, and no hosted live demo. The app is designed for one local user and a portfolio-quality engineering story.
- **Grounding over fluency:** the assistant refuses unsupported questions instead of filling gaps with model knowledge.
- **Visible ingest failures:** corrupt or unsupported files are skipped per file and shown in the artifacts pane so one bad file does not hide the rest of the folder.
- **Shared corpus, chat-local hints:** all ingested chunks live in one local vector table; the active chat's recent messages and artifact names are used only to improve retrieval recall for follow-up questions.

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
| 008 | Vector store | pgvector (Postgres) | Qdrant, Pinecone, ChromaDB | One DB for everything; SQL joins; clear upgrade path to Qdrant |
| 009 | Frontend | React + TypeScript + Vite | Streamlit, Gradio, Vue, Next.js | Production-grade; AU market standard; type-safe |
| 010 | Containers | Docker + Compose (ARM64) | Manual install, Podman | One-command setup; identical env on any machine; native M5 |
| 011 | Orchestration (Phase 3) | Kubernetes (kind local) | Docker Compose only, Nomad | Proves DevOps skills; StatefulSet, CronJob, Ingress |
| 012 | IaC (Phase 4) | Terraform | Pulumi, AWS CDK, manual | AU DevOps standard; cloud-agnostic; version-controlled infra |
| 013 | CI/CD | GitHub Actions | CircleCI, Jenkins, GitLab CI | Free for public repos; native GitHub integration; badges |
| 014 | Testing | Pytest + DeepEval | unittest, RAGAS, manual | TDD discipline + LLM-as-judge eval = AI Engineer differentiator |

---

## Two Core Principles Behind Every Decision

> **1. Privacy-first, local-first** — personal data never leaves the machine by default.
> **2. Simple now, upgradeable later** — every component swappable with one config change.

### Planned Upgrade Path

| Current | Phase 6 Upgrade | Trigger |
|---|---|---|
| pgvector | Qdrant | When vectors exceed 1M or need higher concurrency |
| Nomic Embed v2 | BGE-M3 | When retrieval quality needs improvement |
| qwen3:14b (local) | gpt-4o-mini (OpenAI) | When API cost is acceptable and quality ceiling matters |
| Docker Compose | Kubernetes | Phase 3 — already planned |
| Local Terraform | GCP/AWS via Terraform | Phase 4 — already planned |
