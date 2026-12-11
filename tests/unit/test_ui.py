"""The chat screen's pieces that need no browser: the API client (SSE parsing, errors) and
what is shown (source side panel, sources list, upload status, role choices)."""

import json

import httpx
import pytest

from app.core.config import Settings
from ui import render
from ui.api_client import Api, ApiError, LoginExpired, check, login, parse_sse

S = Settings(_env_file=None)
SOURCE = {"id": "S1", "doc_id": "d1", "source": "hr_leave_policy.pdf", "title": "HR Leave Policy",
          "heading_path": ["HR Leave Policy", "5. Parental leave"], "page": 2,
          "snippet": "The primary carer…", "url": "http://localhost:8000/api/v1/documents/d1/file?sig=abc",
          "text": "The primary carer gets 16 weeks of parental leave at full pay.\n"
                  "Then 6 weeks at half pay."}  # fmt: skip


async def lines(items):
    for i in items:
        yield i


async def collect(agen):
    return [x async for x in agen]


async def test_parse_sse_events():
    raw = ['data: {"type": "token", "text": "A "}', "", 'data: {"type": "done"}', "",
           ": comment", 'data: {"type": "tail"}']  # fmt: skip
    events = await collect(parse_sse(lines(raw)))
    assert [e["type"] for e in events] == ["token", "done", "tail"]


def test_source_panel_shows_file_section_page_passage_and_link():
    panel = render.source_panel(SOURCE)
    assert "S1 · hr_leave_policy.pdf" in panel and "5. Parental leave" in panel
    assert "**Page:** 2" in panel
    assert "> The primary carer gets 16 weeks" in panel and "> Then 6 weeks at half pay." in panel
    assert f"[📄 Open the original file]({SOURCE['url']})" in panel


def test_source_panel_keeps_tables():
    panel = render.source_panel({**SOURCE, "text": "| Grade | Min |\n|---|---|\n| G4 | 52,000 |"})
    assert "| G4 | 52,000 |" in panel and "> |" not in panel


def test_sources_footer_names_every_citation():
    two = [SOURCE, {**SOURCE, "id": "S3", "source": "travel.docx", "page": None,
                    "heading_path": ["Travel", "3. Hotels"]}]  # fmt: skip
    footer = render.sources_footer(two)
    assert "- S1: hr_leave_policy.pdf — 5. Parental leave, page 2" in footer
    assert "- S3: travel.docx — 3. Hotels" in footer
    assert render.sources_footer([]) == ""


def test_accept_types_cover_every_supported_extension():
    exts = [e for v in render.accept_types(S).values() for e in v]
    assert sorted(exts) == sorted(S.supported_extensions)
    assert ".pdf" in render.accept_types(S)["application/pdf"]


def test_role_choices():
    choices = dict((v, label) for label, v in render.role_choices(S))
    assert "all" in choices and "admin" in choices
    assert choices["hr,admin"].startswith("Only hr")  # admins can always manage it


@pytest.mark.parametrize(("job", "finished", "text"), [
    ({"status": "queued", "status_label": "queued"}, False, "queued"),
    ({"status": "done", "searchable": False}, False, "search index"),
    ({"status": "done", "searchable": True}, True, "ready"),
    ({"status": "failed", "error": "bad file"}, True, "bad file"),
    ({"status": "duplicate", "message": "same as x.pdf"}, True, "same as x.pdf"),
    ({"status": "skipped_unchanged"}, True, "unchanged"),
])  # fmt: skip
def test_job_status_text(job, finished, text):
    job = {"filename": "f.csv", **job}
    assert render.job_finished(job) is finished
    assert text in render.job_text(job)


def test_greeting_mentions_upload_only_for_admins():
    user = {"display_name": "Staff", "departments": ["General", "IT"], "roles": ["staff"]}
    assert "upload" not in render.greeting(user)
    assert "upload" in render.greeting({**user, "can_manage_documents": True})


def test_documents_table():
    table = render.documents_table([{"filename": "a.pdf", "department": "IT",
                                     "allowed_roles": ["all"], "searchable": True}])  # fmt: skip
    assert "| a.pdf | IT | all | yes |" in table
    assert "no documents" in render.documents_table([])


def test_check_maps_errors():
    req = httpx.Request("GET", "http://x")
    with pytest.raises(LoginExpired):
        check(httpx.Response(401, json={"detail": "expired"}, request=req))
    with pytest.raises(ApiError, match="Only admins"):
        check(httpx.Response(403, json={"detail": "Only admins"}, request=req))
    with pytest.raises(ApiError, match="field required"):
        check(httpx.Response(422, json={"detail": [{"msg": "field required"}]}, request=req))


async def test_client_streams_chat_and_sends_token(monkeypatch):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = json.loads(request.content)
        body = 'data: {"type": "token", "text": "Hi"}\n\ndata: {"type": "done"}\n\n'
        return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})

    transport = httpx.MockTransport(handler)
    api = Api("http://api", "tok")
    headers = {"Authorization": "Bearer tok"}
    monkeypatch.setattr(api, "_client", lambda: httpx.AsyncClient(
        base_url="http://api", transport=transport, headers=headers))  # fmt: skip
    events = await collect(api.chat("hello?", "conv-1"))
    assert [e["type"] for e in events] == ["token", "done"]
    assert seen["auth"] == "Bearer tok"
    assert seen["body"] == {"question": "hello?", "conversation_id": "conv-1", "stream": True}


async def test_client_chat_raises_on_expired_login(monkeypatch):
    transport = httpx.MockTransport(lambda r: httpx.Response(401, json={"detail": "expired"}))
    api = Api("http://api", "tok")
    monkeypatch.setattr(
        api, "_client", lambda: httpx.AsyncClient(base_url="http://api", transport=transport)
    )
    with pytest.raises(LoginExpired):
        await collect(api.chat("q", None))


async def test_login_wrong_password(monkeypatch):
    transport = httpx.MockTransport(
        lambda r: httpx.Response(401, json={"detail": "Wrong username or password"})
    )
    real = httpx.AsyncClient

    monkeypatch.setattr(httpx, "AsyncClient",
                        lambda **kw: real(transport=transport, **kw))  # fmt: skip
    with pytest.raises(ApiError) as exc:
        await login("http://api", "hr_manager", "nope")
    assert exc.value.status == 401
