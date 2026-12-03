# Development Guide
> Last Updated: 2026-06-09
> Status: Active

## Overview
How to run the Personal Copilot test suite, lint checks, dev server, and Phase 2 Docker stack on a local M5 MacBook.

## Environment Variables

`backend/app/core/config.py` defines a Pydantic `Settings` singleton. It reads `../.env` and `.env`, so the same repo-root file works whether commands are launched from the repo root or from `backend/`.

| Field | Default | Notes |
|---|---|---|
| `chunk_size` | `400` | Characters per chunk (LangChain `len` measure) |
| `chunk_overlap` | `50` | Characters of overlap between adjacent chunks |
| `ollama_base_url` | `http://localhost:11434` | Local Ollama daemon — **minimum version 0.23** (tested; check with `ollama --version` or `ollama_version` in `GET /health`) |
| `embed_model` | `nomic-embed-text` | Pulled via `ollama pull nomic-embed-text` (768-dim) |
| `llm_model` | `qwen3:14b` | Pulled via `ollama pull qwen3:14b`. A reasoning model: every call site passes `reasoning=False` (Ollama's `think` parameter) so it answers directly; the `/no_think` prompt marker alone is ignored by current Ollama and costs ~20 s per answer (#155) |
| `postgres_dsn` | `postgresql://copilot:copilot@localhost:5432/copilot` | Docker-compose default |
| `hybrid_search_enabled` | `true` | Fuse pgvector + Postgres full-text rankings with RRF |
| `rrf_k` | `60` | RRF constant (Cormack et al., SIGIR 2009) |
| `hyde_enabled` | `false` | Embed an LLM-written hypothetical answer instead of the question |

Pydantic Settings is **case-insensitive** and uses `AliasChoices` for repo-friendly env names, so `EMBEDDING_MODEL`, `DATABASE_URL`, `CHUNK_SIZE`, and `CHUNK_OVERLAP` from `.env.example` bind to the internal field names.

## Run commands

```bash
# Full local stack (Ollama still runs on the host)
ollama serve
docker compose -f infra/docker/docker-compose.yml up --build

# Tests (full suite minus the golden-set eval, which `addopts` deselects —
# DB tests auto-skip if Postgres isn't up)
cd backend && uv run pytest tests/ -v

# Fast golden-set gate: same cases, same Postgres retrieval, embeddings +
# LLM stubbed deterministically. Runs by default (incl. CI), ~10 s, no Ollama.
cd backend && uv run pytest tests/eval/test_golden_set_fast.py -v

# Golden-set RAG evaluation (slow; needs Ollama + Postgres running)
# Scores the refusal contract deterministically and grounded-answer
# faithfulness with a local Ollama judge via DeepEval. Each grounded
# case makes 3 qwen3:14b calls (answer + 2 judge extractions), so the
# full 9-case suite typically takes 20-45+ minutes on a MacBook — the
# per-attempt timeout is generously set to 600s for this reason; this
# is a real hardware-speed cost of local-only judging, not a bug.
cd backend && uv run pytest -m eval -v

# Bill-extraction golden set (proactive layer, 30 synthetic emails).
# Fast gates run by default with the rest of tests/eval (~4 s, no Ollama);
# the real qwen3:14b tier is one LLM call per email, ~5 minutes, no Postgres needed.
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
# `api.*` with vi.spyOn, so no backend is needed.
cd frontend && npm run lint && npm run typecheck && npm run test && npm run build

# Single frontend test file, or watch mode while iterating
cd frontend && npx vitest run src/components/Sidebar.test.tsx
cd frontend && npx vitest

# Browser e2e smoke (Playwright, Chromium only): ingest → ask → cited answer.
# The backend is faked in-browser with page.route (frontend/e2e/fakeBackend.ts),
# so it needs no backend, Postgres, or Ollama and runs in ~10 s on its own
# Vite port (5185). Also runs in Frontend CI. See frontend/README.md.
cd frontend && npm run test:e2e:install   # once: download Chromium
cd frontend && npm run test:e2e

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

## Related
- [Architecture](architecture.md)
- [Connectors](connectors.md)

## Local dev ports

- Frontend: `http://localhost:5175`
- Backend: `http://localhost:8000`

Vite proxies `/health`, `/ingest`, `/google-drive`, `/wiki`, `/watcher`,
`/query`, `/conversations`, and `/sources` to the backend in local dev, so
the browser can stay on one origin.
