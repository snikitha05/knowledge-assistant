"""Worker rules on a real Postgres: skip unchanged, new versions, duplicates, failures."""

import uuid
from pathlib import Path

import pytest
from sqlalchemy import select

from app.core.models import Document, IngestionJob
from app.ingestion.pipeline import process_file
from app.ingestion.service import UploadError, process_job, submit_file
from app.ingestion.types import ParsedDocument

pytestmark = pytest.mark.integration
SAMPLES = Path(__file__).parents[2] / "sample_docs"


class CountingProcessor:
    """Wraps the real pipeline and counts how often a file is actually parsed."""

    def __init__(self):
        self.calls: list[str] = []

    def __call__(self, path, file_type, settings):
        self.calls.append(Path(path).name)
        return process_file(path, file_type, settings)


def unique_csv(rows: int = 30) -> tuple[str, bytes]:
    tag = uuid.uuid4().hex[:8]
    lines = ["code,description,amount"] + [
        f"{tag}-{i},Item {tag} number {i} for the test ledger,{i * 10}" for i in range(rows)
    ]
    return f"test_{tag}.csv", ("\n".join(lines) + "\n").encode()


async def upload_and_run(
    sm, queue, settings, processor, *, filename, data, department="Finance", roles=("all",)
):
    async with sm() as session:
        job = await submit_file(
            session,
            queue,
            filename=filename,
            data=data,
            department=department,
            allowed_roles=list(roles),
            uploaded_by="tester",
            settings=settings,
        )
    assert queue.jobs[-1][1] == (str(job.id),)  # the upload was handed to the worker queue
    status = await process_job(sm, job.id, settings, processor=processor)
    async with sm() as session:
        doc = await session.get(Document, job.document_id)
        job = await session.get(IngestionJob, job.id)
    return status, doc, job


async def test_rerunning_unchanged_file_does_nothing(sessionmaker, queue, test_db_settings):
    proc = CountingProcessor()
    name, data = unique_csv()
    status, doc1, _ = await upload_and_run(
        sessionmaker, queue, test_db_settings, proc, filename=name, data=data
    )
    assert status == "done" and doc1.version == 1 and len(proc.calls) == 1

    status, doc2, job2 = await upload_and_run(
        sessionmaker, queue, test_db_settings, proc, filename=name, data=data
    )
    assert status == "skipped_unchanged"
    assert job2.message == "Unchanged file, skipped"
    assert len(proc.calls) == 1  # not parsed a second time
    assert doc2.version == 1
    assert doc2.status == "done"
    assert doc2.parsed == doc1.parsed
    assert doc2.ingested_at == doc1.ingested_at
    assert doc2.updated_at == doc1.updated_at  # the document row was not touched at all


async def test_sample_folder_rerun_parses_nothing(sessionmaker, queue, test_db_settings):
    """Whole sample_docs/ folder (minus the OCR image): second pass parses zero files."""
    proc = CountingProcessor()
    files = [p for p in sorted(SAMPLES.iterdir()) if p.suffix in (".csv", ".xlsx", ".docx")]
    for p in files:
        await upload_and_run(
            sessionmaker,
            queue,
            test_db_settings,
            proc,
            filename=p.name,
            data=p.read_bytes(),
            department="General",
        )
    first_pass = len(proc.calls)
    assert first_pass == len(files)
    statuses = []
    for p in files:
        status, *_ = await upload_and_run(
            sessionmaker,
            queue,
            test_db_settings,
            proc,
            filename=p.name,
            data=p.read_bytes(),
            department="General",
        )
        statuses.append(status)
    assert statuses == ["skipped_unchanged"] * len(files)
    assert len(proc.calls) == first_pass


async def test_department_and_roles_are_stored(sessionmaker, queue, test_db_settings):
    name, data = unique_csv()
    _, doc, _ = await upload_and_run(
        sessionmaker,
        queue,
        test_db_settings,
        CountingProcessor(),
        filename=name,
        data=data,
        department="hr",
        roles=("HR", "admin"),
    )
    assert doc.department == "HR"
    assert doc.allowed_roles == ["admin", "hr"]
    assert doc.uploaded_by == "tester"
    parsed = ParsedDocument.model_validate(doc.parsed)
    assert parsed.tables[0].headers == ["code", "description", "amount"]


async def test_unchanged_file_with_new_access_updates_metadata_only(
    sessionmaker, queue, test_db_settings
):
    proc = CountingProcessor()
    name, data = unique_csv()
    _, first, _ = await upload_and_run(
        sessionmaker, queue, test_db_settings, proc, filename=name, data=data
    )
    async with sessionmaker() as session:  # pretend Step 2 indexed it
        indexed = await session.get(Document, first.id)
        indexed.indexed_version = indexed.version
        await session.commit()
    status, doc, job = await upload_and_run(
        sessionmaker, queue, test_db_settings, proc, filename=name, data=data, roles=("finance",)
    )
    assert status == "skipped_unchanged"
    assert "access updated" in job.message
    assert doc.allowed_roles == ["finance"]
    assert len(proc.calls) == 1
    assert doc.indexed_version is None  # the search index must be refreshed with the new access


async def test_spreadsheet_title_is_the_file_name_not_the_storage_hash(
    sessionmaker, queue, test_db_settings
):
    name, data = unique_csv()
    _, doc, _ = await upload_and_run(
        sessionmaker, queue, test_db_settings, CountingProcessor(), filename=name, data=data
    )
    assert doc.title == Path(name).stem.replace("_", " ")
    assert ParsedDocument.model_validate(doc.parsed).sections[0].heading == doc.title


async def test_changed_file_creates_new_version(sessionmaker, queue, test_db_settings):
    proc = CountingProcessor()
    name, data = unique_csv()
    await upload_and_run(sessionmaker, queue, test_db_settings, proc, filename=name, data=data)
    _, new_data = unique_csv(rows=40)
    status, doc, _ = await upload_and_run(
        sessionmaker, queue, test_db_settings, proc, filename=name, data=new_data
    )
    assert status == "done"
    assert doc.version == 2
    assert len(proc.calls) == 2


async def test_same_file_under_another_name_is_duplicate(sessionmaker, queue, test_db_settings):
    proc = CountingProcessor()
    name, data = unique_csv()
    _, original, _ = await upload_and_run(
        sessionmaker, queue, test_db_settings, proc, filename=name, data=data
    )
    status, copy, job = await upload_and_run(
        sessionmaker, queue, test_db_settings, proc, filename="copy_of_" + name, data=data
    )
    assert status == "duplicate"
    assert copy.status == "duplicate" and copy.duplicate_of == original.id
    assert name in job.message
    assert len(proc.calls) == 1  # the copy was never parsed


async def test_same_content_in_different_bytes_is_duplicate(sessionmaker, queue, test_db_settings):
    proc = CountingProcessor()
    name, data = unique_csv()
    _, original, _ = await upload_and_run(
        sessionmaker, queue, test_db_settings, proc, filename=name, data=data
    )
    quoted = b"\r\n".join(
        b",".join(b'"' + c + b'"' for c in line.split(b",")) for line in data.strip().split(b"\n")
    )  # same table, written with quotes and Windows line endings
    status, copy, _ = await upload_and_run(
        sessionmaker, queue, test_db_settings, proc, filename="requoted_" + name, data=quoted
    )
    assert status == "duplicate"
    assert copy.duplicate_of == original.id


async def test_near_duplicate_is_detected(sessionmaker, queue, test_db_settings):
    proc = CountingProcessor()
    name, data = unique_csv(rows=60)
    _, original, _ = await upload_and_run(
        sessionmaker, queue, test_db_settings, proc, filename=name, data=data
    )
    edited = data.replace(b"number 59 for", b"number fifty-nine for")
    status, copy, _ = await upload_and_run(
        sessionmaker, queue, test_db_settings, proc, filename="edited_" + name, data=edited
    )
    assert status == "duplicate"
    assert copy.duplicate_of == original.id


async def test_failed_parse_is_recorded(sessionmaker, queue, test_db_settings):
    def broken(path, file_type, settings):
        raise RuntimeError("cannot read this file")

    name, data = unique_csv()
    status, doc, job = await upload_and_run(
        sessionmaker, queue, test_db_settings, broken, filename=name, data=data
    )
    assert status == "failed"
    assert doc.status == "failed" and "cannot read this file" in doc.error
    assert "cannot read this file" in job.error
    # A retry of the same file is parsed again (it never succeeded).
    proc = CountingProcessor()
    status, doc, _ = await upload_and_run(
        sessionmaker, queue, test_db_settings, proc, filename=name, data=data
    )
    assert status == "done" and doc.version == 1 and len(proc.calls) == 1


async def test_job_processed_twice_is_harmless(sessionmaker, queue, test_db_settings):
    proc = CountingProcessor()
    name, data = unique_csv()
    _, _, job = await upload_and_run(
        sessionmaker, queue, test_db_settings, proc, filename=name, data=data
    )
    assert await process_job(sessionmaker, job.id, test_db_settings, processor=proc) == "done"
    assert len(proc.calls) == 1


async def test_bad_uploads_are_rejected(sessionmaker, queue, test_db_settings):
    async with sessionmaker() as session:
        before = len((await session.execute(select(IngestionJob))).scalars().all())
        for kwargs, message in [
            ({"filename": "virus.exe", "data": b"x", "department": "HR"}, "not supported"),
            ({"filename": "a.csv", "data": b"", "department": "HR"}, "empty"),
            (
                {"filename": "a.csv", "data": b"a,b", "department": "Marketing"},
                "Unknown department",
            ),
        ]:
            with pytest.raises(UploadError, match=message):
                await submit_file(
                    session, queue, allowed_roles=None, settings=test_db_settings, **kwargs
                )
        after = len((await session.execute(select(IngestionJob))).scalars().all())
    assert after == before  # nothing stored
    assert queue.jobs == []  # nothing sent to the worker
