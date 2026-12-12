# Ingestion worker for local development. Tesseract OCR is installed here, so the Mac
# needs nothing extra. (Hardened production images come in Step 10.)
FROM python:3.12-slim-bookworm

RUN apt-get update \
 && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng libgl1 libglib2.0-0 \
 && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.13.14 /uv /uvx /bin/

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_CACHE_DIR=/root/.cache/uv \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH=/opt/venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    OMP_NUM_THREADS=4

WORKDIR /app
COPY pyproject.toml uv.lock ./
# Dev packages (pytest) are included so the OCR tests can run in this image (`make test-worker`).
# The Chainlit chat screen (`ui` group) runs on the Mac, not here.
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-install-project --no-group ui --no-group eval

# Model downloads (Docling layout/table models) go to the worker_models volume.
ENV HF_HOME=/models/hf XDG_CACHE_HOME=/models/cache
RUN useradd --create-home --uid 1000 app && mkdir -p /models /app/data/uploads \
 && chown -R app:app /models /app/data
COPY alembic.ini ./
COPY alembic ./alembic
COPY app ./app
COPY worker ./worker
USER app

HEALTHCHECK --interval=30s --timeout=10s --start-period=600s --retries=3 \
  CMD ["arq", "--check", "worker.main.WorkerSettings"]
CMD ["sh", "-c", "alembic upgrade head && exec arq worker.main.WorkerSettings"]
