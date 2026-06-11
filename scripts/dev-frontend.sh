#!/usr/bin/env bash
set -euo pipefail

# Frontend-only dev runner. Run this in a separate terminal from
# dev-backend.sh so Vite logs and backend logs stay readable.

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

log() {
  printf '\n[frontend:%s] %s\n' "$1" "$2"
}

main() {
  cd "$ROOT_DIR/frontend"
  log "install" "installing npm dependencies from package-lock.json"
  npm install
  log "lint" "running eslint"
  npm run lint
  log "typecheck" "running TypeScript no-emit check"
  npm run typecheck
  log "build" "running production build as a pre-flight check"
  npm run build
  log "server" "starting Vite at http://localhost:5173"
  npm run dev
}

main "$@"
