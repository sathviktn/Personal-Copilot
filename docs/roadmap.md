# Roadmap
> Last Updated: 2026-12-07
> Status: Active

Where the project has been and what is planned. Moved here from the README in
the front-page rewrite (#280); release-by-release detail is in the
[changelog](../CHANGELOG.md).

## Phases and milestones

Deliberately collapsed from six phases to three after an architecture review ([ADR-007](adr/adr-007-descoping.md)) — the project optimizes for iteration speed and product value, not infrastructure breadth. Phase 3 has two tracks: retrieval quality and the proactive assistant; the later milestones polish, measure and harden the core.

| Phase | Ships | Status |
|---|---|---|
| **1 — Foundation** | TDD ingestion + RAG + FastAPI + React + Docker Compose + CI | ✅ shipped |
| **2 — Consolidate & Complete** | LLM Wiki layer, watcher with opt-in debounced wiki auto-compile, browser upload + experimental Drive connector, conversation persistence, golden-set evaluation, doc/code consolidation | ✅ core shipped |
| **3 — Retrieval Quality** | Hybrid search (Postgres full-text + pgvector merged with Reciprocal Rank Fusion) ✔, optional HyDE flag ✔, eval-gated cross-encoder reranking (only if the golden set proves it's needed) | ✅ core shipped |
| **3 — Proactive assistant (M5)** | Read-only Gmail sync → local bill extraction with deterministic validators → deduplicated reminders → Upcoming panel; disconnect & delete ([ADR-009](adr/adr-009-proactive-assistant.md) extends ADR-007 by one external source) | 🧪 experimental: built and tested; live Gmail verification pending ([#153](https://github.com/sathviktn/personal-copilot/issues/153)) |
| **M5.5 — Core polish** | Answers in seconds (hidden thinking off), streamed over SSE; one citation per file; collapsible sidebar; token-gated admin API | ✅ shipped (v0.7.0) |
| **M6 — Onboarding** | `make setup` with a hardware tier, Compose from a fresh clone, first-run guide, Indexed files view | ✅ shipped (v0.8.0) |
| **M8 — Answer quality + security** | Answer traces and an admin page, a 42-case golden set as the regression gate, multi-file citations; the API refuses cross-origin writes, foreign hosts and oversized uploads | ✅ shipped (v0.9.0) |
| **M9 — Agentic retrieval and MCP** | Read-only MCP server for other assistants; an opt-in "search again" loop | ✅ shipped (v1.0.0) |
| **M10 — Pre-1.0 hardening** | Prompt-injection and Markdown hardening, source/watcher races, clean-up, live [performance numbers](evaluation.md#performance-and-accuracy-live-api-final-code-2026-12-07) | ✅ shipped (v1.0.0) |
| **M11 — Public launch** | Sample documents and recorded demo clips, a one-minute README with detail in `docs/`, contributing and security files, internal notes removed | ✅ shipped (v1.0.1) |

Cut on purpose: Terraform, Qdrant/BGE-M3 migration, ElevenLabs TTS (cloud TTS contradicts local-first; any future voice will be local-only). Kubernetes survives only as a possible one-weekend portfolio demo, never a phase.

## Planned next

- **Run on Linux and Windows** ([#282](https://github.com/sathviktn/personal-copilot/issues/282)):
  today the Docker images are pinned to Apple Silicon (`linux/arm64`) and only
  macOS on Apple Silicon is tested.
- **Bill reminders out of experimental**: a live end-to-end run against a real
  Gmail inbox ([#153](https://github.com/sathviktn/personal-copilot/issues/153)).
  Gmail, Google Drive and desktop notifications stay experimental and off by
  default until then.
