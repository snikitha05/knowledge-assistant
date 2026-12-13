""" "My documents": every logged-in user's own private files (Step 9b).

- Anyone logged in may upload. A private file is stored with the user's id as its owner; search
  finds it for that user only (app/core/access.py), together with the company documents they may
  read. Nobody else can list, open, download, search or delete it — admins included.
- Per-user limits (file size, number of files, total storage; smaller for demo accounts) are
  checked under a per-user database lock, so two uploads at once can't go over them.
- The contents must match the file type (app/ingestion/filetype.py).
- Re-uploading a file with the same name replaces it (a new version) and is not counted twice.
"""

import uuid

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.auto_index import schedule_index
from app.api.deps import CurrentUser, get_current_user, get_db_sessionmaker, my_documents_limits
from app.api.v1.documents import delete_or_409, doc_out, job_out
from app.core.config import Settings, get_settings
from app.core.db import get_session
from app.core.logging import get_logger
from app.core.models import Document, IngestionJob
from app.core.queue import get_queue
from app.guardrails.rate_limit import limiter, my_upload_user_limit, user_key
from app.ingestion.service import UploadError, find_document, safe_filename, submit_file

router = APIRouter(prefix="/my", tags=["my documents"])
log = get_logger(__name__)
MB = 1024 * 1024


def mb(n: float) -> str:
    """A size people can read: '850 KB', '4.2 MB', '20 MB'."""
    if n < MB:
        return f"{max(1, round(n / 1024))} KB"
    value = n / MB
    return f"{value:.1f} MB" if value < 10 else f"{value:.0f} MB"


def owner_lock_key(owner_id: uuid.UUID) -> int:
    """A signed 64-bit number for pg_advisory_xact_lock, the same for every upload of one user."""
    return int.from_bytes(owner_id.bytes[:8], "big", signed=True)


async def my_docs(session: AsyncSession, owner_id: uuid.UUID) -> list[Document]:
    return list(
        (
            await session.execute(
                select(Document).where(Document.owner_id == owner_id).order_by(Document.filename)
            )
        ).scalars()
    )


async def my_latest_jobs(session: AsyncSession, owner_id: uuid.UUID) -> dict:
    rows = (
        await session.execute(
            select(IngestionJob)
            .where(IngestionJob.owner_id == owner_id)
            .distinct(IngestionJob.document_id)
            .order_by(IngestionJob.document_id, IngestionJob.created_at.desc())
        )
    ).scalars()
    return {j.document_id: j for j in rows}


def size_of(doc: Document, last_job: IngestionJob | None) -> int:
    """Storage a file uses: its latest upload (also while it is still being processed)."""
    if last_job is not None and last_job.size_bytes:
        return int(last_job.size_bytes)
    return int(doc.size_bytes or 0)


async def usage(session: AsyncSession, user: CurrentUser, settings: Settings) -> dict:
    docs = await my_docs(session, user.id)
    jobs = await my_latest_jobs(session, user.id)
    limits = my_documents_limits(user.is_demo, settings)
    return {
        "files": len(docs),
        "bytes": sum(size_of(d, jobs.get(d.id)) for d in docs),
        **limits,
    }


def check_limits(filename: str, size: int, used: dict, replacing: Document | None,
                 replacing_size: int) -> None:  # fmt: skip
    """Raise HTTPException(413) with a plain message if this upload would break a limit."""
    if size > used["max_file_bytes"]:
        raise HTTPException(413, f"'{filename}' is {mb(size)}; your limit is "
                                 f"{mb(used['max_file_bytes'])} per file.")  # fmt: skip
    if replacing is None and used["files"] >= used["max_files"]:
        raise HTTPException(413, f"You already have {used['files']} of {used['max_files']} files. "
                                 "Delete one in My documents to add another.")  # fmt: skip
    total = used["bytes"] - replacing_size + size
    if total > used["max_total_bytes"]:
        raise HTTPException(413, f"This would use {mb(total)} of your "
                                 f"{mb(used['max_total_bytes'])} storage. "
                                 "Delete a file in My documents first.")  # fmt: skip


def not_enabled(settings: Settings) -> None:
    if not settings.my_documents_enabled:
        raise HTTPException(404, "My documents is switched off")


@router.post("/documents", status_code=202, summary="Add one of my own private files")
@limiter.limit(my_upload_user_limit, key_func=user_key)
async def upload_my_document(
    request: Request,
    file: UploadFile = File(..., description="PDF, Word, PowerPoint, web page, image, CSV, Excel"),
    user: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    sm: async_sessionmaker[AsyncSession] = Depends(get_db_sessionmaker),
    queue=Depends(get_queue),
    settings: Settings = Depends(get_settings),
) -> dict:
    """Only you can see or search this file. Returns the upload job (202); follow it with
    `GET /api/v1/jobs/{job_id}`. Once done it is indexed and answers can cite it."""
    not_enabled(settings)
    limits = my_documents_limits(user.is_demo, settings)
    try:
        filename = safe_filename(file.filename or "")
    except UploadError as exc:
        raise HTTPException(400, str(exc)) from exc
    ext = "." + filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext not in settings.my_documents_extensions:
        raise HTTPException(400, f"'{ext or filename}' files can't be added. You can add: "
                                 f"{', '.join(settings.my_documents_extensions)}")  # fmt: skip
    data = await file.read(limits["max_file_bytes"] + 1)
    if len(data) > limits["max_file_bytes"]:
        raise HTTPException(413, f"'{filename}' is larger than your limit of "
                                 f"{mb(limits['max_file_bytes'])} per file.")  # fmt: skip

    # One upload per user at a time from here to the commit in submit_file (limits stay true).
    await session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": owner_lock_key(user.id)})
    used = await usage(session, user, settings)
    replacing = await find_document(session, filename, user.id)
    replacing_size = 0
    if replacing is not None:
        last = (await my_latest_jobs(session, user.id)).get(replacing.id)
        replacing_size = size_of(replacing, last)
    check_limits(filename, len(data), used, replacing, replacing_size)
    try:
        job = await submit_file(
            session, queue, filename=filename, data=data, department=None, allowed_roles=None,
            uploaded_by=user.username, settings=settings, owner_id=user.id,
        )  # fmt: skip
    except UploadError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    schedule_index(sm, job.id, job.document_id, settings)
    log.info("my_document_uploaded", user=user.username, job_id=str(job.id), size=len(data),
             replaced=replacing is not None)  # fmt: skip
    return job_out(job)


@router.get("/documents", summary="My own files and how much of my space they use")
async def list_my_documents(
    user: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> dict:
    not_enabled(settings)
    docs = await my_docs(session, user.id)
    jobs = await my_latest_jobs(session, user.id)
    files = []
    for d in docs:
        out = doc_out(d, jobs.get(d.id))
        out["size_bytes"] = size_of(d, jobs.get(d.id))
        files.append(out)
    return {"documents": files, "usage": await usage(session, user, settings)}


@router.delete("/documents/{document_id}", summary="Delete one of my files everywhere")
async def delete_my_document(
    document_id: uuid.UUID,
    user: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> dict:
    """Removes the file from search, the database and storage. Someone else's file (or a
    company document) answers 404, as if it did not exist."""
    not_enabled(settings)
    doc = await session.get(Document, document_id)
    if doc is None or doc.owner_id != user.id:
        raise HTTPException(404, "Document not found")
    return await delete_or_409(session, doc, user, settings)
