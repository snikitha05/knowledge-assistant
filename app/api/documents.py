"""Document routes: upload a file or web page, list documents, preview text, original file,
job status.

Uploads are only stored and queued here; the background worker does the processing.
(Login and role checks on these routes arrive in Step 5.)
"""

import uuid

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, PlainTextResponse
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.db import get_session
from app.core.models import Document, IngestionJob
from app.core.queue import get_queue
from app.ingestion.service import UploadError, submit_file, submit_url
from app.ingestion.types import ParsedDocument

router = APIRouter(tags=["documents"])

STATUS_LABELS = {
    "queued": "queued",
    "processing": "processing",
    "done": "done",
    "failed": "failed",
    "duplicate": "duplicate",
    "skipped_unchanged": "unchanged, skipped",
}


class UrlUpload(BaseModel):
    url: str
    department: str
    allowed_roles: list[str] = []
    uploaded_by: str | None = None


def job_out(job: IngestionJob) -> dict:
    return {
        "job_id": str(job.id),
        "document_id": str(job.document_id),
        "filename": job.filename,
        "status": job.status,
        "status_label": STATUS_LABELS.get(job.status, job.status),
        "message": job.message,
        "error": job.error,
        "created_at": job.created_at.isoformat() if job.created_at else None,
        "finished_at": job.finished_at.isoformat() if job.finished_at else None,
    }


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
        "last_upload": STATUS_LABELS.get(last_job.status, last_job.status) if last_job else None,
        "last_upload_message": last_job.message if last_job else None,
        "pages": doc.page_count,
        "tables": doc.table_count,
        "pii_masked": doc.pii_masked,
        "duplicate_of": str(doc.duplicate_of) if doc.duplicate_of else None,
        "error": doc.error,
        "source_url": doc.source_url,
        "updated_at": doc.updated_at.isoformat() if doc.updated_at else None,
    }


async def latest_jobs(session: AsyncSession) -> dict[uuid.UUID, IngestionJob]:
    rows = (
        await session.execute(
            select(IngestionJob)
            .distinct(IngestionJob.document_id)
            .order_by(IngestionJob.document_id, IngestionJob.created_at.desc())
        )
    ).scalars()
    return {j.document_id: j for j in rows}


@router.post("/documents", status_code=202)
async def upload_document(
    file: UploadFile = File(...),
    department: str = Form(...),
    allowed_roles: str = Form(""),
    uploaded_by: str | None = Form(None),
    session: AsyncSession = Depends(get_session),
    queue=Depends(get_queue),
    settings: Settings = Depends(get_settings),
) -> dict:
    limit = settings.max_upload_mb * 1024 * 1024
    data = await file.read(limit + 1)
    try:
        job = await submit_file(
            session,
            queue,
            filename=file.filename or "",
            data=data,
            department=department,
            allowed_roles=allowed_roles,
            uploaded_by=uploaded_by,
            settings=settings,
        )
    except UploadError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return job_out(job)


@router.post("/documents/url", status_code=202)
async def upload_url(
    body: UrlUpload,
    session: AsyncSession = Depends(get_session),
    queue=Depends(get_queue),
    settings: Settings = Depends(get_settings),
) -> dict:
    try:
        job = await submit_url(
            session,
            queue,
            url=body.url,
            department=body.department,
            allowed_roles=body.allowed_roles,
            uploaded_by=body.uploaded_by,
            settings=settings,
        )
    except UploadError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return job_out(job)


@router.get("/documents")
async def list_documents(session: AsyncSession = Depends(get_session)) -> list[dict]:
    docs = (await session.execute(select(Document).order_by(Document.filename))).scalars().all()
    jobs = await latest_jobs(session)
    return [doc_out(d, jobs.get(d.id)) for d in docs]


async def _get_doc(session: AsyncSession, document_id: uuid.UUID) -> Document:
    doc = await session.get(Document, document_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="Document not found")
    return doc


@router.get("/documents/{document_id}")
async def get_document(document_id: uuid.UUID, session: AsyncSession = Depends(get_session)):
    doc = await _get_doc(session, document_id)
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


@router.get("/documents/{document_id}/preview", response_class=PlainTextResponse)
async def preview_document(
    document_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> str:
    doc = await _get_doc(session, document_id)
    if not doc.parsed:
        return f"No text yet: the document is '{doc.status}'."
    text = ParsedDocument.model_validate(doc.parsed).to_markdown()
    if len(text) > settings.preview_max_chars:
        text = text[: settings.preview_max_chars] + "\n\n[... preview cut short ...]"
    return text


@router.get("/documents/{document_id}/file")
async def download_document(
    document_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> FileResponse:
    """The original uploaded file (answers link their sources here)."""
    doc = await _get_doc(session, document_id)
    if not doc.storage_path:
        raise HTTPException(404, "the original file is not stored")
    root = settings.upload_dir.resolve()
    path = (root / doc.storage_path).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise HTTPException(404, "the original file is not stored")
    return FileResponse(path, filename=doc.filename, content_disposition_type="inline")


@router.get("/jobs/{job_id}")
async def get_job(job_id: uuid.UUID, session: AsyncSession = Depends(get_session)) -> dict:
    job = await session.get(IngestionJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return job_out(job)
