"""Upload every file in a folder through the normal queue + worker, then print a status table.

Usage: uv run python scripts/ingest_folder.py [folder] [--no-wait]
       uv run python scripts/ingest_folder.py --list      (only show every stored document)
The folder's manifest.yaml (if any) gives each file's department and allowed roles;
otherwise the defaults below are used. Requires `make up` (with the worker running).
"""

import argparse
import asyncio
import sys
import time
from pathlib import Path

import yaml
from arq import create_pool
from arq.connections import RedisSettings
from sqlalchemy import select

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import get_settings  # noqa: E402
from app.core.db import make_engine, make_sessionmaker  # noqa: E402
from app.core.logging import configure_logging  # noqa: E402
from app.core.models import Document, IngestionJob, JobStatus  # noqa: E402
from app.ingestion.service import UploadError, submit_file  # noqa: E402

FINISHED = {JobStatus.DONE, JobStatus.FAILED, JobStatus.SKIPPED_UNCHANGED, JobStatus.DUPLICATE}
LABELS = {
    "done": "done",
    "failed": "FAILED",
    "duplicate": "duplicate",
    "skipped_unchanged": "unchanged, skipped",
    "queued": "queued",
    "processing": "processing",
}


def load_manifest(folder: Path) -> dict[str, dict]:
    path = folder / "manifest.yaml"
    if not path.exists():
        return {}
    data = yaml.safe_load(path.read_text()) or {}
    return {d["file"]: d for d in data.get("documents", [])}


def print_table(rows: list[list[str]], headers: list[str]) -> None:
    widths = [max(len(str(x)) for x in col) for col in zip(headers, *rows, strict=False)]
    line = "+" + "+".join("-" * (w + 2) for w in widths) + "+"
    print(line)
    print("| " + " | ".join(h.ljust(w) for h, w in zip(headers, widths, strict=False)) + " |")
    print(line)
    for row in rows:
        print("| " + " | ".join(str(c).ljust(w) for c, w in zip(row, widths, strict=False)) + " |")
    print(line)


def _index_label(d: Document) -> str:
    if d.index_error:
        return "index failed"
    if d.indexed_version is None:
        return "not indexed"
    if d.indexed_version != d.version:
        return "out of date"
    return str(d.chunk_count)


async def list_all() -> int:
    s = get_settings()
    configure_logging("WARNING")
    engine = make_engine(s)
    async with make_sessionmaker(engine)() as session:
        docs = (await session.execute(select(Document).order_by(Document.filename))).scalars().all()
        jobs = {}
        for j in (
            await session.execute(select(IngestionJob).order_by(IngestionJob.created_at))
        ).scalars():
            jobs[j.document_id] = j  # keeps the latest
    rows = [
        [
            d.filename,
            d.file_type,
            d.department,
            "owner only (private)" if d.owner_id else ", ".join(d.allowed_roles),
            d.status,
            LABELS.get(jobs[d.id].status, "") if d.id in jobs else "",
            d.version,
            d.page_count or "-",
            d.table_count if d.table_count is not None else "-",
            sum((d.pii_masked or {}).values()),
            _index_label(d),
            (d.error or d.index_error or "")[:60],
        ]
        for d in docs
    ]
    print_table(
        rows,
        [
            "File",
            "Type",
            "Department",
            "Who may read",
            "Status",
            "Last upload",
            "Version",
            "Pages",
            "Tables",
            "PII masked",
            "Search chunks",
            "Error",
        ],
    )
    await engine.dispose()
    return 0


async def main(folder: Path, wait: bool) -> int:
    s = get_settings()
    configure_logging("WARNING")  # keep the output to the table
    manifest = load_manifest(folder)
    engine = make_engine(s)
    sm = make_sessionmaker(engine)
    queue = await create_pool(RedisSettings.from_dsn(s.redis_url))
    files = sorted(
        p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in s.supported_extensions
    )
    job_ids = []
    errors: dict[str, str] = {}
    async with sm() as session:
        for path in files:
            meta = manifest.get(path.name, {})
            try:
                job = await submit_file(
                    session,
                    queue,
                    filename=path.name,
                    data=path.read_bytes(),
                    department=meta.get("department", s.departments[0]),
                    allowed_roles=meta.get("allowed_roles", s.default_allowed_roles),
                    uploaded_by="ingest_folder",
                    settings=s,
                )
                job_ids.append(job.id)
            except UploadError as exc:
                errors[path.name] = str(exc)
    print(f"Queued {len(job_ids)} files from {folder}/ for the worker.")

    jobs: dict = {}
    deadline = time.monotonic() + s.ingest_wait_timeout_seconds
    while wait:
        async with sm() as session:
            rows = (
                await session.execute(select(IngestionJob).where(IngestionJob.id.in_(job_ids)))
            ).scalars()
            jobs = {j.id: j for j in rows}
        finished = sum(j.status in FINISHED for j in jobs.values())
        print(f"  {finished}/{len(job_ids)} finished", end="\r", flush=True)
        if finished == len(job_ids) or time.monotonic() > deadline:
            break
        await asyncio.sleep(s.ingest_poll_seconds)
    print()

    async with sm() as session:
        docs = {d.filename: d for d in (await session.execute(select(Document))).scalars().all()}
    job_by_file = {j.filename: j for j in jobs.values()}
    rows = []
    for path in files:
        d, j = docs.get(path.name), job_by_file.get(path.name)
        if d is None:
            rows.append(
                [path.name, "-", "-", "-", "rejected", "-", "-", "-", errors.get(path.name, "")]
            )
            continue
        pii = sum((d.pii_masked or {}).values())
        note = (j.error or j.message or "") if j else ""
        rows.append(
            [
                path.name,
                d.file_type,
                d.department,
                ", ".join(d.allowed_roles),
                LABELS.get(j.status, j.status) if j else d.status,
                d.version,
                d.page_count or "-",
                d.table_count if d.table_count is not None else "-",
                pii,
                note[:70],
            ]
        )
    print_table(
        rows,
        [
            "File",
            "Type",
            "Department",
            "Who may read",
            "Status",
            "Version",
            "Pages",
            "Tables",
            "PII masked",
            "Note",
        ],
    )
    await queue.aclose()
    await engine.dispose()
    bad = [r for r in rows if r[4] in ("FAILED", "rejected", "queued", "processing")]
    return 1 if bad else 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("folder", nargs="?", default="sample_docs")
    ap.add_argument("--no-wait", action="store_true")
    ap.add_argument("--list", action="store_true", help="only list stored documents")
    args = ap.parse_args()
    if args.list:
        sys.exit(asyncio.run(list_all()))
    sys.exit(asyncio.run(main(Path(args.folder), not args.no_wait)))
