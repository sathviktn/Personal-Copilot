# Backlog — Personal Copilot

> Approved 2026-12-02 and created on GitHub as issues #6–#42 with milestones M0–M7.
> GitHub is now the source of truth — edit issues there, not this file.
> Source: [AUDIT.md](AUDIT.md). Order agreed with Sat: structure → stabilize → EOL upgrades → security → Phase 2 polish → proactive assistant → onboarding → desktop notifications.

## Conventions

- **Tracker:** GitHub Projects (board + roadmap timeline) over Issues, Milestones and sub-issues. Epics are parent issues with sub-issues.
- **Labels:** `bug`, `feature`, `tech-debt`, `upgrade`, `P1`, `P2`, `P3`. Two additions are proposed: `security` and `epic`.
- **Fields on the project:** Status (Todo / In progress / In review / Done), Priority, Size (S/M/L), Start date, Target date.
- **Flow:** one issue → one branch `<issue#>-short-name` → small PR with `Closes #N` into the current `phase-N` branch → promoted `phase-N` → `develop` → `main` (see CLAUDE.md Git Workflow, #55). Phase-sized PRs are not allowed. If a PR grows past ~400 changed lines, split the issue.
- **Timeline assumption:** ~8–10 h/week solo. Milestone dates below are targets; the roadmap view shows slippage.

---

## M0 · Project structure — target Fri 4 Dec 2026

| # | Title | Description | Acceptance criteria | Labels |
|---|---|---|---|---|
| [#6](https://github.com/sathviktn/personal-copilot/issues/6) | Set up GitHub Project, labels and milestones | Create the tracking structure described above. | Project "Personal Copilot Roadmap" has Board and Roadmap views and the fields listed; all labels exist; milestones M0–M7 have due dates; every issue below is in the project. | `tech-debt` `P1` |
| [#7](https://github.com/sathviktn/personal-copilot/issues/7) | Resolve Codex WIP: wiki auto-compile flag | Six uncommitted edits in the main checkout add `WIKI_AUTO_COMPILE_ENABLED` (default off) + 2 tests. | WIP reviewed. Either landed via its own PR with tests green, or explicitly discarded. Main checkout `git status` is clean. | `tech-debt` `P1` |
| [#8](https://github.com/sathviktn/personal-copilot/issues/8) | Make `main` the trunk: merge phase-2, retire develop, tag v0.5.0 | `main` is 43 commits behind; `develop` holds a reverted merge. This is the **last** big merge — a baseline, not a review. | `main` contains `phase-2` (merge PR with summary, CI green); remote `develop`, `phase-1`, `phase-2-review` deleted; tag `v0.5.0` + GitHub Release from CHANGELOG; CLAUDE.md "branch from phase-2" note removed. Branch protection on `main` (require PR + CI) — needs the repo public or GitHub Pro. | `tech-debt` `P1` |
| [#9](https://github.com/sathviktn/personal-copilot/issues/9) | Land takeover audit + CLAUDE.md corrections | `docs/AUDIT.md`, CLAUDE.md fixes, this backlog file. | Merged via PR; CLAUDE.md commands verified to run as written. | `tech-debt` `P1` |

## M1 · Stabilize v0.5 — target Fri 11 Dec 2026

| # | Title | Description | Acceptance criteria | Labels |
|---|---|---|---|---|
| [#10](https://github.com/sathviktn/personal-copilot/issues/10) | Default `pytest` runs the 20–45 min LLM eval | `eval` marker is never deselected, so `pytest tests/` and `make dev-be` run the golden set when Ollama is up. | `addopts` includes `-m "not eval"`; `pytest tests/` finishes in < 3 min with Ollama running; `pytest -m eval` still runs all 9 cases; dev guide updated. | `bug` `P1` |
| [#11](https://github.com/sathviktn/personal-copilot/issues/11) | Backend container installs dev deps on every start | `CMD uv run …` re-syncs dev group despite `--no-dev` build. | `docker run --network none <image>` starts uvicorn; image contains no ruff/mypy/pytest; startup log shows no downloads. | `bug` `P1` |
| [#12](https://github.com/sathviktn/personal-copilot/issues/12) | Compose frontend (:3000) blocked by CORS | Default `cors_origins` omits `http://localhost:3000`. | Preflight `OPTIONS /query` from `Origin: http://localhost:3000` returns 200 with allow-origin; covered by a test. | `bug` `P1` |
| [#13](https://github.com/sathviktn/personal-copilot/issues/13) | Refusal answers still return citations | Out-of-corpus question returns refusal **and** a source (score 0.52 ≥ 0.5). | When the answer is the refusal sentence, `sources == []`; unit test; UI shows no SourceCard on refusals. | `bug` `P2` |

## M2 · Upgrades & end-of-life — target Wed 23 Dec 2026

| # | Title | Description | Acceptance criteria | Labels |
|---|---|---|---|---|
| [#14](https://github.com/sathviktn/personal-copilot/issues/14) | Node 20 (EOL Apr 2026) → Node 26 LTS | CI and `frontend/Dockerfile` use Node 20. Local machine already runs 26. | CI `setup-node` + Dockerfile on Node 26; `.nvmrc` + `engines` added; lint/typecheck/test/build green in CI. | `upgrade` `security` `P1` |
| [#15](https://github.com/sathviktn/personal-copilot/issues/15) | GitHub Actions majors + uv caching | `checkout@v4`→v7, `setup-node@v4`→v7, `setup-uv@v3`→v10. | Both workflows on latest majors; uv cache enabled; backend CI time recorded before/after. | `upgrade` `P1` |
| [#16](https://github.com/sathviktn/personal-copilot/issues/16) | Clear npm audit critical/high + frontend minor bumps | 1 critical, 8 high in build tooling (vite, cross-spawn, postcss…). | `npm audit --audit-level=high` exits 0; vite ≥ 8.4, react 19.3, eslint/ts-eslint/tailwind latest minors; all frontend checks green. | `upgrade` `security` `P1` |
| [#17](https://github.com/sathviktn/personal-copilot/issues/17) | Backend minor bumps | FastAPI 0.165, Starlette 1.10, uvicorn, pydantic 2.14, langchain-core/ollama, httpx, asyncpg, ruff, mypy, pytest(-asyncio), deepeval. | `uv lock --upgrade` for these; 248 tests + mypy + ruff green; no new deprecation warnings in test output. | `upgrade` `P2` |
| [#18](https://github.com/sathviktn/personal-copilot/issues/18) | Drop `langchain` meta + sunset `langchain-community` | Only loaders are used; upstream repo archived Jun 2026. | Both removed from `pyproject`; `langchain-text-splitters` declared; PDF/text loading via `pypdf`/stdlib; parser tests pass; lockfile shrinks. | `tech-debt` `upgrade` `P2` |
| [#19](https://github.com/sathviktn/personal-copilot/issues/19) | Major bumps: pypdf 7, SQLAlchemy 2.1 | Read migration notes first. | Both upgraded; full suite green; any behaviour change noted in CHANGELOG. | `upgrade` `P2` |
| [#20](https://github.com/sathviktn/personal-copilot/issues/20) | Pin Docker base images | `uv:latest` unpinned; `nginx:1.27` off stable line. | uv image pinned to a version; nginx 1.30; builds reproducible; documented update path (Dependabot docker ecosystem). | `upgrade` `security` `P2` |
| [#21](https://github.com/sathviktn/personal-copilot/issues/21) | Dependabot for uv, npm, Actions, Docker | Prevent silent drift. | `.github/dependabot.yml` weekly, grouped minor/patch PRs per ecosystem; first round of PRs triaged. | `upgrade` `P2` |
| [#22](https://github.com/sathviktn/personal-copilot/issues/22) | Document + bump minimum Ollama version | Local 0.23 vs current 0.40. | README/dev guide state a minimum Ollama version; `/health` reports Ollama version. | `upgrade` `P3` |

## M3 · Security hardening — target Fri 8 Jan 2027

| # | Title | Description | Acceptance criteria | Labels |
|---|---|---|---|---|
| [#23](https://github.com/sathviktn/personal-copilot/issues/23) | Bind Compose ports to localhost | Postgres (`copilot/copilot`) and the unauthenticated API are published on **all interfaces** — reachable from the same Wi-Fi. | Compose ports use `127.0.0.1:` prefixes; Postgres not published at all unless a dev profile is used; README notes it. | `security` `bug` `P1` |
| [#24](https://github.com/sathviktn/personal-copilot/issues/24) | Security review + threat model | Formal pass over API, connectors, OAuth, uploads, frontend, Docker. | `docs/security.md` with threat model (local single-user assumptions stated); each finding filed as an issue. | `security` `P1` |
| [#25](https://github.com/sathviktn/personal-copilot/issues/25) | Restrict ingest/source folder paths to an allowlist | `POST /ingest` and `POST /sources` read any path the OS user can read. | `ALLOWED_INGEST_ROOTS` setting (default: `DOCS_FOLDER` + user home); paths outside → 403; symlink escape covered; tests. | `security` `P1` |
| [#26](https://github.com/sathviktn/personal-copilot/issues/26) | Security scanning in CI | No dependency or secret scanning. | `pip-audit` + `npm audit --audit-level=high` + gitleaks run in CI and fail on findings; README badge. | `security` `P1` |
| [#27](https://github.com/sathviktn/personal-copilot/issues/27) | Prompt-injection hardening for retrieved context | Chunk text is pasted straight into the prompt. | Context delimited and labeled as untrusted data; system prompt says to ignore instructions inside documents; test with a malicious doc keeps refusal + grounding contract. | `security` `P2` |
| [#28](https://github.com/sathviktn/personal-copilot/issues/28) | nginx security headers for the built frontend | Static bundle served without CSP etc. | CSP, `X-Content-Type-Options`, `Referrer-Policy`, `frame-ancestors` set; app works under CSP. | `security` `P2` |

## M4 · Phase 2 polish (v0.6) — target Fri 5 Feb 2027

| # | Title | Description | Acceptance criteria | Labels |
|---|---|---|---|---|
| [#29](https://github.com/sathviktn/personal-copilot/issues/29) | Alembic migrations | Replace `create_all` + ad-hoc `ALTER`s in `init_db`. Prerequisite for the proactive-assistant schema. | Baseline migration matches current schema; app startup runs `upgrade head`; existing dev DB upgrades without data loss; CI runs migrations; ADR-008. | `tech-debt` `P1` |
| [#30](https://github.com/sathviktn/personal-copilot/issues/30) | Enforce formatting + pre-commit | 22 files fail `ruff format --check`. | One formatting-only PR; CI runs `ruff format --check`; `.pre-commit-config.yaml` with ruff + eslint. | `tech-debt` `P2` |
| [#31](https://github.com/sathviktn/personal-copilot/issues/31) | Split functions over 40 lines | `ingest_upload` 97, `ingest_documents` 79, `RagService.query` 69, `ingest_folder` 61, `init_db` 61 (+9 more). | Top 5 under 40 lines with no behaviour change; tests unchanged and green. One PR per function. | `tech-debt` `P2` |
| [#32](https://github.com/sathviktn/personal-copilot/issues/32) | Surface degraded states in `/health` | FTS leg silently falls back to vector-only; background job errors only in status strings. | `/health` reports `hybrid_search: ok/degraded` and last background error; frontend HealthDot reflects it. | `tech-debt` `P2` |
| [#33](https://github.com/sathviktn/personal-copilot/issues/33) | Unit tests for `core/jobs.py` | Shared concurrency primitive has no direct tests. | Tests for StatusStore locking and SingletonTask start/cancel/reschedule. | `tech-debt` `P2` |
| [#34](https://github.com/sathviktn/personal-copilot/issues/34) | Frontend tests for untested components | 6 test files for ~30 modules. | Tests for SourcesPanel, ChatView, Sidebar, useHealth, useToasts; coverage reported in CI. | `tech-debt` `P2` |
| [#35](https://github.com/sathviktn/personal-copilot/issues/35) | Fast deterministic eval gate in CI | Golden set too slow to gate PRs. | Refusal-contract + retrieval-hit cases with stubbed LLM run in CI < 1 min; full DeepEval stays manual/nightly. | `tech-debt` `P2` |
| [#36](https://github.com/sathviktn/personal-copilot/issues/36) | Coalesce watcher debounce | N changed files → N re-ingests. | Bulk change of 50 files triggers one batched ingest; test. | `tech-debt` `P3` |
| [#37](https://github.com/sathviktn/personal-copilot/issues/37) | Single version source + release checklist | pyproject 0.1.0 / package.json 0.0.0 / app 0.5.0. | One source of truth; `docs/releasing.md`; tags per release. | `tech-debt` `P3` |
| [#38](https://github.com/sathviktn/personal-copilot/issues/38) | Playwright e2e smoke | No browser-level test of ingest → ask → cite. | One e2e test runnable locally (Ollama stubbed or real); documented. | `tech-debt` `P3` |
| [#39](https://github.com/sathviktn/personal-copilot/issues/39) | Remove dead assets | `hero.png` + Vite scaffold assets unused. | Removed; build green. | `tech-debt` `P3` |

---

## Feature epics (broken into sub-issues when their milestone starts)

| Milestone | Epic | Scope sketch | Labels |
|---|---|---|---|
| **M5 · Proactive assistant — target Fri 12 Mar 2027** | [#40](https://github.com/sathviktn/personal-copilot/issues/40) Gmail-driven proactive reminders | ADR-009 (direction change vs ADR-007); read-only Gmail connector with incremental sync; structured fact extraction (bill: payee, amount, due date, link to source email) with its own golden set; `reminders` table + scheduler; in-app "Upcoming" panel; every reminder cites its source. | `epic` `feature` `P1` |
| **M6 · Onboarding v1.0 — target Fri 2 Apr 2027** | [#41](https://github.com/sathviktn/personal-copilot/issues/41) Clone → running in 10 minutes | One-command setup (`make setup`) checks Docker/Ollama/RAM and pulls models; hardware tiers (14B vs smaller model); first-run wizard to add a source; README quickstart verified on a clean machine. | `epic` `feature` `P2` |
| **M7 · Desktop notifications — target Fri 16 Apr 2027** | [#42](https://github.com/sathviktn/personal-copilot/issues/42) Reminders reach you outside the app | Native desktop notifications for due reminders (OS notifier or PWA/web push); snooze/dismiss; quiet hours. | `epic` `feature` `P2` |

**Backlog, not scheduled:** TypeScript 7, Vitest 5, jsdom 31 majors; Ollama model trials (`qwen3.5`, `nomic-embed-text-v2-moe`) gated on the golden set; self-hosting with auth + HTTPS for phone access.
