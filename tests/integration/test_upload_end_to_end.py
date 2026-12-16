"""Real path: API upload (logged in as hr_manager) -> Redis queue -> worker container ->
Postgres -> automatic indexing in the API -> searchable -> DELETE removes it everywhere.
Needs `make up` and `make seed-users`.

Each test uploads uniquely named files to the real database and removes them afterwards.
"""

import io
import random
import time
import uuid

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw, ImageFont

from app.core.config import get_settings
from app.core.security import create_access_token
from app.main import create_app

pytestmark = pytest.mark.integration
TIMEOUT_S = 300
OCR_SAFE_DIGITS = "23456789"


@pytest.fixture(scope="module")
def api():
    created: list[str] = []
    with TestClient(create_app()) as client:
        client.created = created
        yield client
        # Clean up: delete through the API (search index, files, cache), then anything left.
        for doc_id in created:
            client.delete(f"/api/v1/documents/{doc_id}", headers=auth())
        import asyncio

        import asyncpg

        async def cleanup():
            conn = await asyncpg.connect(get_settings().postgres_dsn)
            try:
                rows = await conn.fetch(
                    "DELETE FROM documents WHERE id = ANY($1::uuid[]) RETURNING storage_path",
                    created,
                )
            finally:
                await conn.close()
            for r in rows:
                if r["storage_path"]:
                    (get_settings().upload_dir / r["storage_path"]).unlink(missing_ok=True)

        asyncio.run(cleanup())


def auth(user: str = "hr_manager") -> dict:
    return {"Authorization": f"Bearer {create_access_token(user)}"}


def wait_for(api, job_id: str, searchable: bool = False) -> dict:
    deadline = time.monotonic() + TIMEOUT_S
    while time.monotonic() < deadline:
        job = api.get(f"/api/v1/jobs/{job_id}", headers=auth()).json()
        if job["status"] not in ("queued", "processing") and (
            not searchable or job["searchable"] or job["status"] != "done"
        ):
            return job
        time.sleep(1)
    raise AssertionError(f"job {job_id} did not finish in {TIMEOUT_S}s: is the worker running?")


def upload(api, name: str, data: bytes, department="Finance", roles="all") -> dict:
    resp = api.post(
        "/api/v1/documents/upload",
        files={"file": (name, data)},
        data={"department": department, "allowed_roles": roles},
        headers=auth(),
    )
    assert resp.status_code == 202, resp.text
    body = resp.json()
    assert body["status"] == "queued"  # the API only queues; the worker does the work
    api.created.append(body["document_id"])
    return body


def test_csv_upload_is_processed_then_skipped_when_unchanged(api):
    tag = uuid.uuid4().hex[:8]
    name = f"e2e_{tag}.csv"
    data = f"item,cost\nlaptop {tag},1200\nmonitor {tag},300\n".encode()

    job = wait_for(api, upload(api, name, data, roles="finance,admin")["job_id"], searchable=True)
    assert job["status"] == "done" and job["searchable"], job  # indexed automatically

    docs = {d["filename"]: d for d in api.get("/api/v1/documents", headers=auth()).json()}
    doc = docs[name]
    assert doc["status"] == "done" and doc["version"] == 1 and doc["chunks"] >= 1
    assert doc["department"] == "Finance" and doc["allowed_roles"] == ["admin", "finance"]
    preview = api.get(f"/api/v1/documents/{doc['id']}/preview", headers=auth()).text
    assert f"| laptop {tag} | 1200 |" in preview
    staff_docs = api.get("/api/v1/documents", headers=auth("staff_member")).json()
    assert name not in {d["filename"] for d in staff_docs}  # Finance, finance/admin only

    again = wait_for(api, upload(api, name, data, roles="finance,admin")["job_id"])
    assert again["status"] == "skipped_unchanged"
    assert again["status_label"] == "unchanged, skipped"
    doc2 = next(d for d in api.get("/api/v1/documents", headers=auth()).json()
                if d["filename"] == name)  # fmt: skip
    assert doc2["last_upload"] == "unchanged, skipped"
    assert doc2["version"] == 1 and doc2["updated_at"] == doc["updated_at"]

    # Delete: gone from the list, the search index and the disk.
    from app.retrieval.vector_store import VectorStore

    assert VectorStore().count(doc["id"]) >= 1
    resp = api.delete(f"/api/v1/documents/{doc['id']}", headers=auth())
    assert resp.status_code == 200 and resp.json()["deleted"]
    assert VectorStore().count(doc["id"]) == 0
    assert api.get(f"/api/v1/documents/{doc['id']}", headers=auth()).status_code == 404
    api.created.remove(doc["id"])


def test_scanned_image_is_ocrd_by_the_worker(api):
    # The random code makes every upload unique (same text = duplicate, not processed again).
    # Digits 2-9 only: measured in the worker, Tesseract misread 8 of 1,200 random letter codes
    # (M -> U, X -> K, W -> IW, a space inside TT) and 0 of 1,200 digit codes; 0 and 1 are left
    # out because they look like O and I.
    code = "".join(random.choice(OCR_SAFE_DIGITS) for _ in range(6))
    img = Image.new("RGB", (1400, 500), "white")
    draw = ImageDraw.Draw(img)
    font = ImageFont.load_default(size=48)
    draw.text((60, 80), "FACILITIES NOTICE", fill="black", font=font)
    draw.text((60, 200), f"Reference {code}", fill="black", font=font)
    draw.text((60, 320), "The car park closes on 3 March 2027.", fill="black", font=font)
    buf = io.BytesIO()
    img.save(buf, format="PNG")

    body = upload(api, f"e2e_scan_{code}.png", buf.getvalue(), department="General")
    job = wait_for(api, body["job_id"])
    assert job["status"] == "done", job
    preview = api.get(f"/api/v1/documents/{body['document_id']}/preview", headers=auth()).text
    assert f"Reference {code}" in preview
    assert "3 March 2027" in preview
