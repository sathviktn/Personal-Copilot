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
  -> qwen3.5:9b via Ollama (LLM_MODEL)
  -> generated Markdown wiki pages
  -> chunk_documents(namespace="wiki")
  -> IngestService.ingest_documents(namespace="wiki")
  -> query wiki first, raw fallback second
```

## Triggering

Wiki compilation runs two ways:

1. **Automatic (opt-in, `WIKI_AUTO_COMPILE_ENABLED=true`):** successful local-folder ingests and watcher-detected file changes schedule a debounced compile (2 s settle window). Off by default because each compile runs one local LLM call per source file and would queue chat behind it. Rapid edits collapse into one rebuild; a compile requested while another is running is queued and runs once afterwards.
2. **Manual (default way to refresh the wiki):**

```bash
curl -X POST http://localhost:8000/wiki/compile
```

Use the manual endpoint (or the sidebar button) to force an immediate rebuild without waiting for the debounce.

## Page format: Open Knowledge Format (OKF)

Generated pages conform to Google's [Open Knowledge Format](adr/adr-006-wiki-layer.md) (June 2026): each opens with a YAML frontmatter block, and the index cross-links entries with `[[id]]` syntax.

```markdown
---
id: about-me-bio
category: about-me
updated: 2026-07-20T11:30:00+00:00
confidence: medium
source: about-me/bio.md
---

# <LLM-written title>
## Summary
...
```

The deterministic fields (`id`, `category`, `updated`, `source`) are stamped by code after generation — never trusted to the LLM. `confidence` is `medium` for LLM-synthesized pages and `high` for the deterministic index. Any frontmatter the LLM emits on its own is stripped and replaced.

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

`POST /query` asks the wiki namespace first. If no wiki chunks exist, or if the wiki answer is the exact refusal sentence, the API falls back to raw RAG. This keeps answers grounded and prevents a stale or sparse wiki from hiding useful raw evidence. `GET /wiki/status` reports `stale: true` when raw chunks are newer than the last compile (#52), and the sidebar shows a recompile hint. When a document is removed (source sync, watcher, disconnect) its page and the corpus index are deleted in the same transaction, so a deleted file is never answered from the wiki, and `stale` stays `true` until the next compile rebuilds the index (#175). Each compile also deletes pages whose original document is gone.

## Related
- [Architecture](architecture.md)
- [API Reference](api.md)
- [Ingestion Pipeline](ingestion-pipeline.md)
