# ADR-004: Ollama for local embeddings and generation
> Status: Accepted | Date: 2026-05-18

## Context
Personal Copilot's core promise is **no data leaves the machine**. That's not a "nice to have" — it's the reason the project exists. Sending the user's Obsidian notes, work documents, or personal writing to a hosted LLM API would defeat the whole point, regardless of how good that API's privacy posture looks on paper.

We need two model surfaces:
1. **Embeddings** — 768-dim vectors for ~10⁴–10⁵ chunks, called in batches during ingestion and once per `/query` for the question.
2. **Generation** — a chat model with strong instruction-following (the strict-grounding prompt in `app/main.py` must be obeyed verbatim, including the exact refusal sentence) and a context window large enough to fit top-k retrieved chunks plus the user's question.

Hardware: M5 MacBook, Apple Silicon. The whole point of buying it was that mid-size models run locally at usable latency.

## Decision
Run both surfaces through **Ollama** as a local HTTP server (`http://localhost:11434`):
- **Embeddings:** `nomic-embed-text` (768-dim, MTEB-strong, MLX-optimised wheel on Apple Silicon)
- **Generation:** `qwen3:14b` (24 GB on disk, 128k context, top-tier instruction-following among 14B-class open weights as of 2026-05)

Wiring:
- `app/services/ingestion.py::get_embeddings()` returns `OllamaEmbeddings(model=settings.embed_model, base_url=settings.ollama_base_url)`
- `app/main.py` builds `ChatOllama(model=settings.llm_model, base_url=settings.ollama_base_url)` per request
- `GET /health` probes `GET {OLLAMA_BASE_URL}` with a 2-second timeout and surfaces the result as `health.ollama`

## Alternatives Considered

| Option | Why rejected |
|---|---|
| **OpenAI API (`gpt-4o-mini` + `text-embedding-3-small`)** | Cheap, fast, high quality — but breaks the "no data leaves the machine" rule. The repo would also need an API-key story (rotation, secrets handling, billing alerts) that adds operational surface for zero user benefit. Earmarked as a *fallback* model the user can opt into via env-var swap, not a default. |
| **llama.cpp directly (no Ollama)** | Works, but Ollama gives us a single HTTP surface, model pulling/versioning, and a hot-swap story without writing our own model server. The cost is one extra daemon, which we'd run anyway under llama.cpp. |
| **MLX-LM Python bindings (no daemon)** | In-process inference avoids the HTTP hop. Rejected because it couples model loading to the FastAPI process — every `uvicorn --reload` re-loads 24 GB of weights. Ollama keeps the model resident across reloads, which is the difference between a 1-second test cycle and a 30-second one. |
| **Hugging Face transformers + safetensors** | More flexibility, but we'd be writing the inference loop, the batching, and the streaming ourselves. Ollama already does all of that. |
| **Smaller embedding model (e.g. `all-MiniLM-L6-v2`, 384-dim)** | Faster, half the storage. Rejected because retrieval quality at 768-dim with `nomic-embed-text` is meaningfully better in our smoke tests (the test_retrieval similarity-threshold tests pass at 0.85+ on the bio.md vs. a 0.6-0.7 floor we observed with MiniLM-class models). 768 floats per chunk is negligible at our scale. |

## Consequences

**Positive**
- Zero API cost, zero external dependency at query time. The app runs on a plane.
- Both ingestion and retrieval paths use the **same** `get_embeddings()` factory — guarantees the query is embedded by the same model as the documents. (Mixing embedding models silently produces unrelated vectors and tanks recall; this is the most common RAG bug we've designed out.)
- Model swaps are an env-var change: `EMBEDDING_MODEL`, `LLM_MODEL`, and `OLLAMA_BASE_URL` in `.env` are the entire surface.
- `qwen3:14b`'s 128k context means we can comfortably send top-50 chunks if Phase 3 reranking ever wants that much headroom.

**Negative / accepted risk**
- **Ollama must be running.** This is the one operational dependency a user has to install before the app works. Mitigation: `Makefile` has a `dev-ollama` target and `/health` clearly surfaces `ollama: false` when the daemon is down; the README's quickstart starts with `ollama serve`.
- **Not portable to cloud as-is.** Deploying to a CPU-only VM would mean swapping to a hosted embedding + LLM API. Acceptable — Phase 1's whole point is local-first; cloud is Phase 6 and will be a deliberate swap, not an accident.
- **Cold-start latency.** First request after Ollama boot pays the model-load cost (~5 s for qwen3:14b on M5). Subsequent requests are instant. Tests work around this by running ingestion (which warms the embedding model) before query tests.
- **qwen3:14b's `/no_think` directive is model-specific.** Our system prompt opens with `/no_think` to suppress qwen's reasoning trace. Swapping to a non-qwen model means revisiting the prompt. Documented inline in `main.py`.

## Note, 2026-12-20: default chat model is now `qwen3.5:9b` (#304)

The decision above (local models through Ollama) stands. The generation model it names is no
longer the default: since #304 a fresh install runs `qwen3.5:9b` (7.6 GB download, Ollama's MLX
runner), chosen on the measurements in `docs/evaluation.md` ("Chat models (#291)" and "Default
switched to qwen3.5:9b (#304)"). `qwen3:14b` remains supported with `LLM_MODEL=qwen3:14b` and is
still the faithfulness judge of the eval tiers. The context and `/no_think` notes above were written
for `qwen3:14b` and were not re-checked for `qwen3.5:9b`; what #291 did check is that, with Ollama's
`think` option off (#155), neither model returns a thinking field or a think tag.

## Related
- [ADR-001: pgvector](adr-001-pgvector.md) — the 768-dim vector column shape is set by this ADR's embedding choice
- `backend/app/services/ingestion.py::get_embeddings` — the shared factory
- `backend/app/main.py` — `ChatOllama` wiring and the `/no_think` strict-grounding prompt
