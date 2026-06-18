# Ingestion Pipeline
> Last Updated: 2026-06-11
> Status: Active — Phase 1 complete end-to-end through pgvector persistence

## Overview
The ingestion pipeline turns selected local documents into queryable vector chunks. Phase 1 ships the full chain: connector → per-file loader → chunker → embedder → pgvector upsert → per-file artifact status. Incremental hashing (skip-if-unchanged), durable ingest jobs, and the watchdog re-indexer are deferred to Phase 2.

## Flow

```mermaid
flowchart LR
    A[Browser folder upload or host path] --> B[LocalFolderConnector.iter_supported_files]
    B --> C[LocalFolderConnector.load_file]
    C --> D[chunk_documents]
    D --> E[get_embeddings.embed_documents]
    E --> F[Per-file delete + insert]
    F --> G[(pgvector chunks table)]
    F --> H[/ingest/status artifacts]
```

## `IngestService.ingest_folder(folder_path, source_type) -> dict`

Async. Walks the selected folder, processes each supported file independently,
and reports success/failure per file. For a successful file it:

1. Loads Markdown or PDF documents through `LocalFolderConnector.load_file`.
2. Splits them with `chunk_documents`.
3. Strips NUL bytes before persistence so PostgreSQL text columns cannot reject malformed PDF output.
4. Embeds the chunks with `nomic-embed-text` through Ollama.
5. Deletes existing rows for that logical `file_path`.
6. Inserts the fresh chunks for that file.

This keeps re-ingestion idempotent per file while allowing bad files to be
skipped. A corrupt PDF, unsupported binary, or loader error is logged with the
file path and returned in the `files` array instead of aborting the whole
folder.

Returned shape:
```python
{
    "status": "ok" | "partial",
    "documents": <successful file count>,
    "chunks": <total rows written>,
    "files": [
        {
            "file_path": "notes/example.md",
            "status": "ingested",
            "chunks": 4,
            "error": None,
        },
        {
            "file_path": "reports/broken.pdf",
            "status": "failed",
            "chunks": 0,
            "error": "short loader error",
        },
    ],
}
```

`POST /ingest/upload` uses the same service after writing browser-selected
files into a temporary folder. The upload endpoint records unsupported file
types up front so the right artifacts panel can show failed files even though
the connector never attempts to load them.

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

## `LocalFolderConnector`

Phase 1 exposes three small methods:

| Method | Role |
|---|---|
| `iter_supported_files()` | Recursively finds supported files under the selected root |
| `load_file(file_path)` | Loads one Markdown/PDF file and normalizes `metadata["source"]` to a folder-relative path |
| `list_documents()` | Compatibility helper that yields all loaded documents |

Hidden folders are skipped. Unsupported files are ignored by host-path ingest
and explicitly reported as failed artifacts by browser upload ingest.

## `chunk_documents(documents, source_type="local", chunk_size=None, chunk_overlap=None) -> list[Document]`

Splits with `RecursiveCharacterTextSplitter`. By default it uses
`settings.chunk_size` and `settings.chunk_overlap`; the settings page can send
per-ingest overrides through `/ingest/upload`. Each chunk's `metadata` dict is
enriched with:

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
