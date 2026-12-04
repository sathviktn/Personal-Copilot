FROM --platform=linux/arm64 python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
# Run straight from the venv `uv sync` builds below. `uv run` would re-sync the
# default groups (incl. dev) on every container start (#11).
ENV PATH="/app/.venv/bin:$PATH"

WORKDIR /app

# Unprivileged runtime user (#100, docs/security.md S3). UID/GID 1000 is the
# first user on most Linux hosts, so files the server writes into the
# workspace bind mount (e.g. the Google Drive token) belong to that host user;
# Docker Desktop on macOS maps bind-mount ownership to you whatever the UID.
# The home directory gives libraries a writable ~/.cache.
RUN groupadd --gid 1000 app \
    && useradd --uid 1000 --gid 1000 --create-home --shell /usr/sbin/nologin app

# Exact uv version for reproducible builds; Dependabot (docker ecosystem) bumps it.
COPY --from=ghcr.io/astral-sh/uv:0.13.12 /uv /uvx /bin/
COPY pyproject.toml uv.lock ./

RUN uv sync --frozen --no-dev

COPY app ./app

# Everything above ran as root and stays root-owned (read-only to the server);
# from here on the process can write only /tmp (upload staging), its home and
# the mounted /workspace.
USER app

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
