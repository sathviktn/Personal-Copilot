# API Reference
> Last Updated: 2026-05-18
> Status: Active

## Overview
The Personal Copilot backend exposes three endpoints over JSON HTTP. All paths are relative to `http://localhost:8000` in local dev. CORS is open to the React dev server (Phase 1 — locked down in Phase 4).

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

Queues a vault re-index. Returns immediately; the actual work runs as a FastAPI `BackgroundTask`. Re-ingestion is idempotent — `IngestService` deletes existing rows per `file_path` then re-inserts.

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

## `POST /query`

Embeds the question, retrieves `top_k` most-similar chunks from pgvector, and asks the local LLM (qwen3:14b) to answer **using only the retrieved context**. If the answer isn't in context, returns the exact refusal sentence.

```http
POST /query
Content-Type: application/json

{
  "question": "What are Sat's skills?",
  "top_k": 5
}
```
```json
{
  "answer": "Sat's skills include Python, TypeScript, React, FastAPI, ...",
  "sources": [
    {"file_path": "about-me/bio.md"}
  ]
}
```

| Field | Type | Default | Constraints |
|---|---|---|---|
| `question` | string | required | |
| `top_k` | int | `5` | `1 ≤ top_k ≤ 50` |

**Refusal behaviour:** if retrieval returns zero rows the API short-circuits and returns the refusal string directly; otherwise the LLM is instructed to emit the refusal verbatim when the context doesn't contain the answer.

```bash
curl -X POST http://localhost:8000/query \
  -H 'content-type: application/json' \
  -d '{"question": "What is Sat'\''s current project?", "top_k": 5}'
```

## Related
- [Architecture](architecture.md)
- [Ingestion Pipeline](ingestion-pipeline.md)
- [Development Guide](development-guide.md)
