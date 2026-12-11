"""Request-ID middleware: each request gets an ID shown in all its log lines and the response.

Step 7: it also counts every request in the Prometheus metrics (by route template, never the
raw path) and returns the OpenTelemetry trace ID in `trace_id_header`.
"""

import re
import time
import uuid

import structlog
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.config import get_settings
from app.core.logging import get_logger
from app.observability import metrics
from app.observability.otel import current_ids

_SAFE_ID = re.compile(r"^[A-Za-z0-9._\-]+$")
log = get_logger("app.access")


def _valid_incoming(value: str | None, max_len: int) -> bool:
    return bool(value) and len(value) <= max_len and bool(_SAFE_ID.match(value))


def route_of(scope: Scope) -> str:
    """The matched route's template ("/api/v1/conversations/{conversation_id}"), or "unmatched"
    (so a scan of random paths cannot create thousands of metric series)."""
    # Routes in included routers: FastAPI keeps the full template (with /api/v1) here.
    ctx = (scope.get("fastapi") or {}).get("effective_route_context")
    path = getattr(ctx, "path_format", None) or getattr(scope.get("route"), "path", None)
    return path or "unmatched"


class RequestIDMiddleware:
    """Pure ASGI middleware (works with streaming responses)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        settings = get_settings()
        self.header_name = settings.request_id_header
        self.header_key = settings.request_id_header.lower().encode()
        self.max_len = settings.request_id_max_length
        self.trace_header = settings.trace_id_header.lower().encode()
        self.metrics = settings.metrics_enabled

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        incoming = None
        for key, value in scope.get("headers", []):
            if key == self.header_key:
                incoming = value.decode("latin-1")
                break
        request_id = incoming if _valid_incoming(incoming, self.max_len) else uuid.uuid4().hex

        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(request_id=request_id)
        start = time.perf_counter()
        status_code = 500

        async def send_wrapper(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
                headers = list(message.get("headers", []))
                headers.append((self.header_key, request_id.encode("latin-1")))
                ids = current_ids()
                if ids is not None:
                    headers.append((self.trace_header, ids[0].encode("latin-1")))
                message["headers"] = headers
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        except Exception:
            log.exception("request_failed", method=scope["method"], path=scope["path"])
            raise
        finally:
            elapsed = time.perf_counter() - start
            log.info(
                "request",
                method=scope["method"],
                path=scope["path"],
                status=status_code,
                duration_ms=round(elapsed * 1000, 2),
            )
            if self.metrics:
                route = route_of(scope)
                metrics.HTTP_REQUESTS.labels(scope["method"], route, str(status_code)).inc()
                metrics.HTTP_LATENCY.labels(scope["method"], route).observe(elapsed)
            structlog.contextvars.clear_contextvars()
