# Development Guide
> Last Updated: 2026-12-07
> Status: Active

## Overview
How to set up a new machine, then run the Personal Copilot test suite, lint checks, dev servers and Docker stack. Tuned on an M5 MacBook (24 GB); smaller machines pick a smaller model tier (below).

## Quick start in detail

The README keeps the three-command path; this is the full version, moved here
in the front-page rewrite (#280).

The shortest path: install the prerequisites, run `make setup`, then run one command.

### Prerequisites

| Tool | Version | Why |
|---|---|---|
| macOS on Apple Silicon | tested on an M5 MacBook, 24 GB | Linux and Windows are planned, not yet supported ([#282](https://github.com/sathviktn/personal-copilot/issues/282)) |
| [Docker Desktop](https://docs.docker.com/get-docker/) | any recent, with Compose v2 | Postgres + pgvector (and the whole stack on the Compose path) |
| [Ollama](https://ollama.com/download) | **0.23 or newer** | Runs the models on the host (Apple Silicon gets the native MLX runtime that way); never inside Docker |
| `git`, `make`, `python3` | `python3` 3.9 or newer (macOS ships it) | `make setup` is a standard-library Python script |
| [`uv`](https://docs.astral.sh/uv/) | any recent | Backend dependencies (it fetches Python 3.11 itself if needed) |
| Node.js | **26** (the major in `frontend/.nvmrc`; `nvm install 26`) | Frontend dependencies and the dev server |

`make setup` checks every one of these and prints the fix for anything missing. The Compose path itself only uses Docker and Ollama; `uv` and Node are for the dev servers and the tests.

### Set up

```bash
git clone https://github.com/sathviktn/personal-copilot.git
cd personal-copilot
ollama serve        # skip if the Ollama app is already running
make setup-check    # optional: report only, downloads and changes nothing
make setup
```

The checks and what `make setup` changes are described under "First run" below; the recommended model per memory size is under "Model tiers".

Expected downloads on a first run: the models in "Model tiers", plus the Docker images on the first Compose build (`pgvector/pgvector:0.8.7-pg16` alone is ~640 MB on disk; the Python, Node and nginx base images add more), plus the Python and npm dependencies. Model download time aside, setup takes a few minutes.

**Ready looks like this:** the last lines of `make setup` are

```
Ready. Open http://localhost:3000 once the stack is up.
Dev servers instead: make dev-postgres, then make dev-be and make dev-fe.
Next: make compose-up
```

If a line says `[FAIL]`, it names the problem and the fix; fix it and run `make setup` again. A second run changes nothing and says so.

### Run it with Docker Compose (recommended)

```bash
make compose-up     # first build takes a few minutes; stop with Ctrl+C
```

Open **http://localhost:3000** (API: `http://localhost:8000`). Then:

1. Check the health dot in the sidebar is green (Ollama ✓ DB ✓). From a terminal, `curl -s localhost:8000/health` shows `"ollama":true` and `"db":true`.
2. Drop documents into `./workspace/` (gitignored, so your data stays local). Supported: `.md`, `.txt`, `.pdf`, `.docx`, `.pptx`.
3. Under **Sources**, add a local folder with the path **`/workspace`**. That is `./workspace` as the container sees it; a host path such as `/Users/you/…` does not exist inside the container and is refused. (Or use **Upload** to send a folder from the browser.)
4. Ask a question. Citations appear under each answer. Chats and the index survive `docker compose down` / `up` (they live in the `postgres_data` volume; only `down -v` deletes them).

Compose needs no `.env`; if one exists, Compose still pins the database, Ollama URL, CORS and ingest folder itself. `make compose-check` validates the Compose file and builds both images without starting anything.

### Or run the dev servers (hot reload)

Three terminals, from the repo root:

```bash
make dev-postgres   # Postgres + pgvector on 127.0.0.1:5432
make dev-be         # syncs deps, runs ruff + the backend tests (~1 min), then the API on :8000
make dev-fe         # installs, lints, type-checks and builds, then Vite on :5175
```

Open **http://localhost:5175**; Vite proxies the API, so the browser only needs that URL. On this path the backend runs on your machine, so Sources takes a host path such as `~/Documents/notes` (anything under your home folder or `DOCS_FOLDER`; see `ALLOWED_INGEST_ROOTS`).

### Tests and checks

The quick versions; the full list, with what each one needs, is under "Run commands" below.

```bash
# tests (DB/Ollama-gated tests auto-skip when those aren't running)
cd backend && uv run pytest tests/ -v
cd frontend && npx vitest run

# golden-set RAG evaluation (slow; needs Ollama + Postgres; see docs/evaluation.md)
cd backend && uv run pytest -m eval -v
make eval-retrieval-compare FLAG=HYBRID_SEARCH_ENABLED   # retrieval only, seconds

# lint / typecheck (the frontend's full gate is one line, under "Run commands")
cd backend && uv run ruff check . && uv run mypy app
```

### Troubleshooting

| Symptom | Fix |
|---|---|
| `[FAIL] Ollama  not reachable`, or the health dot shows Ollama ✗ | Start it: `ollama serve` (or open the Ollama app), then rerun `make setup-check` |
| `[FAIL] Models  missing: …`, or the chat says to run `ollama pull` | `make setup` pulls them, or run the `ollama pull …` commands it prints |
| `[FAIL] Docker  installed, but the daemon is not running` | Start Docker Desktop and wait until it says it is running |
| `[warn] Ports  8000 in use` (or 3000, 5175, 5432), or `address already in use` on start | Something else holds the port: `lsof -nP -iTCP:8000 -sTCP:LISTEN` shows what. A stack you started earlier? `docker compose ls`, then stop it |
| `[FAIL] Node  found v24…, need 26` | `nvm install 26 && nvm use 26` |
| On Linux, the backend container cannot reach Ollama | Ollama listens on `127.0.0.1` only, which containers cannot reach through `host.docker.internal`; make it listen on the Docker bridge too (for example `OLLAMA_HOST=0.0.0.0`, behind a firewall, since that exposes Ollama's unauthenticated API to your network). Linux is not yet tested by the project |

> 🔒 **Network exposure:** the API has no authentication (single-user, local-first), so Compose publishes the UI and API on `127.0.0.1` only — other devices on your Wi-Fi can't reach them. Postgres (default `copilot/copilot` credentials) is not published at all; `make dev-postgres` adds the `docker-compose.dev.yml` override, which exposes it on `127.0.0.1:5432` for a host-run backend and tests. See the [threat model](security.md) for what else is (and isn't) defended.

## First run: `make setup`

Start here on a new machine (#205). From the repo root:

```bash
make setup-check   # report only: downloads, installs and writes nothing
make setup         # get the machine ready, then print the next command
```

Prerequisites it checks, one line each with the fix when one is missing:
Docker installed and running, `uv`, Node with the major in `frontend/.nvmrc`
(plus npm), Ollama installed and reachable (`OLLAMA_BASE_URL`, default
`http://localhost:11434`), the embedding model and the configured chat model
pulled, and the host ports the run paths publish (3000 and 8000 for Compose;
5432, 8000 and 5175 for the dev servers).

What `make setup` changes, and only when needed:

- **Env file:** creates the repo-root env file from the example file, with the
  recommended tier's `LLM_MODEL` and `LLM_NUM_CTX` filled in and owner-only
  permissions. An existing env file is never touched; if its model differs
  from the recommendation, the output shows the two lines you could change.
- **Dependencies:** `uv sync --locked` in `backend/` (skipped when `uv sync
  --check` says the venv matches `uv.lock`) and `npm ci` in `frontend/`
  (skipped when `node_modules` already matches `package-lock.json`). `uv`
  may fetch Python 3.11 itself if the machine lacks it.
- **Models:** prints `Will download: …` with approximate sizes, then runs
  `ollama pull` for each missing model. It never stops or restarts Ollama.

It exits 1 when a required check fails and 0 otherwise; a port that is already
in use is a warning, not a failure. A second run changes nothing and ends with
`Nothing changed`. The last line is always the command to run next
(`make compose-up` on a ready machine). The script is `scripts/setup_local.py`:
plain `python3`, standard library only (macOS's 3.9 works), so it runs before
any dependency is installed.

### Model tiers

`make setup` reads total memory and recommends a tier. The table is data in
`scripts/model_tiers.json`; `backend/tests/test_setup_script.py` fails if this
table drifts from it. The embedding model is `nomic-embed-text` on every tier,
because the `vector(768)` column depends on it. Any tier can be overridden by
setting `LLM_MODEL` and `LLM_NUM_CTX` yourself; `GET /health` reports the
values the backend loaded (`llm_model`, `llm_num_ctx`).

| Memory | `LLM_MODEL` | `LLM_NUM_CTX` | Download | Status |
|---|---|---|---|---|
| 24 GB or more | `qwen3.5:9b` | `8192` | ~7.6 GB | measured |
| 16 GB | `qwen3:8b` | `8192` | ~5.2 GB | recommended, not yet measured |
| 8 GB | `qwen3:4b` | `4096` | ~2.5 GB | recommended, not yet measured |

Plus `nomic-embed-text` (~0.3 GB) on every tier. Sizes are approximate, from
the Ollama library listing.

- **Measured:** the 24 GB tier is the reference machine (M5 MacBook, 24 GB,
  v0.7.0, December 2026): a warm one-sentence answer takes 1.5–5 s (#155), and
  the golden sets run on this model.
- **Not yet measured:** the 16 GB and 8 GB rows are recommendations, not
  results. Before they count as measured, each needs its warm answer time and
  a pass of the fast golden-set gate plus the refusal cases; a model that
  breaks the refusal contract is dropped from the table.
- A machine within 1 GB of a tier's minimum gets that tier (Linux reports a
  little less than the installed memory). Below 8 GB, `make setup` warns and
  suggests the smallest tier.

## Environment Variables

Moved to [configuration.md](configuration.md) (#280): the settings you are
most likely to change, and how `Settings` in `backend/app/core/config.py`
reads them (field names, aliases, the minimum Ollama version).

## Run commands

```bash
# First run on a new machine (see "First run" above)
make setup

# Full local stack (Ollama still runs on the host; see "Docker Compose stack" below)
ollama serve
make compose-up   # mkdir -p workspace + docker compose ... up --build

# Tests (full suite minus the golden-set eval, which `addopts` deselects —
# DB tests auto-skip if Postgres isn't up)
cd backend && uv run pytest tests/ -v

# Fast golden-set gate: same 42 cases, same Postgres retrieval, embeddings +
# LLM stubbed deterministically. Runs by default (incl. CI), ~3 s, no Ollama.
cd backend && uv run pytest tests/eval/test_golden_set_fast.py -v

# Retrieval metrics (needs Postgres + Ollama embeddings, no chat model, seconds):
# top-1/top-5/MRR by file, chunk@1/chunk@5 by chunk, per category.
make eval-retrieval                                   # one run -> .local/retrieval-metrics.json
make eval-retrieval-compare FLAG=HYBRID_SEARCH_ENABLED # off vs on, with the diff

# Golden-set RAG answers (slow; needs Ollama + Postgres running)
# Scores the refusal contract deterministically and grounded-answer
# faithfulness with the local model as judge (thinking off, the app's
# context size), about 20–45 minutes for 42 cases on the reference machine.
# Method and recorded baseline: docs/evaluation.md.
cd backend && uv run pytest -m eval tests/eval/test_golden_set.py -v --no-cov

# Bill-extraction golden set (proactive layer, 30 synthetic emails).
# Fast gates run by default with the rest of tests/eval (~4 s, no Ollama);
# the real-model tier is one LLM call per email (~2.5 minutes on qwen3.5:9b), no Postgres needed.
# Latest recorded numbers: docs/proactive-assistant.md, "Evaluation results".
cd backend && uv run pytest tests/eval -q
cd backend && uv run pytest tests/eval/test_extraction_real.py -m eval -q

# Single file
cd backend && uv run pytest tests/test_parser.py -v

# Lint + format (CI runs both; the format check fails on drift)
cd backend && uv run ruff check .
cd backend && uv run ruff format --check .

# Optional: run the same checks (plus eslint) automatically on every commit
uvx pre-commit install

# Frontend checks (same as CI). `npm run test` runs Vitest with v8
# coverage and prints a per-file table + summary (report-only, no
# threshold yet). Tests are colocated as src/**/*.test.ts(x); they stub
# `api.*` with vi.spyOn, so no backend is needed. The last step is the
# Playwright browser suite (below). It is part of the gate for every
# frontend change: a PR into a phase branch gets no Frontend CI run, so a
# check that is not run locally is first run on the promotion PR (#246).
cd frontend && npm run lint && npm run typecheck && npm run test && npm run build && npm run test:e2e

# Single frontend test file, or watch mode while iterating
cd frontend && npx vitest run src/components/Sidebar.test.tsx
cd frontend && npx vitest

# Browser e2e (Playwright, Chromium only): ingest → ask → cited answer, the
# first-run guide, Indexed files, narrow viewports, the sidebar and its menus.
# The backend is faked in-browser with page.route (frontend/e2e/fakeBackend.ts),
# so it needs no backend, Postgres, or Ollama and runs in ~15 s on its own
# Vite port (5185). Also runs in Frontend CI. See frontend/README.md.
cd frontend && npm run test:e2e:install   # once: download Chromium
cd frontend && npm run test:e2e           # on its own, e.g. while iterating

# Backend API
cd backend && uv run uvicorn app.main:app --reload

# Frontend dev server (http://localhost:5175)
cd frontend && npm install && npm run dev

# Start Postgres + pgvector, published on 127.0.0.1:5432 for host-run
# backend/tests (the base Compose file publishes no Postgres port, #23)
docker compose -f infra/docker/docker-compose.yml -f infra/docker/docker-compose.dev.yml up postgres -d   # or: make dev-postgres

# Schema changes apply automatically: startup runs `alembic upgrade head`
# (ADR-008). After changing a model, add a migration and review it:
cd backend && uv run alembic revision --autogenerate -m "describe change"
# Wipe everything and re-migrate from scratch (destroys data):
make reset-db

# Start Ollama (if not running)
ollama serve &
```

## Docker Compose stack

The one-command path, verified end to end from a fresh clone in #204 (macOS,
Apple Silicon, Docker Desktop, host Ollama with `qwen3:14b` + `nomic-embed-text`).

```bash
ollama serve                 # on the host, never in Compose
make compose-up              # UI http://localhost:3000, API http://localhost:8000
make compose-check           # validate the Compose file + build both images, start nothing
```

What a new user needs to know:

- **No env file is needed.** The repo-root env file is optional
  (`required: false`); if it exists it supplies your settings, but the
  backend's `environment:` block wins over it for the values Compose must
  control: `DATABASE_URL` (the `postgres` service), `OLLAMA_BASE_URL`
  (`host.docker.internal`), `DOCS_FOLDER`, `ALLOWED_INGEST_ROOTS` and
  `CORS_ORIGINS`. `CORS_ORIGINS` is pinned to the :3000 origins because the
  example env file lists only the Vite dev origins, which would otherwise block
  the Compose frontend.
- **Ingest `/workspace`.** `./workspace` is bind-mounted at `/workspace` and is
  the only ingest root. In **Sources**, add a local folder with the path
  `/workspace` (or a folder under it). A host path such as
  `/Users/you/…/workspace` does not exist inside the container and gets a 403
  that names `/workspace`.
- **Data survives restarts.** Chats, sources and the index live in the
  `postgres_data` volume: `docker compose down` then `up` keeps them; only
  `down -v` deletes them. Migrations run on every start (`alembic upgrade head`),
  including the first one against an empty volume.
- **Ollama on the host.** The backend reaches it at
  `http://host.docker.internal:11434`. If Ollama is down, `/health` reports
  `"ollama": false` and the chat says to start it; if a model is not pulled,
  the chat names the `ollama pull` commands. On Linux (not yet tested by the
  project), Ollama listens on `127.0.0.1` only, which containers cannot reach:
  make it listen on the Docker bridge too (for example `OLLAMA_HOST=0.0.0.0`,
  behind a firewall).
- **The backend runs as a non-root user** (`app`, UID/GID 1000; #100). On
  macOS, Docker Desktop maps bind-mount ownership to you, so this changes
  nothing. On Linux, files it writes into `workspace/` (the Drive token) are
  owned by UID 1000, and it can only write there if `workspace/` is writable
  by that UID: true when you are the first user on the machine, otherwise
  `chmod`/`chown` the folder.
- **Streaming** (`POST /query/stream`) goes straight from the browser to the API
  on :8000, not through nginx, so nothing buffers it.

To check a stack by hand without a browser (this is what #204 ran; use your
own project name with `-p` if you also run the default stack):

```bash
curl -s localhost:8000/health
curl -s -X POST localhost:8000/sources -H 'content-type: application/json' \
  -d '{"label":"Workspace","source":{"type":"local","folder_path":"/workspace"}}'
curl -s -X POST localhost:8000/query -H 'content-type: application/json' \
  -d '{"question":"<something your documents answer>"}'
curl -sN -X POST localhost:8000/query/stream -H 'content-type: application/json' \
  -d '{"question":"<same>"}'
curl -sI localhost:3000      # CSP, nosniff, no-referrer, X-Frame-Options, …
```

CI: `.github/workflows/compose.yml` runs on any change to `infra/docker/**`, the
Dockerfiles, `.dockerignore` files, the nginx template or the lockfiles. On a
native arm64 runner it validates the Compose file, builds both images, starts
the stack and checks `/health` (database up, so migrations ran) and the
frontend's security headers. There is no Ollama in CI, so the answer path stays
a manual check.

## Project layout

Moved here from the README (#280). The file-by-file map is the project tree
in `CLAUDE.md`.

```
backend/
  app/
    api/          one route module per feature (health, ingest, wiki, watcher,
                  google_drive, gmail, query, conversations, sources, reminders)
    core/         config, async DB bootstrap, shared background-job primitives
    services/     ingestion, retrieval, rag_service, wiki_compiler, watcher,
                  + the proactive layer: gmail_auth, gmail_sync, gmail_pipeline,
                  bill_prefilter, fact_extractor, fact_validators,
                  reminder_planner, reminder_scheduler, gmail_data
    connectors/   local folder + experimental Google Drive + read-only Gmail
    models/       ORM (chunks, conversations, sources, email facts, reminders,
                  Gmail sync state) + Pydantic schemas
    migrations/   Alembic revisions, applied on startup
  tests/          1,911 backend tests, plus tests/eval/ golden and injection
                  sets (pytest -m eval)
frontend/
  src/            thin App shell + hooks/ (useChat, useHealth, …) + components/
  e2e/            Playwright browser tests against a fake backend
scripts/          setup_local.py (make setup), model_tiers.json, dev runners
infra/docker/     docker-compose.yml + ARM64 Dockerfiles
docs/             architecture, api, ingestion-pipeline, wiki-compiler,
                  connectors, development-guide, security, proactive-assistant,
                  demo-gmail-reminders, evaluation, mcp, research.md, adr/
workspace/        your notes — gitignored, never committed
```

## Related
- [Architecture](architecture.md)
- [Connectors](connectors.md)

## Local dev ports

- Frontend: `http://localhost:5175`
- Backend: `http://localhost:8000`

Vite proxies `/health`, `/ingest`, `/google-drive`, `/wiki`, `/watcher`,
`/query`, `/conversations`, and `/sources` to the backend in local dev, so
the browser can stay on one origin.
