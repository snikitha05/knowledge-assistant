import io
import json
import logging

import structlog
from fastapi.testclient import TestClient

from app.core.logging import configure_logging, get_logger
from app.main import create_app


def _lines(stream: io.StringIO) -> list[dict]:
    return [json.loads(line) for line in stream.getvalue().splitlines() if line.strip()]


def test_logs_are_valid_json_with_request_id():
    stream = io.StringIO()
    configure_logging("INFO", stream=stream)
    structlog.contextvars.bind_contextvars(request_id="req-1")
    get_logger("test").info("hello", answer=42)
    logging.getLogger("plain.stdlib").warning("from stdlib")
    structlog.contextvars.clear_contextvars()

    lines = _lines(stream)
    hello = next(line for line in lines if line["event"] == "hello")
    assert hello["request_id"] == "req-1"
    assert hello["answer"] == 42
    assert hello["level"] == "info"
    assert "timestamp" in hello
    assert any(line["event"] == "from stdlib" for line in lines)


def test_access_log_carries_same_request_id_as_header():
    app = create_app()
    stream = io.StringIO()
    configure_logging("INFO", stream=stream)
    resp = TestClient(app).get("/health", headers={"X-Request-ID": "trace-me"})
    access = [line for line in _lines(stream) if line["event"] == "request"]
    assert access, "no access log line written"
    assert access[-1]["request_id"] == resp.headers["X-Request-ID"] == "trace-me"
    assert access[-1]["status"] == 200
    assert access[-1]["path"] == "/health"
