# Project Audit — Personal Copilot

> Date: 2026-12-02 · Audited ref: `origin/phase-2` @ `2408f61` (v0.5.0) · Auditor: Claude Code (takeover from Codex)
> Scope: read-only review of code + git history, plus real runs of install, lint, typecheck, tests, builds and Docker images.
> No application code was changed during this audit.

## How this audit was run

| Step | Command | Result |
|---|---|---|
| Backend install | `cd backend && uv sync` | ✅ |
| Backend lint | `uv run ruff check .` | ✅ All checks passed |
| Backend format | `uv run ruff format --check .` | ⚠️ 22 files would be reformatted (not enforced in CI) |
| Backend types | `uv run mypy app/ --ignore-missing-imports` | ✅ No issues in 32 files |
| Backend tests | `uv run pytest tests/ -m "not eval"` against a throwaway `pgvector/pgvector:pg16` container + host Ollama (`qwen3:14b`, `nomic-embed-text`) | ✅ 248 passed, 0 failed, 0 skipped, 9 deselected (eval); coverage 93.0% (gate 90%); 1 min 44 s |
| Frontend install | `cd frontend && npm ci` | ✅ (23 audit findings, see Tech debt) |
| Frontend lint / typecheck | `npm run lint`, `npm run typecheck` | ✅ / ✅ |
| Frontend tests | `npm run test` (Vitest) | ✅ 32/32 in 6 files |
| Frontend build | `npm run build` | ✅ 365 kB JS (110 kB gzip) |
| Docker images | `docker build backend/`, `docker build frontend/` | ✅ both build (≈1.5 min / 2.3 min); ⚠️ backend container installs dev deps at start (see Broken) |
| Runtime smoke | uvicorn → `/health`, `POST /sources` (1 md file), 2× `POST /query` | ✅ health ok (ollama+db true); source synced 1 doc / 1 chunk; grounded answer with correct citation (27 s); out-of-corpus question → exact refusal sentence (15 s) |
| CI status on GitHub | `gh` | ❓ Not verifiable — the active `gh` token (`GH_TOKEN`) can't see this private repo |

Not run: `pytest -m eval` (golden set; documented at 20–45+ min on local hardware). A first plain `pytest tests/` run was stopped after 9 min because it silently includes the eval — see Broken #1.

---

## 1. What it is

Personal Copilot is a local-first, single-user RAG assistant: it answers questions **only** from the user's own documents and refuses otherwise ("I don't have that information in your documents."). Nothing leaves the machine — LLM (`qwen3:14b`) and embeddings (`nomic-embed-text`, 768-dim) run in host Ollama.

Architecture: **FastAPI** backend (`backend/app/api/*` route modules → `services/*` → async SQLAlchemy) over **Postgres + pgvector**; **React 19 + Vite** frontend talking to it through a typed fetch client. Documents (md/pdf/txt/docx/pptx) are loaded by connectors (local folder, experimental Google Drive), chunked (400 chars / 50 overlap), embedded and stored as `chunks` rows with typed metadata and a `namespace` (`raw` vs `wiki`). An optional **LLM-Wiki** layer pre-synthesises docs into wiki pages; queries try wiki first, then raw chunks. Retrieval is **hybrid** (Postgres full-text + pgvector cosine, fused with RRF), with optional HyDE. Conversations and named sources persist in Postgres.

## 2. Done (working)

Verified = ran it in this audit. Claimed = documented + covered by tests, not exercised end-to-end here.

| Feature | Where | Status |
|---|---|---|
| Ingestion: md/pdf/txt/docx/pptx → chunk → embed → store, transactional per file | `services/ingestion.py`, `connectors/local_folder.py` | **Verified** (md, live Ollama) + tests for all formats |
| Strict-grounding query with refusal contract + citations | `services/rag_service.py`, `api/query.py` | **Verified** live: correct cited answer; exact refusal for out-of-corpus question |
| Hybrid retrieval (FTS + pgvector, RRF k=60, GIN index), HyDE behind flag | `services/retrieval.py` | Tests pass (`test_hybrid_retrieval.py`) |
| LLM-Wiki compile (OKF frontmatter, `[[id]]` links), wiki-first routing | `services/wiki_compiler.py`, `api/wiki.py` | Tests pass (fake LLM) |
| Folder watcher (mtime polling, debounced re-ingest) | `services/watcher.py`, `api/watcher.py` | Tests pass |
| Browser folder upload with streamed size cap + traversal guard | `api/ingest.py` (`_safe_relative_path`, `_save_upload_file`) | Tests pass; logic reviewed |
| Multi-source dashboard (durable `sources`, sync/refresh/delete, cascade) | `api/sources.py`, `models/source.py`, `SourcesPanel.tsx` | **Verified** live (create → background sync → `done`, 1 doc / 1 chunk) |
| Conversation persistence (CRUD, auto-title) + delete UI | `api/conversations.py`, `hooks/useChat.ts` | Tests pass |
| Frontend: chat, sources panel, settings, toasts, health dot, theme | `frontend/src/**` | Lint/types/tests/build ✅ |
| CI: backend (ruff, mypy, pytest + pgvector service), frontend (lint, types, vitest, build) | `.github/workflows/` | Config reviewed; run status not visible |
| Docs: README, 7 ADRs, architecture/api/connectors/ingestion/wiki/dev guide, CHANGELOG | `docs/`, root | Mostly accurate (see drift below) |

## 3. Half-done

| Item | Location | State |
|---|---|---|
| **Uncommitted Codex WIP**: `WIKI_AUTO_COMPILE_ENABLED` flag (default off) so auto-recompile stops queueing chat behind the LLM; + 2 tests, README tagline tweak, CLAUDE.md/env-example lines | Main checkout `~/Projects/personal-copilot` on `phase-2`: `backend/app/api/wiki.py`, `core/config.py`, `tests/test_api.py`, `README.md`, `CLAUDE.md`, `.env.example` | Looks complete and tested, never committed |
| **Phase 2 never merged to `main`** | `main` is 43 commits behind `phase-2`; `develop` holds a merged-then-reverted Phase 2 (PRs #2/#3) | Branch model unresolved |
| Google Drive connector | `connectors/google_drive.py`, `services/google_drive_auth.py`, `GoogleDriveModal.tsx` | Real code, disabled by default (`GOOGLE_DRIVE_ENABLED=false`); never verified against real Google OAuth in this audit |
| Per-source auto-watching | `api/sources.py:17-21` (docstring says no per-source watcher yet) | Sources sync on demand only; the global watcher is separate |
| Golden set as a regression gate | `tests/eval/` (9 cases) | Exists, but excluded from CI and too slow to gate PRs |
| Cross-encoder reranking | Roadmap (CLAUDE.md Phase 3) | Not started — evidence-gated by design |
| Version bookkeeping | `APP_VERSION="0.5.0"` (`core/config.py:31`) vs `pyproject.toml` `0.1.0` vs `package.json` `0.0.0`; no git tags | Inconsistent |

## 4. Broken

No build, lint, typecheck or test failures. Every gate that CI runs is green locally. These four things are broken at runtime or in the dev loop:

1. **Default test command runs the 20–45 min LLM eval.** `tests/eval/test_golden_set.py:48` sets `pytestmark = pytest.mark.eval`, but nothing deselects the marker (`pyproject.toml` `addopts` has no `-m "not eval"`). With Ollama running, `uv run pytest tests/` (the documented command) and `scripts/dev-backend.sh` (which runs pytest **before** starting uvicorn, so it blocks `make dev-be`) both execute 9 golden-set cases × ~3 qwen3:14b calls at 25–45 s each. Observed: the run was still going after 9 min, and Ollama's log showed `/api/chat` calls taking 25–44 s. CI is unaffected only because Ollama isn't present there, so the tests skip.
2. **Backend container installs dev dependencies on every start.** `backend/Dockerfile` builds with `uv sync --frozen --no-dev`, but `CMD ["uv", "run", "uvicorn", …]` re-syncs the default groups (dev included). Observed on `docker run`: `Downloaded grpcio … Downloaded ruff … Downloaded mypy … Installed 45 packages`. Container start therefore needs network access, is slower, and ships test tooling. Fix: `uv run --no-dev` / `UV_NO_SYNC=1`, or call `.venv/bin/uvicorn` directly.
3. **Docker Compose frontend can't call the backend with default CORS.** The compose frontend is served on `http://localhost:3000` (`infra/docker/docker-compose.yml`), but the default `cors_origins` (`core/config.py:219-229`) only allows ports 5173–5175. Observed preflight `OPTIONS /query` with `Origin: http://localhost:3000` → **400, no `access-control-allow-origin`** (`:5175` → 200). It works only if your own environment file sets `CORS_ORIGINS` to include :3000 (not inspected in this audit).
4. **Refusals still show a citation.** For an out-of-corpus question the API returned the refusal sentence **plus** a source (`project-falcon.md`, score 0.52 ≥ `RETRIEVAL_MIN_SCORE` 0.5). The UI renders a SourceCard under "I don't have that information", which undercuts the grounding message. Minor.

## 5. Tech debt and risks

**Security**
- **No auth on any endpoint**, and `POST /ingest` / `POST /sources` read any folder path the OS user can read (`api/ingest.py:285`, `api/sources.py:182`). This is acceptable for a localhost-only, single-user app, but it rules out ever binding beyond `127.0.0.1` until an allowlist (e.g. under `DOCS_FOLDER`) or a local token exists.
- **Prompt injection from the corpus**: chunk text is interpolated into the prompt (`rag_service.py:250-257`). There are no tools, so impact is limited to wrong answers.
- **Frontend dependency advisories**: `npm audit` → 23 (1 critical, 8 high, 14 moderate). All are in dev/build tooling (cross-spawn, vite, postcss, brace-expansion, undici, zod via eslint-plugin-react-hooks…), and all have non-breaking fixes (`npm audit fix`). The shipped static bundle is not affected.
- No hardcoded secrets found. Drive token file is written `0600`; OAuth state is cookie-checked. CORS is an explicit allowlist. SQL is parameterised (FTS input is sanitised to `[A-Za-z0-9]+`).
- Backend has no dependency-vulnerability scan (no `pip-audit` / Dependabot / Renovate).

**Correctness / maintainability**
- ~~**No migration tool**~~ — fixed in #29 (Alembic, ADR-008). Was: schema = `create_all` + hand-written idempotent `ALTER … IF NOT EXISTS` in `init_db` (`core/database.py:116-176`). Fine for adding columns, but it can't express renames, type changes or drops; `make reset-db` is the escape hatch, and it wipes data.
- **Background errors are swallowed into status strings** (`ingest.py:189`, `sources.py:171`, `watcher.py:85`, `ingestion.py:190`). There is no retry, and the hybrid FTS leg silently degrades to vector-only (`retrieval.py:269-279`) without surfacing in `/health`.
- Module-global mutable state without locks (`sources.py:50` `_source_progress`, `watcher.py:37-38`). This is safe only because everything runs on one event loop.
- ~~Watcher debounce spawns one sleeping task per changed path~~ — fixed in #36 (changes coalesce into one batch once the folder is quiet). Was: one sleeping task per changed path (`services/watcher.py:66-76`), so a bulk move means N re-ingests.
- **14 functions exceed the 40-line rule** (CLAUDE.md). Worst: `ingest_upload` 97 (`api/ingest.py:307`), `ingest_documents` 79 (`services/ingestion.py:384`), `RagService.query` 69 (`services/rag_service.py:305`), `ingest_folder` 61, `init_db` 61.
- **Formatter drift**: 22 files fail `ruff format --check`; CI only runs `ruff check`.
- Dependency hygiene: `langchain` (the full meta package) is declared, but only `langchain-core`, `langchain-ollama`, `langchain-text-splitters` (undeclared, transitive) and `langchain-community` are imported. Upstream is sunsetting `langchain-community`, and it's used only for `PyPDFLoader`/`TextLoader` — both trivially replaceable with `pypdf` (already a dependency) and `open()`.
- Docker: `COPY --from=ghcr.io/astral-sh/uv:latest` is unpinned (`backend/Dockerfile:9`), so builds are non-reproducible. Compose frontend runs on `:3000`, but `:3000` isn't in the default `CORS_ORIGINS` (`core/config.py:219-229`): see Broken #3.
- Dead asset: `frontend/src/assets/hero.png` (unreferenced).

**Tests**
- Backend: 248 tests + 9 eval cases across 21 files; 93% coverage against a 90% gate. `core/jobs.py` (`StatusStore`/`SingletonTask`, the shared concurrency primitive) has no direct unit tests.
- Frontend: 6 test files for ~30 modules. Untested: `ChatView`, `ChatMessage`, `Sidebar`, `SourcesPanel`, `SourceCard`, `SettingsPage`, `GoogleDriveModal`, `ToastStack`, `ArtifactPanel`, `HealthDot`, `useGoogleDrive`, `useHealth`, `useSettings`, `useToasts`, `conversationState`, `theme`.
- No end-to-end (browser) test of the ingest → ask → cite flow.

**Process / docs**
- All 87 commits are authored as the repo owner, and many are bulk commits with very long subjects (e.g. `a9eef76`, `ede8587`), so history is hard to bisect.
- `main` is stale, `develop` is dead, and there are no tags or releases even though the CHANGELOG reaches 0.5.0.
- CLAUDE.md drift fixed in this audit: stale LangChain/embedding versions, `pr-review.yml` listed but gitignored, Dockerfile location, missing `sources.py`/`source.py`/hooks/components, Drive token path default, missing run/test/build commands and Git workflow. AGENTS.md is intentionally a pointer to CLAUDE.md (ADR-007), so it is not imported back.

## 6. Outdated stack

Latest versions checked on 2026-12-02 against pypi.org, registry.npmjs.org, nodejs.org, GitHub releases and nginx.org.

**Runtimes / infra / CI**

| Item | Current | Latest | Note |
|---|---|---|---|
| Node (CI `setup-node` "20", `node:20-alpine`) | 20 | 26 LTS (24, 22 still maintained) | **Node 20 hit EOL 2026-04-30** — the most urgent item. Local dev already runs Node 26. |
| `actions/checkout` / `actions/setup-node` | v4 / v4 | v7 / v7 | Old majors |
| `astral-sh/setup-uv` | v3 | v10 | Old major; lacks built-in caching defaults |
| uv (local) | 0.11.7 | 0.13.x | |
| Ollama (local) | 0.23.2 | 0.40.x | Big gap — newer model support and performance |
| PostgreSQL (`pgvector/pgvector:pg16`) | 16 | 19 (pgvector ext 0.8.7) | pg16 is supported until 2028; not urgent |
| nginx (`nginx:1.27-alpine`) | 1.27 | 1.30 stable | 1.27 line is no longer the stable branch |
| Python | 3.11 | 3.15 (3.11 EOL ~Oct 2027) | Still supported; 3.12/3.13 give free speedups |
| LLM `qwen3:14b` | — | `qwen3.5` family on Ollama | Exact 14B tag not verified; eval-gate any swap |
| Embeddings `nomic-embed-text` v1.5 | — | `nomic-embed-text-v2-moe` (768-dim) | Same dimension, but needs a full re-embed; eval-gate it |

**Backend (locked → latest)**

| Package | Locked | Latest | Gap |
|---|---|---|---|
| fastapi | 0.136.1 | 0.165.0 | minor ×29 |
| starlette | 1.0.0 | 1.10.0 | minor |
| uvicorn | 0.46.0 | 0.55.0 | minor |
| langchain / langchain-core | 1.2.18 / 1.4.0 | 1.5.2 / 1.8.5 | minor |
| langchain-community | 0.4.1 | 0.4.2 | **sunset upstream (repo archived 2026-06)** |
| langchain-ollama | 1.1.0 | 1.2.0 | minor |
| sqlalchemy | 2.0.49 | 2.1.9 | new feature line |
| pgvector (py) | 0.4.2 | 0.5.1 | minor |
| pydantic / pydantic-settings | 2.13.4 / 2.14.1 | 2.14.4 / 2.16.3 | minor |
| pypdf | 6.11.0 | 7.2.0 | **major** |
| httpx | 0.28.1 | 0.29.0 | minor |
| asyncpg, python-multipart, psycopg2-binary | 0.31.0, 0.0.32, 2.9.12 | 0.32.0, 0.0.34, 2.9.13 | patch-level |
| deepeval | 4.0.0 | 4.3.7 | minor (fast-moving API) |
| pytest / pytest-asyncio | 9.0.3 / 1.3.0 | 9.2.0 / 1.5.0 | minor |
| ruff / mypy | 0.15.12 / 2.1.0 | 0.17.6 / 2.4.1 | minor |
| python-docx, python-pptx, pytest-cov | — | — | current |

**Frontend (locked → latest)**

| Package | Locked | Latest | Gap |
|---|---|---|---|
| typescript | 6.0.3 | 7.0.2 | **major** (Go-native compiler) |
| vitest | 4.1.9 | 5.1.2 | **major** |
| jsdom | 29.1.1 | 31.0.1 | **major** |
| @testing-library/jest-dom | 6.9.1 | 8.0.0 | **major** |
| vite | 8.0.16 | 8.4.1 | minor (fixes the high advisories) |
| react / react-dom | 19.2.6 | 19.3.1 | minor |
| lucide-react | 1.16.0 | 1.86.0 | minor |
| eslint / typescript-eslint | 10.3.0 / 8.59.3 | 10.16.0 / 8.74.0 | minor |
| tailwindcss (+vite plugin) | 4.3.0 | 4.3.5 | patch |
| react-markdown, @tailwindcss/typography, eslint-plugin-react-hooks | — | — | current |

**Patterns behind current practice:** no DB migrations (Alembic); no dependency bot; no formatter or pre-commit enforcement; Docker base images and the `uv` image are not pinned by digest/version; CI has no dependency caching for uv.

## 7. Recommended upgrades

Only items that meaningfully speed up development or improve quality.

| # | Upgrade | Effort | Why it's worth it |
|---|---|---|---|
| 0 | **Fix the four Broken items**: add `-m "not eval"` to pytest `addopts`; `uv run --no-dev` in the backend image; add `:3000` to default CORS; drop sources on refusal | S | Each is a few lines. #1 alone turns a potential 30-minute wait into a 2-minute test loop on every `make dev-be`. |
| 1 | **Resolve the branch model**: commit or drop the Codex WIP, merge `phase-2` → `main`, delete `develop`, tag `v0.5.0` | S | Every future issue branch needs one trunk. Today `main` is Phase 1 and a new contributor (or agent) starts from the wrong code. |
| 2 | **Node 20 → 24/26 LTS** in CI + `frontend/Dockerfile`; bump `actions/*` and `setup-uv` majors (enable uv cache) | S | Node 20 is past EOL, so no more security fixes. New action majors give faster, cached CI. |
| 3 | **`npm audit fix` + minor bumps** (vite 8.4, react 19.3, eslint, tailwind) | S | Clears the critical and all 8 high advisories with no breaking changes. |
| 4 | **Enforce formatting**: `ruff format` once, add `ruff format --check` to CI, add pre-commit (ruff + eslint) | S | Stops whitespace-only churn in diffs and catches it before CI instead of after. |
| 5 | **Dependabot or Renovate** (pip/uv, npm, GitHub Actions, Docker) + `pip-audit` in CI | S | Every gap in section 6 accrued silently. Small weekly PRs are cheaper than one big upgrade. |
| 6 | **Alembic migrations** replacing ad-hoc `ALTER`s in `init_db` | M | Any non-additive schema change today means `reset-db` (data loss) or more hand-written DDL. Required before the embedding model can ever change. |
| 7 | **Drop `langchain` meta + `langchain-community`**: declare `langchain-text-splitters`, load PDFs with `pypdf` directly | S | Removes a sunset dependency and roughly halves the transitive dependency tree, so `uv sync` and Docker builds get faster. |
| 8 | **Fast deterministic eval subset in CI** (refusal-contract cases with a stubbed LLM); keep the DeepEval set as a manual/nightly job | M | Makes "retrieval quality" a real regression gate instead of a 45-minute manual run. |
| 9 | **Backend minor bumps** (FastAPI 0.165, SQLAlchemy 2.1, pydantic 2.14, pypdf 7, ruff, mypy, pytest-asyncio) behind the existing 245-test suite | M | Stays inside supported lines. pypdf 7 and SQLAlchemy 2.1 need a changelog read. |
| 10 | **Split the five >60-line functions** (`ingest_upload`, `ingest_documents`, `RagService.query`, `ingest_folder`, `init_db`) | M | These are the hottest paths, and they break the project's own 40-line rule. Smaller units make TDD changes there safer. |
| 11 | **Frontend test coverage** for `SourcesPanel`, `ChatView`, `Sidebar`, `useHealth`, `useToasts` + one Playwright e2e (ingest → ask → cited answer) | M | The UI is where most recent bugs landed (see `1daa878`, `30f6e4d`), and 6 test files cover about 30 modules. |
| 12 | **Ollama 0.23 → 0.40** (local), then eval-gated trial of `qwen3.5` and `nomic-embed-text-v2-moe` | M | Possibly better answers and recall for free, but only adopt if the golden set improves (ADR-007 rule). |
| 13 | TypeScript 7 / Vitest 5 / jsdom 31 | L | Real speedups (TS7 native compiler), but these are majors with plugin-compat risk. Do them after 2–5. |
