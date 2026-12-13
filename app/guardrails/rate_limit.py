"""Rate limits (slowapi), counted in Redis so they hold across API restarts.

- chat: per logged-in user (`rate_limit_chat_user`) and per IP address (`rate_limit_chat_ip`);
- login: per IP address (`rate_limit_login_ip`), against password guessing;
- "My documents" uploads: per user (`rate_limit_my_upload_user`);
- sign up: per IP address (`rate_limit_signup_ip`), against invite-code guessing and spam.

The user key is read from the login token without touching the database; a missing or bad token
counts against the IP address (the route then answers 401 anyway). If Redis is unreachable,
counting falls back to memory, so rate limiting never breaks chat. Too many requests → 429 with
the "please slow down" text from prompts/guardrails.yaml.
"""

import contextlib
import math

from fastapi import Request
from fastapi.responses import JSONResponse
from slowapi import Limiter
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address

from app.core.config import get_settings
from app.core.logging import get_logger
from app.core.security import TokenError, decode_access_token

log = get_logger(__name__)


def ip_key(request: Request) -> str:
    return f"ip:{get_remote_address(request)}"


def user_key(request: Request) -> str:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        try:
            return f"user:{decode_access_token(auth[7:].strip())}"
        except TokenError:
            pass
    return ip_key(request)


def chat_user_limit() -> str:
    return get_settings().rate_limit_chat_user


def chat_ip_limit() -> str:
    return get_settings().rate_limit_chat_ip


def login_ip_limit() -> str:
    return get_settings().rate_limit_login_ip


def my_upload_user_limit() -> str:
    return get_settings().rate_limit_my_upload_user


def signup_ip_limit() -> str:
    return get_settings().rate_limit_signup_ip


def _make_limiter() -> Limiter:
    s = get_settings()
    return Limiter(
        key_func=ip_key,
        storage_uri=s.rate_limit_storage or s.redis_url,
        in_memory_fallback_enabled=True,
        swallow_errors=True,
        headers_enabled=False,
        enabled=s.guard_rate_limit,
        key_prefix="ratelimit",
    )


limiter = _make_limiter()


async def rate_limited(request: Request, exc: RateLimitExceeded) -> JSONResponse:
    from app.guardrails.messages import load_messages

    retry = 1
    with contextlib.suppress(Exception):  # only for the Retry-After hint
        retry = max(1, math.ceil(exc.limit.limit.get_expiry()))
    from app.core.middleware import route_of
    from app.observability import metrics

    metrics.RATE_LIMITED.labels(route_of(request.scope)).inc()
    log.warning("rate_limited", path=request.url.path, key=user_key(request),
                limit=str(getattr(exc, "detail", "")))  # fmt: skip
    return JSONResponse({"detail": load_messages().get("rate_limited")}, status_code=429,
                        headers={"Retry-After": str(retry)})  # fmt: skip
