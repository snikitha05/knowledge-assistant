"""Upload handling (API side) and job processing (worker side), sharing one set of rules.

Upload: store the file, create/find the document, create an ingestion job, enqueue it.
Worker: skip unchanged files, detect duplicates, parse + clean + mask, save the result.
"""

import asyncio
import re
import uuid
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.core.models import DocStatus, Document, IngestionJob, JobStatus
from app.ingestion.dedup import hamming, sha256_bytes
from app.ingestion.filetype import FileTypeError, check_content
from app.ingestion.parsers import file_type_for
from app.ingestion.pipeline import ProcessedFile, process_file
from app.ingestion.url_fetcher import fetch_url, filename_for_url

log = get_logger(__name__)
INGEST_FUNCTION = "ingest_document"
_ROLE = re.compile(r"^[a-z0-9_-]{1,64}$")


class UploadError(ValueError):
    """A problem with what the user sent (shown to them as-is)."""


def now() -> datetime:
    return datetime.now(UTC)


# ---------- validation and storage ----------


def normalise_department(department: str | None, settings: Settings) -> str:
    value = (department or "").strip()
    for known in settings.departments:
        if known.lower() == value.lower():
            return known
    raise UploadError(
        f"Unknown department '{value}'. Choose one of: {', '.join(settings.departments)}"
    )


def normalise_roles(roles: list[str] | str | None, settings: Settings) -> list[str]:
    if isinstance(roles, str):
        roles = roles.split(",")
    cleaned = sorted({r.strip().lower() for r in roles or [] if r and r.strip()})
    if not cleaned:
        return list(settings.default_allowed_roles)
    bad = [r for r in cleaned if not _ROLE.match(r)]
    if bad:
        raise UploadError(f"Invalid role name(s): {', '.join(bad)}")
    return cleaned


def safe_filename(name: str) -> str:
    name = Path(name.replace("\\", "/")).name.strip()
    if not name or name.startswith("."):
        raise UploadError("The file needs a proper name.")
    return name[:255]


def store_bytes(data: bytes, ext: str, settings: Settings) -> tuple[str, str]:
    """Save bytes under their hash. Returns (sha256, path relative to upload_dir)."""
    sha = sha256_bytes(data)
    rel = f"{sha[:2]}/{sha}{ext.lower()}"
    dest = settings.upload_dir / rel
    if not dest.exists():
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(dest.suffix + ".part")
        tmp.write_bytes(data)
        tmp.replace(dest)
    return sha, rel


# ---------- API side ----------


def same_owner(owner_id: uuid.UUID | None):
    """SQL condition: documents with this owner (None = company documents)."""
    return Document.owner_id.is_(None) if owner_id is None else Document.owner_id == owner_id


async def find_document(
    session: AsyncSession, filename: str, owner_id: uuid.UUID | None = None
) -> Document | None:
    """The company document with this name, or (owner_id given) that user's private one."""
    return (
        await session.execute(
            select(Document).where(Document.filename == filename, same_owner(owner_id))
        )
    ).scalar_one_or_none()


async def _get_or_create_document(
    session: AsyncSession,
    filename: str,
    file_type: str,
    department: str,
    roles: list[str],
    uploaded_by: str,
    source_url: str | None = None,
    owner_id: uuid.UUID | None = None,
) -> Document:
    doc = await find_document(session, filename, owner_id)
    if doc is None:
        doc = Document(
            id=uuid.uuid4(),
            owner_id=owner_id,
            filename=filename,
            file_type=file_type,
            source_url=source_url,
            department=department,
            allowed_roles=roles,
            uploaded_by=uploaded_by,
            status=DocStatus.QUEUED,
            version=0,
        )
        session.add(doc)
        await session.flush()
    return doc


async def enqueue(queue, job_id: uuid.UUID, settings: Settings) -> None:
    await queue.enqueue_job(
        INGEST_FUNCTION,
        str(job_id),
        _queue_name=settings.ingest_queue_name,
        _job_id=f"ingest-{job_id}",
    )


async def submit_file(
    session: AsyncSession,
    queue,
    *,
    filename: str,
    data: bytes,
    department: str | None,
    allowed_roles: list[str] | str | None,
    uploaded_by: str | None = None,
    settings: Settings | None = None,
    owner_id: uuid.UUID | None = None,
) -> IngestionJob:
    """Store and queue a file. `owner_id` makes it that user's private file (department and
    roles are then ignored: private files get `my_documents_department` and no roles)."""
    s = settings or get_settings()
    filename = safe_filename(filename)
    try:
        file_type = file_type_for(filename, s)
    except ValueError as exc:
        raise UploadError(str(exc)) from exc
    if not data:
        raise UploadError("The file is empty.")
    if len(data) > s.max_upload_mb * 1024 * 1024:
        raise UploadError(f"The file is larger than {s.max_upload_mb} MB.")
    try:
        check_content(filename, data, s)
    except FileTypeError as exc:
        raise UploadError(str(exc)) from exc
    if owner_id is None:
        department = normalise_department(department, s)
        roles = normalise_roles(allowed_roles, s)
    else:
        department, roles = s.my_documents_department, []
    uploaded_by = uploaded_by or s.default_uploaded_by

    sha, rel = store_bytes(data, Path(filename).suffix, s)
    doc = await _get_or_create_document(
        session, filename, file_type, department, roles, uploaded_by, owner_id=owner_id
    )
    job = IngestionJob(
        id=uuid.uuid4(),
        document_id=doc.id,
        owner_id=owner_id,
        filename=filename,
        sha256=sha,
        storage_path=rel,
        size_bytes=len(data),
        department=department,
        allowed_roles=roles,
        uploaded_by=uploaded_by,
        status=JobStatus.QUEUED,
    )
    session.add(job)
    await session.commit()
    await enqueue(queue, job.id, s)
    log.info("upload_queued", job_id=str(job.id), filename=filename, sha256=sha[:12])
    return job


async def submit_url(
    session: AsyncSession,
    queue,
    *,
    url: str,
    department: str | None,
    allowed_roles: list[str] | str | None,
    uploaded_by: str | None = None,
    settings: Settings | None = None,
) -> IngestionJob:
    s = settings or get_settings()
    url = url.strip()
    if not re.match(r"^https?://", url):
        raise UploadError("The address must start with http:// or https://")
    department = normalise_department(department, s)
    roles = normalise_roles(allowed_roles, s)
    uploaded_by = uploaded_by or s.default_uploaded_by
    filename = filename_for_url(url)
    doc = await _get_or_create_document(
        session, filename, "html", department, roles, uploaded_by, source_url=url
    )
    job = IngestionJob(
        id=uuid.uuid4(),
        document_id=doc.id,
        filename=filename,
        source_url=url,
        department=department,
        allowed_roles=roles,
        uploaded_by=uploaded_by,
        status=JobStatus.QUEUED,
    )
    session.add(job)
    await session.commit()
    await enqueue(queue, job.id, s)
    log.info("url_queued", job_id=str(job.id), url=url)
    return job


# ---------- worker side ----------


def _finish(job: IngestionJob, status: str, message: str | None = None, error: str | None = None):
    job.status, job.message, job.error, job.finished_at = status, message, error, now()


def _apply_metadata(doc: Document, job: IngestionJob) -> bool:
    changed = doc.department != job.department or sorted(doc.allowed_roles) != sorted(
        job.allowed_roles
    )
    doc.department, doc.allowed_roles, doc.uploaded_by = (
        job.department,
        job.allowed_roles,
        job.uploaded_by,
    )
    return changed


async def _find_duplicate(
    session: AsyncSession, doc: Document, result: ProcessedFile, settings: Settings
) -> Document | None:
    # Only documents with the same owner: a user's private copy of a company file (or of another
    # user's file) must still be searchable for them, and must not reveal that the other exists.
    others = (
        await session.execute(
            select(Document).where(
                Document.id != doc.id, Document.status == DocStatus.DONE, same_owner(doc.owner_id)
            )  # fmt: skip
        )
    ).scalars()
    for other in others:
        if other.content_sha256 == result.content_sha256:
            return other
        if (
            settings.near_duplicate_enabled
            and result.text_chars >= settings.near_duplicate_min_chars
            and other.simhash is not None
            and hamming(other.simhash, result.simhash) <= settings.near_duplicate_max_hamming
        ):
            return other
    return None


async def process_job(
    sessionmaker: async_sessionmaker[AsyncSession],
    job_id: str | uuid.UUID,
    settings: Settings | None = None,
    processor=process_file,
) -> str:
    """Run one ingestion job. Returns the job's final status. Safe to call twice."""
    s = settings or get_settings()
    job_id = uuid.UUID(str(job_id))
    async with sessionmaker() as session:
        job = await session.get(IngestionJob, job_id)
        if job is None:
            log.warning("job_not_found", job_id=str(job_id))
            return "missing"
        if job.status not in (JobStatus.QUEUED, JobStatus.PROCESSING):
            return job.status  # already finished (e.g. a retried queue message)
        doc = await session.get(Document, job.document_id)
        job.status, job.started_at = JobStatus.PROCESSING, now()
        await session.commit()
        log.info("job_started", job_id=str(job_id), filename=job.filename)

        try:
            if job.source_url and not job.sha256:
                data, final_url = await fetch_url(job.source_url, s)
                job.sha256, job.storage_path = store_bytes(data, ".html", s)
                job.size_bytes = len(data)
                doc.source_url = final_url
                await session.commit()

            # 1. Unchanged: this document already holds exactly these bytes.
            if doc.sha256 == job.sha256 and doc.status in (DocStatus.DONE, DocStatus.DUPLICATE):
                meta_changed = _apply_metadata(doc, job)
                note = "Unchanged file, skipped"
                if meta_changed:
                    note += "; department/access updated"
                    doc.indexed_version = None  # the search index must pick up the new access
                _finish(job, JobStatus.SKIPPED_UNCHANGED, note)
                await session.commit()
                log.info("job_skipped_unchanged", job_id=str(job_id), filename=job.filename)
                return job.status

            # 2. The same bytes are already stored as another document.
            same_file = (
                (
                    await session.execute(
                        select(Document).where(
                            Document.sha256 == job.sha256,
                            Document.id != doc.id,
                            Document.status == DocStatus.DONE,
                            same_owner(doc.owner_id),
                        )
                    )
                )
                .scalars()
                .first()
            )
            if same_file is not None:
                return await _mark_duplicate(session, doc, job, same_file, "identical file")

            # 3. Parse, clean, mask (CPU-heavy: runs in a thread).
            doc.status, doc.error = DocStatus.PROCESSING, None
            await session.commit()
            path = s.upload_dir / job.storage_path
            result = await asyncio.to_thread(processor, path, doc.file_type, s)

            # 4. Same or nearly the same content as another document.
            other = await _find_duplicate(session, doc, result, s)
            if other is not None:
                doc.content_sha256, doc.simhash = result.content_sha256, result.simhash
                return await _mark_duplicate(session, doc, job, other, "same content")

            # 5. Save the new version.
            parsed = result.document
            parsed.replace_storage_title(job.storage_path, job.filename)
            _apply_metadata(doc, job)
            doc.title = parsed.title
            doc.sha256, doc.storage_path, doc.size_bytes = (
                job.sha256,
                job.storage_path,
                job.size_bytes,
            )
            doc.content_sha256, doc.simhash = result.content_sha256, result.simhash
            doc.parser, doc.page_count = parsed.parser, parsed.page_count
            doc.table_count = len(parsed.tables)
            doc.pii_masked, doc.cleaning = result.pii_masked, result.cleaning
            doc.parsed = parsed.model_dump(mode="json")
            doc.version += 1
            doc.status, doc.error, doc.duplicate_of = DocStatus.DONE, None, None
            doc.ingested_at = now()
            masked = sum(result.pii_masked.values())
            _finish(
                job,
                JobStatus.DONE,
                f"Version {doc.version}: {len(parsed.sections)} sections, "
                f"{doc.table_count} tables, {masked} personal-data items masked",
            )
            await session.commit()
            log.info("job_done", job_id=str(job_id), filename=job.filename, version=doc.version)
            return job.status
        except Exception as exc:
            await session.rollback()
            error = f"{type(exc).__name__}: {exc}"[:2000]
            log.exception("job_failed", job_id=str(job_id), filename=job.filename)
            await _mark_failed(sessionmaker, job_id, error)
            return JobStatus.FAILED
        except asyncio.CancelledError:  # arq job timeout
            await asyncio.shield(_mark_failed(sessionmaker, job_id, "Timed out"))
            raise


async def _mark_duplicate(
    session: AsyncSession, doc: Document, job: IngestionJob, other: Document, why: str
) -> str:
    _apply_metadata(doc, job)
    doc.sha256, doc.storage_path, doc.size_bytes = job.sha256, job.storage_path, job.size_bytes
    doc.status, doc.duplicate_of, doc.error = DocStatus.DUPLICATE, other.id, None
    _finish(job, JobStatus.DUPLICATE, f"Duplicate of {other.filename} ({why}); not indexed again")
    await session.commit()
    log.info("job_duplicate", filename=job.filename, duplicate_of=other.filename, reason=why)
    return job.status


async def _mark_failed(sessionmaker, job_id: uuid.UUID, error: str) -> None:
    async with sessionmaker() as session:
        job = await session.get(IngestionJob, job_id)
        if job is None:
            return
        _finish(job, JobStatus.FAILED, error=error)
        doc = await session.get(Document, job.document_id)
        if doc is not None:
            doc.status, doc.error = DocStatus.FAILED, error
        await session.commit()
