"""Step 5 API on a real Postgres (`knowledge_test`): login, chat saved in conversations with
history for follow-ups, conversation privacy, feedback stored/updated, document visibility,
upload and delete roles. The answer pipeline is a fast stub here (test_api_v1_live.py uses the
real one)."""

import uuid

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import select

from app.api import deps
from app.core.access import seed_users
from app.core.config import get_settings
from app.core.db import get_session
from app.core.models import Document, Feedback, Message, User
from app.core.queue import get_queue
from app.main import create_app
from app.observability.tracing import Tracer
from tests.conftest import TEST_JWT_SECRET

pytestmark = pytest.mark.integration


class StubAnswerer:
    def __init__(self):
        self.histories = []

    async def stream(self, question, scope, history=None, trace=None):
        self.histories.append(history)
        yield {"type": "retrieval", "standalone_question": question, "rewritten": False,
               "passages": 1}  # fmt: skip
        text = f"Answer to: {question} [S1]."
        yield {"type": "token", "text": text}
        yield {"type": "done", "answer": {
            "question": question, "standalone_question": question, "answer": text,
            "refused": False, "reason": "", "prompt": "answer@1", "timings_ms": {"total": 1},
            "sources": [{"id": "S1", "doc_id": "d1", "source": "x.pdf", "title": "X", "page": 1,
                         "heading_path": ["X"], "url": "/api/v1/documents/d1/file",
                         "snippet": "s", "text": "t"}]}}  # fmt: skip


@pytest.fixture(scope="module")
def api_settings(test_db_settings):
    tag = uuid.uuid4().hex[:8]
    return test_db_settings.model_copy(update={
        "jwt_secret": SecretStr(TEST_JWT_SECRET), "bcrypt_rounds": 4,
        "auto_index_after_upload": False,
        "retrieval_cache_prefix": f"test:{tag}:cache:",
        "retrieval_index_version_key": f"test:{tag}:index_version",
    })  # fmt: skip


@pytest.fixture
async def env(sessionmaker, api_settings, queue, monkeypatch):
    # Settings used inside helpers that call get_settings() directly.
    for key in ("bcrypt_rounds", "upload_dir", "retrieval_cache_prefix",
                "retrieval_index_version_key"):  # fmt: skip
        monkeypatch.setattr(get_settings(), key, getattr(api_settings, key))
    await seed_users(sessionmaker, api_settings)
    async with sessionmaker() as s:
        for d in (await s.execute(select(Document))).scalars():
            await s.delete(d)
        await s.commit()
    app = create_app()

    async def session():
        async with sessionmaker() as s:
            yield s

    stub = StubAnswerer()
    app.dependency_overrides[get_session] = session
    app.dependency_overrides[deps.get_db_sessionmaker] = lambda: sessionmaker
    app.dependency_overrides[get_queue] = lambda: queue
    app.dependency_overrides[get_settings] = lambda: api_settings
    app.dependency_overrides[deps.get_answer_pipeline] = lambda: stub
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")
    yield client, stub, sessionmaker
    await client.aclose()


async def login(api, user, password) -> dict:
    resp = await api.post("/api/v1/auth/login", data={"username": user, "password": password})
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def demo_password(username: str) -> str:
    return next(u["password"] for u in get_settings().demo_users if u["username"] == username)


async def ask(api, headers, question, conversation_id=None) -> dict:
    resp = await api.post("/api/v1/chat", headers=headers, json={
        "question": question, "conversation_id": conversation_id, "stream": False})  # fmt: skip
    assert resp.status_code == 200, resp.text
    return resp.json()


async def test_login(env):
    api, *_ = env
    hr = await login(api, "hr_manager", demo_password("hr_manager"))
    me = (await api.get("/api/v1/auth/me", headers=hr)).json()
    assert me["username"] == "hr_manager" and me["can_manage_documents"]
    for user, pw in [("hr_manager", "wrong-password"), ("nobody", "whatever-123"),
                     ("staff_member", demo_password("hr_manager"))]:  # fmt: skip
        resp = await api.post("/api/v1/auth/login", data={"username": user, "password": pw})
        assert resp.status_code == 401 and resp.json()["detail"] == "Wrong username or password"


async def test_switched_off_user_is_locked_out_at_once(env):
    api, _, sm = env
    staff = await login(api, "staff_member", demo_password("staff_member"))
    async with sm() as s:
        user = (await s.execute(select(User).where(User.username == "staff_member"))).scalar_one()
        user.is_active = False
        await s.commit()
    try:
        assert (await api.get("/api/v1/auth/me", headers=staff)).status_code == 401  # old token
        resp = await api.post(
            "/api/v1/auth/login",
            data={"username": "staff_member", "password": demo_password("staff_member")},
        )
        assert resp.status_code == 401
    finally:
        async with sm() as s:
            user = (
                await s.execute(select(User).where(User.username == "staff_member"))
            ).scalar_one()
            user.is_active = True
            await s.commit()


async def test_passwords_are_stored_hashed(env):
    _, _, sm = env
    async with sm() as s:
        users = (await s.execute(select(User))).scalars().all()
    for u in users:
        if u.username in ("hr_manager", "staff_member"):
            assert (
                u.password_hash.startswith("$2")
                and demo_password(u.username) not in u.password_hash
            )


async def test_conversation_history_follow_ups_and_privacy(env):
    api, stub, sm = env
    hr = await login(api, "hr_manager", demo_password("hr_manager"))
    staff = await login(api, "staff_member", demo_password("staff_member"))

    first = await ask(api, hr, "Who is the Head of IT?")
    conv = first["conversation_id"]
    second = await ask(api, hr, "What is his phone extension?", conv)
    assert second["conversation_id"] == conv
    assert stub.histories[0] == []  # a new conversation has no history
    assert stub.histories[1] == [  # the follow-up sees the earlier question and answer
        {"role": "user", "content": "Who is the Head of IT?"},
        {"role": "assistant", "content": "Answer to: Who is the Head of IT? [S1]."},
    ]

    convs = (await api.get("/api/v1/conversations", headers=hr)).json()
    assert convs[0]["id"] == conv and convs[0]["messages"] == 4
    assert convs[0]["title"] == "Who is the Head of IT?"
    full = (await api.get(f"/api/v1/conversations/{conv}", headers=hr)).json()
    assert [m["role"] for m in full["messages"]] == ["user", "assistant"] * 2
    assert full["messages"][1]["sources"][0]["id"] == "S1"
    assert full["messages"][1]["sources"][0]["url"].startswith("http://localhost:8000/")

    # Someone else's conversation: invisible, cannot be continued or deleted.
    assert (await api.get(f"/api/v1/conversations/{conv}", headers=staff)).status_code == 404
    assert (await api.get("/api/v1/conversations", headers=staff)).json() == []
    resp = await api.post(
        "/api/v1/chat",
        headers=staff,
        json={"question": "x", "conversation_id": conv, "stream": False},
    )
    assert resp.status_code == 404
    assert (await api.delete(f"/api/v1/conversations/{conv}", headers=staff)).status_code == 404

    assert (await api.delete(f"/api/v1/conversations/{conv}", headers=hr)).status_code == 204
    assert (await api.get(f"/api/v1/conversations/{conv}", headers=hr)).status_code == 404
    async with sm() as s:  # its messages went with it
        assert (await s.execute(select(Message).where(
            Message.conversation_id == uuid.UUID(conv)))).first() is None  # fmt: skip


async def test_streamed_answer_is_saved(env):
    api, _, sm = env
    hr = await login(api, "hr_manager", demo_password("hr_manager"))
    resp = await api.post("/api/v1/chat", headers=hr, json={"question": "Streamed?"})
    done = [ln for ln in resp.text.splitlines() if '"type": "done"' in ln][0]
    import json

    message_id = json.loads(done[6:])["message_id"]
    async with sm() as s:
        msg = await s.get(Message, uuid.UUID(message_id))
    assert msg.role == "assistant" and msg.content == "Answer to: Streamed? [S1]."


async def test_feedback_is_stored_and_updated(env):
    api, _, sm = env
    hr = await login(api, "hr_manager", demo_password("hr_manager"))
    staff = await login(api, "staff_member", demo_password("staff_member"))
    answer = await ask(api, hr, "How long is parental leave?")
    mid = answer["message_id"]

    up = await api.post("/api/v1/feedback", headers=hr, json={"message_id": mid, "rating": "up"})
    assert up.status_code == 200 and up.json()["updated"] is False
    down = await api.post(
        "/api/v1/feedback",
        headers=hr,
        json={"message_id": mid, "rating": "down", "comment": "  Too short  "},
    )
    assert down.json()["updated"] is True and down.json()["comment"] == "Too short"
    async with sm() as s:
        rows = await s.execute(select(Feedback).where(Feedback.message_id == uuid.UUID(mid)))
        rows = rows.scalars().all()
    assert len(rows) == 1 and rows[0].rating == "down" and rows[0].comment == "Too short"

    conv = (await api.get(f"/api/v1/conversations/{answer['conversation_id']}", headers=hr)).json()
    assert conv["messages"][1]["feedback"] == "down"

    # Not someone else's answer, not a question, not an unknown id.
    assert (
        await api.post("/api/v1/feedback", headers=staff, json={"message_id": mid, "rating": "up"})
    ).status_code == 404
    question_id = conv["messages"][0]["id"]
    assert (
        await api.post(
            "/api/v1/feedback", headers=hr, json={"message_id": question_id, "rating": "up"}
        )
    ).status_code == 404
    assert (
        await api.post(
            "/api/v1/feedback", headers=hr, json={"message_id": str(uuid.uuid4()), "rating": "up"}
        )
    ).status_code == 404


async def test_answer_keeps_its_trace_and_feedback_becomes_a_score(env):
    """Step 7: the trace ID is saved with the answer, and a thumbs down is sent to that trace."""
    from tests.unit.test_observability import FakeLangfuse

    api, _, sm = env
    fake = FakeLangfuse()
    api._transport.app.dependency_overrides[deps.get_question_tracer] = lambda: Tracer(
        get_settings(), fake
    )
    hr = await login(api, "hr_manager", demo_password("hr_manager"))
    answer = await ask(api, hr, "How long is parental leave?")
    trace_id = fake.roots[0].trace_context["trace_id"]
    assert answer["trace_id"] == trace_id and len(trace_id) == 32
    async with sm() as s:
        msg = await s.get(Message, uuid.UUID(answer["message_id"]))
    assert msg.trace_id == trace_id

    resp = await api.post("/api/v1/feedback", headers=hr,
                          json={"message_id": answer["message_id"], "rating": "down",
                                "comment": "Missing the pay details"})  # fmt: skip
    assert resp.status_code == 200
    assert fake.scores == [{"name": "user_feedback", "trace_id": trace_id, "value": 0.0,
                            "data_type": "NUMERIC", "comment": "Missing the pay details",
                            "score_id": f"{trace_id}-feedback"}]  # fmt: skip


async def test_documents_visible_by_access_group(env):
    api, _, sm = env
    async with sm() as s:
        for name, dept, roles in [("vpn.docx", "IT", ["all"]), ("leave.pdf", "HR", ["all"]),
                                  ("salary.csv", "HR", ["hr", "admin"])]:  # fmt: skip
            s.add(
                Document(
                    filename=name,
                    file_type=name.rsplit(".", 1)[1],
                    department=dept,
                    allowed_roles=roles,
                    uploaded_by="test",
                    status="done",
                    version=1,
                )
            )
        await s.commit()
    hr = await login(api, "hr_manager", demo_password("hr_manager"))
    staff = await login(api, "staff_member", demo_password("staff_member"))
    hr_docs = {d["filename"]: d for d in (await api.get("/api/v1/documents", headers=hr)).json()}
    staff_docs = {
        d["filename"]: d for d in (await api.get("/api/v1/documents", headers=staff)).json()
    }
    assert set(hr_docs) == {"vpn.docx", "leave.pdf", "salary.csv"}
    assert set(staff_docs) == {"vpn.docx"}  # staff_member: General and IT only
    salary_id = hr_docs["salary.csv"]["id"]
    for path in ["", "/preview", "/file"]:
        assert (
            await api.get(f"/api/v1/documents/{salary_id}{path}", headers=staff)
        ).status_code == 404
    assert (await api.get(f"/api/v1/documents/{salary_id}", headers=hr)).status_code == 200


async def test_upload_and_delete_roles(env, queue):
    api, _, sm = env
    hr = await login(api, "hr_manager", demo_password("hr_manager"))
    staff = await login(api, "staff_member", demo_password("staff_member"))
    files = {"file": ("notes.csv", b"a,b\n1,2\n")}
    assert (await api.post("/api/v1/documents/upload", headers=staff, files=files,
                    data={"department": "IT"})).status_code == 403  # fmt: skip
    resp = await api.post("/api/v1/documents/upload", headers=hr, files=files,
                    data={"department": "IT", "allowed_roles": "staff"})  # fmt: skip
    assert resp.status_code == 202 and resp.json()["status"] == "queued"
    job = resp.json()
    assert queue.jobs and queue.jobs[-1][1] == (job["job_id"],)
    async with sm() as s:
        doc = await s.get(Document, uuid.UUID(job["document_id"]))
    assert doc.uploaded_by == "hr_manager" and doc.allowed_roles == ["staff"]
    assert (await api.get(f"/api/v1/jobs/{job['job_id']}", headers=hr)).json()["status"] == "queued"
    assert (await api.get(f"/api/v1/jobs/{job['job_id']}", headers=staff)).status_code == 404

    # Still queued: deleting now would race the worker.
    assert (await api.delete(f"/api/v1/documents/{doc.id}", headers=hr)).status_code == 409
    async with sm() as s:
        from app.core.models import IngestionJob

        j = await s.get(IngestionJob, uuid.UUID(job["job_id"]))
        j.status = "failed"
        await s.commit()
    assert (await api.delete(f"/api/v1/documents/{doc.id}", headers=staff)).status_code == 403
    resp = await api.delete(f"/api/v1/documents/{doc.id}", headers=hr)
    assert resp.status_code == 200 and resp.json()["files_removed"] == 1
    assert (await api.get(f"/api/v1/documents/{doc.id}", headers=hr)).status_code == 404
    assert (await api.delete(f"/api/v1/documents/{doc.id}", headers=hr)).status_code == 404
