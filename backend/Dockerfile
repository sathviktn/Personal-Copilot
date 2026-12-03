FROM --platform=linux/arm64 python:3.15-slim

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
# Run straight from the venv `uv sync` builds below. `uv run` would re-sync the
# default groups (incl. dev) on every container start (#11).
ENV PATH="/app/.venv/bin:$PATH"

WORKDIR /app

# Exact uv version for reproducible builds; Dependabot (docker ecosystem) bumps it.
COPY --from=ghcr.io/astral-sh/uv:0.13.12 /uv /uvx /bin/
COPY pyproject.toml uv.lock ./

RUN uv sync --frozen --no-dev

COPY app ./app

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
