# Development Guide
> Last Updated: 2026-05-17
> Status: Active

## Overview
How to run the Personal Copilot backend test suite, lint, and dev server on a local M5 MacBook.

## Environment Variables

`backend/app/core/config.py` defines a Pydantic `Settings` singleton. It reads `../.env` and `.env`, so the same repo-root file works whether commands are launched from the repo root or from `backend/`.

| Field | Default | Notes |
|---|---|---|
| `chunk_size` | `400` | Characters per chunk (LangChain `len` measure) |
| `chunk_overlap` | `50` | Characters of overlap between adjacent chunks |
| `ollama_base_url` | `http://localhost:11434` | Local Ollama daemon |
| `embed_model` | `nomic-embed-text` | Pulled via `ollama pull nomic-embed-text` (768-dim) |
| `llm_model` | `qwen3:14b` | Pulled via `ollama pull qwen3:14b` — use `/no_think` for fast replies |
| `postgres_dsn` | `postgresql://copilot:copilot@localhost:5432/copilot` | Docker-compose default |

Pydantic Settings is **case-insensitive** and uses `AliasChoices` for repo-friendly env names, so `EMBEDDING_MODEL`, `DATABASE_URL`, `CHUNK_SIZE`, and `CHUNK_OVERLAP` from `.env.example` bind to the internal field names.

## Run commands

```bash
# Terminal 1: local model daemon
ollama serve

# Terminal 2: backend checks, Postgres, FastAPI logs
cd backend && make dev

# Terminal 3: frontend checks and Vite logs
cd frontend && make dev

# Tests (full suite — DB tests auto-skip if Postgres isn't up)
cd backend && uv run pytest tests/ -v

# Single file
cd backend && uv run pytest tests/test_parser.py -v

# Lint
cd backend && uv run ruff check .

# Dev server (after main.py exists)
cd backend && uv run uvicorn app.main:app --reload

# Start Postgres + pgvector
docker compose -f infra/docker/docker-compose.yml up postgres -d

# Start Ollama (if not running)
ollama serve &
```

`backend && make dev` expects Ollama to already be reachable at
`http://127.0.0.1:11434`, starts Postgres through Docker Compose, runs backend
lint/tests, and then launches FastAPI. `frontend && make dev` runs frontend
install/lint/typecheck/build and then launches Vite. Keep them in separate
terminals so backend and frontend logs do not overlap. From the repo root, use
`make dev-be` and `make dev-fe` for the same split workflow.

## Related
- [Architecture](architecture.md)
- [Connectors](connectors.md)
