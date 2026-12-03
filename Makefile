.PHONY: lint test test-backend reset-db dev dev-be dev-fe dev-postgres dev-ollama compose-up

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

compose-up:
	docker compose -f infra/docker/docker-compose.yml up --build
