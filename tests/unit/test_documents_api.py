"""Upload validation in the API (no database or queue needed: bad uploads stop first)."""

import pytest
from fastapi.testclient import TestClient

from app.core.db import get_session
from app.core.queue import get_queue
from app.main import create_app


@pytest.fixture
def api():
    app = create_app()

    async def no_session():
        yield None

    async def no_queue():
        return None

    app.dependency_overrides[get_session] = no_session
    app.dependency_overrides[get_queue] = no_queue
    return TestClient(app)


def post(api, name, data=b"a,b\n1,2", department="HR"):
    return api.post("/documents", files={"file": (name, data)}, data={"department": department})


def test_unsupported_file_type_rejected(api):
    resp = post(api, "setup.exe")
    assert resp.status_code == 400
    assert "not supported" in resp.json()["detail"]


def test_unknown_department_rejected(api):
    resp = post(api, "a.csv", department="Marketing")
    assert resp.status_code == 400
    assert "Unknown department" in resp.json()["detail"]


def test_empty_file_rejected(api):
    assert post(api, "a.csv", data=b"").status_code == 400


def test_too_large_file_rejected(api, monkeypatch):
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "max_upload_mb", 0)
    resp = post(api, "a.csv")
    assert resp.status_code == 400
    assert "larger than" in resp.json()["detail"]


def test_bad_role_name_rejected(api):
    resp = api.post(
        "/documents",
        files={"file": ("a.csv", b"a,b")},
        data={"department": "HR", "allowed_roles": "hr, drop table;"},
    )
    assert resp.status_code == 400


def test_url_must_be_http(api):
    resp = api.post("/documents/url", json={"url": "file:///etc/passwd", "department": "IT"})
    assert resp.status_code == 400
