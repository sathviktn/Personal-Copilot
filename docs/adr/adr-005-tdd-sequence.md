# ADR-005: TDD red-green sequence for all backend files
> Status: Accepted | Date: 2026-05-18

## Context
Phase 1 of Personal Copilot is six service files (`config`, `database`, two `models`, `connectors/local_folder`, `services/ingestion`, `services/retrieval`, `main`) and six test files covering parsing, chunking, embedding, metadata, retrieval, and the FastAPI surface — 27 test cases in total.

Two ways to sequence the build:
1. Write each implementation file alongside its test, file-by-file, green as you go.
2. Write **every test first**, watch all 27 go red, then implement in dependency order until all 27 are green.

Option 1 is the default rhythm most teams use. Option 2 is more disciplined and harder up-front — you commit to the public API of every module before you've written a line of any of them.

The decision matters because this project is a **portfolio piece**. The git history will be read by people deciding whether to interview the author. "TDD" written in a README is cheap; a commit graph showing all tests landing red before any implementation is the receipt.

## Decision
**Full red-first TDD for the entire backend:**
1. Write Files 2–7 (six test files, 27 tests) before File 8.
2. Run `pytest -v`, confirm all 27 are red with import errors or assertion failures — not skips.
3. Implement Files 8–15 in dependency order (`config → connector → ingestion/chunking → database → models → IngestService → retrieval → schemas → main`).
4. Each implementation commit either turns specific tests green or is rejected.

Tests live in `backend/tests/` and import from `app.*` via `pythonpath = ["."]` in `[tool.pytest.ini_options]`.

## Alternatives Considered

| Option | Why rejected |
|---|---|
| **File-by-file test-then-impl (classic TDD rhythm)** | Looks the same in aggregate but loses the design-pressure benefit. Writing `test_retrieval.py` *before* `app.services.retrieval` exists forces you to commit to `RetrievalService.retrieve(question, top_k) -> list[Document]` as a public API before implementation drift can rationalise a different shape. Doing it test-by-test lets that drift sneak in. |
| **Impl-first, tests-after** | Tests written after implementation tend to test the implementation, not the contract. Caught zero design issues, just regression-locks the code as written. The whole point of TDD is the test pushing back on the API. |
| **No tests, ship fast, add tests in Phase 2** | The 27 tests caught real issues during implementation (async loop scoping, asyncpg portal boundaries, the metadata `page_number` 0-vs-1-indexing in PyPDFLoader). Discovering those in production via flaky behaviour would have cost more than the upfront test-writing time. |

## Consequences

**Positive**
- The public API of every service was decided **before** implementation pressure could compromise it. `RetrievalService.retrieve` returning a list of LangChain `Document`s with a `score` metadata field was a test-driven choice — without the test, we'd likely have leaked the ORM `ChunkRecord` upward and regretted it the moment the `/sources` endpoint needed a different shape.
- Async seams were forced into the open early. `test_retrieval.py`'s `await retriever.retrieve(...)` made it impossible to ship a sync retrieval method; pushed the async event loop discussion (see [ADR-002: asyncpg + NullPool](adr-002-asyncpg-nullpool.md)) to surface during File 11 (`database.py`) rather than during integration.
- Refactor confidence is high. The retrieval layer was rewritten once mid-build (from a LangChain `PGVector` wrapper to hand-rolled SQL, see [ADR-003](adr-003-langchain-scoped.md)) and the 5 retrieval tests caught the regression and signed off on the replacement in one cycle.
- The commit log shows the discipline. `feat: red tests for ingestion pipeline` lands as a separate commit from `feat: implement IngestService` — readable as a sequence of decisions, not a wall of mixed code.

**Negative / accepted risk**
- **Slow start.** No working backend for the first half-dozen files. Felt unproductive at the time. Worth it in retrospect.
- **Test files had to be written against an imagined API.** Required a clear mental model of the final module shape up-front. For a more exploratory project (genuinely unknown problem space), full red-first would over-constrain — file-by-file TDD would be the right call there. Phase 1 was well-scoped enough that the up-front design was tractable.
- **Doesn't generalise to the frontend.** React + Vitest TDD has different ergonomics; the frontend will use component-level TDD rather than a full red-first sweep. Acknowledging this is not the same trade-off twice.

## Related
- `backend/tests/` — all six test files written before any of `backend/app/services/`
- [ADR-002: asyncpg + NullPool](adr-002-asyncpg-nullpool.md) — async event-loop issues surfaced by tests, not by production
- [ADR-003: LangChain scoped](adr-003-langchain-scoped.md) — the retrieval-layer pivot the tests made safe
