.PHONY: lint test test-backend reset-db dev-postgres dev-ollama compose-up

lint:
	cd backend && uv run ruff check .

test:
	cd backend && uv run pytest tests/ -v

test-backend:
	cd backend && uv run pytest tests/ -v

reset-db:
	cd backend && uv run python -m app.core.reset_db

dev-postgres:
	docker compose -f infra/docker/docker-compose.yml up postgres -d

dev-ollama:
	ollama serve &

compose-up:
	docker compose -f infra/docker/docker-compose.yml up --build
