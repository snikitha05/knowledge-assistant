def test_request_id_is_created_when_missing(client):
    resp = client.get("/health")
    rid = resp.headers.get("X-Request-ID")
    assert rid and len(rid) == 32


def test_request_id_is_echoed_back(client):
    resp = client.get("/health", headers={"X-Request-ID": "abc-123"})
    assert resp.headers["X-Request-ID"] == "abc-123"


def test_unsafe_request_id_is_replaced(client):
    resp = client.get("/health", headers={"X-Request-ID": "bad id\x01<script>"})
    assert resp.headers["X-Request-ID"] != "bad id\x01<script>"
    assert len(resp.headers["X-Request-ID"]) == 32


def test_each_request_gets_a_new_id(client):
    a = client.get("/health").headers["X-Request-ID"]
    b = client.get("/health").headers["X-Request-ID"]
    assert a != b
