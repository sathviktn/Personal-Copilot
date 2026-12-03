# ADR-006: LLM Wiki Layer (Pre-Synthesized Knowledge alongside Raw RAG)

Status: Accepted | Date: 2026-07-17

## Context

Chunk-level vector RAG answers *local* questions well ("what does file X
say about Y?") but structurally cannot answer *global* questions that
span the corpus ("what are the main themes across my notes?"): no single
400-character chunk contains the answer, so retrieval has nothing to
find. Personal knowledge bases are full of such questions.

The project adopted a "Karpathy-style LLM Wiki": at compile time the
local LLM reads raw indexed chunks and writes structured, cross-linked
Markdown wiki pages (one per source file plus an index). Wiki pages are
chunked and embedded like any other document and stored in the **same**
`chunks` table with `namespace = "wiki"`. Queries hit the wiki namespace
first and fall back to raw chunks when the wiki is empty or returns the
exact refusal sentence.

## Decision

Keep the wiki layer as a first-class part of the architecture (it is the
project's main differentiator over plain RAG), implemented as:

1. **Same store, different namespace** — wiki chunks live beside raw
   chunks in pgvector, separated by the `namespace` column. No second
   index, no second retrieval path.
2. **Compile is asynchronous and debounced** — successful ingests and
   watcher-detected changes schedule a compile after a 2 s settle
   window; `POST /wiki/compile` remains a manual override.
3. **Wiki-first, raw-fallback routing** — a stale or sparse wiki can
   never hide raw evidence, because the refusal sentence triggers
   fallback.

## Industry validation: Open Knowledge Format (July 2026 update)

In June 2026 Google published the **Open Knowledge Format (OKF)** — a
vendor-neutral spec for exactly this pattern: LLM-maintained knowledge
bases as folders of Markdown files with standardized YAML frontmatter
(`id`, `category`, `updated`, `confidence`, `source`) and `[[id]]`
cross-links, explicitly building on Karpathy's LLM-wiki concept. OKF is
a *content format*, not a retrieval system — Google's own material is
clear it complements RAG rather than replacing it.

As of v0.4 the wiki compiler emits OKF-conformant pages. Deterministic
frontmatter fields are stamped by code (never trusted to the LLM);
`confidence` is a constant `medium` for synthesized pages, reflecting
RAPTOR's ~4% summary-hallucination finding below, and `high` only for
the deterministic index page.

## Academic grounding

This design was arrived at independently but matches two published
patterns (see [docs/research.md](../research.md)):

- **RAPTOR** (Sarthi et al., ICLR 2024, arXiv:2401.18059) stores
  LLM-written summaries alongside raw chunks in one vector index and
  retrieves across abstraction levels — the `namespace` column is
  effectively a two-level RAPTOR tree. RAPTOR also measured ~4% minor
  hallucination in generated summaries, which motivates the golden-set
  check on wiki faithfulness (Phase 2 eval).
- **GraphRAG** (Edge et al., 2024, arXiv:2404.16130) pre-writes
  community summaries at index time to answer corpus-level questions
  that per-chunk retrieval misses — the same bet the wiki layer makes,
  with the same cost profile warning: compile-time LLM passes are
  expensive on a local 14B model, hence the debounce and the manual
  override rather than compile-on-every-write.

## Alternatives considered

- **Raw RAG only** — simpler, but gives up global questions entirely.
- **Knowledge graph (full GraphRAG)** — entity extraction + community
  detection is a large dependency and token budget for marginal gain at
  personal-corpus scale.
- **Separate wiki store** — a second table or vector index would
  duplicate retrieval code and complicate citations for no benefit.

## Consequences

- Positive: global questions become answerable; wiki pages are
  human-readable artifacts; retrieval and citation code is shared.
- Negative: compiled wiki can lag raw content (mitigated by debounced
  auto-compile + refusal-triggered fallback); compile cost scales with
  corpus size; wiki pages can themselves contain small hallucinations
  (mitigated by eval sampling, per RAPTOR's findings).
