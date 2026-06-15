# API Reference
> Last Updated: 2026-06-11
> Status: Active

## Overview
The Personal Copilot backend exposes JSON HTTP endpoints plus a multipart
folder-upload endpoint. All paths are relative to `http://localhost:8000` in
local dev. CORS is open to the React dev server (Phase 1 — locked down in
Phase 4).

## `GET /health`

Liveness + dependency probe. Always returns `200`; the body's bool fields say what's actually up.

```http
GET /health
```
```json
{
  "status": "ok",
  "version": "0.1.0",
  "ollama": true,
  "db": true
}
```

| Field | Meaning |
|---|---|
| `status` | Always `"ok"` if the API process is responding |
| `version` | App version string |
| `ollama` | `true` if `GET {OLLAMA_BASE_URL}` returned 200 within 2 s |
| `db` | `true` if `SELECT 1` succeeded on the async engine |

```bash
curl http://localhost:8000/health
```

## `POST /ingest`

Queues a host-path re-index. This is useful for scripts and tests. The browser
UI uses `/ingest/upload` because browsers do not expose absolute folder paths.
Re-ingestion is idempotent per file path, and individual file failures are
reported through `/ingest/status` instead of failing the whole job.

```http
POST /ingest
Content-Type: application/json

{
  "folder_path": "/abs/path/to/workspace",
  "source_type": "local"
}
```
```json
{"status": "started"}
```

| Field | Type | Default | Notes |
|---|---|---|---|
| `folder_path` | string | required | Absolute path on the host running the API |
| `source_type` | string | `"local"` | One of `"local"`, `"drive"`, `"slack"` |

```bash
curl -X POST http://localhost:8000/ingest \
  -H 'content-type: application/json' \
  -d '{"folder_path": "./workspace"}'
```

## `POST /ingest/upload`

Accepts files from the browser folder picker. Each `files` part has a matching
`relative_paths` form field containing the file's path inside the selected
folder. Unsupported or failed files are reported through `/ingest/status`.
Optional `chunk_size` and `chunk_overlap` fields let the settings page override
the backend defaults for the next ingest. Each uploaded file is streamed to a
temporary folder and rejected if it exceeds `MAX_UPLOAD_FILE_MB`.

```http
POST /ingest/upload
Content-Type: multipart/form-data

folder_label=Downloads
chunk_size=800
chunk_overlap=150
relative_paths=notes/a.md
files=@a.md
```

```json
{"status": "started"}
```

## `GET /ingest/status`

Returns the current ingest job snapshot, including per-file artifacts for the
right-hand UI panel.

```json
{
  "state": "done",
  "progress": 100,
  "folder_label": "Downloads",
  "documents": 32,
  "documents_done": 32,
  "chunks": 984,
  "files": [
    {
      "file_path": "resume.md",
      "status": "ingested",
      "chunks": 6,
      "error": null
    },
    {
      "file_path": "archive.zip",
      "status": "failed",
      "chunks": 0,
      "error": "Unsupported file type"
    }
  ],
  "error": null
}
```

## `POST /query`

Handles simple greetings directly, otherwise embeds a retrieval query, retrieves
the most-similar chunks from pgvector, filters out rows below
`RETRIEVAL_MIN_SCORE`, and asks the local LLM (qwen3:14b) to answer **using only
the retrieved context**. If the answer isn't in context, returns the exact
refusal sentence.

```http
POST /query
Content-Type: application/json

{
  "question": "What are Sat's skills?",
  "mode": "medium",
  "conversation_context": "User is asking follow-up questions about the OT FCA report.",
  "artifact_files": ["reports/ot-fca-report.pdf"]
}
```
```json
{
  "answer": "Sat's skills include Python, TypeScript, React, FastAPI, ...",
  "sources": [
    {
      "file_path": "about-me/bio.md",
      "page_number": 1,
      "chunk_index": 0,
      "score": 0.82
    }
  ]
}
```

| Field | Type | Default | Constraints |
|---|---|---|---|
| `question` | string | required | |
| `mode` | string | `"medium"` | One of `"fast"`, `"medium"`, `"high"` |
| `top_k` | int | `10` | Backward-compatible field; mode controls the effective depth |
| `conversation_context` | string or null | `null` | Recent frontend chat text used only to improve retrieval recall |
| `artifact_files` | string[] | `[]` | Files attached to the active chat, used only as retrieval hints |

| Mode | Retrieval depth | Ollama context | Intended use |
|---|---:|---:|---|
| `fast` | 5 chunks | 4k tokens | Quick conversational answers |
| `medium` | 10 chunks | 8k tokens | Default day-to-day questions |
| `high` | 20 chunks | 32k tokens | Deeper answers over larger ingested folders |

`conversation_context` and `artifact_files` are not answer context. They only
help phrase the embedding query for vague follow-ups such as "who is that
person?". The final answer still receives only retrieved document chunks.

Response `sources[]` fields:

| Field | Type | Notes |
|---|---|---|
| `file_path` | string | Logical source path |
| `page_number` | int or null | 1-indexed page when known |
| `chunk_index` | int or null | Chunk number within the source file |
| `score` | float or null | Cosine similarity, where higher means closer |

**Refusal behaviour:** if retrieval returns zero rows the API short-circuits and returns the refusal string directly; otherwise the LLM is instructed to emit the refusal verbatim when the context doesn't contain the answer.

```bash
curl -X POST http://localhost:8000/query \
  -H 'content-type: application/json' \
  -d '{"question": "What is Sat'\''s current project?", "mode": "medium"}'
```

## Related
- [Architecture](architecture.md)
- [Ingestion Pipeline](ingestion-pipeline.md)
- [Development Guide](development-guide.md)
