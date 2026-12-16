"""Index parsed documents into Qdrant: chunk → embed → store. Safe to run any number of times.

A document is (re)indexed when it is `done` and its search index is out of date
(`indexed_version != version`, e.g. a new version or changed access), or when `force=True`.
Documents that are no longer `done` (duplicates, failures, deleted rows) lose their chunks.

A document deleted *while* it is being indexed (an admin removes a file seconds after uploading
it) must not come back: removal deletes the database row first, then the passages
(app/api/removal.py); if the row is gone when the indexer records its work, the indexer deletes
the passages it has just written.
"""

import asyncio
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm.exc import StaleDataError

from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.core.models import DocStatus, Document
from app.ingestion.chunker import Chunk, chunk_document
from app.ingestion.types import ParsedDocument
from app.retrieval.vector_store import ChunkPoint, VectorStore, point_id

log = get_logger(__name__)


class IndexStatus:
    INDEXED = "indexed"
    UNCHANGED = "unchanged"
    REMOVED = "removed"
    FAILED = "failed"


@dataclass
class IndexResult:
    filename: str
    department: str
    allowed_roles: list[str]
    status: str
    chunks: int = 0
    tables: int = 0
    note: str = ""


def chunk_payload(doc: Document, chunk: Chunk) -> dict:
    """The metadata stored with every chunk (also what search results show)."""
    return {
        "doc_id": str(doc.id),
        "chunk_id": point_id(str(doc.id), doc.version, chunk.chunk_index),
        "chunk_index": chunk.chunk_index,
        "doc_version": doc.version,
        "source": doc.filename,
        "source_url": doc.source_url,
        "title": doc.title,
        "file_type": doc.file_type,
        "department": doc.department,
        "allowed_roles": sorted(doc.allowed_roles),
        # Set only for a user's private file (Step 9b): then only that user can find it.
        "owner_id": str(doc.owner_id) if doc.owner_id else None,
        "section": chunk.section,
        "heading_path": chunk.heading_path,
        "heading_text": chunk.heading_text,
        "page": chunk.page,
        "pages": chunk.pages,
        "kind": chunk.kind,
        "table_rows": chunk.table_rows,
        "token_count": chunk.token_count,
        "text": chunk.text,
    }


def build_points(doc: Document, chunks: list[Chunk], embeddings) -> list[ChunkPoint]:
    return [
        ChunkPoint(id=point_id(str(doc.id), doc.version, c.chunk_index), embedding=e,
                   payload=chunk_payload(doc, c))
        for c, e in zip(chunks, embeddings, strict=True)
    ]  # fmt: skip


def _result(doc: Document, status: str, **kw) -> IndexResult:
    return IndexResult(doc.filename, doc.department, sorted(doc.allowed_roles), status, **kw)


async def index_document(doc: Document, embedder, store: VectorStore, settings: Settings) -> int:
    """Chunk, embed and store one document. Returns the number of chunks."""
    parsed = ParsedDocument.model_validate(doc.parsed)
    if doc.storage_path and parsed.replace_storage_title(doc.storage_path, doc.filename):
        doc.title = parsed.title  # documents ingested before this fix
    chunks = chunk_document(parsed, embedder.count_tokens, settings)
    embeddings = await asyncio.to_thread(embedder.embed, [c.embed_text for c in chunks])
    points = build_points(doc, chunks, embeddings)
    await asyncio.to_thread(store.replace_document, str(doc.id), points)
    return len(chunks)


async def _commit_or_gone(session: AsyncSession, store: VectorStore, doc: Document,
                          keep: set[str], results: list[IndexResult]) -> bool:  # fmt: skip
    """Commit this document's index state. False when its row was deleted meanwhile: then
    the passages just written for it are deleted again, so a removed document stays removed."""
    doc_id, gone = str(doc.id), _result(doc, IndexStatus.REMOVED, note="deleted while indexing")
    try:
        await session.commit()
        return True
    except StaleDataError:
        await session.rollback()
    await asyncio.to_thread(store.delete_document, doc_id)
    keep.discard(doc_id)
    results.append(gone)
    log.info("index_document_deleted_meanwhile", doc_id=doc_id)
    return False


async def index_documents(
    sessionmaker: async_sessionmaker[AsyncSession],
    embedder,
    store: VectorStore,
    settings: Settings | None = None,
    force: bool = False,
    only: set[uuid.UUID] | None = None,
    cache=None,
) -> list[IndexResult]:
    """Index what changed. If anything was added, replaced or removed, `cache` (a
    RetrievalCache) is cleared so no one gets results from the old documents."""
    s = settings or get_settings()
    await asyncio.to_thread(store.ensure_collection)
    results: list[IndexResult] = []
    async with sessionmaker() as session:
        by_name = select(Document.id).order_by(Document.filename)
        ids = (await session.execute(by_name)).scalars().all()
        keep: set[str] = set()
        for doc_id in ids:
            # Loaded one at a time: after a rollback (a document deleted meanwhile) the rest of
            # the run reloads cleanly instead of touching expired objects.
            doc = await session.get(Document, doc_id)
            if doc is None:  # deleted since the list was read
                continue
            searchable = doc.status == DocStatus.DONE and doc.parsed is not None
            if not searchable:
                if doc.indexed_version is not None or doc.chunk_count:
                    doc.indexed_version, doc.chunk_count, doc.indexed_at = None, None, None
                    results.append(_result(doc, IndexStatus.REMOVED, note=f"status {doc.status}"))
                    try:  # committed now, so a later commit only ever carries one document
                        await session.commit()
                    except StaleDataError:  # deleted meanwhile: nothing left to reset
                        await session.rollback()
                continue
            keep.add(str(doc.id))
            if only is not None and doc.id not in only:
                continue
            up_to_date = doc.indexed_version == doc.version and doc.index_error is None
            if up_to_date and not force:
                results.append(_result(doc, IndexStatus.UNCHANGED, chunks=doc.chunk_count or 0,
                                       tables=doc.table_count or 0))  # fmt: skip
                continue
            try:
                n = await index_document(doc, embedder, store, s)
            except Exception as exc:  # one bad document must not stop the others
                doc.index_error = f"{type(exc).__name__}: {exc}"[:2000]
                log.exception("index_failed", filename=doc.filename)
                failed = _result(doc, IndexStatus.FAILED, note=doc.index_error[:70])
                if await _commit_or_gone(session, store, doc, keep, results):
                    results.append(failed)
                continue
            doc.indexed_version, doc.chunk_count = doc.version, n
            doc.indexed_at, doc.index_error = datetime.now(UTC), None
            if not await _commit_or_gone(session, store, doc, keep, results):
                continue
            log.info("document_indexed", filename=doc.filename, version=doc.version, chunks=n)
            results.append(_result(doc, IndexStatus.INDEXED, chunks=n, tables=doc.table_count or 0,
                                   note=f"version {doc.version}"))  # fmt: skip
        await session.commit()
    removed = await asyncio.to_thread(store.delete_except, keep)
    if removed:
        log.info("index_swept", removed_docs=len(removed))
    changed = removed or any(
        r.status in (IndexStatus.INDEXED, IndexStatus.REMOVED) for r in results
    )
    if changed and cache is not None:
        await cache.invalidate()
    return results
