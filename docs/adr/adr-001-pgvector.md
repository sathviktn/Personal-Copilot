# ADR-001: pgvector over a dedicated vector database
> Status: Accepted | Date: 2026-05-18

## Context
Phase 1 of Personal Copilot needs vector similarity search over `nomic-embed-text` (768-dim) embeddings of a single user's notes — call it 10³–10⁴ chunks today, 10⁵ when a few years of Obsidian + PDFs are loaded. The chunks also need relational metadata (`file_path`, `page_number`, `chunk_index`, `indexed_at`, `source_type`) that's used both at retrieval time and by the future `/sources` endpoint and watchdog re-indexer.

The constraint that matters most for a personal, local-first app: **how many services have to be running on the M5 for the system to work?** Every extra container or daemon is one more thing to start, log, healthcheck, and explain in the README.

## Decision
Use the **`pgvector` extension on a single Postgres 16 instance** as both the vector store and the relational store. The `chunks` table holds embeddings (`vector(768)`) alongside typed columns, and pgvector's `<=>` cosine distance operator drives retrieval.

## Alternatives Considered

| Option | Why rejected |
|---|---|
| **Pinecone** | Cloud-only, requires API key, contradicts the "no data leaves the machine" rule. Free tier exists but billing surprises are a real-world risk for a side project. |
| **Weaviate (self-hosted)** | A whole second service in docker-compose, its own auth model, GraphQL-flavoured API. Overkill at our scale. |
| **Qdrant (self-hosted)** | Genuinely fast and well-engineered, but still a second service to operate and a second source of truth — metadata would either live in Postgres *and* Qdrant payloads (sync burden) or only in Qdrant (loses SQL joins for future features). Earmarked as a Phase 6 upgrade target precisely because the swap is a one-config-change away. |
| **ChromaDB** | Embedded mode is appealing for a personal app, but the persistence story is weaker than Postgres + WAL, and metadata querying is limited. |
| **FAISS in-process** | No persistence story without rolling our own. Loses transactional guarantees the moment ingestion fails mid-write. |

## Consequences

**Positive**
- One container in docker-compose (`pgvector/pgvector:pg16`), one connection string, one backup procedure.
- Metadata and vectors live in the same row — per-file deletes during re-ingestion are a single `DELETE WHERE file_path = ANY(...)`, fully transactional with the inserts.
- `pg_dump` is the backup tool; no special vector-store export format to learn.
- Free `CREATE INDEX USING ivfflat` / `hnsw` upgrade path the moment query latency gets noticeable.

**Negative / accepted risk**
- pgvector is slower than Qdrant or a tuned FAISS index at 10⁶+ vectors. We are nowhere near that, and `EXPLAIN ANALYZE` is one command away when we get there.
- No native sparse/dense hybrid search — Phase 3 will need a separate BM25 dependency plus RRF fusion in application code rather than getting it from the store for free.
- Locked into the asyncpg / SQLAlchemy combo; swap to Qdrant later means rewriting `RetrievalService.retrieve` and the seed path in `IngestService` (manageable — both are ~30-line methods).

## Related
- `backend/app/models/chunk.py` — the `ChunkRecord` schema this decision shapes
- [ADR-002: asyncpg + NullPool](adr-002-asyncpg-nullpool.md) — the driver choice that flows from picking Postgres
- [ADR-003: LangChain for loading only](adr-003-langchain-scoped.md) — why we don't use LangChain's `PGVector` wrapper
