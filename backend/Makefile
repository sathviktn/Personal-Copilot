.PHONY: dev lint test

dev:
	../scripts/dev-backend.sh

lint:
	uv run ruff check .

test:
	uv run pytest tests/ -v
