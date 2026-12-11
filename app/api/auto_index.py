"""After an upload, wait for the worker to finish the job, then index the document here.

Embedding (bge-m3) runs on the Mac, inside the API process, not in the 2 GB worker; doing it
here makes an uploaded file answerable within seconds without anyone running `make index`.
Running the same indexer as `make index` keeps it safe to repeat (unchanged documents are
skipped, duplicates and failures are swept out of the search index, the cache is cleared).
"""

import asyncio
import time
import uuid

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.core.models import IngestionJob, JobStatus

log = get_logger(__name__)

FINISHED = {JobStatus.DONE, JobStatus.FAILED, JobStatus.DUPLICATE, JobStatus.SKIPPED_UNCHANGED}
_tasks: set[asyncio.Task] = set()  # keep a reference so running tasks are not garbage-collected
_index_lock = asyncio.Lock()  # one indexing run at a time


async def wait_for_job(
    sm: async_sessionmaker[AsyncSession], job_id: uuid.UUID, settings: Settings
) -> str | None:
    deadline = time.monotonic() + settings.auto_index_timeout_seconds
    while time.monotonic() < deadline:
        async with sm() as session:
            job = await session.get(IngestionJob, job_id)
            if job is None:
                return None
            if job.status in FINISHED:
                return job.status
        await asyncio.sleep(settings.auto_index_poll_seconds)
    return None


async def run_index(sm: async_sessionmaker[AsyncSession], doc_ids: set[uuid.UUID],
                    settings: Settings) -> list:  # fmt: skip
    """Index these documents (and sweep removed ones) with the real models. Clears the cache."""
    from app.retrieval.cache import RetrievalCache, make_redis
    from app.retrieval.embedder import get_embedder
    from app.retrieval.indexer import index_documents
    from app.retrieval.vector_store import VectorStore

    redis = make_redis(settings)
    try:
        async with _index_lock:
            return await index_documents(
                sm, get_embedder(), VectorStore(settings=settings), settings, only=doc_ids,
                cache=RetrievalCache(redis, settings),
            )  # fmt: skip
    finally:
        await redis.aclose()


async def index_after_job(sm: async_sessionmaker[AsyncSession], job_id: uuid.UUID,
                          doc_id: uuid.UUID, settings: Settings | None = None) -> None:  # fmt: skip
    s = settings or get_settings()
    try:
        status = await wait_for_job(sm, job_id, s)
        if status is None:
            log.warning("auto_index_gave_up", job_id=str(job_id))
            return
        results = await run_index(sm, {doc_id}, s)
        changed = [(r.filename, r.status, r.chunks) for r in results if r.status != "unchanged"]
        log.info("auto_index_done", job_id=str(job_id), job_status=status, changed=changed)
    except Exception:
        log.exception("auto_index_failed", job_id=str(job_id))


def schedule_index(sm, job_id: uuid.UUID, doc_id: uuid.UUID, settings: Settings) -> None:
    if not settings.auto_index_after_upload:
        return
    task = asyncio.create_task(index_after_job(sm, job_id, doc_id, settings))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


async def cancel_pending() -> None:
    for task in list(_tasks):
        task.cancel()
    await asyncio.gather(*_tasks, return_exceptions=True)
