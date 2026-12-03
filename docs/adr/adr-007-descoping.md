# ADR-007: Deliberate Descoping — 3 Phases, No Terraform/Qdrant/Cloud TTS

Status: Accepted | Date: 2026-07-17

## Context

The original roadmap had six phases: (3) Kubernetes on kind, (4)
Terraform IaC + observability, (5) voice with Whisper + ElevenLabs, and
(6) a Qdrant/BGE-M3/hosted-demo upgrade wave. An architecture review in
July 2026 concluded the plan optimized for infrastructure breadth over
the things that actually matter for a solo, single-user, local-first
portfolio project: iteration speed, retrieval quality, and honest
documentation. Two empty scaffold directories (`infra/k8s/`,
`infra/terraform/`) and a duplicated agent-instruction file (AGENTS.md,
already drifted from CLAUDE.md) were the visible symptoms.

## Decision

Collapse the roadmap to three phases and cut the following permanently:

| Cut | Why |
|---|---|
| **Terraform IaC** | IaC with no cloud target is process theater. The app is local-first by design; there is no infrastructure to declare. |
| **Qdrant swap** | ADR-001's own trigger (">1M vectors / higher concurrency") is unreachable for one user's documents. pgvector on one Postgres stays correct indefinitely at this scale. |
| **BGE-M3 swap** | Embedding upgrades are now evidence-gated: only if the golden-set eval shows recall is embedding-bound (see architecture.md upgrade table). |
| **ElevenLabs TTS** | A cloud TTS service directly contradicts the "no data leaves the machine" rule. If voice ever returns it must be local-only (e.g. local Whisper STT + a local TTS model), and only after Phase 3. |
| **Kubernetes as a phase** | StatefulSets/CronJobs/Ingress for a single-user app whose LLM runs on the host is demo-only complexity. At most, a small optional kind-cluster portfolio demo may appear later — explicitly labeled as such, never the supported deployment. |
| **AGENTS.md as a second instruction file** | Two hand-maintained near-duplicates drifted (different models, env vars, phase tables). AGENTS.md is now a pointer to CLAUDE.md. |

The three remaining phases: **1 — Foundation** (shipped), **2 —
Consolidate & Complete** (wiki layer, watcher auto-compile, conversation
persistence, code consolidation, small DeepEval golden set), **3 —
Retrieval Quality** (hybrid full-text + vector search with RRF, HyDE
behind a flag, eval-gated reranking).

## Consequences

- Positive: every remaining roadmap item improves the actual product;
  the repo stops advertising work that will never happen; docs and code
  agree; a reviewer sees deliberate senior-level scoping instead of
  aspiration.
- Negative: fewer DevOps keywords in the repo. Accepted: Docker Compose
  + GitHub Actions CI already demonstrate the relevant competence, and
  the optional K8s demo remains available if ever needed.
- Reversal path: each cut is one ADR away from reinstatement if the
  facts change (e.g. the project genuinely goes multi-user).
