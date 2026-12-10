"""FastAPI application entry point. Run with `make run`."""

from fastapi import FastAPI

from app.api.health import router as health_router
from app.core.config import get_settings
from app.core.logging import configure_logging, get_logger
from app.core.middleware import RequestIDMiddleware


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(settings.log_level)
    app = FastAPI(title=settings.app_name, version="0.1.0")
    app.add_middleware(RequestIDMiddleware)
    app.include_router(health_router)
    get_logger(__name__).info("app_created", env=settings.app_env)
    return app


app = create_app()
