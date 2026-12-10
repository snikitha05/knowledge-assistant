"""Real path: API upload -> Redis queue -> worker container -> Postgres. Needs `make up`.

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
from app.main import create_app

pytestmark = pytest.mark.integration
TIMEOUT_S = 300


@pytest.fixture(scope="module")
def api():
    created: list[str] = []
    with TestClient(create_app()) as client:
        client.created = created
        yield client
        # Clean up: delete the test documents (their jobs go with them) and stored files.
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


def wait_for(api, job_id: str) -> dict:
    deadline = time.monotonic() + TIMEOUT_S
    while time.monotonic() < deadline:
        job = api.get(f"/jobs/{job_id}").json()
        if job["status"] not in ("queued", "processing"):
            return job
        time.sleep(1)
    raise AssertionError(f"job {job_id} did not finish in {TIMEOUT_S}s: is the worker running?")


def upload(api, name: str, data: bytes, department="Finance", roles="all") -> dict:
    resp = api.post(
        "/documents",
        files={"file": (name, data)},
        data={"department": department, "allowed_roles": roles},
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

    job = wait_for(api, upload(api, name, data, roles="finance,admin")["job_id"])
    assert job["status"] == "done", job

    docs = {d["filename"]: d for d in api.get("/documents").json()}
    doc = docs[name]
    assert doc["status"] == "done" and doc["version"] == 1
    assert doc["department"] == "Finance" and doc["allowed_roles"] == ["admin", "finance"]
    preview = api.get(f"/documents/{doc['id']}/preview").text
    assert f"| laptop {tag} | 1200 |" in preview

    again = wait_for(api, upload(api, name, data, roles="finance,admin")["job_id"])
    assert again["status"] == "skipped_unchanged"
    assert again["status_label"] == "unchanged, skipped"
    doc2 = next(d for d in api.get("/documents").json() if d["filename"] == name)
    assert doc2["last_upload"] == "unchanged, skipped"
    assert doc2["version"] == 1 and doc2["updated_at"] == doc["updated_at"]


def test_scanned_image_is_ocrd_by_the_worker(api):
    # Letters only: OCR can confuse 0/O and 1/I, which would make the check flaky.
    code = "".join(random.choice("ACEFHKMNPRTWXY") for _ in range(6))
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
    preview = api.get(f"/documents/{body['document_id']}/preview").text
    assert f"Reference {code}" in preview
    assert "3 March 2027" in preview
