.PHONY: setup setup-check lint test test-backend reset-db dev dev-be dev-fe dev-postgres dev-ollama compose-up compose-check

# First run on a new machine (#205): checks Docker, uv, Node, Ollama, models,
# memory (recommends a model tier, #206) and ports; creates the env file from
# the example only if none exists; runs uv sync + npm ci; pulls missing models
# after saying what it will download. Safe to rerun. Plain python3, stdlib only.
setup:
	python3 scripts/setup_local.py

# Same checks, but downloads, installs and writes nothing.
setup-check:
	python3 scripts/setup_local.py --check

lint:
	cd backend && uv run ruff check .

test:
	cd backend && uv run pytest tests/ -v

test-backend:
	cd backend && uv run pytest tests/ -v

reset-db:
	cd backend && uv run python -m app.core.reset_db

dev:
	@echo "Run backend and frontend in separate terminals so logs stay readable:"
	@echo "  make dev-be"
	@echo "  make dev-fe"

dev-be:
	./scripts/dev-backend.sh

dev-fe:
	./scripts/dev-frontend.sh

dev-postgres:
	docker compose -f infra/docker/docker-compose.yml -f infra/docker/docker-compose.dev.yml up postgres -d

dev-ollama:
	ollama serve &

# Create workspace/ first: Docker Engine on Linux would create a missing bind
# source owned by root, and you could not drop files into it (#204).
compose-up:
	mkdir -p workspace
	docker compose -f infra/docker/docker-compose.yml up --build

# Same check as .github/workflows/compose.yml, minus the smoke test: validate
# the Compose file and build both images. Its own project name, so it never
# retags the images of a stack you run with `make compose-up` (#204).
compose-check:
	docker compose -p personal-copilot-check -f infra/docker/docker-compose.yml config --quiet
	docker compose -p personal-copilot-check -f infra/docker/docker-compose.yml build
