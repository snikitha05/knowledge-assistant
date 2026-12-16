"""Remove a document everywhere: search index (Qdrant), database rows (with its upload history),
stored files no other document or job still uses, and cached search results.

Shared by the admin delete, "My documents" delete and the demo-account cleanup.
"""

import asyncio
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.core.models import Document, IngestionJob, JobStatus

log = get_logger(__name__)
BUSY = {JobStatus.QUEUED, JobStatus.PROCESSING}


class DocumentBusy(Exception):
    """The worker is still processing an upload of this document."""


async def stored_paths(session: AsyncSession, doc: Document) -> tuple[set[str], bool]:
    """(stored file paths of the document and its jobs, whether a job is still running)."""
    jobs = (
        (await session.execute(select(IngestionJob).where(IngestionJob.document_id == doc.id)))
        .scalars()
        .all()
    )
    paths = {p for p in [doc.storage_path, *(j.storage_path for j in jobs)] if p}
    return paths, any(j.status in BUSY for j in jobs)


async def delete_unused_files(session: AsyncSession, paths: set[str], settings: Settings) -> int:
    """Delete the stored files no document or job refers to any more (files are stored by
    their hash, so two documents can share one). Returns the number deleted."""
    if not paths:
        return 0
    still_used: set[str] = set()
    for column in (Document.storage_path, IngestionJob.storage_path):
        found = await session.execute(select(column).where(column.in_(paths)))
        still_used |= set(found.scalars())
    root = settings.upload_dir.resolve()
    removed = 0
    for rel in paths - still_used:
        path = (root / rel).resolve()
        if path.is_relative_to(root) and path.is_file():
            path.unlink()
            removed += 1
    return removed


async def clear_search_cache(settings: Settings) -> None:
    from app.retrieval.cache import RetrievalCache, make_redis

    redis = make_redis(settings)
    try:
        await RetrievalCache(redis, settings).invalidate()
    finally:
        await redis.aclose()


async def remove_document(
    session: AsyncSession, doc: Document, settings: Settings | None = None, *, store=None,
    clear_cache: bool = True,
) -> dict:  # fmt: skip
    """Delete one document everywhere. Raises DocumentBusy while it is being processed."""
    from app.retrieval.vector_store import VectorStore

    s = settings or get_settings()
    paths, busy = await stored_paths(session, doc)
    if busy:
        raise DocumentBusy(doc.filename)
    store = store or VectorStore(settings=s)
    doc_id, filename, private = doc.id, doc.filename, doc.owner_id is not None
    # Passages, row, passages again. The first pass fails cleanly (nothing changed) if the
    # search index is down. The second removes passages an indexing run still busy with this
    # document wrote meanwhile; an indexing run that finishes later finds the row gone and
    # deletes its own passages (app/retrieval/indexer.py).
    await asyncio.to_thread(store.delete_document, str(doc_id))
    await session.delete(doc)  # upload jobs go with it (ON DELETE CASCADE)
    await session.commit()
    await asyncio.to_thread(store.delete_document, str(doc_id))
    removed_files = await delete_unused_files(session, paths, s)
    if clear_cache:
        await clear_search_cache(s)
    log.info("document_removed", doc_id=str(doc_id), private=private,
             files=removed_files)  # fmt: skip
    return {"deleted": True, "id": str(doc_id), "filename": filename,
            "files_removed": removed_files}  # fmt: skip


async def remove_user_files(session: AsyncSession, owner_id: uuid.UUID,
                            settings: Settings | None = None, *, store=None) -> int:  # fmt: skip
    """Delete every private document of one user (used before deleting the account).
    Documents still being processed are deleted too (the worker then finds no job)."""
    from app.retrieval.vector_store import VectorStore

    s = settings or get_settings()
    store = store or VectorStore(settings=s)
    docs = (await session.execute(select(Document).where(Document.owner_id == owner_id))).scalars()
    count = 0
    for doc in list(docs):
        paths, _busy = await stored_paths(session, doc)
        doc_id = str(doc.id)
        await asyncio.to_thread(store.delete_document, doc_id)  # before and after the row,
        await session.delete(doc)  # as in remove_document
        await session.commit()
        await asyncio.to_thread(store.delete_document, doc_id)
        await delete_unused_files(session, paths, s)
        count += 1
    return count
