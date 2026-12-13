"""Backups of Postgres, Qdrant and the uploaded files, and a checked restore (Step 10).

One backup = one folder in `backup_dir`, named by its UTC time (20261213_023000):

    postgres.dump    pg_dump custom format (documents, users, conversations, feedback …)
    qdrant.snapshot  snapshot of the search collection (vectors + payloads)
    uploads.tar.gz   the original uploaded files (data/uploads)
    manifest.json    when, which version, SHA-256 of each file, row and point counts

Restore checks every checksum first, then restores and compares the counts with the manifest.
`check` mode restores into a scratch database and a scratch collection (then removes them), so it
proves a backup works without touching the real data. `live` mode replaces the real data.

Redis is not backed up: it holds only the job queue, caches and rate-limit counters.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

import asyncpg
import httpx

from app.core.config import Settings, get_settings
from app.core.logging import get_logger

log = get_logger(__name__)

FOLDER_FORMAT = "%Y%m%d_%H%M%S"
PG_FILE = "postgres.dump"
QDRANT_FILE = "qdrant.snapshot"
UPLOADS_FILE = "uploads.tar.gz"
MANIFEST = "manifest.json"
STATUS_FILE = "status.json"
# Rows counted before a backup and after a restore (the tables people's data lives in).
COUNTED_TABLES = ["users", "documents", "ingestion_jobs", "conversations", "messages", "feedback"]


class BackupError(RuntimeError):
    pass


# ---------------------------------------------------------------- folders and manifest


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def folder_time(folder: Path) -> datetime | None:
    try:
        return datetime.strptime(folder.name, FOLDER_FORMAT).replace(tzinfo=UTC)
    except ValueError:
        return None


def list_backups(s: Settings) -> list[Path]:
    """Complete backups (with a manifest), oldest first."""
    if not s.backup_dir.exists():
        return []
    found = [p for p in s.backup_dir.iterdir()
             if p.is_dir() and folder_time(p) and (p / MANIFEST).exists()]  # fmt: skip
    return sorted(found, key=lambda p: p.name)


def prune(s: Settings, now: datetime | None = None) -> list[Path]:
    """Delete backups older than `backup_keep_days` (the newest one is always kept)."""
    now = now or datetime.now(UTC)
    backups = list_backups(s)
    cutoff = now - timedelta(days=s.backup_keep_days)
    removed = []
    for folder in backups[:-1]:
        if folder_time(folder) < cutoff:
            shutil.rmtree(folder)
            removed.append(folder)
    # Half-written folders (a backup that crashed) older than a day go too.
    if s.backup_dir.exists():
        for folder in s.backup_dir.iterdir():
            t = folder_time(folder) if folder.is_dir() else None
            if t and not (folder / MANIFEST).exists() and t < now - timedelta(days=1):
                shutil.rmtree(folder)
                removed.append(folder)
    return removed


def resolve_folder(s: Settings, name: str) -> Path:
    """A backup folder by name or path ("latest" = the newest). Refuses anything else."""
    if not name:
        raise BackupError("Say which backup to use (a folder name from `make backups`).")
    if name == "latest":
        backups = list_backups(s)
        if not backups:
            raise BackupError(f"No backups in {s.backup_dir}.")
        return backups[-1]
    folder = Path(name)
    if not folder.is_absolute() and not folder.exists():
        folder = s.backup_dir / name
    if not (folder / MANIFEST).is_file():
        raise BackupError(f"{folder} is not a backup folder (no {MANIFEST}).")
    return folder


def verify(folder: Path) -> dict:
    """Read the manifest and check every file's SHA-256. Returns the manifest."""
    manifest = json.loads((folder / MANIFEST).read_text())
    for name, info in manifest["files"].items():
        path = folder / name
        if not path.is_file():
            raise BackupError(f"{name} is missing from {folder}.")
        if sha256_of(path) != info["sha256"]:
            raise BackupError(f"{name} in {folder} is damaged (checksum differs).")
    return manifest


# ---------------------------------------------------------------- Postgres


def pg_command(s: Settings, tool: str, args: list[str]) -> list[str]:
    """pg_dump / pg_restore / psql: inside the compose Postgres container on the Mac, else direct.
    The password never appears on the command line (PGPASSWORD in the environment)."""
    if s.backup_pg_via_docker:
        return ["docker", "compose", "exec", "-T", s.backup_compose_service, tool,
                "-U", s.postgres_user, *args]  # fmt: skip
    return [tool, "-h", s.postgres_host, "-p", str(s.postgres_port), "-U", s.postgres_user, *args]


def pg_env(s: Settings) -> dict:
    return {**os.environ, "PGPASSWORD": s.postgres_password.get_secret_value()}


def _run(cmd: list[str], s: Settings, stdin=None, stdout=None) -> None:
    proc = subprocess.run(cmd, stdin=stdin, stdout=stdout, stderr=subprocess.PIPE, env=pg_env(s))
    if proc.returncode != 0:
        err = proc.stderr.decode(errors="replace").strip()[-800:]
        raise BackupError(f"{cmd[0] if cmd[0] != 'docker' else cmd[5]} failed: {err}")


def dump_postgres(s: Settings, target: Path) -> None:
    with target.open("wb") as out:
        _run(pg_command(s, "pg_dump", ["-d", s.postgres_db, "-Fc", "--no-owner"]), s, stdout=out)


def restore_postgres(s: Settings, dump: Path, database: str) -> None:
    args = ["-d", database, "--clean", "--if-exists", "--no-owner", "--single-transaction"]
    with dump.open("rb") as inp:
        _run(pg_command(s, "pg_restore", args), s, stdin=inp)


async def _connect(s: Settings, database: str | None = None) -> asyncpg.Connection:
    return await asyncpg.connect(
        host=s.postgres_host, port=s.postgres_port, user=s.postgres_user,
        password=s.postgres_password.get_secret_value(), database=database or s.postgres_db,
    )  # fmt: skip


async def pg_counts(s: Settings, database: str | None = None) -> dict[str, int]:
    conn = await _connect(s, database)
    try:
        counts = {}
        for table in COUNTED_TABLES:
            exists = await conn.fetchval("SELECT to_regclass($1) IS NOT NULL", f"public.{table}")
            counts[table] = await conn.fetchval(f'SELECT count(*) FROM "{table}"') if exists else 0
        return counts
    finally:
        await conn.close()


async def recreate_database(s: Settings, name: str) -> None:
    conn = await _connect(s)
    try:
        await conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await conn.execute(f'CREATE DATABASE "{name}"')
    finally:
        await conn.close()


async def drop_database(s: Settings, name: str) -> None:
    conn = await _connect(s)
    try:
        await conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
    finally:
        await conn.close()


async def first_document(s: Settings, database: str | None = None) -> dict | None:
    """One known row to compare after a restore (oldest document: id, file name, checksum)."""
    conn = await _connect(s, database)
    try:
        row = await conn.fetchrow(
            "SELECT id::text AS id, filename, sha256 FROM documents ORDER BY created_at, id LIMIT 1"
        )
        return dict(row) if row else None
    finally:
        await conn.close()


# ---------------------------------------------------------------- Qdrant


class Qdrant:
    def __init__(self, s: Settings):
        self.s = s
        self.http = httpx.Client(base_url=s.qdrant_url, timeout=s.backup_qdrant_timeout_seconds)

    def close(self) -> None:
        self.http.close()

    def exists(self, collection: str) -> bool:
        r = self.http.get(f"/collections/{collection}/exists")
        r.raise_for_status()
        return bool(r.json()["result"]["exists"])

    def count(self, collection: str) -> int:
        r = self.http.post(f"/collections/{collection}/points/count", json={"exact": True})
        r.raise_for_status()
        return int(r.json()["result"]["count"])

    def snapshot_to(self, collection: str, target: Path) -> None:
        r = self.http.post(f"/collections/{collection}/snapshots", params={"wait": "true"})
        r.raise_for_status()
        name = r.json()["result"]["name"]
        try:
            with self.http.stream("GET", f"/collections/{collection}/snapshots/{name}") as resp:
                resp.raise_for_status()
                with target.open("wb") as out:
                    for chunk in resp.iter_bytes(1 << 20):
                        out.write(chunk)
        finally:  # the copy inside Qdrant's storage is not needed any more
            self.http.delete(f"/collections/{collection}/snapshots/{name}")

    def restore_from(self, collection: str, snapshot: Path) -> None:
        with snapshot.open("rb") as f:
            r = self.http.post(
                f"/collections/{collection}/snapshots/upload",
                params={"priority": "snapshot", "wait": "true"},
                files={"snapshot": (snapshot.name, f, "application/octet-stream")},
            )
        if r.status_code >= 400:
            raise BackupError(f"Qdrant restore failed: {r.status_code} {r.text[:300]}")

    def delete(self, collection: str) -> None:
        self.http.delete(f"/collections/{collection}")


# ---------------------------------------------------------------- uploaded files


def pack_uploads(source: Path, target: Path) -> int:
    files = [p for p in source.rglob("*") if p.is_file()] if source.exists() else []
    with tarfile.open(target, "w:gz") as tar:
        for p in sorted(files):
            tar.add(p, arcname=str(p.relative_to(source)))
    return len(files)


def unpack_uploads(archive: Path, target: Path) -> int:
    target.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive, "r:gz") as tar:
        members = [m for m in tar.getmembers() if m.isfile()]
        tar.extractall(target, members=members, filter="data")  # refuses ../ and links
    return len(members)


# ---------------------------------------------------------------- backup


@dataclass
class RestoreReport:
    folder: Path
    mode: str
    expected: dict
    found: dict
    problems: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems


def backup(s: Settings | None = None, now: datetime | None = None) -> Path:
    """Make one complete backup; returns its folder. A failed backup leaves no manifest."""
    s = s or get_settings()
    now = now or datetime.now(UTC)
    folder = s.backup_dir / now.strftime(FOLDER_FORMAT)
    folder.mkdir(parents=True, exist_ok=False)
    started = time.monotonic()
    counts = asyncio.run(pg_counts(s))
    known = asyncio.run(first_document(s)) if counts["documents"] else None
    dump_postgres(s, folder / PG_FILE)

    qdrant = Qdrant(s)
    try:
        points = None
        if qdrant.exists(s.qdrant_collection):
            points = qdrant.count(s.qdrant_collection)
            qdrant.snapshot_to(s.qdrant_collection, folder / QDRANT_FILE)
    finally:
        qdrant.close()

    upload_files = None
    if s.backup_include_uploads:
        upload_files = pack_uploads(s.upload_dir, folder / UPLOADS_FILE)

    files = {p.name: {"sha256": sha256_of(p), "bytes": p.stat().st_size}
             for p in sorted(folder.iterdir()) if p.is_file()}  # fmt: skip
    manifest = {
        "created": now.isoformat(),
        "app_version": s.app_version,
        "database": s.postgres_db,
        "collection": s.qdrant_collection,
        "counts": {"postgres": counts, "qdrant_points": points, "upload_files": upload_files},
        "known_document": known,
        "files": files,
        "seconds": round(time.monotonic() - started, 1),
    }
    # Written last: a folder without a manifest is an unfinished backup.
    (folder / MANIFEST).write_text(json.dumps(manifest, indent=2))
    log.info("backup_done", folder=str(folder), seconds=manifest["seconds"],
             bytes=sum(f["bytes"] for f in files.values()))  # fmt: skip
    return folder


def write_status(s: Settings, ok: bool, detail: str) -> None:
    s.backup_dir.mkdir(parents=True, exist_ok=True)
    status = {"time": datetime.now(UTC).isoformat(), "ok": ok, "detail": detail}
    (s.backup_dir / STATUS_FILE).write_text(json.dumps(status))


def healthy(s: Settings) -> bool:
    """The backup service is healthy unless its last attempt failed."""
    path = s.backup_dir / STATUS_FILE
    if not path.exists():
        return True
    return bool(json.loads(path.read_text()).get("ok"))


def next_run(s: Settings, now: datetime) -> datetime:
    run = now.replace(hour=s.backup_hour_utc, minute=s.backup_minute_utc, second=0, microsecond=0)
    return run if run > now else run + timedelta(days=1)


def due_now(s: Settings, now: datetime) -> bool:
    """At start-up: back up straight away if the newest backup is more than a day old."""
    backups = list_backups(s)
    return not backups or folder_time(backups[-1]) < now - timedelta(days=1)


def run_once(s: Settings) -> Path | None:
    try:
        folder = backup(s)
        removed = prune(s)
        write_status(s, True, f"{folder.name}; removed {len(removed)} old")
        return folder
    except Exception as exc:  # recorded for the health check, then tried again next night
        log.error("backup_failed", error=str(exc))
        write_status(s, False, str(exc)[:500])
        return None


def loop(s: Settings | None = None) -> None:  # pragma: no cover (runs forever)
    s = s or get_settings()
    if due_now(s, datetime.now(UTC)):
        run_once(s)
    while True:
        now = datetime.now(UTC)
        wait = (next_run(s, now) - now).total_seconds()
        log.info("backup_next", at=next_run(s, now).isoformat())
        time.sleep(wait)
        run_once(s)


# ---------------------------------------------------------------- restore


def compare(manifest: dict, found: dict) -> list[str]:
    problems = []
    exp = manifest["counts"]
    for table, n in exp["postgres"].items():
        if found["postgres"].get(table) != n:
            problems.append(f"{table}: {found['postgres'].get(table)} rows, backup had {n}")
    if exp["qdrant_points"] is not None and found["qdrant_points"] != exp["qdrant_points"]:
        problems.append(f"search index: {found['qdrant_points']} passages, "
                        f"backup had {exp['qdrant_points']}")  # fmt: skip
    if exp["upload_files"] is not None and found["upload_files"] != exp["upload_files"]:
        problems.append(
            f"uploaded files: {found['upload_files']}, backup had {exp['upload_files']}"
        )
    if manifest.get("known_document") and found.get("known_document") != manifest["known_document"]:
        problems.append("the reference document differs from the backup")
    return problems


def restore(folder: Path, mode: str = "check", s: Settings | None = None) -> RestoreReport:
    """Restore a backup. mode "check": into scratch copies (removed afterwards); "live": over the
    real data (stop the API and worker first)."""
    s = s or get_settings()
    if mode not in {"check", "live"}:
        raise BackupError("mode must be 'check' or 'live'")
    manifest = verify(folder)
    database = s.backup_check_database if mode == "check" else s.postgres_db
    collection = s.qdrant_collection + (s.backup_check_collection_suffix if mode == "check" else "")
    if mode == "check" and database == s.postgres_db:
        raise BackupError("the check database must not be the real database")

    qdrant = Qdrant(s)
    scratch_uploads = Path(tempfile.mkdtemp(prefix="restore_uploads_")) if mode == "check" else None
    try:
        if mode == "check":
            asyncio.run(recreate_database(s, database))
            if qdrant.exists(collection):
                qdrant.delete(collection)
        restore_postgres(s, folder / PG_FILE, database)
        if (folder / QDRANT_FILE).exists():
            qdrant.restore_from(collection, folder / QDRANT_FILE)
        upload_files = None
        if (folder / UPLOADS_FILE).exists():
            upload_files = unpack_uploads(folder / UPLOADS_FILE, scratch_uploads or s.upload_dir)
        found = {
            "postgres": asyncio.run(pg_counts(s, database)),
            "qdrant_points": qdrant.count(collection) if qdrant.exists(collection) else None,
            "upload_files": upload_files,
            "known_document": asyncio.run(first_document(s, database)),
        }
        report = RestoreReport(folder, mode, manifest["counts"], found, compare(manifest, found))
        if mode == "live":
            _new_index_version(s)
        log.info("restore_done", folder=str(folder), mode=mode, ok=report.ok,
                 problems=report.problems)  # fmt: skip
        return report
    finally:
        if mode == "check":
            asyncio.run(drop_database(s, database))
            qdrant.delete(collection)
            shutil.rmtree(scratch_uploads, ignore_errors=True)
        qdrant.close()


def _new_index_version(s: Settings) -> None:
    """After a live restore, cached search results from before are not used again."""
    import redis

    try:
        r = redis.Redis.from_url(s.redis_url)
        r.incr(s.retrieval_index_version_key)
        r.close()
    except Exception as exc:  # the cache expires by itself (retrieval_cache_ttl_seconds)
        log.warning("restore_cache_not_cleared", error=str(exc))
