"""Background ingestion worker (arq on Redis). Run with `make worker` (inside Docker)."""

import asyncio

from arq.connections import RedisSettings

from app.core.config import get_settings
from app.core.db import make_engine, make_sessionmaker
from app.core.logging import configure_logging, get_logger
from app.ingestion.service import process_job

settings = get_settings()
log = get_logger("worker")


async def startup(ctx: dict) -> None:
    configure_logging(settings.log_level)
    ctx["engine"] = make_engine(settings)
    ctx["sessionmaker"] = make_sessionmaker(ctx["engine"])
    if settings.worker_warmup:
        from app.ingestion.parsers.docling_parser import warm_up

        log.info("worker_warming_up")
        await asyncio.to_thread(warm_up, settings)
    log.info("worker_ready", queue=settings.ingest_queue_name, max_jobs=settings.worker_max_jobs)


async def shutdown(ctx: dict) -> None:
    await ctx["engine"].dispose()


async def ingest_document(ctx: dict, job_id: str) -> str:
    return await process_job(ctx["sessionmaker"], job_id, settings)


class WorkerSettings:
    functions = [ingest_document]
    on_startup = startup
    on_shutdown = shutdown
    redis_settings = RedisSettings.from_dsn(settings.redis_url)
    queue_name = settings.ingest_queue_name
    max_jobs = settings.worker_max_jobs
    job_timeout = settings.worker_job_timeout_seconds
    max_tries = settings.worker_max_tries
    health_check_key = f"{settings.ingest_queue_name}:health-check"
