"""Request-ID middleware: each request gets an ID shown in all its log lines and the response."""

import re
import time
import uuid

import structlog
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.config import get_settings
from app.core.logging import get_logger

_SAFE_ID = re.compile(r"^[A-Za-z0-9._\-]+$")
log = get_logger("app.access")


def _valid_incoming(value: str | None, max_len: int) -> bool:
    return bool(value) and len(value) <= max_len and bool(_SAFE_ID.match(value))


class RequestIDMiddleware:
    """Pure ASGI middleware (works with streaming responses)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        settings = get_settings()
        self.header_name = settings.request_id_header
        self.header_key = settings.request_id_header.lower().encode()
        self.max_len = settings.request_id_max_length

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
                message["headers"] = headers
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        except Exception:
            log.exception("request_failed", method=scope["method"], path=scope["path"])
            raise
        finally:
            log.info(
                "request",
                method=scope["method"],
                path=scope["path"],
                status=status_code,
                duration_ms=round((time.perf_counter() - start) * 1000, 2),
            )
            structlog.contextvars.clear_contextvars()
