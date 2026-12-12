.PHONY: setup setup-check lint test eval-retrieval eval-retrieval-compare experiment experiments-table reset-db dev dev-be dev-fe dev-postgres dev-ollama compose-up compose-check mcp-server demo-media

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

# Retrieval metrics on the golden set (#168): real Ollama embeddings, no chat
# model, a few seconds. Prints the table, writes .local/retrieval-metrics.json.
eval-retrieval:
	mkdir -p .local
	cd backend && RETRIEVAL_METRICS_JSON=../.local/retrieval-metrics.json \
		uv run pytest -m eval tests/eval/test_retrieval_metrics.py -q -s --no-cov

# The same metrics with a boolean setting off, then on, and the per-category
# change (#169, #170). Example: make eval-retrieval-compare FLAG=HYBRID_SEARCH_ENABLED
# CONTEXTUAL_RETRIEVAL_ENABLED's "on" run also loads the chat model (it applies
# at ingest), so that run takes minutes rather than seconds.
eval-retrieval-compare:
	@test -n "$(FLAG)" || { echo "usage: make eval-retrieval-compare FLAG=SETTING_NAME"; exit 2; }
	mkdir -p .local
	cd backend && $(FLAG)=false RETRIEVAL_METRICS_JSON=../.local/retrieval-$(FLAG)-off.json \
		uv run pytest -m eval tests/eval/test_retrieval_metrics.py -q -s --no-cov
	cd backend && $(FLAG)=true RETRIEVAL_METRICS_JSON=../.local/retrieval-$(FLAG)-on.json \
		uv run pytest -m eval tests/eval/test_retrieval_metrics.py -q -s --no-cov
	cd backend && uv run python -m tests.eval.retrieval_metrics diff \
		../.local/retrieval-$(FLAG)-off.json ../.local/retrieval-$(FLAG)-on.json

# One named configuration end to end on the 42 golden questions (#290;
# docs/evaluation.md, "Experiments"): clean test database, real uvicorn,
# POST /query/stream, constant judge. Writes docs/experiments/runs/ and
# rebuilds the table. Tens of minutes with the judge; needs the models pulled.
# Example: make experiment CONFIG=baseline MODES=fast JUDGE=off
experiment:
	@test -n "$(CONFIG)" || { echo "usage: make experiment CONFIG=<name> [MODES=fast,medium] [JUDGE=off] [QUIET_LOAD=4] [QUIET_WAIT=900]"; exit 2; }
	cd backend && uv run python -m tests.eval.experiment $(CONFIG) --modes "$(MODES)" --judge $(or $(JUDGE),on) $(if $(QUIET_LOAD),--quiet-load $(QUIET_LOAD)) $(if $(QUIET_WAIT),--quiet-wait $(QUIET_WAIT))

# Rebuild the generated "Experiments" table in docs/evaluation.md from the
# result files (a fast test fails while it is stale).
experiments-table:
	cd backend && uv run python -m tests.eval.experiment_table

reset-db:
	cd backend && uv run python -m app.core.reset_db

# Read-only MCP server over stdio (#172; docs/mcp.md). Exits with status 2
# unless MCP_SERVER_ENABLED=true. The recipe is silent (@) because stdout is
# the MCP protocol channel; MCP clients should run the uv command directly.
mcp-server:
	@uv run --directory backend python -m app.mcp_server

# Front-page clips and stills (#279; docs/demo-media.md): a throwaway stack
# (own Postgres container, backend and Vite ports), the real local model, the
# sample documents. Writes docs/media/. Minutes, not seconds; never in CI.
# Ports, names and the work folder take DEMO_* overrides.
demo-media:
	cd backend && uv run python ../scripts/demo_media.py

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
