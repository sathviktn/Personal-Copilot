# Architecture

Personal Copilot is a local-first retrieval-augmented generation system. Phase 2 keeps the architecture local and private while adding an LLM Wiki layer, opt-in folder watcher, connector abstraction, and single-command Docker startup.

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
- **Small Phase 2 surface:** local folders are the only ingestion source, with no app auth, no multi-user mode, and no hosted live demo. Google Drive OAuth/token handling exists as Phase 2.x groundwork, but Drive ingestion stays disabled until token-backed listing/loading lands.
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
