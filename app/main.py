"""FastAPI application entry point. Run with `make run`. Interactive docs: /docs."""

import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI, Response
from slowapi.errors import RateLimitExceeded

from app.api import demo_cleanup
from app.api.auto_index import cancel_pending
from app.api.health import router as health_router
from app.api.v1 import router as v1_router
from app.core.config import get_settings
from app.core.db import close_db
from app.core.logging import configure_logging, get_logger
from app.core.middleware import RequestIDMiddleware
from app.core.queue import close_queue
from app.guardrails.rate_limit import limiter, rate_limited
from app.observability import ingestion_poller, metrics, otel

DESCRIPTION = """
Answers questions **only** from the company's documents, citing every fact as `[S1]`, `[S2]`…

**How to try it here:** click **Authorize** (top right), enter a username and password, then
use any endpoint. Every `/api/v1` endpoint needs a login, except `POST /api/v1/auth/login` and
sign-up (`/api/v1/auth/signup`, needs the invite code).

**My documents:** `POST /api/v1/my/documents` adds one of your own files. Only you can see or
search it; answers mark it as your own document.
"""


def warm_up_guardrails() -> None:
    """Load the guardrail models (and check the messages file) so the first question is fast."""
    from app.guardrails.input_guard import get_input_guard

    guard = get_input_guard()
    guard.injection.classifier.load()
    guard.toxicity.classifier.load()


def flush_traces() -> None:
    from app.observability.tracing import get_tracer

    if get_tracer.cache_info().currsize:  # only if a tracer was ever made
        get_tracer().flush()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    log = get_logger(__name__)
    task = None
    if get_settings().guard_warmup:

        async def warm():
            try:
                await asyncio.to_thread(warm_up_guardrails)
                log.info("guardrails_ready")
            except Exception as exc:  # the first question will try again
                log.error("guardrails_warmup_failed", error=str(exc))

        task = asyncio.create_task(warm())
    poller = ingestion_poller.start()  # queue length + document/job counts for /metrics
    cleanup = demo_cleanup.start()  # expired demo accounts and their files (Step 9b)
    yield
    await demo_cleanup.stop(cleanup)
    await ingestion_poller.stop(poller)
    flush_traces()
    if task is not None and not task.done():
        task.cancel()
    await cancel_pending()
    await close_queue()
    await close_db()


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(settings.log_level)
    app = FastAPI(title=settings.app_name, version="0.1.0", description=DESCRIPTION,
                  lifespan=lifespan)  # fmt: skip
    app.state.limiter = limiter
    app.add_exception_handler(RateLimitExceeded, rate_limited)
    app.add_middleware(RequestIDMiddleware)
    app.include_router(health_router)
    if settings.metrics_enabled:
        metrics.init_series()

        @app.get(settings.metrics_path, include_in_schema=False)
        async def prometheus_metrics() -> Response:
            """Prometheus metrics (no login, like /health; the port is bound to 127.0.0.1)."""
            body, content_type = metrics.render()
            return Response(body, media_type=content_type)

    otel.instrument(app, settings)
    app.include_router(v1_router, prefix=settings.api_prefix)
    get_logger(__name__).info("app_created", env=settings.app_env)
    return app


app = create_app()
