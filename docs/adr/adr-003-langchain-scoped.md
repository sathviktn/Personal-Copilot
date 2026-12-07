# ADR-003: LangChain for loading only, hand-rolled retrieval

> Status: Accepted | Date: 2026-05-18
>
> **Status update (#18, #257):** the loaders listed below were later replaced by small hand-rolled loaders (`pypdf`, `python-docx`, `python-pptx`, stdlib text) in `app/connectors/local_folder.py`, and `langchain-community` was removed. The rest of this decision (splitter and Ollama clients only, hand-written retrieval SQL) still holds. The text below is the original record.

## Context
LangChain ships a `PGVector` vector store that wraps Postgres + pgvector behind its `VectorStore` interface — `from_documents`, `similarity_search_with_score`, the lot. On paper it's the obvious fit: we use Postgres + pgvector (see [ADR-001: pgvector](adr-001-pgvector.md)), we already have LangChain in deps for document loaders, and the wrapper would save us writing SQL.

In practice the wrapper imposes **its own schema**: a `langchain_pg_collection` table plus a `langchain_pg_embedding` table with a generic `cmetadata JSONB` column. Our `ChunkRecord` model (see `backend/app/models/chunk.py`) has typed columns — `file_path`, `page_number`, `chunk_index`, `source_type`, `indexed_at` — because those fields are queried directly (per-file deletes during re-ingestion, future `/sources` endpoint listing distinct `file_path`s, watchdog re-indexer comparing `indexed_at`). Forcing them through a JSONB blob loses the btree index on `file_path` and turns `DELETE WHERE file_path = ANY(...)` into a JSONB containment query.

So the choice was: bend our data model to LangChain's wrapper, or use LangChain selectively for the parts where it adds value and write the ~20 lines of SQL where it doesn't.

## Decision
Use LangChain for **document loading and LLM clients only**:
- `TextLoader` and `PyPDFLoader` in `app/connectors/local_folder.py`
- `RecursiveCharacterTextSplitter` in `app/services/ingestion.py`
- `OllamaEmbeddings` and `ChatOllama` in `app/services/ingestion.py` / `app/main.py`

**Do not** use `langchain_community.vectorstores.PGVector`. Write retrieval directly:
```python
stmt = (
    select(ChunkRecord, ChunkRecord.embedding.cosine_distance(q_vec).label("distance"))
    .order_by("distance")
    .limit(top_k)
)
```
(implemented in `app/services/retrieval.py` via `pgvector.sqlalchemy.Vector.cosine_distance`)

## Alternatives Considered

| Option | Why rejected |
|---|---|
| **Full LangChain `PGVector` wrapper** | Forces the langchain_pg_embedding schema; typed metadata columns become a JSONB blob; per-file deletes become JSONB containment queries; the chunks table stops being human-greppable in `psql`. |
| **Dual-write: LangChain `PGVector` + our `chunks` table** | Two sources of truth for the same data. Sync failures during ingestion would leave the stores divergent silently. Hard rule violated: one row, one home. |
| **Drop LangChain entirely, write our own PDF/Markdown loaders** | PyPDFLoader handles per-page metadata, encoding edge cases, and password-protected PDFs. `RecursiveCharacterTextSplitter`'s separator-aware splitting is a non-trivial chunk of code. No reason to re-derive it. |
| **Use LangChain only for chains (`RetrievalQA`), with our retrieval underneath** | Considered — we'd implement `BaseRetriever` and plug it into `RetrievalQA`. Rejected because the actual chain is twelve lines: format context, render strict-grounding prompt, call `ChatOllama`, return. The framework saves nothing at that size and adds a debugging layer when prompts misbehave. |

## Consequences

**Positive**
- `chunks` table is the single source of truth for embeddings + metadata. Backups, manual inspection, and ad-hoc SQL all just work.
- `RetrievalService.retrieve` is ~25 lines and uses the same `AsyncSessionLocal` as the rest of the app. No second connection pool, no second config surface.
- Swapping LangChain versions is low-risk — we only touch the loader/embeddings/chat surfaces, which are the most stable parts of the LangChain API.
- Loader work (PDF pagination, encoding, separator-aware splitting) stays delegated to a maintained library.

**Negative / accepted risk**
- We own the retrieval SQL. If pgvector adds a new operator or index type, we have to wire it up by hand rather than getting it from a `PGVector` upgrade.
- Hybrid search (Phase 3 BM25 + dense fusion) won't get to reuse LangChain's `EnsembleRetriever` plumbing — we'll write the RRF fusion ourselves. Tradeoff already priced in via [ADR-001: pgvector](adr-001-pgvector.md)'s "no native sparse/dense hybrid" note.
- Newcomers to the codebase who expect `from langchain.vectorstores import PGVector` will be briefly surprised; mitigated by the comment block in `services/retrieval.py` pointing here.

## Related
- [ADR-001: pgvector](adr-001-pgvector.md) — the schema this ADR protects
- `backend/app/services/retrieval.py` — the hand-rolled query
- `backend/app/connectors/local_folder.py` — where LangChain loaders are used
