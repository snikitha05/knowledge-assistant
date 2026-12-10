import pytest

pytestmark = pytest.mark.integration


def test_ready_reports_every_service_ok(client):
    resp = client.get("/ready")
    body = resp.json()
    assert resp.status_code == 200, body
    assert {k: v["status"] for k, v in body["checks"].items()} == {
        "qdrant": "ok",
        "postgres": "ok",
        "redis": "ok",
        "ollama": "ok",
    }
