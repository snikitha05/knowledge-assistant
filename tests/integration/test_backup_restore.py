"""Step 10: a real backup and restore against the running Postgres and Qdrant (`make up`).

Everything happens in throw-away copies: the test database `knowledge_test` (from conftest), a
test collection and a temporary backup folder. The real data is only read (backup of it), never
changed: its restore check goes into scratch copies.
"""

import asyncio
import uuid

import asyncpg
import pytest
from qdrant_client import QdrantClient, models

from app.core.config import get_settings
from app.ops import backup as b

pytestmark = pytest.mark.integration


def _settings(base, tmp_path, **kw):
    return base.model_copy(update={"backup_dir": tmp_path / "backups", **kw})


async def _sql(s, query, *args):
    conn = await asyncpg.connect(host=s.postgres_host, port=s.postgres_port, user=s.postgres_user,
                                 password=s.postgres_password.get_secret_value(),
                                 database=s.postgres_db)  # fmt: skip
    try:
        return await conn.fetch(query, *args)
    finally:
        await conn.close()


def test_backup_of_the_real_data_restores_into_scratch_copies(tmp_path):
    s = _settings(get_settings(), tmp_path)
    before = asyncio.run(b.pg_counts(s))
    folder = b.backup(s)
    manifest = b.verify(folder)
    assert manifest["counts"]["postgres"] == before
    report = b.restore(folder, "check", s)
    assert report.ok, report.problems
    # the scratch copies are gone and the real data is unchanged
    q = b.Qdrant(s)
    try:
        assert not q.exists(s.qdrant_collection + s.backup_check_collection_suffix)
    finally:
        q.close()
    assert asyncio.run(b.pg_counts(s)) == before
    names = [r["datname"] for r in asyncio.run(_sql(s, "SELECT datname FROM pg_database"))]
    assert s.backup_check_database not in names


def test_live_restore_brings_back_deleted_data(tmp_path, test_db_settings):
    """Live mode on the test database + a test collection: delete, restore, it's back."""
    collection = f"test_restore_{uuid.uuid4().hex[:8]}"
    uploads = tmp_path / "uploads"
    (uploads / "ab").mkdir(parents=True)
    (uploads / "ab" / "file.pdf").write_bytes(b"%PDF-1.7 test")
    s = _settings(test_db_settings, tmp_path, qdrant_collection=collection, upload_dir=uploads,
                  retrieval_index_version_key=f"test:{collection}:v")  # fmt: skip
    user = f"restore_{uuid.uuid4().hex[:6]}"
    asyncio.run(_sql(s, "INSERT INTO users (id, username, roles, departments, is_active, is_demo) "
                        "VALUES ($1, $2, '{staff}', '{General}', true, false)",
                     uuid.uuid4(), user))  # fmt: skip
    client = QdrantClient(url=s.qdrant_url)
    client.create_collection(collection, vectors_config=models.VectorParams(
        size=4, distance=models.Distance.COSINE))  # fmt: skip
    points = [models.PointStruct(id=i, vector=[1.0, 0, 0, float(i)], payload={"n": i})
              for i in range(1, 6)]  # fmt: skip
    client.upsert(collection, points)
    try:
        folder = b.backup(s)
        # the accident: a user, two passages and the uploaded file are deleted
        asyncio.run(_sql(s, "DELETE FROM users WHERE username = $1", user))
        client.delete(collection, points_selector=models.PointIdsList(points=[1, 2]))
        (uploads / "ab" / "file.pdf").unlink()

        report = b.restore(folder, "live", s)
        assert report.ok, report.problems
        assert asyncio.run(_sql(s, "SELECT 1 FROM users WHERE username = $1", user))
        assert client.count(collection, exact=True).count == 5
        assert (uploads / "ab" / "file.pdf").read_bytes() == b"%PDF-1.7 test"
    finally:
        client.delete_collection(collection)
        asyncio.run(_sql(s, "DELETE FROM users WHERE username = $1", user))


def test_a_damaged_backup_is_refused_before_anything_changes(tmp_path):
    s = _settings(get_settings(), tmp_path)
    folder = b.backup(s)
    with (folder / b.PG_FILE).open("r+b") as f:
        f.seek(100)
        f.write(b"XXXX")
    with pytest.raises(b.BackupError, match="damaged"):
        b.restore(folder, "check", s)
