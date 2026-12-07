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

Async. Walks the folder and ingests every supported file on its own, `INGEST_CONCURRENCY` files at a time (default 4). For each file it loads, chunks, embeds the chunks in batches through Ollama, then in **one transaction per file** deletes that file's existing rows (same path, namespace and owning source) and inserts the new ones. One file failing does not undo the others, and re-ingestion is idempotent: running it twice on an unchanged folder yields the same row count.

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
| Watcher start (`POST /watcher/start`, or auto-start after a folder ingest) | Once, before polling: the same reconciliation for every connected local source whose folder is the watched folder or lies inside it (#260). A source that is syncing or being deleted is skipped. | Folder missing or unreadable (logged); rows with no source (see below). |
| Watcher, while running | The changed file's rows under its owning source (see "Which source a watched file belongs to" below; un-owned rows for a file in no source), plus its wiki page once no copy remains anywhere. A watched folder that vanishes puts the watcher in `error`; it is never read as "every file deleted". | |
| `DELETE /sources/{id}` | Every chunk of the source and the wiki pages compiled from them. | |
| A file that is still there but can no longer be read or parsed | Its old rows (its old text must not stay answerable); the failure is still reported. An emptied file keeps zero rows. Embedding or database failures keep the old rows (likely transient). | |

Scoping: rows are replaced and deleted only within their owner. Two sources that
both hold `notes.md` never touch each other's rows (before #175 a sync of one
replaced the other's), and rows without a source (one-off `POST /ingest` folders
and browser uploads, `source_id` NULL) are never reconciled: nothing records
which folder they came from. Re-running `POST /ingest` on a folder therefore
still keeps rows of files deleted from it; use a source for a folder you edit.

### Which source a watched file belongs to (#260)

The watcher watches one folder, normally `DOCS_FOLDER`; sources are folders
inside it (with Compose, `/workspace` is the mount and a source is
`/workspace/notes`). Each changed or deleted file is routed by where it lies:

- **Inside a source folder:** it is that source's file. Its rows use the path
  relative to the source folder and the source's `source_id`, exactly what a
  sync of that source writes, so they are replaced in place; a delete forgets
  them and the wiki page as a sync does. Before #260 the watcher indexed such
  a file a second time (`notes/a.md`, no source) and left the source's copy
  stale. Handling a file this way also removes any un-owned rows under its
  `DOCS_FOLDER`-relative path, which cleans those old duplicates without a
  migration.
- **Nested sources:** the innermost source folder wins. The outer source's
  own copy of that file (a sync of the outer folder indexes everything under
  it) is refreshed by the outer source's next sync.
- **Source busy:** while the owning source syncs or is being deleted, nothing
  is written beside that job (a deleted source must not get rows back). The
  path stays pending and is retried after the next quiet period, on a later
  poll (#264): the sync may already have read the old text. Once the sync
  ends the retry indexes the change; once a deleted source is gone, the retry
  routes the file afresh (another source, or none). While the watcher writes, it holds the same per-source claim
  (`watching`), so `DELETE /sources/{id}` and a manual sync answer `409` for
  that moment and the admin guard counts it as a source sync.
- **In no source:** unchanged behaviour. The file is indexed relative to the
  watched folder with no `source_id`, like a one-off `POST /ingest` of that
  folder; it is not reconciled at watcher start (nothing records its folder),
  but a delete seen while the watcher runs removes it.
- A symlink pointing outside its folder is never read (#259), whichever case
  applies.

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
| `content` | text | raw chunk text (what citations show and the answer model reads) |
| `context` | text, nullable | situating line for contextual retrieval (#169); NULL when the flag was off, for wiki rows, or when the model failed for that file |
| `embedding` | `vector(768)` | nomic-embed-text |

## `chunk_documents(documents, source_type="local", namespace="raw") -> list[Document]`

Splits with `RecursiveCharacterTextSplitter(chunk_size=settings.chunk_size, chunk_overlap=settings.chunk_overlap)` and enriches each chunk's `metadata` dict with:

| Field | Value | Source |
|---|---|---|
| `file_path` | input `metadata["source"]` (vault-relative path) | from connector |
| `page_number` | `metadata["page"] + 1` if int else `1` (`PdfLoader` and `PptxLoader` count from 0) | from loader |
| `chunk_index` | sequential int per file, starting at 0 | computed |
| `indexed_at` | UTC `datetime` snapshot taken once per call | computed |
| `source_type` | connector id such as `"local"` / `"google_drive"` | argument |
| `namespace` | `"raw"` / `"wiki"` | argument |
| `file_hash` | SHA-256 per logical file/page set | computed |

Chunks are grouped by `file_path` first so `chunk_index` restarts per file even when the connector emits multiple `Document`s per file (e.g. one per PDF page).

## Contextual retrieval (#169, off by default)

A 400-character chunk often loses what it is about: the Kyoto row of an
itinerary table does not say which trip, a router's settings do not say which
router. With `CONTEXTUAL_RETRIEVAL_ENABLED=true`, ingest asks the local chat
model (`LLM_MODEL`, same `LLM_NUM_CTX`, thinking off, temperature 0, so Ollama
keeps its one loaded copy) for one short sentence per raw chunk that situates
it in its document (`app/services/chunk_context.py`). Anthropic described the
technique as "contextual retrieval" (2024).

- **For retrieval only.** The line is stored in `chunks.context`, embedded in
  front of the chunk (`line + "\n\n" + chunk`) and included in the full-text
  input: the GIN index and the keyword leg use
  `to_tsvector('english', (coalesce(context, '') || ' ') || content)`, so a
  row without a line searches exactly as before. `content` is unchanged:
  citations and the answer prompt never see the line.
- **One call per batch of a document.** The document (its first 12,000
  characters) is sent once with up to 8 numbered passages; the reply is
  schema-constrained JSON with one line per passage. A file of 20 chunks
  costs 3 calls.
- **The document is untrusted.** It is fenced in `<document>`/`<passage>`
  blocks, look-alike tags inside are defanged, the system prompt says
  instructions inside are content, and each reply line is reduced to one
  plain sentence of at most 200 characters (tags, markdown and control
  characters removed).
- **Never a failed ingest.** A model error, a timeout (180 s per call) or a
  malformed or mismatched reply logs the file path and the error type (never
  the text) and indexes that file as plain chunks.
- **Raw only.** Local folders, uploads and Google Drive files get lines;
  compiled wiki pages are already self-describing and never do.

**Flipping the flag.** It applies when a file is (re-)indexed, so after
turning it on or off, sync each source (or re-run `/ingest`) to rebuild:
until then files indexed the old way stay as they were, and the watcher only
re-indexes files that change. The index never silently mixes without saying
so: `GET /knowledge/summary` reports `contextual_retrieval.enabled` and
`files_with_context`; "on" with `files_with_context` below `files` means some
documents still need a sync (or their model call failed; the log says which).
Turning it off and syncing writes NULL lines, back to plain chunks.

Cost and measured effect on the golden set: [evaluation.md](evaluation.md).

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
