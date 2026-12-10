import asyncio

import pytest

from app.core import checks


async def _ok(settings):
    return None


async def _fail(settings):
    raise ConnectionError("connection refused")


async def _hang(settings):
    await asyncio.sleep(10)


@pytest.fixture
def all_ok(monkeypatch):
    fakes = {name: _ok for name in checks.CHECKS}
    monkeypatch.setattr(checks, "CHECKS", fakes)
    return fakes


def test_ready_200_when_everything_is_up(client, all_ok):
    resp = client.get("/ready")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert set(body["checks"]) == {"qdrant", "postgres", "redis", "ollama"}
    assert all(c["status"] == "ok" for c in body["checks"].values())


def test_ready_503_when_a_dependency_is_down(client, all_ok):
    all_ok["redis"] = _fail
    resp = client.get("/ready")
    assert resp.status_code == 503
    body = resp.json()
    assert body["status"] == "error"
    assert body["checks"]["redis"]["status"] == "error"
    assert "connection refused" in body["checks"]["redis"]["error"]
    assert body["checks"]["postgres"]["status"] == "ok"


def test_ready_503_when_a_dependency_hangs(client, all_ok, monkeypatch):
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "ready_check_timeout_seconds", 0.1)
    all_ok["qdrant"] = _hang
    resp = client.get("/ready")
    assert resp.status_code == 503
    assert "timed out" in resp.json()["checks"]["qdrant"]["error"]
