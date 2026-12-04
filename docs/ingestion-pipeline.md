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
{"status": "ok", "documents": <distinct file count>, "chunks": <total rows written>,
 "files": [...per-file results...], "present": [<every ingestible relative path found>]}
```

`present` is what a source sync reconciles against (next section). With a
`source_id` the walk is strict: a folder that cannot be listed raises.

## Removed files: what a sync forgets (#175)

Ingesting only adds or replaces a file's rows, so removal is a separate step,
`app/services/reconcile.py`, run in one place for every flow that knows which
source owns a folder:

| Trigger | What is deleted | When nothing is deleted |
|---|---|---|
| `POST /sources/{id}/sync` (and the first sync after `POST /sources`), local folders | Raw chunks of **that source** (`source_id`) whose file is no longer ingestible in the folder: deleted, renamed (the new name is ingested), moved into a hidden folder, or renamed to an unsupported type. Same transaction: the wiki pages compiled from those files, the corpus index, and the source's new `documents` / `chunks`, which are counted from the index. | The folder is missing, renamed, unmounted or any folder in it is unreadable: the strict walk raises, the source shows `error`, the index is untouched. An existing but **empty** folder is a real "everything was deleted". Google Drive sources: never (the connector skips folders it fails to list, so a listing cannot prove a file is gone); their counts are still refreshed from the index. |
| Watcher start (`POST /watcher/start`, or auto-start after a folder ingest) | Once, before polling: the same reconciliation for every connected source whose folder is the watched folder. | Folder missing or unreadable (logged); rows with no source (see below). |
| Watcher, while running | The changed file's rows under its owning source (or un-owned rows when no source owns the folder), plus its wiki page once no copy remains anywhere. A watched folder that vanishes puts the watcher in `error`; it is never read as "every file deleted". | |
| `DELETE /sources/{id}` | Every chunk of the source and the wiki pages compiled from them. | |
| A file that is still there but can no longer be read or parsed | Its old rows (its old text must not stay answerable); the failure is still reported. An emptied file keeps zero rows. Embedding or database failures keep the old rows (likely transient). | |

Scoping: rows are replaced and deleted only within their owner. Two sources that
both hold `notes.md` never touch each other's rows (before #175 a sync of one
replaced the other's), and rows without a source (one-off `POST /ingest` folders
and browser uploads, `source_id` NULL) are never reconciled: nothing records
which folder they came from. Re-running `POST /ingest` on a folder therefore
still keeps rows of files deleted from it; use a source for a folder you edit.

Wiki: the wiki merges same-path files from every source into one page, so a
page is deleted once **no** raw chunk with its original path remains. Deleting
a page also deletes `wiki/index.md` (it still lists the page), and `/wiki/status`
reports `stale: true` while wiki pages exist without an index. A compile deletes
any page whose original is gone and writes a fresh index.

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
