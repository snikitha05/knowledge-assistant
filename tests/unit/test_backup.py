"""Step 10: backup folders, retention, checksums, commands and restore comparison (no services)."""

import io
import json
import tarfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from app.core.config import Settings
from app.ops import backup as b


def settings(tmp_path: Path, **kw) -> Settings:
    return Settings(_env_file=None, backup_dir=tmp_path / "backups", postgres_user="knowledge",
                    postgres_password="s3cret-value", **kw)  # fmt: skip


def make_backup(s: Settings, when: datetime, complete: bool = True) -> Path:
    folder = s.backup_dir / when.strftime(b.FOLDER_FORMAT)
    folder.mkdir(parents=True)
    (folder / b.PG_FILE).write_bytes(b"dump")
    if complete:
        files = {b.PG_FILE: {"sha256": b.sha256_of(folder / b.PG_FILE), "bytes": 4}}
        (folder / b.MANIFEST).write_text(json.dumps({"files": files, "counts": {}}))
    return folder


def test_prune_keeps_seven_days_and_always_the_newest(tmp_path):
    s = settings(tmp_path, backup_keep_days=7)
    now = datetime(2026, 12, 20, 3, 0, tzinfo=UTC)
    old = [make_backup(s, now - timedelta(days=d)) for d in (10, 9, 8)]
    recent = [make_backup(s, now - timedelta(days=d)) for d in (6, 1)]
    crashed = make_backup(s, now - timedelta(days=2), complete=False)
    removed = b.prune(s, now)
    assert set(removed) == {*old, crashed}
    assert b.list_backups(s) == recent

    s2 = settings(tmp_path / "other", backup_keep_days=7)
    only = make_backup(s2, now - timedelta(days=30))
    assert b.prune(s2, now) == [] and b.list_backups(s2) == [only]  # never delete the last one


def test_resolve_folder(tmp_path):
    s = settings(tmp_path)
    with pytest.raises(b.BackupError):
        b.resolve_folder(s, "latest")
    first = make_backup(s, datetime(2026, 12, 1, tzinfo=UTC))
    last = make_backup(s, datetime(2026, 12, 2, tzinfo=UTC))
    assert b.resolve_folder(s, "latest") == last
    assert b.resolve_folder(s, first.name) == first
    for bad in ("", "nope", str(tmp_path)):
        with pytest.raises(b.BackupError):
            b.resolve_folder(s, bad)


def test_verify_detects_a_damaged_or_missing_file(tmp_path):
    s = settings(tmp_path)
    folder = make_backup(s, datetime(2026, 12, 1, tzinfo=UTC))
    assert b.verify(folder)["files"]
    (folder / b.PG_FILE).write_bytes(b"dumq")
    with pytest.raises(b.BackupError, match="damaged"):
        b.verify(folder)
    (folder / b.PG_FILE).unlink()
    with pytest.raises(b.BackupError, match="missing"):
        b.verify(folder)


def test_pg_commands_never_contain_the_password(tmp_path):
    mac = settings(tmp_path, backup_pg_via_docker=True)
    cmd = b.pg_command(mac, "pg_dump", ["-d", "knowledge"])
    assert cmd[:6] == ["docker", "compose", "exec", "-T", "postgres", "pg_dump"]
    server = settings(tmp_path, backup_pg_via_docker=False, postgres_host="postgres")
    cmd2 = b.pg_command(server, "pg_restore", ["-d", "x"])
    assert cmd2[:3] == ["pg_restore", "-h", "postgres"]
    for c in (cmd, cmd2):
        assert "s3cret-value" not in " ".join(c)
    assert b.pg_env(server)["PGPASSWORD"] == "s3cret-value"


def test_uploads_round_trip_and_unsafe_archives_are_refused(tmp_path):
    src = tmp_path / "uploads"
    (src / "aa").mkdir(parents=True)
    (src / "aa" / "file.pdf").write_bytes(b"%PDF")
    (src / "b.csv").write_text("a,b")
    archive = tmp_path / "u.tar.gz"
    assert b.pack_uploads(src, archive) == 2
    assert b.unpack_uploads(archive, tmp_path / "out") == 2
    assert (tmp_path / "out" / "aa" / "file.pdf").read_bytes() == b"%PDF"
    assert b.pack_uploads(tmp_path / "missing", tmp_path / "empty.tar.gz") == 0

    evil = tmp_path / "evil.tar.gz"
    with tarfile.open(evil, "w:gz") as tar:
        data = b"x"
        info = tarfile.TarInfo("../escaped.txt")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    with pytest.raises(tarfile.TarError):
        b.unpack_uploads(evil, tmp_path / "safe")
    assert not (tmp_path / "escaped.txt").exists()


def test_compare_lists_every_difference():
    manifest = {"counts": {"postgres": {"users": 2, "documents": 16}, "qdrant_points": 82,
                           "upload_files": 16},
                "known_document": {"id": "1", "filename": "a.pdf", "sha256": "x"}}  # fmt: skip
    same = {"postgres": {"users": 2, "documents": 16}, "qdrant_points": 82, "upload_files": 16,
            "known_document": {"id": "1", "filename": "a.pdf", "sha256": "x"}}  # fmt: skip
    assert b.compare(manifest, same) == []
    other = {**same, "postgres": {"users": 2, "documents": 15}, "qdrant_points": 80,
             "upload_files": 3, "known_document": None}  # fmt: skip
    problems = b.compare(manifest, other)
    assert len(problems) == 4 and any("documents" in p for p in problems)


def test_schedule_and_health(tmp_path):
    s = settings(tmp_path, backup_hour_utc=2, backup_minute_utc=30)
    before = datetime(2026, 12, 13, 1, 0, tzinfo=UTC)
    after = datetime(2026, 12, 13, 3, 0, tzinfo=UTC)
    assert b.next_run(s, before) == datetime(2026, 12, 13, 2, 30, tzinfo=UTC)
    assert b.next_run(s, after) == datetime(2026, 12, 14, 2, 30, tzinfo=UTC)
    assert b.due_now(s, after)  # no backups yet
    make_backup(s, after - timedelta(hours=3))
    assert not b.due_now(s, after)
    assert b.due_now(s, after + timedelta(days=2))
    assert b.healthy(s)
    b.write_status(s, False, "pg_dump failed")
    assert not b.healthy(s)
    b.write_status(s, True, "ok")
    assert b.healthy(s)


def test_restore_refuses_bad_mode_and_check_over_real_database(tmp_path):
    s = settings(tmp_path)
    folder = make_backup(s, datetime(2026, 12, 1, tzinfo=UTC))
    with pytest.raises(b.BackupError):
        b.restore(folder, "sideways", s)
    same = settings(tmp_path, backup_check_database="knowledge", postgres_db="knowledge")
    with pytest.raises(b.BackupError, match="real database"):
        b.restore(folder, "check", same)


def test_failed_backup_is_recorded_for_the_health_check(tmp_path, monkeypatch):
    s = settings(tmp_path)

    def boom(_s):
        raise b.BackupError("postgres unreachable")

    monkeypatch.setattr(b, "backup", boom)
    assert b.run_once(s) is None
    assert not b.healthy(s)
