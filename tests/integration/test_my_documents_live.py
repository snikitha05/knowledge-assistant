"""Private files end to end on the real stack (Step 9b): upload → worker → indexing in the API →
real hybrid search + re-ranker + qwen3 → checked citations.

Three throw-away users with the same roles as staff_member: alice adds a private note with a
made-up fact; alice's answer uses it and marks it as her own; bob and the admin hr_manager ask
the very same question and never get it (answer, sources and raw search); carol uploads the
same bytes and still gets her own searchable copy (no cross-user "duplicate"); after alice
deletes it, it is gone from search. Needs `make up`, `make ingest`, `make seed-users`, Ollama.
Everything it creates is removed afterwards.
"""

import asyncio
import random
import time
import uuid

import asyncpg
import pytest
from fastapi.testclient import TestClient

from app.core.access import AccessScope
from app.core.config import get_settings
from app.core.security import create_access_token
from app.main import create_app
from app.retrieval.vector_store import VectorStore

pytestmark = pytest.mark.integration
TIMEOUT_S = 300
TAG = uuid.uuid4().hex[:6]
USERS = {name: f"test-{name}-{TAG}" for name in ("alice", "bob", "carol")}
CODE = str(random.randint(2000, 8999))
NOTE = f"""<html><head><title>My allotment notes</title></head><body>
<h1>My allotment notes</h1>
<p>The padlock code for the shed on my allotment is {CODE}. I water the tomatoes on Sundays.</p>
</body></html>""".encode()
QUESTION = "What is the padlock code for the shed on my allotment?"


async def _sql(query: str, *args):
    conn = await asyncpg.connect(get_settings().postgres_dsn)
    try:
        return await conn.fetch(query, *args)
    finally:
        await conn.close()


@pytest.fixture(scope="module")
def api(live_settings):
    s = get_settings()
    ids = {}
    for name, username in USERS.items():
        rows = asyncio.run(_sql(
            "INSERT INTO users (id, username, display_name, roles, departments, is_active, is_demo)"
            " VALUES ($1, $2, $3, $4, $5, true, false) RETURNING id",
            uuid.uuid4(), username, name.title(), s.demo_roles, s.demo_departments,
        ))  # fmt: skip
        ids[name] = rows[0]["id"]
    with TestClient(create_app()) as client:
        client.user_ids = ids
        yield client
        docs = asyncio.run(_sql("SELECT id, storage_path FROM documents WHERE owner_id = ANY($1)",
                                list(ids.values())))  # fmt: skip
        store = VectorStore(settings=s)
        for d in docs:
            store.delete_document(str(d["id"]))
        asyncio.run(_sql("DELETE FROM users WHERE id = ANY($1)", list(ids.values())))
        for d in docs:
            if d["storage_path"]:
                still = asyncio.run(_sql("SELECT 1 FROM documents WHERE storage_path = $1",
                                         d["storage_path"]))  # fmt: skip
                if not still:
                    (s.upload_dir / d["storage_path"]).unlink(missing_ok=True)


def auth(name: str) -> dict:
    username = USERS.get(name, name)
    return {"Authorization": f"Bearer {create_access_token(username)}"}


def add_note(api, name: str) -> dict:
    resp = api.post("/api/v1/my/documents", headers=auth(name),
                    files={"file": ("allotment.html", NOTE)})  # fmt: skip
    assert resp.status_code == 202, resp.text
    deadline = time.monotonic() + TIMEOUT_S
    job = resp.json()
    while time.monotonic() < deadline:
        job = api.get(f"/api/v1/jobs/{job['job_id']}", headers=auth(name)).json()
        if job["status"] not in ("queued", "processing") and (
            job["searchable"] or job["status"] != "done"
        ):
            return job
        time.sleep(1)
    raise AssertionError("the upload did not finish: is the worker running?")


def ask(api, name: str) -> dict:
    resp = api.post("/api/v1/chat", headers=auth(name),
                    json={"question": QUESTION, "stream": False})  # fmt: skip
    assert resp.status_code == 200, resp.text
    body = resp.json()  # the answer itself, with conversation_id and message_id
    api.delete(f"/api/v1/conversations/{body['conversation_id']}", headers=auth(name))
    return body


def raw_owners(api, name: str) -> set[str]:
    from app.retrieval.embedder import get_embedder

    scope = AccessScope.of(name, get_settings().demo_roles, get_settings().demo_departments,
                           api.user_ids.get(name))  # fmt: skip
    emb = get_embedder().embed_query(QUESTION)
    hits = VectorStore(settings=get_settings()).hybrid_search(emb, 100, None, scope)
    return {str(h.payload.get("owner_id")) for h in hits if h.payload.get("owner_id")}


def test_private_file_is_answered_for_its_owner_only(api):
    alice_id = str(api.user_ids["alice"])
    job = add_note(api, "alice")
    assert job["status"] == "done" and job["searchable"], job

    answer = ask(api, "alice")
    assert not answer["refused"] and CODE in answer["answer"], answer["answer"]
    mine = [s for s in answer["sources"] if s["source"] == "allotment.html"]
    assert mine and all(s["mine"] for s in mine)
    assert raw_owners(api, "alice") == {alice_id}

    for other in ("bob", "hr_manager"):
        answer = ask(api, other)
        assert CODE not in answer["answer"], (other, answer["answer"])
        assert not any(s.get("mine") or s["source"] == "allotment.html"
                       for s in answer["sources"]), other  # fmt: skip
        assert alice_id not in raw_owners(api, other)

    # carol uploads the very same bytes: her own copy, not a "duplicate" of alice's.
    carol = add_note(api, "carol")
    assert carol["status"] == "done" and carol["searchable"], carol
    assert raw_owners(api, "carol") == {str(api.user_ids["carol"])}

    # alice deletes hers: gone from search, carol's copy stays.
    resp = api.delete(f"/api/v1/my/documents/{job['document_id']}", headers=auth("alice"))
    assert resp.status_code == 200, resp.text
    assert VectorStore(settings=get_settings()).count(job["document_id"]) == 0
    assert raw_owners(api, "alice") == set()
    assert raw_owners(api, "carol") == {str(api.user_ids["carol"])}
    assert CODE not in ask(api, "alice")["answer"]
