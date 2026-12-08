# Research & Citations

The papers behind Personal Copilot's architecture, grouped by which part
of the system they inform. Each entry notes the paper's own limitations
and future-work directions, and how they shaped this project's roadmap.
All arXiv IDs verified against arxiv.org (2026-07-17).

## At a glance

The cornerstones, as the README listed them before the front-page rewrite
(#280); each has a full entry below.

| Paper | What it contributes here |
|---|---|
| Lewis et al., *Retrieval-Augmented Generation* (NeurIPS 2020) — [arXiv:2005.11401](https://arxiv.org/abs/2005.11401) | The foundational retrieve-then-generate pattern; its index-freshness framing motivates the watcher |
| Gao et al., *RAG for LLMs: A Survey* (2024) — [arXiv:2312.10997](https://arxiv.org/abs/2312.10997) | The Naive→Advanced→Modular taxonomy this project's phases map onto; names *negative rejection*, which the refusal contract implements |
| Sarthi et al., *RAPTOR* (ICLR 2024) — [arXiv:2401.18059](https://arxiv.org/abs/2401.18059) | Peer-reviewed validation of storing LLM-written abstractions beside raw chunks — the wiki layer's design |
| Edge et al., *GraphRAG* (Microsoft, 2024) — [arXiv:2404.16130](https://arxiv.org/abs/2404.16130) | Pre-synthesized summaries answering corpus-level questions raw RAG can't |
| Cormack et al., *Reciprocal Rank Fusion* (SIGIR 2009) — [DOI:10.1145/1571941.1572114](https://dl.acm.org/doi/10.1145/1571941.1572114) | The Phase 3 fusion algorithm for hybrid keyword + vector search |
| Es et al., *RAGAS* (EACL 2024) — [arXiv:2309.15217](https://arxiv.org/abs/2309.15217) | Reference-free faithfulness metrics behind the golden-set eval |
| Packer et al., *MemGPT* (2023) — [arXiv:2310.08560](https://arxiv.org/abs/2310.08560) | A deliberate *anti*-influence: why conversation memory here is plain CRUD, not LLM-managed |

## Foundations & surveys

### Retrieval-Augmented Generation for Knowledge-Intensive NLP Tasks
Lewis, P., Perez, E., Piktus, A., et al. NeurIPS 2020. [arXiv:2005.11401](https://arxiv.org/abs/2005.11401)

The paper that coined "RAG": a seq2seq generator over a dense vector
index of documents, showing more specific and factual generations than
parametric-only baselines. **Limitations/future work:** notes "retrieval
collapse" (the retriever degenerating to fetching the same documents)
and index-freshness problems. **Influence here:** the non-parametric
"updatable knowledge" framing is exactly what the folder watcher +
idempotent re-ingest implement — the index stays current without
retraining anything.

### Retrieval-Augmented Generation for Large Language Models: A Survey
Gao, Y., Xiong, Y., Gao, X., et al. 2023 (v5 2024). [arXiv:2312.10997](https://arxiv.org/abs/2312.10997)

The standard survey: organizes the field into Naive, Advanced, and
Modular RAG and catalogs retrieval, generation, and evaluation
techniques. **Limitations of the field it identifies:** chunk
precision/recall problems, hallucination beyond context, and immature
evaluation — especially *negative rejection* (declining to answer).
**Influence here:** Phase 1 is Naive RAG, Phase 3 is Advanced (hybrid +
fusion), and the wiki layer is a Modular pre-processing module; the
refusal contract is this project's answer to the negative-rejection gap,
and the golden set scores it explicitly.

### Modular RAG: Transforming RAG Systems into LEGO-like Reconfigurable Frameworks
Gao, Y., Xiong, Y., Wang, M., Wang, H. 2024. [arXiv:2407.21059](https://arxiv.org/abs/2407.21059)

Formalizes RAG as reconfigurable modules with linear, conditional,
branching, and looping flows. **Influence here:** the wiki-first →
raw-fallback query path is a textbook "conditional flow"; the paper
provides shared vocabulary for ADR-006 without importing any framework.

## The wiki layer (pre-synthesized knowledge)

### RAPTOR: Recursive Abstractive Processing for Tree-Organized Retrieval
Sarthi, P., Abdullah, S., Tuli, A., et al. ICLR 2024. [arXiv:2401.18059](https://arxiv.org/abs/2401.18059)

Clusters chunks, summarizes each cluster with an LLM, recurses upward,
and retrieves across all abstraction levels from one index — the closest
peer-reviewed validation of this project's wiki namespace design.
**Limitations:** ~4% of generated summaries contained minor
hallucinations (which did not propagate); clustering assumptions may not
fit skewed text. **Influence here:** the eval plan samples wiki pages
and verifies claims against source chunks, directly motivated by that
4% finding.

### From Local to Global: A Graph RAG Approach to Query-Focused Summarization
Edge, D., Trinh, H., Cheng, N., et al. (Microsoft Research) 2024. [arXiv:2404.16130](https://arxiv.org/abs/2404.16130)

Pre-writes hierarchical community summaries at index time so *global*
questions ("main themes across my documents?") become answerable —
substantially beating vector RAG on comprehensiveness for corpus-level
questions. **Limitations (§6.1):** evaluated on only two corpora;
fabrication rates unmeasured; LLM-as-judge caveats. **Future work
(§6.2):** hybrid embedding + community-summary retrieval, hierarchical
roll-up, drill-down. **Influence here:** the strongest argument for the
wiki layer; its roll-up idea motivates routing broad queries to the wiki
index page (a "GraphRAG-lite" global mode), and its token-cost warnings
justify the compile debounce on a local 14B model.

### Precise Zero-Shot Dense Retrieval without Relevance Labels (HyDE)
Gao, L., Ma, X., Lin, J., Callan, J. ACL 2023. [arXiv:2212.10496](https://arxiv.org/abs/2212.10496)

Embeds an LLM-generated *hypothetical answer* instead of the query,
bridging the query-document vocabulary gap with zero training.
**Limitations:** assumes unambiguous queries; weaker in specialized
domains. **Future work:** routing rare queries to HyDE while common ones
use standard retrieval. **Influence here:** Phase 3 ships HyDE behind a
config flag, ideally routed only to low-similarity queries to bound the
extra LLM call's latency.

### Self-RAG: Learning to Retrieve, Generate, and Critique through Self-Reflection
Asai, A., Wu, Z., Wang, Y., Sil, A., Hajishirzi, H. ICLR 2024. [arXiv:2310.11511](https://arxiv.org/abs/2310.11511)

Trains an LM to decide *when* to retrieve and to grade its own output's
support. **Limitations:** outputs can still be unsupported by citations;
requires GPT-4-generated training data and fine-tuning. **Influence
here:** cited as the adaptive-retrieval direction; the full method is
impractical solo, but the greeting short-circuit (skip retrieval for
small talk) is a training-free version of "don't always retrieve."

## Hybrid search & reranking (Phase 3)

### Reciprocal Rank Fusion Outperforms Condorcet and Individual Rank Learning Methods
Cormack, G.V., Clarke, C.L.A., Buettcher, S. SIGIR 2009, pp. 758-759. [DOI:10.1145/1571941.1572114](https://dl.acm.org/doi/10.1145/1571941.1572114)

Two pages: score each document as Σ 1/(k + rank) across ranked lists
(k=60). No score calibration, no tuning, and it beat learned fusion
methods — now the default in most hybrid-search stacks. **Influence
here:** exactly the algorithm Phase 3 uses to merge Postgres full-text
and pgvector rankings (~5 lines of Python, no new infrastructure).

### Passage Re-ranking with BERT
Nogueira, R., Cho, K. 2019. [arXiv:1901.04085](https://arxiv.org/abs/1901.04085)

The founding cross-encoder reranking paper: retrieve cheap (BM25), then
re-score the candidates with a full attention pass; 27% relative MRR@10
gain on MS MARCO. **Limitations:** no cost or failure analysis.
**Influence here:** the lineage of local rerankers (ms-marco-MiniLM,
bge-reranker) that Phase 3 adds *only if* the golden set shows relevant
chunks landing below the top-5 cut — reranking is evidence-gated, not
assumed.

## Memory & conversation persistence

### MemGPT: Towards LLMs as Operating Systems
Packer, C., Wooders, S., Lin, K., et al. 2023. [arXiv:2310.08560](https://arxiv.org/abs/2310.08560)

Treats the context window as RAM: the LLM pages conversation memory in
and out of external storage via function calls. **Limitations:**
performance degrades sharply with weaker function-calling models.
**Influence here:** a deliberate *anti*-influence — on a local 14B
model, LLM-managed memory ops are the binding risk, so conversation
persistence here is plain code paths over Postgres (store, list,
resume), not agentic memory.

### Generative Agents: Interactive Simulacra of Human Behavior
Park, J.S., O'Brien, J.C., Cai, C.J., et al. UIST 2023. [arXiv:2304.03442](https://arxiv.org/abs/2304.03442)

Memory stream scored by recency + importance + relevance, plus a
*reflection* mechanism that periodically synthesizes raw memories into
higher-level abstractions. **Limitations:** retrieval degrades as the
memory stream grows; high token cost. **Influence here:** reflection is
the same design move as the wiki compile pass; recency-weighted
retrieval scoring is a cheap future upgrade over pure cosine similarity
for conversation-aware retrieval.

### Mem0: Building Production-Ready AI Agents with Scalable Long-Term Memory
Chhikara, P., Khant, D., Aryan, S., Singh, T., Yadav, D. 2025. [arXiv:2504.19413](https://arxiv.org/abs/2504.19413)

*(Vendor paper — company-authored benchmarks; read accordingly.)*
Extracts and consolidates salient facts from conversations; reports
large token savings versus full-context on the LOCOMO benchmark.
**Influence here:** the extract-and-consolidate design this project's
conversation store could grow into if chat history ever becomes a
retrieval source.

## Evaluation

### RAGAS: Automated Evaluation of Retrieval Augmented Generation
Es, S., James, J., Espinosa-Anke, L., Schockaert, S. EACL 2024. [arXiv:2309.15217](https://arxiv.org/abs/2309.15217)

Reference-free LLM-as-judge metrics: faithfulness (decompose the answer
into statements, verify each against context), answer relevance, context
relevance. **Limitations:** context relevance judging is weak on long
contexts; faithfulness agreed with humans ~95%. **Influence here:** the
DeepEval golden set uses RAGAS-style faithfulness plus refusal-contract
cases — reference-free evaluation is exactly what a solo developer
without a labeling budget needs.

### ARES: An Automated Evaluation Framework for Retrieval-Augmented Generation Systems
Saad-Falcon, J., Khattab, O., Potts, C., Zaharia, M. NAACL 2024. [arXiv:2311.09476](https://arxiv.org/abs/2311.09476)

Fine-tunes lightweight judges with synthetic data and calibrates them
with prediction-powered inference. **Limitations (explicit):** needs
150-300 human-annotated validation examples and ~32 GB GPU for judging;
generalization breaks under drastic domain shift. **Influence here:**
documented as the rigorous upgrade path, and as the explicit rationale
for choosing RAGAS-style judging first: ARES's own limitations section
prices it out of a solo local setup.

## Honest gap

No credible dedicated academic paper on *local-first personal RAG
assistants* surfaced during this review — MemGPT and Generative Agents
are the nearest neighbors. This project sits in that gap deliberately.
