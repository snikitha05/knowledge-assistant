"""REST API contract tests (no database, no models): login required everywhere, roles on
upload/delete, upload validation, chat streaming/JSON, signed file links, feedback validation."""

import json
import uuid

import pytest
from fastapi.testclient import TestClient

from app.api import deps
from app.api.deps import CurrentUser
from app.api.v1 import chat as chat_module
from app.api.v1 import documents as documents_module
from app.core.access import AccessScope
from app.core.config import get_settings
from app.core.db import get_session
from app.core.queue import get_queue
from app.core.security import create_access_token, create_file_token
from app.main import create_app

PUBLIC = {("post", "/api/v1/auth/login"), ("get", "/health"), ("get", "/ready"),
          ("post", "/api/v1/auth/signup"), ("get", "/api/v1/auth/signup")}  # fmt: skip


def make_user(username, roles, departments) -> CurrentUser:
    scope = AccessScope.of(username, roles, departments)
    return CurrentUser(uuid.uuid5(uuid.NAMESPACE_DNS, username), username, username.title(),
                       scope.roles, scope.departments, scope)  # fmt: skip


HR = make_user("hr_manager", ["hr", "admin"], ["all"])
STAFF = make_user("staff_member", ["staff"], ["General", "IT"])


async def no_session():
    yield None


async def no_queue():
    return None


@pytest.fixture
def app():
    return make_app()


def make_app():
    """The app with no database or queue (shared with test_observability.py)."""
    app = create_app()
    app.dependency_overrides[get_session] = no_session
    app.dependency_overrides[get_queue] = no_queue
    app.dependency_overrides[deps.get_db_sessionmaker] = lambda: None
    return app


def as_user(app, user: CurrentUser) -> TestClient:
    app.dependency_overrides[deps.get_current_user] = lambda: user
    return TestClient(app)


# ---------- login required ----------


def all_operations(app) -> list[tuple[str, str]]:
    return [(method, path) for path, ops in app.openapi()["paths"].items() for method in ops]


def fill(path: str) -> str:
    return path.replace("{conversation_id}", str(uuid.uuid4())).replace(
        "{document_id}", str(uuid.uuid4())).replace("{job_id}", str(uuid.uuid4()))  # fmt: skip


def test_docs_list_every_step5_endpoint(app):
    ops = set(all_operations(app))
    for expected in [
        ("post", "/api/v1/auth/login"), ("get", "/api/v1/auth/me"), ("post", "/api/v1/chat"),
        ("get", "/api/v1/conversations"), ("get", "/api/v1/conversations/{conversation_id}"),
        ("delete", "/api/v1/conversations/{conversation_id}"), ("post", "/api/v1/feedback"),
        ("post", "/api/v1/documents/upload"), ("get", "/api/v1/documents"),
        ("get", "/api/v1/documents/{document_id}"), ("delete", "/api/v1/documents/{document_id}"),
        ("get", "/api/v1/documents/{document_id}/file"), ("get", "/api/v1/jobs/{job_id}"),
    ]:  # fmt: skip
        assert expected in ops
    assert TestClient(app).get("/docs").status_code == 200


@pytest.mark.parametrize("token", [None, "not-a-token", "file"])
def test_every_endpoint_needs_a_login(app, token):
    """Enumerated from the OpenAPI schema, so a new endpoint is covered automatically."""
    client = TestClient(app)
    if token == "file":  # a signed file link is not a login
        token = create_file_token("hr_manager", str(uuid.uuid4()))
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    checked = 0
    for method, path in all_operations(app):
        if (method, path) in PUBLIC:
            continue
        resp = client.request(method.upper(), fill(path), headers=headers, json={})
        assert resp.status_code == 401, (method, path, resp.status_code, resp.text)
        assert resp.headers.get("www-authenticate") == "Bearer"
        checked += 1
    assert checked >= 12


def test_old_unprotected_routes_are_gone(client):
    for path in ["/documents", "/dev/ask?q=x", f"/jobs/{uuid.uuid4()}"]:
        assert client.get(path).status_code == 404


def test_me(app):
    body = as_user(app, STAFF).get("/api/v1/auth/me").json()
    assert body["username"] == "staff_member" and body["can_manage_documents"] is False
    assert body["departments"] == ["General", "IT"]  # configured spelling
    assert as_user(app, HR).get("/api/v1/auth/me").json()["can_manage_documents"] is True


# ---------- roles ----------


def upload(client, name="a.csv", data=b"a,b\n1,2", department="HR", **form):
    return client.post("/api/v1/documents/upload", files={"file": (name, data)},
                       data={"department": department, **form})  # fmt: skip


def test_staff_cannot_upload_or_delete(app):
    api = as_user(app, STAFF)
    resp = upload(api)
    assert resp.status_code == 403 and "admin" in resp.json()["detail"]
    assert (
        api.post(
            "/api/v1/documents/upload", data={"url": "https://example.com", "department": "IT"}
        ).status_code
        == 403
    )
    assert api.delete(f"/api/v1/documents/{uuid.uuid4()}").status_code == 403


# ---------- upload validation (admin) ----------


def test_unsupported_file_type_rejected(app):
    resp = upload(as_user(app, HR), "setup.exe")
    assert resp.status_code == 400 and "not supported" in resp.json()["detail"]


def test_unknown_department_rejected(app):
    resp = upload(as_user(app, HR), department="Marketing")
    assert resp.status_code == 400 and "Unknown department" in resp.json()["detail"]


def test_empty_file_rejected(app):
    assert upload(as_user(app, HR), data=b"").status_code == 400


def test_too_large_file_rejected(app, monkeypatch):
    monkeypatch.setattr(get_settings(), "max_upload_mb", 0)
    resp = upload(as_user(app, HR))
    assert resp.status_code == 400 and "larger than" in resp.json()["detail"]


def test_bad_role_name_rejected(app):
    assert upload(as_user(app, HR), allowed_roles="hr, drop table;").status_code == 400


def test_url_must_be_http(app):
    form = {"url": "file:///etc/passwd", "department": "IT"}
    resp = as_user(app, HR).post("/api/v1/documents/upload", data=form)
    assert resp.status_code == 400


def test_file_or_url_but_not_both_or_neither(app):
    api = as_user(app, HR)
    assert api.post("/api/v1/documents/upload", data={"department": "IT"}).status_code == 400
    both = api.post("/api/v1/documents/upload", files={"file": ("a.csv", b"a,b")},
                    data={"url": "https://example.com", "department": "IT"})  # fmt: skip
    assert both.status_code == 400


# ---------- chat ----------


class StubAnswerer:
    def __init__(self):
        self.calls = []

    async def stream(self, question, scope, history=None, trace=None):
        self.calls.append((question, scope.username, history))
        yield {"type": "retrieval", "standalone_question": question, "rewritten": False,
               "passages": 1}  # fmt: skip
        for w in ["Hotels ", "cost ", "£180 ", "[S1]."]:
            yield {"type": "token", "text": w}
        yield {"type": "done", "answer": {
            "question": question, "standalone_question": question,
            "answer": "Hotels cost £180 [S1].", "refused": False, "reason": "",
            "sources": [{"id": "S1", "doc_id": "doc-9", "source": "travel.docx", "title": "Travel",
                         "page": None, "heading_path": ["Travel", "3. Hotels"],
                         "url": "/api/v1/documents/doc-9/file", "snippet": "The maximum",
                         "text": "The maximum hotel cost per night in London is £180."}],
            "prompt": "answer@1", "timings_ms": {"total": 1.0}}}  # fmt: skip


class BrokenAnswerer:
    async def stream(self, question, scope, history=None, trace=None):
        yield {"type": "retrieval", "standalone_question": question, "rewritten": False,
               "passages": 0}  # fmt: skip
        raise RuntimeError("qdrant down")


@pytest.fixture
def chat_api(app, monkeypatch):
    return make_chat_api(app, monkeypatch)


def make_chat_api(app, monkeypatch):
    """Chat as staff_member with a stub answer pipeline; saved turns are kept in `saved`."""
    saved = {}
    conv_id, q_id, a_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()

    async def start_turn(_sm, user, body, question, _settings):
        saved["start"] = (user.username, body.conversation_id, question)
        return conv_id, q_id, [{"role": "user", "content": "earlier"}]

    async def save_answer(_sm, conversation_id, answer):
        saved["answer"] = (conversation_id, answer)
        return a_id

    monkeypatch.setattr(chat_module, "start_turn", start_turn)
    monkeypatch.setattr(chat_module, "save_answer", save_answer)
    stub = StubAnswerer()
    app.dependency_overrides[deps.get_answer_pipeline] = lambda: stub
    return as_user(app, STAFF), stub, saved, (conv_id, q_id, a_id), app


def sse_events(text: str) -> list[dict]:
    return [json.loads(line[6:]) for line in text.splitlines() if line.startswith("data: ")]


def test_chat_streams_events_in_order(chat_api):
    api, stub, saved, (conv_id, q_id, a_id), _ = chat_api
    resp = api.post("/api/v1/chat", json={"question": "  London hotel cap?  "})
    assert resp.status_code == 200 and resp.headers["content-type"].startswith("text/event-stream")
    events = sse_events(resp.text)
    assert [e["type"] for e in events] == ["conversation", "retrieval"] + ["token"] * 4 + ["done"]
    assert events[0] == {"type": "conversation", "conversation_id": str(conv_id),
                         "question_id": str(q_id)}  # fmt: skip
    done = events[-1]
    assert done["message_id"] == str(a_id) and done["conversation_id"] == str(conv_id)
    assert "".join(e["text"] for e in events if e["type"] == "token") == "Hotels cost £180 [S1]."
    # the question is trimmed, asked as the logged-in user, with the conversation's history
    assert stub.calls == [("London hotel cap?", "staff_member",
                           [{"role": "user", "content": "earlier"}])]  # fmt: skip
    assert saved["answer"][1]["answer"] == "Hotels cost £180 [S1]."


def test_chat_sources_get_signed_absolute_links(chat_api):
    from app.core.security import decode_file_token

    api, *_ = chat_api
    source = sse_events(api.post("/api/v1/chat", json={"question": "hotel?"}).text)[-1][
        "answer"]["sources"][0]  # fmt: skip
    base, sig = source["url"].split("?sig=")
    assert base == "http://localhost:8000/api/v1/documents/doc-9/file"
    assert decode_file_token(sig, "doc-9") == "staff_member"  # made for the asking user
    assert source["text"].startswith("The maximum hotel cost")


def test_chat_json_mode(chat_api):
    api, _, _, (conv_id, _, a_id), _ = chat_api
    body = api.post("/api/v1/chat", json={"question": "hotel?", "stream": False,
                                          "conversation_id": str(conv_id)}).json()  # fmt: skip
    assert body["answer"] == "Hotels cost £180 [S1]." and body["message_id"] == str(a_id)
    assert body["conversation_id"] == str(conv_id) and body["sources"][0]["id"] == "S1"


@pytest.mark.parametrize("question", ["", "   ", "x" * 1001])
def test_chat_rejects_empty_or_long_questions(chat_api, question):
    api, stub, *_ = chat_api
    assert api.post("/api/v1/chat", json={"question": question}).status_code == 422
    assert stub.calls == []


def test_chat_failure_mid_stream_is_an_error_event(chat_api):
    api, _, saved, _, app = chat_api
    app.dependency_overrides[deps.get_answer_pipeline] = lambda: BrokenAnswerer()
    events = sse_events(api.post("/api/v1/chat", json={"question": "hotel?"}).text)
    assert events[-1]["type"] == "error" and "qdrant" not in events[-1]["message"]
    assert "answer" not in saved  # nothing half-done is stored as an answer
    resp = api.post("/api/v1/chat", json={"question": "hotel?", "stream": False})
    assert resp.status_code == 500


# ---------- feedback ----------


@pytest.mark.parametrize("body", [
    {"message_id": "not-a-uuid", "rating": "up"},
    {"message_id": str(uuid.uuid4()), "rating": "meh"},
    {"rating": "up"},
])  # fmt: skip
def test_feedback_validation(app, body):
    assert as_user(app, STAFF).post("/api/v1/feedback", json=body).status_code == 422


def test_feedback_comment_too_long(app, monkeypatch):
    monkeypatch.setattr(get_settings(), "feedback_comment_max_chars", 5)
    resp = as_user(app, STAFF).post("/api/v1/feedback", json={
        "message_id": str(uuid.uuid4()), "rating": "down", "comment": "far too long"})  # fmt: skip
    assert resp.status_code == 422


# ---------- original file links ----------


@pytest.fixture
def file_api(tmp_path, monkeypatch, app):
    from app.core.models import Document

    (tmp_path / "ab").mkdir()
    (tmp_path / "ab" / "abc.pdf").write_bytes(b"%PDF-1.4 test")
    docs = {
        "it": Document(id=uuid.uuid4(), filename="vpn.pdf", storage_path="ab/abc.pdf",
                       department="IT", allowed_roles=["all"]),
        "hr": Document(id=uuid.uuid4(), filename="salary.pdf", storage_path="ab/abc.pdf",
                       department="HR", allowed_roles=["hr", "admin"]),
        "escape": Document(id=uuid.uuid4(), filename="x.pdf", storage_path="../../etc/passwd",
                           department="IT", allowed_roles=["all"]),
        "missing": Document(id=uuid.uuid4(), filename="y.pdf", storage_path=None,
                            department="IT", allowed_roles=["all"]),
    }  # fmt: skip

    class Session:
        async def get(self, _model, doc_id):
            return next((d for d in docs.values() if d.id == doc_id), None)

    async def session():
        yield Session()

    async def load_user(_session, username):
        return {"hr_manager": HR, "staff_member": STAFF}[username]

    monkeypatch.setattr(get_settings(), "upload_dir", tmp_path)
    monkeypatch.setattr(documents_module, "load_user", load_user)
    app.dependency_overrides[get_session] = session
    return TestClient(app), docs


def file_url(doc, sig=None):
    return f"/api/v1/documents/{doc.id}/file" + (f"?sig={sig}" if sig else "")


def test_signed_link_opens_the_file(file_api):
    api, docs = file_api
    resp = api.get(file_url(docs["it"], create_file_token("staff_member", str(docs["it"].id))))
    assert resp.status_code == 200 and resp.content == b"%PDF-1.4 test"
    assert 'filename="vpn.pdf"' in resp.headers["content-disposition"]


def test_bearer_token_also_works(file_api):
    api, docs = file_api
    headers = {"Authorization": f"Bearer {create_access_token('staff_member')}"}
    assert api.get(file_url(docs["it"]), headers=headers).status_code == 200


def test_file_link_refusals(file_api):
    api, docs = file_api
    it, hr = docs["it"], docs["hr"]
    assert api.get(file_url(it)).status_code == 401  # no link, no login
    other = create_file_token("staff_member", str(hr.id))
    assert api.get(file_url(it, other)).status_code == 401  # link for another document
    # staff may not read HR documents: the file is "not found" even with a valid link
    assert api.get(file_url(hr, other)).status_code == 404
    assert api.get(file_url(hr, create_file_token("hr_manager", str(hr.id)))).status_code == 200
    for key in ("escape", "missing"):
        d = docs[key]
        assert api.get(file_url(d, create_file_token("hr_manager", str(d.id)))).status_code == 404
