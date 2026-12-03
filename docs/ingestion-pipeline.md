# Ingestion Pipeline
> Last Updated: 2026-06-09
> Status: Active

## Overview
The ingestion pipeline turns raw source documents and generated wiki pages into queryable vector chunks. Phase 2 stores both in the same pgvector-backed table and separates them with `namespace = "raw"` or `namespace = "wiki"`.

## Flow

```mermaid
flowchart LR
    A[workspace/ vault] --> B[SourceConnector.list_documents]
    B --> C[chunk_documents]
    C --> D[get_embeddings.embed_documents]
    D --> E[IngestService.ingest_source]
    E --> F[(pgvector chunks table)]
    F --> G[WikiCompiler]
    G --> C
```

## `IngestService.ingest_folder(folder_path, source_type) -> dict`

Async. Walks the vault, chunks every supported file, embeds in a single batch call to Ollama, then in **one transaction** deletes every existing row whose `file_path` is in the touched set and inserts the freshly-chunked rows. This makes re-ingestion idempotent — running it twice on an unchanged vault yields the same row count.

Returned shape:
```python
{"status": "ok", "documents": <distinct file count>, "chunks": <total rows written>}
```

## `chunks` table (from `ChunkRecord`)

| Column | Type | Notes |
|---|---|---|
| `id` | UUID pk | `uuid4()` default |
| `file_path` | varchar(1024) | btree-indexed for fast per-file delete |
| `page_number` | int | 1-indexed |
| `chunk_index` | int | sequential per file, starting at 0 |
| `source_type` | varchar(32) | `"local"` / `"wiki"` / future source types |
| `namespace` | varchar(32) | `"raw"` or `"wiki"` |
| `file_hash` | varchar(64) | SHA-256 of logical source content |
| `indexed_at` | timestamptz | UTC |
| `content` | text | raw chunk text |
| `embedding` | `vector(768)` | nomic-embed-text |

## `chunk_documents(documents, source_type="local", namespace="raw") -> list[Document]`

Splits with `RecursiveCharacterTextSplitter(chunk_size=settings.chunk_size, chunk_overlap=settings.chunk_overlap)` and enriches each chunk's `metadata` dict with:

| Field | Value | Source |
|---|---|---|
| `file_path` | input `metadata["source"]` (vault-relative path) | from connector |
| `page_number` | `metadata["page"] + 1` if int else `1` (PyPDFLoader is 0-indexed) | from loader |
| `chunk_index` | sequential int per file, starting at 0 | computed |
| `indexed_at` | UTC `datetime` snapshot taken once per call | computed |
| `source_type` | connector id such as `"local"` / `"google_drive"` | argument |
| `namespace` | `"raw"` / `"wiki"` | argument |
| `file_hash` | SHA-256 per logical file/page set | computed |

Chunks are grouped by `file_path` first so `chunk_index` restarts per file even when the connector emits multiple `Document`s per file (e.g. one per PDF page).

## `get_embeddings() -> OllamaEmbeddings`

Returns a `langchain_ollama.OllamaEmbeddings` instance wired to `settings.embed_model` (`nomic-embed-text`, 768-dim) and `settings.ollama_base_url`. Shared by the ingestion *and* retrieval paths so the same model embeds documents and queries.

## Resetting local schema

Schema changes are Alembic migrations applied on startup (`init_db()` runs `alembic upgrade head`; see [ADR-008](adr/adr-008-alembic.md)), so existing databases upgrade in place. To start over from an empty schema:

```bash
make reset-db
```

This drops every app table plus `alembic_version` and re-runs the migrations; re-ingest documents and recompile the wiki afterwards.

## Related
- [Architecture](architecture.md)
- [Connectors](connectors.md)
- [Wiki Compiler](wiki-compiler.md)
- [Development Guide](development-guide.md)
