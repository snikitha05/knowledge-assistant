# Production images (Step 10). One file, three final targets:
#   docker build -f docker/Dockerfile --target api    -t knowledge-assistant-api .
#   docker build -f docker/Dockerfile --target worker -t knowledge-assistant-worker .
#   docker build -f docker/Dockerfile --target ui     -t knowledge-assistant-ui .
# (`make prod-build` builds all three through docker-compose.prod.yml.)
#
# Each image: multi-stage (packages are installed in a builder stage; uv, compilers and caches
# stay behind), runs as the non-root user `app` (uid 10001), and has a HEALTHCHECK.
# PyTorch is the CPU-only build on Linux (pyproject.toml [tool.uv.sources]).
# The development worker image (`worker/Dockerfile`, with pytest for `make test-worker`) is separate.

ARG PYTHON_IMAGE=python:3.12-slim-trixie
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.13.14

FROM ${UV_IMAGE} AS uv

# ---------- builders: one virtual environment per image ----------
FROM ${PYTHON_IMAGE} AS build-base
COPY --from=uv /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv
WORKDIR /src
COPY pyproject.toml uv.lock ./

FROM build-base AS build-core
# API and worker: the application's own packages only (no tests, chat screen or evaluation).
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-install-project --no-default-groups

FROM build-base AS build-ui
# Chat screen: Chainlit plus the few packages the `ui` group lists (no PyTorch, no Docling).
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-install-project --only-group ui

# ---------- shared runtime base ----------
FROM ${PYTHON_IMAGE} AS runtime
# Security updates for the operating-system packages of the base image (`make security`).
# SECURITY_UPDATES (the build date, set by `make prod-build`) makes Docker run this step again on
# a new day instead of reusing a cached layer with old packages (found 2026-12-17: a rebuild
# kept passwd 4.17.4 although Debian had the fix for CVE-2026-150246).
ARG SECURITY_UPDATES=unset
RUN echo "security updates: ${SECURITY_UPDATES}" && apt-get update && apt-get upgrade -y --no-install-recommends && rm -rf /var/lib/apt/lists/*
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HF_HOME=/models/hf \
    XDG_CACHE_HOME=/models/cache
RUN groupadd --gid 10001 app \
 && useradd --uid 10001 --gid app --no-create-home --home-dir /app --shell /usr/sbin/nologin app \
 && mkdir -p /app/data/uploads /models \
 && chown -R app:app /app /models
WORKDIR /app

# ---------- API ----------
FROM runtime AS api
# postgresql-client: `pg_dump` / `pg_restore` for the nightly backup service, which uses this
# image (same major version as the database: 17, from the PostgreSQL project's own apt repo).
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl gnupg \
 && install -d /usr/share/postgresql-common/pgdg \
 && curl -fsSL https://www.postgresql.org/media/keys/ACCC4CF8.asc \
      | gpg --dearmor -o /usr/share/postgresql-common/pgdg/apt.postgresql.org.gpg \
 && echo "deb [signed-by=/usr/share/postgresql-common/pgdg/apt.postgresql.org.gpg] https://apt.postgresql.org/pub/repos/apt trixie-pgdg main" \
      > /etc/apt/sources.list.d/pgdg.list \
 && apt-get update \
 && apt-get install -y --no-install-recommends postgresql-client-17 \
 && apt-get purge -y gnupg curl && apt-get autoremove -y \
 && rm -rf /var/lib/apt/lists/* \
 && mkdir -p /backups && chown app:app /backups
COPY --from=build-core /opt/venv /opt/venv
COPY --chown=app:app alembic.ini ./
COPY --chown=app:app alembic ./alembic
COPY --chown=app:app app ./app
COPY --chown=app:app prompts ./prompts
COPY --chown=app:app scripts ./scripts
USER app
EXPOSE 8000
# /health answers as soon as the process is up; the guardrail models load in the background.
HEALTHCHECK --interval=30s --timeout=5s --start-period=120s --retries=3 \
  CMD ["python", "-m", "app.healthcheck", "api"]
CMD ["python", "-m", "app.serve", "api"]

# ---------- ingestion worker ----------
FROM runtime AS worker
RUN apt-get update \
 && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng libgl1 libglib2.0-0 \
 && rm -rf /var/lib/apt/lists/*
COPY --from=build-core /opt/venv /opt/venv
ENV OMP_NUM_THREADS=4
COPY --chown=app:app alembic.ini ./
COPY --chown=app:app alembic ./alembic
COPY --chown=app:app app ./app
COPY --chown=app:app worker ./worker
USER app
HEALTHCHECK --interval=30s --timeout=10s --start-period=600s --retries=3 \
  CMD ["arq", "--check", "worker.main.WorkerSettings"]
CMD ["arq", "worker.main.WorkerSettings"]

# ---------- chat screen (Chainlit) ----------
FROM runtime AS ui
COPY --from=build-ui /opt/venv /opt/venv
COPY --chown=app:app app/__init__.py ./app/__init__.py
COPY --chown=app:app app/core ./app/core
COPY --chown=app:app app/guardrails/__init__.py app/guardrails/log_masking.py app/guardrails/pii.py ./app/guardrails/
COPY --chown=app:app app/observability/__init__.py app/observability/otel.py ./app/observability/
COPY --chown=app:app app/serve.py app/healthcheck.py ./app/
COPY --chown=app:app ui ./ui
COPY --chown=app:app public ./public
COPY --chown=app:app .chainlit ./.chainlit
COPY --chown=app:app chainlit.md ./
USER app
EXPOSE 8001
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
  CMD ["python", "-m", "app.healthcheck", "ui"]
CMD ["python", "-m", "app.serve", "ui"]
