# syntax=docker/dockerfile:1
#
# Two stages: uv resolves the workspace and installs into /app/.venv, then the runtime image
# copies that venv and the source. No compiler, no build cache, no uv in the final image.
#
#   docker build -f docker/Dockerfile -t home-buddy/finance-bot .

# --- build -------------------------------------------------------------------
FROM python:3.14-slim AS build

COPY --from=ghcr.io/astral-sh/uv:0.8.17 /uv /usr/local/bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=0 \
    UV_PROJECT_ENVIRONMENT=/app/.venv

WORKDIR /app

# Dependency layers first: manifests and the lockfile only, so source edits do not reinstall.
COPY pyproject.toml uv.lock .python-version ./
COPY apps/finance-bot/pyproject.toml apps/finance-bot/pyproject.toml
COPY packages/hb-core/pyproject.toml packages/hb-core/pyproject.toml
COPY packages/hb-db/pyproject.toml packages/hb-db/pyproject.toml
COPY packages/hb-ai/pyproject.toml packages/hb-ai/pyproject.toml
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-project --all-packages

COPY . .
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --all-packages

# --- runtime -----------------------------------------------------------------
FROM python:3.14-slim AS runtime

RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid app --create-home app

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH="/app/.venv/bin:$PATH" \
    HEALTH_PORT=8080

WORKDIR /app
COPY --from=build --chown=app:app /app /app

USER app
EXPOSE 8080

# Long polling: no inbound ports are published. This only answers on loopback.
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request as u; u.urlopen('http://127.0.0.1:8080/healthz', timeout=4)"

CMD ["finance-bot"]
