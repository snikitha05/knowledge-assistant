"""Background task in the API: every `metrics_poll_seconds`, read how the ingestion is doing.

The worker runs in Docker and is not scraped itself; instead the API reads
- the length of the arq upload queue in Redis (`ka_ingestion_queue_length`), and
- the number of documents and ingestion jobs in each status from Postgres (`ka_documents`,
  `ka_ingestion_jobs`, which include `failed`).
A failed read is counted (`ka_ingestion_poll_errors_total`) and never stops the API.
"""

import asyncio
import contextlib
import time

from sqlalchemy import func, select

from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.core.models import DocStatus, Document, IngestionJob, JobStatus
from app.observability import metrics

log = get_logger(__name__)

DOC_STATUSES = [v for k, v in vars(DocStatus).items() if k.isupper()]
JOB_STATUSES = [v for k, v in vars(JobStatus).items() if k.isupper()]


async def counts_by_status(session, model) -> dict[str, int]:
    rows = await session.execute(select(model.status, func.count()).group_by(model.status))
    return {status: n for status, n in rows.all()}


async def poll_once(queue_length, sessionmaker) -> None:
    """queue_length: async () -> int; sessionmaker: async_sessionmaker."""
    length = await queue_length()
    async with sessionmaker() as session:
        docs = await counts_by_status(session, Document)
        jobs = await counts_by_status(session, IngestionJob)
    metrics.INGEST_QUEUE.set(length)
    for status in {*DOC_STATUSES, *docs}:
        metrics.DOCUMENTS.labels(status).set(docs.get(status, 0))
    for status in {*JOB_STATUSES, *jobs}:
        metrics.INGEST_JOBS.labels(status).set(jobs.get(status, 0))
    metrics.INGEST_LAST_POLL.set(time.time())


async def arq_queue_length() -> int:
    from app.core.queue import get_queue

    pool = await get_queue()
    return int(await pool.zcard(get_settings().ingest_queue_name))


async def run_forever(settings: Settings | None = None, queue_length=None, sessionmaker=None):
    from app.core.db import get_sessionmaker

    s = settings or get_settings()
    queue_length = queue_length or arq_queue_length
    while True:
        try:
            await poll_once(queue_length, sessionmaker or get_sessionmaker())
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            metrics.INGEST_POLL_ERRORS.inc()
            log.warning("ingestion_poll_failed", error=f"{type(exc).__name__}: {exc}")
        await asyncio.sleep(s.metrics_poll_seconds)


def start(settings: Settings | None = None) -> asyncio.Task | None:
    s = settings or get_settings()
    if not (s.metrics_enabled and s.metrics_poll_enabled):
        return None
    return asyncio.create_task(run_forever(s))


async def stop(task: asyncio.Task | None) -> None:
    if task is not None and not task.done():
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await task
