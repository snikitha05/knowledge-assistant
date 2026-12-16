"""Step 9b pieces that need no database: file-type checks, limits, settings, sign-up code
generation, the chat screen's text and the Sign up page."""

import io
import uuid
import zipfile
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.api.deps import my_documents_limits
from app.api.v1.my_documents import check_limits, owner_lock_key
from app.core.config import Settings
from app.ingestion.filetype import FileTypeError, check_content
from app.ingestion.parsers import FILE_TYPES
from scripts.setup_env import CODE_ALPHABET, render, short_code
from ui import render as ui_render

S = Settings(_env_file=None)
ROOT = Path(__file__).parents[2]
SAMPLES = sorted(p for p in (ROOT / "sample_docs").iterdir() if p.suffix in FILE_TYPES)


# ---------- file-type check ----------


@pytest.mark.parametrize("path", SAMPLES, ids=lambda p: p.name)
def test_every_sample_document_passes_the_type_check(path):
    check_content(path.name, path.read_bytes(), S)


def office_zip(part: str, extra: dict | None = None) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr(part, "<x/>")
        for name, data in (extra or {}).items():
            zf.writestr(name, data)
    return buf.getvalue()


@pytest.mark.parametrize("name,data", [
    ("program.pdf", b"MZ\x90\x00\x03\x00\x00\x00"),
    ("report.pdf", b"just some text"),
    ("notes.docx", b"PK\x03\x04 not really a zip"),
    ("notes.docx", office_zip("xl/workbook.xml")),  # an Excel file renamed .docx
    ("slides.pptx", office_zip("word/document.xml")),
    ("photo.png", b"\xff\xd8\xff\xe0 jpeg bytes"),
    ("photo.jpg", b"GIF89a"),
    ("scan.tif", b"PK\x03\x04"),
    ("table.csv", b"a,b\x00\x01\x02"),
    ("page.html", b"\x7fELF\x02\x01\x01\x00"),
    ("page.html", b"no tags at all, just words"),
])  # fmt: skip
def test_mismatched_contents_are_refused(name, data):
    with pytest.raises(FileTypeError, match="does not look like"):
        check_content(name, data, S)


@pytest.mark.parametrize("name,data", [
    ("ok.pdf", b"\n\n%PDF-1.7\n..."),
    ("ok.docx", office_zip("word/document.xml")),
    ("ok.pptx", office_zip("ppt/presentation.xml")),
    ("ok.xlsx", office_zip("xl/workbook.xml")),
    ("ok.png", b"\x89PNG\r\n\x1a\n...."),
    ("ok.jpeg", b"\xff\xd8\xff\xdb...."),
    ("ok.tiff", b"MM\x00*...."),
    ("ok.csv", "name,city\nZoë,Kraków\n".encode()),
    ("ok.csv", "price\n£5\n".encode("cp1252")),
    ("ok.htm", b"<p>hello</p>"),
])  # fmt: skip
def test_matching_contents_pass(name, data):
    check_content(name, data, S)


def test_zip_bomb_is_refused():
    big = office_zip("word/document.xml", {"word/media/huge.bin": b"0" * (2 * 1024 * 1024)})
    small = S.model_copy(update={"filetype_zip_max_uncompressed_mb": 1})
    with pytest.raises(FileTypeError, match="too large once unpacked"):
        check_content("bomb.docx", big, small)


def test_long_utf8_csv_cut_mid_character_still_passes():
    data = ("é" * 40000).encode()  # 2 bytes each: the sample ends in the middle of one
    check_content("long.csv", data, S.model_copy(update={"filetype_text_sniff_bytes": 1001}))


# ---------- limits and settings ----------


def test_my_documents_settings_are_consistent():
    assert set(S.my_documents_extensions) <= set(S.supported_extensions)
    assert S.my_documents_department not in S.departments  # never a company department
    normal, demo = my_documents_limits(False, S), my_documents_limits(True, S)
    for key in ("max_file_bytes", "max_files", "max_total_bytes"):
        assert 0 < demo[key] <= normal[key]
    assert normal["max_file_bytes"] <= normal["max_total_bytes"]
    assert normal["max_file_bytes"] <= S.max_upload_mb * 1024 * 1024
    assert set(S.demo_departments) <= set(S.departments)
    assert not S.signup_invite_code.get_secret_value()  # closed unless .env sets a code


USED = {"files": 2, "bytes": 1000, "max_files": 3, "max_file_bytes": 600, "max_total_bytes": 2000}


@pytest.mark.parametrize("size,files,replacing_size,refused", [
    (500, 2, None, None),
    (700, 2, None, "per file"),
    (500, 3, None, "3 of 3 files"),
    (500, 3, 100, None),  # replacing one of my files is not an extra file
    (600, 2, None, None),
    (600, 3, 0, None),
    (599, 2, None, None),
])  # fmt: skip
def test_check_limits(size, files, replacing_size, refused):
    used = {**USED, "files": files, "bytes": 1300}
    replacing = object() if replacing_size is not None else None
    if refused is None:
        check_limits("f.csv", size, used, replacing, replacing_size or 0)
        return
    with pytest.raises(HTTPException) as exc:
        check_limits("f.csv", size, used, replacing, replacing_size or 0)
    assert exc.value.status_code == 413 and refused in exc.value.detail


def test_total_storage_limit_counts_the_replaced_file_out():
    used = {**USED, "bytes": 1900}
    with pytest.raises(HTTPException, match="storage"):
        check_limits("f.csv", 200, used, None, 0)
    check_limits("f.csv", 200, used, object(), 150)  # 1900 - 150 + 200 = 1950 ≤ 2000


def test_sizes_in_messages_are_readable():
    from app.api.v1.my_documents import mb

    assert mb(300) == "1 KB" and mb(20 * 1024) == "20 KB"
    assert mb(4.2 * 1024 * 1024) == "4.2 MB" and mb(20 * 1024 * 1024) == "20 MB"


def test_owner_lock_key_is_stable_and_64_bit():
    uid = uuid.uuid4()
    assert owner_lock_key(uid) == owner_lock_key(uuid.UUID(str(uid)))
    assert -(2**63) <= owner_lock_key(uid) < 2**63


# ---------- invite code generation ----------


def test_invite_code_is_short_and_readable():
    codes = {short_code() for _ in range(50)}
    assert len(codes) == 50
    for code in codes:
        assert len(code) == 14 and code.count("-") == 2
        assert set(code.replace("-", "")) <= set(CODE_ALPHABET)
    out = render("SIGNUP_INVITE_CODE=CHANGE_ME_CODE\nJWT_SECRET=CHANGE_ME\n").splitlines()
    assert len(out[0].split("=", 1)[1]) == 14 and len(out[1].split("=", 1)[1]) == 64
    assert "SIGNUP_INVITE_CODE=CHANGE_ME_CODE" in (ROOT / ".env.example").read_text()


# ---------- chat screen ----------


def test_private_sources_are_labelled():
    src = {"id": "S2", "source": "my_notes.pdf", "title": "my_notes.pdf", "mine": True,
           "heading_path": ["Notes", "Shed"], "text": "code 1234"}  # fmt: skip
    assert "S2: my_notes.pdf (🔒 your document)" in ui_render.source_line(src)
    assert "From your own documents" in ui_render.source_panel(src)
    company = {**src, "mine": False}
    assert "🔒" not in ui_render.source_line(company) + ui_render.source_panel(company)
    assert "🔒 your document" in ui_render.sources_footer([src])


def test_my_documents_table_and_usage():
    data = {"documents": [
        {"id": "1", "filename": "a.pdf", "size_bytes": 2048, "searchable": True},
        {"id": "2", "filename": "b.csv", "size_bytes": 10, "status": "failed"},
    ], "usage": {"files": 2, "bytes": 2058, "max_files": 20, "max_total_bytes": 100 * 1024 * 1024,
                 "max_file_bytes": 10 * 1024 * 1024}}  # fmt: skip
    table = ui_render.my_documents_table(data)
    assert "2 of 20 files" in table and "100.0 MB" in table and "10.0 MB per file" in table
    assert "| a.pdf | 2 KB | yes |" in table and "| b.csv | 10 bytes | could not be read |" in table
    empty = ui_render.my_documents_table({"documents": [], "usage": data["usage"]})
    assert "not added any files" in empty
    assert "only you 🔒" in ui_render.documents_table([{"filename": "a.pdf", "private": True}])


def test_greeting_for_demo_accounts_and_my_documents():
    user = {
        "display_name": "Dee",
        "departments": ["General", "IT"],
        "roles": ["staff"],
        "my_documents": True,
        "is_demo": True,
        "expires_at": "2026-12-20T10:00:00+00:00",
    }
    text = ui_render.greeting(user)
    assert "your own files" in text and "demo account" in text and "2026-12-20" in text
    assert "demo account" not in ui_render.greeting({**user, "is_demo": False})


def test_accept_types_for_my_documents():
    types = ui_render.accept_types(S, S.my_documents_extensions)
    assert sorted(e for exts in types.values() for e in exts) == sorted(S.my_documents_extensions)


# ---------- Sign up page ----------


@pytest.fixture
def signup_app(monkeypatch):
    import chainlit.server
    from fastapi import FastAPI

    from ui import signup

    app = FastAPI()

    @app.get("/{full_path:path}")  # like Chainlit's catch-all, registered first
    async def catch_all(full_path: str):
        return {"catch_all": full_path}

    monkeypatch.setattr(chainlit.server, "app", app)
    calls = {}

    async def info(_url):
        return {"open": True, "demo_account_days": 7, "password_min_length": 8}

    async def fake_signup(_url, username, password, code, display_name):
        calls.update(username=username, code=code, display_name=display_name)
        if code != "GOOD":
            from ui.api_client import ApiError

            raise ApiError(403, "That invite code is not right.")
        return {"access_token": "t", "user": {}}

    monkeypatch.setattr(signup, "signup_info", info)
    monkeypatch.setattr(signup, "signup", fake_signup)
    signup.register()
    signup.register()  # twice (Chainlit reloads): no duplicate routes
    assert sum(getattr(r, "path", None) == "/signup" for r in app.router.routes) == 2
    return TestClient(app), calls


def test_signup_page_is_served_before_chainlits_catch_all(signup_app):
    client, _ = signup_app
    page = client.get("/signup?code=ABCD")
    assert page.status_code == 200 and "Create a demo account" in page.text
    assert 'value="ABCD"' in page.text and "7 days" in page.text
    assert client.get("/other").json() == {"catch_all": "other"}


def test_signup_page_success_and_refusal(signup_app):
    client, calls = signup_app
    form = {"invite_code": "GOOD", "username": "dee", "display_name": "Dee", "password": "x" * 9}
    resp = client.post("/signup", data=form, follow_redirects=False)
    assert resp.status_code == 303 and resp.headers["location"] == "/login?signed_up=1"
    assert calls == {"username": "dee", "code": "GOOD", "display_name": "Dee"}
    bad = client.post("/signup", data={**form, "invite_code": "<script>x</script>"})
    assert bad.status_code == 200 and "invite code is not right" in bad.text
    assert "<script>x</script>" not in bad.text and "&lt;script&gt;" in bad.text  # escaped
    assert "x" * 9 not in bad.text  # the password is never sent back


def test_login_page_gets_the_signup_link():
    js = (ROOT / "public" / "signup.js").read_text()
    assert 'href = "/signup"' in js or 'link.href = "/signup"' in js
    assert 'custom_js = "/public/signup.js"' in (ROOT / ".chainlit" / "config.toml").read_text()


def test_logins_file_has_the_signup_link_and_code(monkeypatch):
    from pydantic import SecretStr

    from scripts import write_logins
    from scripts.write_logins import render as logins

    monkeypatch.setattr(write_logins, "share_state", lambda s: {})  # not the Mac's real state

    assert "closed" in logins(S)
    text = logins(S.model_copy(update={"signup_invite_code": SecretStr("AAAA-BBBB-CCCC")}))
    assert "http://localhost:8001/signup" in text and "invite code: AAAA-BBBB-CCCC" in text
