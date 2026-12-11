"""FastAPI application entry point. Run with `make run`. Interactive docs: /docs."""

from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.auto_index import cancel_pending
from app.api.health import router as health_router
from app.api.v1 import router as v1_router
from app.core.config import get_settings
from app.core.db import close_db
from app.core.logging import configure_logging, get_logger
from app.core.middleware import RequestIDMiddleware
from app.core.queue import close_queue

DESCRIPTION = """
Answers questions **only** from the company's documents, citing every fact as `[S1]`, `[S2]`…

**How to try it here:** click **Authorize** (top right), enter a username and password, then
use any endpoint. Every `/api/v1` endpoint needs a login, except `POST /api/v1/auth/login`.
"""


@asynccontextmanager
async def lifespan(_app: FastAPI):
    yield
    await cancel_pending()
    await close_queue()
    await close_db()


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(settings.log_level)
    app = FastAPI(title=settings.app_name, version="0.1.0", description=DESCRIPTION,
                  lifespan=lifespan)  # fmt: skip
    app.add_middleware(RequestIDMiddleware)
    app.include_router(health_router)
    app.include_router(v1_router, prefix=settings.api_prefix)
    get_logger(__name__).info("app_created", env=settings.app_env)
    return app


app = create_app()
