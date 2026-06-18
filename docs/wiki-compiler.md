# LLM Wiki Compiler
> Last Updated: 2026-06-09
> Status: Active

## Overview
The Phase 2 LLM Wiki layer pre-synthesises indexed raw chunks into structured Markdown pages. Those pages are embedded and stored in the same `chunks` table as raw documents, but with `namespace = "wiki"`.

This follows the Karpathy-style "LLM Wiki" pattern: spend more time upfront compiling a readable intermediate knowledge base, then query that compact wiki first for better cross-document reasoning.

## Flow

```text
raw chunks in pgvector
  -> WikiCompiler
  -> qwen3:14b via Ollama
  -> generated Markdown wiki pages
  -> chunk_documents(namespace="wiki")
  -> IngestService.ingest_documents(namespace="wiki")
  -> query wiki first, raw fallback second
```

## Triggering

Wiki compilation is manual:

```bash
curl -X POST http://localhost:8000/wiki/compile
```

The watcher does not compile the wiki automatically. After file changes settle, recompile manually from the sidebar or API.

## Storage

Wiki chunks use:

| Field | Value |
|---|---|
| `namespace` | `"wiki"` |
| `source_type` | `"wiki"` |
| `file_path` | `wiki/<raw-source-path>` or `wiki/index.md` |
| `file_hash` | SHA-256 of generated wiki content |

Raw chunks keep `namespace = "raw"`.

## Query Behaviour

`POST /query` asks the wiki namespace first. If no wiki chunks exist, or if the wiki answer is the exact refusal sentence, the API falls back to raw RAG. This keeps answers grounded and prevents a stale or sparse wiki from hiding useful raw evidence.

## Related
- [Architecture](architecture.md)
- [API Reference](api.md)
- [Ingestion Pipeline](ingestion-pipeline.md)
