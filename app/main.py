"""FastAPI application entry point. Run with `make run`."""

from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.dev_ask import router as dev_ask_router
from app.api.documents import router as documents_router
from app.api.health import router as health_router
from app.core.config import get_settings
from app.core.logging import configure_logging, get_logger
from app.core.middleware import RequestIDMiddleware
from app.core.queue import close_queue


@asynccontextmanager
async def lifespan(_app: FastAPI):
    yield
    await close_queue()


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(settings.log_level)
    app = FastAPI(title=settings.app_name, version="0.1.0", lifespan=lifespan)
    app.add_middleware(RequestIDMiddleware)
    app.include_router(health_router)
    app.include_router(documents_router)
    if settings.dev_ask_enabled and settings.app_env == "development":
        app.include_router(dev_ask_router)
    get_logger(__name__).info("app_created", env=settings.app_env)
    return app


app = create_app()
