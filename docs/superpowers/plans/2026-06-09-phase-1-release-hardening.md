# Phase 1 Release Hardening Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Prepare Phase 1 for a safe public GitHub push with realistic CI, clean release notes, and minimal test-backed cleanup.

**Architecture:** Keep Phase 1 behavior unchanged: local FastAPI + Ollama + Postgres + Vite. Treat this as a release audit across repository safety, CI, docs, changelog, and small code cleanup only. Any behavior-adjacent backend or frontend change must follow red-green-refactor before implementation.

**Tech Stack:** Python 3.11, FastAPI, SQLAlchemy async, pgvector, Ollama, pytest, ruff, React, TypeScript, Vite, GitHub Actions.

---

## Files And Responsibilities

- `.gitignore`: Protect local secrets, personal documents, generated artifacts, and dependency folders while allowing required lockfiles to be committed.
- `.env.example`: Public-safe defaults and placeholders aligned with local Ollama Phase 1.
- `.github/workflows/ci-backend.yml`: Backend CI that is realistic on GitHub-hosted runners and does not depend on expensive local LLM pulls unless explicitly gated.
- `.github/workflows/ci-frontend.yml`: Frontend CI for lint, typecheck, and build.
- `README.md`: Public Phase 1 quickstart, safety notes, CI/GitHub Pages guidance, and release status.
- `CHANGELOG.md`: Move shipped work into a `0.1.0` Phase 1 release section.
- `backend/pyproject.toml`: Minimal dependency and tooling cleanup if inspection shows redundant or stale entries.
- `backend/app/**` and `frontend/src/**`: Only tiny cleanup when directly supported by tests or static checks.
- `docs/**`: Keep docs consistent with Phase 1 and avoid misleading Phase 2 promises.

---

### Task 1: Repository Safety Audit

**Files:**
- Inspect: `.gitignore`
- Inspect: `.env.example`
- Inspect: `README.md`
- Inspect: `CHANGELOG.md`
- Inspect: `AGENTS.md`
- Inspect: `CLAUDE.md`
- Inspect: `docs/**`
- Inspect: `backend/**`
- Inspect: `frontend/**`

- [ ] **Step 1: Check git state**

Run:

```bash
git status --short
```

Expected: Shows the current Phase 1 working tree. Do not revert unrelated user changes.

- [ ] **Step 2: Scan for public-exposure risks**

Run:

```bash
rg -n "sk-[A-Za-z0-9]|OPENAI_API_KEY=sk-|BEGIN PRIVATE KEY|password\\s*=\\s*[^\\s#]+|secret\\s*=\\s*[^\\s#]+|token\\s*=\\s*[^\\s#]+|/Users/sathvik|workspace/" -S .
```

Expected: Only intentional placeholders, documentation examples, test strings, and ignored local-workspace references appear. No real API keys, private keys, personal document contents, or absolute local paths should be staged for public release.

- [ ] **Step 3: Check ignore protection**

Run:

```bash
git check-ignore -v .env workspace/example.md frontend/dist backend/.venv node_modules
```

Expected: Each path is ignored by `.gitignore` or a relevant ignore rule.

- [ ] **Step 4: Fix clear safety issues**

If `.gitignore` still ignores `backend/uv.lock`, remove that ignore rule because AGENTS.md requires `uv.lock` to be committed. If `.env.example` contains stale cloud defaults, replace them with local Ollama-safe placeholders.

- [ ] **Step 5: Verify safety fixes**

Run:

```bash
git check-ignore -v .env workspace/example.md frontend/dist backend/.venv node_modules
```

Expected: Safety paths remain ignored; `backend/uv.lock` should not be ignored.

---

### Task 2: Backend CI And Dependency Audit

**Files:**
- Modify: `.github/workflows/ci-backend.yml`
- Possibly modify: `backend/pyproject.toml`
- Possibly inspect: `backend/tests/conftest.py`

- [ ] **Step 1: Inspect backend test gating**

Run:

```bash
sed -n '1,260p' backend/tests/conftest.py
```

Expected: Ollama and Postgres dependent tests are controlled by fixtures or clear requirements.

- [ ] **Step 2: Decide CI shape**

Use this rule: CI must always run ruff and deterministic tests. If live Ollama/qwen tests are impractical on GitHub-hosted runners, do not make the default CI pull `qwen3:14b`; either rely on fixture skips for unavailable services or split live integration into an optional/manual workflow.

- [ ] **Step 3: Update backend workflow**

Edit `.github/workflows/ci-backend.yml` so default CI:

```yaml
name: Backend CI

on:
  push:
    paths: ["backend/**", ".github/workflows/ci-backend.yml"]
  pull_request:
    paths: ["backend/**", ".github/workflows/ci-backend.yml"]

jobs:
  test:
    runs-on: ubuntu-latest
    services:
      postgres:
        image: pgvector/pgvector:pg16
        env:
          POSTGRES_USER: copilot
          POSTGRES_PASSWORD: copilot
          POSTGRES_DB: copilot_test
        ports:
          - 5432:5432
        options: >-
          --health-cmd pg_isready
          --health-interval 5s
          --health-timeout 5s
          --health-retries 5

    steps:
      - uses: actions/checkout@v4

      - uses: astral-sh/setup-uv@v3
        with:
          python-version: "3.11"

      - name: Install dependencies
        working-directory: backend
        run: uv sync

      - name: Lint
        working-directory: backend
        run: uv run ruff check .

      - name: Type check
        working-directory: backend
        run: uv run mypy app/ --ignore-missing-imports

      - name: Run tests
        working-directory: backend
        env:
          DATABASE_URL: postgresql://copilot:copilot@localhost:5432/copilot_test
          OLLAMA_BASE_URL: http://localhost:11434
          DOCS_FOLDER: ./workspace
          CHUNK_SIZE: "400"
          CHUNK_OVERLAP: "50"
          EMBEDDING_MODEL: nomic-embed-text
          LLM_MODEL: qwen3:14b
          LLM_PROVIDER: ollama
        run: uv run pytest tests/ -v
```

If tests fail because Ollama-only tests are not skipped when Ollama is unavailable, add or fix test gating first via TDD.

- [ ] **Step 4: Remove obvious dependency duplication only if safe**

If `backend/pyproject.toml` has both `[dependency-groups] dev = [...]` and legacy `dev-dependencies = [...]`, normalize to one uv-supported dev dependency group while keeping `pytest`, `pytest-asyncio`, `httpx`, `ruff`, `mypy`, and `deepeval` available.

- [ ] **Step 5: Verify backend tooling**

Run:

```bash
cd backend
uv run ruff check .
uv run mypy app/ --ignore-missing-imports
```

Expected: Both commands pass. If `uv sync` or tool execution needs network and fails due sandboxing, request escalation.

---

### Task 3: Frontend CI And Static Build Audit

**Files:**
- Modify: `.github/workflows/ci-frontend.yml` only if needed
- Inspect: `frontend/package.json`
- Inspect: `frontend/vite.config.ts`

- [ ] **Step 1: Inspect frontend scripts**

Run:

```bash
sed -n '1,220p' frontend/package.json
```

Expected: Scripts include `lint`, `typecheck`, and `build`.

- [ ] **Step 2: Keep or tighten frontend workflow**

Ensure `.github/workflows/ci-frontend.yml` runs:

```bash
npm ci
npm run lint
npm run typecheck
npm run build
```

Expected: The workflow should not deploy to Pages automatically unless the README explicitly frames Pages as a static docs/demo shell.

- [ ] **Step 3: Verify frontend**

Run:

```bash
cd frontend
npm run lint
npm run typecheck
npm run build
```

Expected: All commands pass. If dependencies are missing and install requires network, request escalation for `npm ci`.

---

### Task 4: Release Documentation And Changelog

**Files:**
- Modify: `README.md`
- Modify: `CHANGELOG.md`
- Modify: `.env.example`
- Possibly modify: `docs/development-guide.md`

- [ ] **Step 1: Update `.env.example`**

Use local-first defaults:

```env
# LLM
LLM_MODEL=qwen3:14b
LLM_PROVIDER=ollama

# Database
POSTGRES_USER=copilot
POSTGRES_PASSWORD=copilot
POSTGRES_DB=copilot
DATABASE_URL=postgresql://copilot:copilot@localhost:5432/copilot

# Ingestion
DOCS_FOLDER=./workspace
CHUNK_SIZE=400
CHUNK_OVERLAP=50

# Embeddings (Ollama local)
EMBEDDING_MODEL=nomic-embed-text
OLLAMA_BASE_URL=http://localhost:11434

# Frontend
VITE_API_URL=http://localhost:8000
VITE_DEFAULT_FOLDER=/absolute/path/to/workspace

# App
DEMO_MODE=false
LOG_LEVEL=INFO
```

- [ ] **Step 2: Update changelog release section**

Move shipped Phase 1 work from `Unreleased` to:

```markdown
## [0.1.0] - 2026-06-09
```

Keep `Unreleased` present but small, with either no entries or a short note that Phase 2 work has not started.

- [ ] **Step 3: Update README GitHub guidance**

Add a concise section explaining:

```markdown
## GitHub Pages

Phase 1 is a local-first app that needs FastAPI, Ollama, and Postgres on the user's machine, so GitHub Pages cannot host the working assistant by itself. For Phase 1, use GitHub Pages only for project documentation or a static portfolio/demo page. The live app should be run locally with the quickstart above.
```

- [ ] **Step 4: Verify docs consistency**

Run:

```bash
rg -n "gpt-4o-mini|OPENAI_API_KEY|Phase 1.*Dockerfile|single.*docker compose|backend/Dockerfile" README.md docs .env.example CHANGELOG.md
```

Expected: Any matches are either historical ADR alternatives or explicit Phase 2 deferrals, not Phase 1 setup instructions.

---

### Task 5: Minimal Code Cleanup

**Files:**
- Inspect: `backend/app/main.py`
- Inspect: `backend/app/services/ingestion.py`
- Inspect: `backend/app/services/retrieval.py`
- Inspect: `backend/app/connectors/local_folder.py`
- Inspect: `frontend/src/App.tsx`
- Inspect: `frontend/src/components/*.tsx`
- Modify only files with clear, low-risk cleanup opportunities.

- [ ] **Step 1: Inspect code for obvious cleanup**

Run:

```bash
rg -n "TODO|FIXME|print\\(|except:|# your actual|any\\]|dict\\]" backend/app frontend/src
```

Expected: Any findings are reviewed. Fix only clear issues that improve correctness, docs, typing, or public polish.

- [ ] **Step 2: Use TDD for behavior changes**

If a code cleanup changes behavior, write or update the failing test first, then run the targeted test and confirm it fails for the expected reason before editing production code.

Example command shape:

```bash
cd backend
uv run pytest tests/test_api.py::test_specific_behavior -v
```

Expected: The targeted test fails before production code changes and passes after.

- [ ] **Step 3: Apply non-behavioral cleanup**

Allowed non-behavioral examples:

```python
_ingest_status: dict[str, int | str | None] = {
    "state": "idle",
    "progress": 0,
    "documents": 0,
    "documents_done": 0,
    "chunks": 0,
    "error": None,
}
```

Do not introduce new abstractions or Phase 2 connector interfaces.

- [ ] **Step 4: Verify targeted cleanup**

Run relevant checks based on touched files:

```bash
cd backend
uv run ruff check .
uv run pytest tests/ -v
```

```bash
cd frontend
npm run lint
npm run typecheck
npm run build
```

Expected: Relevant checks pass, or unavailable Ollama/Postgres integration requirements are reported clearly.

---

### Task 6: Final Release Verification

**Files:**
- Inspect all changed files.

- [ ] **Step 1: Show changed files**

Run:

```bash
git status --short
```

Expected: Only intended Phase 1 release files are changed or untracked.

- [ ] **Step 2: Review diff**

Run:

```bash
git diff -- . ':!frontend/package-lock.json'
```

Expected: Diff is scoped to safety, CI, docs, changelog, and tiny cleanup.

- [ ] **Step 3: Re-run public-safety scan**

Run:

```bash
rg -n "sk-[A-Za-z0-9]|OPENAI_API_KEY=sk-|BEGIN PRIVATE KEY|/Users/sathvik|workspace/" -S .
```

Expected: No real secrets or personal document contents. Any owner-name/project-context matches are intentional docs.

- [ ] **Step 4: Prepare release commit guidance**

Recommended commit grouping:

```bash
git add docs/superpowers/specs/2026-06-09-phase-1-release-hardening-design.md docs/superpowers/plans/2026-06-09-phase-1-release-hardening.md
git commit -m "docs: add phase 1 release hardening plan"

git add .gitignore .env.example .github/workflows README.md CHANGELOG.md docs backend frontend Makefile
git commit -m "chore: harden phase 1 release"
```

Expected: Do not push until the user approves the final diff and confirms the target remote/branch.
