""" "My documents" and Sign up (Step 9b) on a real Postgres (`knowledge_test`), with a fake queue.

- every logged-in user can add private files; nobody else (admins included) can list, open,
  download (also with a signed link), delete them or follow their upload job;
- the same file name may exist once per user and once among company documents;
- limits per user (file size, number of files, total storage; smaller for demo accounts),
  file-type checks, replacing a file, deleting one's own file;
- sign-up with the invite code makes a demo account (staff_member's access), refusals,
  the cap on demo accounts, expiry, and the cleanup of expired accounts with their files.
The search side of privacy is tested in tests/unit/test_my_documents_access.py (filter) and
tests/integration/test_my_documents_live.py (real worker, models and Qdrant).
"""
# ruff: noqa: F811  (the `env` fixture is imported from test_api_v1_db)

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import SecretStr
from sqlalchemy import select

from app.api.demo_cleanup import cleanup_expired_demo_users
from app.core.config import get_settings
from app.core.models import Document, IngestionJob, User
from app.core.security import create_file_token
from tests.conftest import TEST_JWT_SECRET
from tests.integration.test_api_v1_db import demo_password, env, login  # noqa: F401

pytestmark = pytest.mark.integration
CODE = "TEST-CODE-1234"
CSV = b"name,value\nalpha,1\nbeta,2\n"
PDF = b"%PDF-1.4\n% fake but with a proper header\n"


@pytest.fixture(scope="module")
def api_settings(test_db_settings):
    """Overrides the fixture of the same name used by `env`."""
    tag = uuid.uuid4().hex[:8]
    return test_db_settings.model_copy(update={
        "jwt_secret": SecretStr(TEST_JWT_SECRET), "bcrypt_rounds": 4,
        "auto_index_after_upload": False,
        "retrieval_cache_prefix": f"test:{tag}:cache:",
        "retrieval_index_version_key": f"test:{tag}:index_version",
        "signup_invite_code": SecretStr(CODE),
        "my_docs_max_files": 3, "my_docs_max_file_mb": 0.01, "my_docs_max_total_mb": 0.02,
        "demo_my_docs_max_files": 2, "demo_my_docs_max_file_mb": 0.005,
        "demo_my_docs_max_total_mb": 0.008, "signup_max_demo_users": 1000,
    })  # fmt: skip


@pytest.fixture(autouse=True)
def generous_rate_limits(monkeypatch):
    monkeypatch.setattr(get_settings(), "rate_limit_signup_ip", "1000/hour")
    monkeypatch.setattr(get_settings(), "rate_limit_my_upload_user", "1000/minute")


async def add_mine(api, headers, name="notes.csv", data=CSV):
    return await api.post("/api/v1/my/documents", headers=headers, files={"file": (name, data)})


async def finish_job(sm, job_id: str, status="done") -> None:
    async with sm() as s:
        job = await s.get(IngestionJob, uuid.UUID(job_id))
        job.status = status
        doc = await s.get(Document, job.document_id)
        doc.status, doc.version = ("done", 1) if status == "done" else (status, doc.version)
        doc.storage_path = doc.storage_path or job.storage_path
        await s.commit()


async def signup(api, username, password="long-enough-pw", code=CODE, display_name=None):
    return await api.post("/api/v1/auth/signup", json={
        "username": username, "password": password, "invite_code": code,
        "display_name": display_name})  # fmt: skip


def bearer(resp) -> dict:
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def new_name(prefix="demo") -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


# ---------- privacy ----------


async def test_private_file_is_invisible_to_everyone_else(env):
    api, _, sm = env
    staff = await login(api, "staff_member", demo_password("staff_member"))
    hr = await login(api, "hr_manager", demo_password("hr_manager"))  # admin, every department
    other = bearer(await signup(api, new_name()))
    resp = await add_mine(api, staff)
    assert resp.status_code == 202, resp.text
    job = resp.json()
    doc_id, job_id = job["document_id"], job["job_id"]

    async with sm() as s:
        doc = await s.get(Document, uuid.UUID(doc_id))
        owner = (await s.execute(select(User).where(User.username == "staff_member"))).scalar_one()
        stored_job = await s.get(IngestionJob, uuid.UUID(job_id))
    assert doc.owner_id == owner.id and stored_job.owner_id == owner.id
    assert doc.department == "Personal" and doc.allowed_roles == []
    await finish_job(sm, job_id)

    # The owner sees it everywhere.
    mine = (await api.get("/api/v1/my/documents", headers=staff)).json()
    assert [d["id"] for d in mine["documents"]] == [doc_id]
    assert mine["usage"]["files"] == 1 and mine["usage"]["bytes"] == len(CSV)
    listed = {d["id"]: d for d in (await api.get("/api/v1/documents", headers=staff)).json()}
    assert listed[doc_id]["private"] is True
    assert (await api.get(f"/api/v1/documents/{doc_id}", headers=staff)).status_code == 200
    assert (await api.get(f"/api/v1/jobs/{job_id}", headers=staff)).status_code == 200

    # Nobody else does: not an admin with every department, not another user.
    for headers, who in [(hr, "hr_manager"), (other, None)]:
        listed = (await api.get("/api/v1/documents", headers=headers)).json()
        assert doc_id not in {d["id"] for d in listed}
        assert (await api.get("/api/v1/my/documents", headers=headers)).json()["documents"] == []
        for path in ["", "/preview", "/file"]:
            r = await api.get(f"/api/v1/documents/{doc_id}{path}", headers=headers)
            assert r.status_code == 404, (path, r.status_code)
        assert (await api.get(f"/api/v1/jobs/{job_id}", headers=headers)).status_code == 404
        assert (await api.delete(f"/api/v1/my/documents/{doc_id}", headers=headers)
                ).status_code == 404  # fmt: skip
        if who:  # a signed link made for the admin opens nothing either
            sig = create_file_token(who, doc_id)
            r = await api.get(f"/api/v1/documents/{doc_id}/file", params={"sig": sig})
            assert r.status_code == 404
    # The admin delete route doesn't reach private files either.
    assert (await api.delete(f"/api/v1/documents/{doc_id}", headers=hr)).status_code == 404
    async with sm() as s:
        assert await s.get(Document, uuid.UUID(doc_id)) is not None


async def test_same_file_name_per_user_and_company(env, queue):
    api, _, sm = env
    staff = await login(api, "staff_member", demo_password("staff_member"))
    hr = await login(api, "hr_manager", demo_password("hr_manager"))
    files, form = {"file": ("shared.csv", CSV)}, {"department": "IT"}
    company = await api.post("/api/v1/documents/upload", headers=hr, files=files, data=form)
    a = await add_mine(api, staff, "shared.csv")
    b = await add_mine(api, hr, "shared.csv")
    assert {company.status_code, a.status_code, b.status_code} == {202}
    ids = {company.json()["document_id"], a.json()["document_id"], b.json()["document_id"]}
    assert len(ids) == 3
    async with sm() as s:
        docs = (
            await s.execute(select(Document).where(Document.filename == "shared.csv"))
        ).scalars()
        assert sorted(str(d.owner_id is not None) for d in docs) == ["False", "True", "True"]


# ---------- limits and file types ----------


async def test_limits_type_checks_and_replacing(env):
    api, _, sm = env
    staff = await login(api, "staff_member", demo_password("staff_member"))
    limits = (await api.get("/api/v1/auth/me", headers=staff)).json()["my_documents_limits"]
    assert limits["max_files"] == 3

    too_big = b"a,b\n" + b"1,2\n" * 4000  # > 0.01 MB
    r = await add_mine(api, staff, "big.csv", too_big)
    assert r.status_code == 413 and "limit" in r.json()["detail"]

    for name, data in [("virus.exe", b"MZ\x90\x00"), ("fake.pdf", b"MZ\x90\x00binary"),
                       ("fake.docx", b"PK\x03\x04nope"), ("empty.csv", b"")]:  # fmt: skip
        r = await add_mine(api, staff, name, data)
        assert r.status_code == 400, (name, r.status_code, r.text)

    for i in range(3):
        assert (await add_mine(api, staff, f"f{i}.csv")).status_code == 202
    r = await add_mine(api, staff, "f3.csv")
    assert r.status_code == 413 and "3 of 3 files" in r.json()["detail"]
    r = await add_mine(api, staff, "f0.csv", CSV + b"gamma,3\n")  # replacing is not an extra file
    assert r.status_code == 202, r.text
    usage = (await api.get("/api/v1/my/documents", headers=staff)).json()["usage"]
    assert usage["files"] == 3 and usage["bytes"] == 3 * len(CSV) + len(b"gamma,3\n")

    # Total storage: 0.02 MB. Replace two files with ~7 KB each: the third pushes it over.
    seven_kb = b"a,b\n" + b"1,2\n" * 1750
    assert (await add_mine(api, staff, "f1.csv", seven_kb)).status_code == 202
    assert (await add_mine(api, staff, "f2.csv", seven_kb)).status_code == 202
    r = await add_mine(api, staff, "f0.csv", seven_kb)
    assert r.status_code == 413 and "storage" in r.json()["detail"]


async def test_demo_accounts_get_smaller_limits(env):
    api, _, _ = env
    demo = bearer(await signup(api, new_name()))
    limits = (await api.get("/api/v1/auth/me", headers=demo)).json()["my_documents_limits"]
    assert limits["max_files"] == 2
    assert (await add_mine(api, demo, "a.csv")).status_code == 202
    assert (await add_mine(api, demo, "b.pdf", PDF)).status_code == 202
    assert (await add_mine(api, demo, "c.csv")).status_code == 413


async def test_delete_my_document(env):
    api, _, sm = env
    staff = await login(api, "staff_member", demo_password("staff_member"))
    job = (await add_mine(api, staff, "delete-me.csv")).json()
    doc_id = job["document_id"]
    r = await api.delete(f"/api/v1/my/documents/{doc_id}", headers=staff)
    assert r.status_code == 409  # still queued: the worker may be reading it
    await finish_job(sm, job["job_id"])
    r = await api.delete(f"/api/v1/my/documents/{doc_id}", headers=staff)
    assert r.status_code == 200 and r.json()["files_removed"] == 1
    assert (await api.delete(f"/api/v1/my/documents/{doc_id}", headers=staff)).status_code == 404
    assert (await api.get("/api/v1/my/documents", headers=staff)).json()["documents"] == []


# ---------- sign up ----------


async def test_signup_makes_a_demo_account(env):
    api, _, sm = env
    assert (await api.get("/api/v1/auth/signup")).json()["open"] is True
    name = new_name()
    r = await signup(api, name.upper(), display_name="  New   Person ")
    assert r.status_code == 201, r.text
    user = r.json()["user"]
    assert user["username"] == name and user["display_name"] == "New Person"
    assert user["is_demo"] is True and user["roles"] == ["staff"]
    assert user["departments"] == ["General", "IT"] and user["can_manage_documents"] is False
    me = (await api.get("/api/v1/auth/me", headers=bearer(r))).json()
    assert me["expires_at"] and me["is_demo"]
    await login(api, name, "long-enough-pw")  # the normal login works too
    async with sm() as s:
        row = (await s.execute(select(User).where(User.username == name))).scalar_one()
        assert row.password_hash and row.password_hash != "long-enough-pw"
        assert timedelta(days=6) < row.expires_at - datetime.now(UTC) <= timedelta(days=7)


@pytest.mark.parametrize("kwargs,status,words", [
    ({"code": "WRONG-CODE"}, 403, "invite code"),
    ({"code": ""}, 403, "invite code"),
    ({"code": " test-code-1234 "}, 201, None),  # spaces and case don't matter
    ({"password": "short"}, 422, "password"),
    ({"username": "x"}, 422, "username"),
    ({"username": "has spaces"}, 422, "username"),
    ({"username": "hr_manager"}, 409, "taken"),
])  # fmt: skip
async def test_signup_refusals(env, kwargs, status, words):
    api, _, _ = env
    args = {"username": new_name(), **kwargs}
    r = await signup(api, args.pop("username"), **args)
    assert r.status_code == status, r.text
    if words:
        assert words in r.json()["detail"].lower()


async def test_signup_closed_without_a_code_and_capped(env, api_settings, monkeypatch):
    api, _, _ = env
    monkeypatch.setattr(api_settings, "signup_invite_code", SecretStr(""))
    assert (await api.get("/api/v1/auth/signup")).json()["open"] is False
    r = await signup(api, new_name(), code="")
    assert r.status_code == 403 and "closed" in r.json()["detail"]
    monkeypatch.setattr(api_settings, "signup_invite_code", SecretStr(CODE))
    monkeypatch.setattr(api_settings, "signup_max_demo_users", 0)
    r = await signup(api, new_name())
    assert r.status_code == 403 and "no free demo accounts" in r.json()["detail"]


async def test_expired_demo_account_is_locked_out_then_cleaned_up(env, api_settings):
    api, _, sm = env
    name, keep = new_name("old"), new_name("new")
    r = await signup(api, name)
    headers = bearer(r)
    kept_headers = bearer(await signup(api, keep))
    job = (await add_mine(api, headers, "mine.csv")).json()
    await finish_job(sm, job["job_id"])
    kept_job = (await add_mine(api, kept_headers, "mine.csv")).json()
    async with sm() as s:
        user = (await s.execute(select(User).where(User.username == name))).scalar_one()
        user.expires_at = datetime.now(UTC) - timedelta(minutes=1)
        await s.commit()
    assert (await api.get("/api/v1/auth/me", headers=headers)).status_code == 401
    r = await api.post("/api/v1/auth/login", data={"username": name, "password": "long-enough-pw"})
    assert r.status_code == 401 and "expired" in r.json()["detail"]

    class Store:
        deleted: list[str] = []

        def delete_document(self, doc_id):
            self.deleted.append(doc_id)

    store = Store()
    removed = await cleanup_expired_demo_users(sm, api_settings, store=store)
    assert (name, 1) in removed and all(u != keep for u, _ in removed)
    assert set(store.deleted) == {job["document_id"]}
    async with sm() as s:
        assert (await s.execute(select(User).where(User.username == name))).first() is None
        assert await s.get(Document, uuid.UUID(job["document_id"])) is None
        assert await s.get(Document, uuid.UUID(kept_job["document_id"])) is not None
