# Ingestion Pipeline
> Last Updated: 2026-05-18
> Status: Active — Phase 1 complete end-to-end through pgvector persistence

## Overview
The ingestion pipeline turns documents on disk into queryable vector chunks. Phase 1 ships the full chain: connector → chunker → embedder → pgvector upsert. Incremental hashing (skip-if-unchanged) and the watchdog re-indexer are deferred to Phase 2.

## Flow

```mermaid
flowchart LR
    A[workspace/ vault] --> B[LocalFolderConnector.list_documents]
    B --> C[chunk_documents]
    C --> D[get_embeddings.embed_documents]
    D --> E[IngestService.ingest_folder]
    E --> F[(pgvector chunks table)]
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
| `source_type` | varchar(32) | `"local"` / `"drive"` / `"slack"` |
| `indexed_at` | timestamptz | UTC |
| `content` | text | raw chunk text |
| `embedding` | `vector(768)` | nomic-embed-text |

## `chunk_documents(documents, source_type="local") -> list[Document]`

Splits with `RecursiveCharacterTextSplitter(chunk_size=settings.chunk_size, chunk_overlap=settings.chunk_overlap)` and enriches each chunk's `metadata` dict with:

| Field | Value | Source |
|---|---|---|
| `file_path` | input `metadata["source"]` (vault-relative path) | from connector |
| `page_number` | `metadata["page"] + 1` if int else `1` (PyPDFLoader is 0-indexed) | from loader |
| `chunk_index` | sequential int per file, starting at 0 | computed |
| `indexed_at` | UTC `datetime` snapshot taken once per call | computed |
| `source_type` | `"local"` / `"drive"` / `"slack"` | argument |

Chunks are grouped by `file_path` first so `chunk_index` restarts per file even when the connector emits multiple `Document`s per file (e.g. one per PDF page).

## `get_embeddings() -> OllamaEmbeddings`

Returns a `langchain_ollama.OllamaEmbeddings` instance wired to `settings.embed_model` (`nomic-embed-text`, 768-dim) and `settings.ollama_base_url`. Shared by the ingestion *and* retrieval paths so the same model embeds documents and queries.

## Related
- [Architecture](architecture.md)
- [Connectors](connectors.md)
- [Development Guide](development-guide.md)
