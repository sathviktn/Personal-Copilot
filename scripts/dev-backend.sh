#!/usr/bin/env bash
set -euo pipefail

# Backend-only dev runner. Keep this in its own terminal so FastAPI,
# pytest, and database logs never interleave with Vite output.

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
COMPOSE_FILE="$ROOT_DIR/infra/docker/docker-compose.yml"
# Publishes Postgres on 127.0.0.1:5432 for the host-run backend (#23).
COMPOSE_DEV_FILE="$ROOT_DIR/infra/docker/docker-compose.dev.yml"

log() {
  printf '\n[backend:%s] %s\n' "$1" "$2"
}

require_ollama() {
  log "ollama" "checking http://127.0.0.1:11434"
  if ! curl --silent --fail --max-time 2 http://127.0.0.1:11434 >/dev/null; then
    cat <<'MESSAGE'
[backend:ollama] Ollama is not reachable.

Start it in another terminal:
  ollama serve

First-run model pulls:
  ollama pull nomic-embed-text
  ollama pull qwen3.5:9b
MESSAGE
    exit 1
  fi
  log "ollama" "reachable"
}

start_postgres() {
  log "postgres" "starting pgvector container"
  docker compose -f "$COMPOSE_FILE" -f "$COMPOSE_DEV_FILE" up postgres -d
  log "postgres" "container requested; Docker healthcheck will gate app startup"
}

run_checks() {
  cd "$ROOT_DIR/backend"
  log "deps" "syncing uv environment"
  uv sync
  log "lint" "running ruff"
  uv run ruff check .
  log "test" "running backend pytest suite"
  uv run pytest tests/ -v
}

start_backend() {
  cd "$ROOT_DIR/backend"
  log "server" "starting FastAPI at http://localhost:8000"
  uv run uvicorn app.main:app --reload
}

main() {
  require_ollama
  start_postgres
  run_checks
  start_backend
}

main "$@"
