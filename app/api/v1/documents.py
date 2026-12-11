"""Documents: upload (file or web page), list, details, text preview, original file, delete,
and upload job status.

- Everyone logged in sees only the documents they may read (same rule as search:
  role AND department, see app/core/access.py).
- Uploading and deleting need one of `document_admin_roles` (default: admin).
- Uploads are only stored and queued here; the background worker parses them, then the API
  indexes them for search (app/api/auto_index.py).
"""

import asyncio
import uuid

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, PlainTextResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.auto_index import schedule_index
from app.api.deps import (
    CurrentUser,
    get_current_user,
    get_db_sessionmaker,
    load_user,
    oauth2_scheme,
    require_document_admin,
    unauthorized,
)
from app.core.config import Settings, get_settings
from app.core.db import get_session
from app.core.logging import get_logger
from app.core.models import DocStatus, Document, IngestionJob, JobStatus
from app.core.queue import get_queue
from app.core.security import TokenError, decode_access_token, decode_file_token
from app.ingestion.service import UploadError, submit_file, submit_url
from app.ingestion.types import ParsedDocument

router = APIRouter(tags=["documents"])
log = get_logger(__name__)

STATUS_LABELS = {
    "queued": "queued",
    "processing": "processing",
    "done": "done",
    "failed": "failed",
    "duplicate": "duplicate",
    "skipped_unchanged": "unchanged, skipped",
}
BUSY = {JobStatus.QUEUED, JobStatus.PROCESSING}


def iso(dt) -> str | None:
    return dt.isoformat() if dt else None


def job_out(job: IngestionJob) -> dict:
    return {
        "job_id": str(job.id),
        "document_id": str(job.document_id),
        "filename": job.filename,
        "status": job.status,
        "status_label": STATUS_LABELS.get(job.status, job.status),
        "message": job.message,
        "error": job.error,
        "created_at": iso(job.created_at),
        "finished_at": iso(job.finished_at),
    }


def searchable(doc: Document) -> bool:
    return (doc.status == DocStatus.DONE and doc.indexed_version == doc.version
            and doc.index_error is None and bool(doc.chunk_count))  # fmt: skip


def doc_out(doc: Document, last_job: IngestionJob | None) -> dict:
    return {
        "id": str(doc.id),
        "filename": doc.filename,
        "title": doc.title,
        "file_type": doc.file_type,
        "department": doc.department,
        "allowed_roles": doc.allowed_roles,
        "status": doc.status,
        "version": doc.version,
        "searchable": searchable(doc),
        "chunks": doc.chunk_count,
        "index_error": doc.index_error,
        "last_upload": STATUS_LABELS.get(last_job.status, last_job.status) if last_job else None,
        "last_upload_message": last_job.message if last_job else None,
        "pages": doc.page_count,
        "tables": doc.table_count,
        "pii_masked": doc.pii_masked,
        "duplicate_of": str(doc.duplicate_of) if doc.duplicate_of else None,
        "error": doc.error,
        "source_url": doc.source_url,
        "uploaded_by": doc.uploaded_by,
        "updated_at": iso(doc.updated_at),
    }


def can_read(user: CurrentUser, doc: Document) -> bool:
    return user.scope.can_read({"allowed_roles": doc.allowed_roles, "department": doc.department})


async def latest_jobs(session: AsyncSession) -> dict[uuid.UUID, IngestionJob]:
    rows = (
        await session.execute(
            select(IngestionJob)
            .distinct(IngestionJob.document_id)
            .order_by(IngestionJob.document_id, IngestionJob.created_at.desc())
        )
    ).scalars()
    return {j.document_id: j for j in rows}


async def readable_doc(
    session: AsyncSession, document_id: uuid.UUID, user: CurrentUser
) -> Document:
    """The document, or 404 (also when the user may not read it: its existence is not revealed)."""
    doc = await session.get(Document, document_id)
    if doc is None or not (can_read(user, doc) or user.is_document_admin()):
        raise HTTPException(404, "Document not found")
    return doc


@router.post("/documents/upload", status_code=202,
             summary="Upload a file or a web page address (admins)")  # fmt: skip
async def upload_document(
    file: UploadFile | None = File(None, description="The document (PDF, Word, PowerPoint, …)"),
    url: str | None = Form(None, description="Or: a web page address to fetch instead of a file"),
    department: str = Form(..., description="Department the document belongs to, e.g. HR"),
    allowed_roles: str = Form(
        "", description="Comma-separated roles that may read it; empty = everyone ('all')"
    ),
    user: CurrentUser = Depends(require_document_admin),
    session: AsyncSession = Depends(get_session),
    sm: async_sessionmaker[AsyncSession] = Depends(get_db_sessionmaker),
    queue=Depends(get_queue),
    settings: Settings = Depends(get_settings),
) -> dict:
    """Returns the upload job (202). Follow it with `GET /api/v1/jobs/{job_id}`; once it is
    `done`, the document is indexed automatically and appears as `searchable` in the list."""
    has_file = file is not None and bool(file.filename)
    if has_file == bool(url and url.strip()):
        raise HTTPException(400, "Send either a file or a web page address (url), not both.")
    try:
        if has_file:
            limit = settings.max_upload_mb * 1024 * 1024
            data = await file.read(limit + 1)
            job = await submit_file(
                session, queue, filename=file.filename or "", data=data, department=department,
                allowed_roles=allowed_roles, uploaded_by=user.username, settings=settings,
            )  # fmt: skip
        else:
            job = await submit_url(
                session, queue, url=url or "", department=department,
                allowed_roles=allowed_roles, uploaded_by=user.username, settings=settings,
            )  # fmt: skip
    except UploadError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    schedule_index(sm, job.id, job.document_id, settings)
    log.info("document_uploaded", user=user.username, filename=job.filename, job_id=str(job.id))
    return job_out(job)


@router.get("/documents", summary="Documents I may read")
async def list_documents(
    user: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> list[dict]:
    """Admins (`document_admin_roles`) see every document, including failed and duplicate
    uploads, so they can manage them. Everyone else sees only the processed documents
    they may read."""
    docs = (await session.execute(select(Document).order_by(Document.filename))).scalars().all()
    admin = user.is_document_admin(settings)
    jobs = await latest_jobs(session)
    return [doc_out(d, jobs.get(d.id)) for d in docs
            if (admin or (can_read(user, d) and d.status == DocStatus.DONE))]  # fmt: skip


@router.get("/documents/{document_id}", summary="One document's details and upload history")
async def get_document(
    document_id: uuid.UUID,
    user: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict:
    doc = await readable_doc(session, document_id, user)
    jobs = (
        (
            await session.execute(
                select(IngestionJob)
                .where(IngestionJob.document_id == document_id)
                .order_by(IngestionJob.created_at.desc())
            )
        )
        .scalars()
        .all()
    )
    out = doc_out(doc, jobs[0] if jobs else None)
    out["cleaning"] = doc.cleaning
    out["jobs"] = [job_out(j) for j in jobs]
    return out


@router.get("/documents/{document_id}/preview", response_class=PlainTextResponse,
            summary="The document's text as the assistant reads it")  # fmt: skip
async def preview_document(
    document_id: uuid.UUID,
    user: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> str:
    doc = await readable_doc(session, document_id, user)
    if not doc.parsed:
        return f"No text yet: the document is '{doc.status}'."
    text = ParsedDocument.model_validate(doc.parsed).to_markdown()
    if len(text) > settings.preview_max_chars:
        text = text[: settings.preview_max_chars] + "\n\n[... preview cut short ...]"
    return text


@router.get("/documents/{document_id}/file", summary="The original file")
async def download_document(
    document_id: uuid.UUID,
    sig: str | None = Query(None, description="Signed link from an answer's sources"),
    token: str | None = Depends(oauth2_scheme),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> FileResponse:
    """Needs either a Bearer token or `sig`, the signed link given in an answer's sources
    (a browser tab cannot send a Bearer token). Access is checked again either way."""
    try:
        if sig:
            username = decode_file_token(sig, str(document_id), settings)
        elif token:
            username = decode_access_token(token, settings)
        else:
            raise unauthorized()
    except TokenError as exc:
        raise unauthorized(str(exc)) from exc
    user = await load_user(session, username)
    doc = await readable_doc(session, document_id, user)
    if not doc.storage_path:
        raise HTTPException(404, "the original file is not stored")
    root = settings.upload_dir.resolve()
    path = (root / doc.storage_path).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise HTTPException(404, "the original file is not stored")
    return FileResponse(path, filename=doc.filename, content_disposition_type="inline")


@router.delete("/documents/{document_id}", summary="Delete a document everywhere (admins)")
async def delete_document(
    document_id: uuid.UUID,
    user: CurrentUser = Depends(require_document_admin),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> dict:
    """Removes the document from search (Qdrant), the database (with its upload history) and
    the stored files no other document uses, and clears cached search results."""
    from app.retrieval.cache import RetrievalCache, make_redis
    from app.retrieval.vector_store import VectorStore

    doc = await session.get(Document, document_id)
    if doc is None:
        raise HTTPException(404, "Document not found")
    jobs = (
        (await session.execute(select(IngestionJob).where(IngestionJob.document_id == doc.id)))
        .scalars()
        .all()
    )
    if any(j.status in BUSY for j in jobs):
        raise HTTPException(409, "This document is still being processed. Try again in a minute.")
    paths = {p for p in [doc.storage_path, *(j.storage_path for j in jobs)] if p}

    await asyncio.to_thread(VectorStore(settings=settings).delete_document, str(doc.id))
    filename = doc.filename
    await session.delete(doc)  # upload jobs go with it (ON DELETE CASCADE)
    await session.commit()

    still_used = set()
    if paths:
        still_used = set(
            (
                await session.execute(
                    select(Document.storage_path).where(Document.storage_path.in_(paths))
                )
            ).scalars()
        ) | set(
            (
                await session.execute(
                    select(IngestionJob.storage_path).where(IngestionJob.storage_path.in_(paths))
                )
            ).scalars()
        )
    root = settings.upload_dir.resolve()
    removed_files = 0
    for rel in paths - still_used:
        path = (root / rel).resolve()
        if path.is_relative_to(root) and path.is_file():
            path.unlink()
            removed_files += 1

    redis = make_redis(settings)
    try:
        await RetrievalCache(redis, settings).invalidate()
    finally:
        await redis.aclose()
    log.info("document_deleted", user=user.username, filename=filename, files=removed_files)
    return {"deleted": True, "id": str(document_id), "filename": filename,
            "files_removed": removed_files}  # fmt: skip


@router.get("/jobs/{job_id}", summary="Status of an upload job")
async def get_job(
    job_id: uuid.UUID,
    user: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict:
    job = await session.get(IngestionJob, job_id)
    if job is None or not (user.is_document_admin() or job.uploaded_by == user.username):
        raise HTTPException(404, "Job not found")
    out = job_out(job)
    doc = await session.get(Document, job.document_id)
    out["searchable"] = bool(doc and searchable(doc))
    return out
