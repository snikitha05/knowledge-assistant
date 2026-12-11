"""Shared FastAPI dependencies: the logged-in user, role checks, the answer pipeline.

Every `/api/v1` route except `POST /auth/login` depends on `get_current_user`, so a request
without a valid token never reaches the route. Roles and departments are re-read from the
database on every request (a token never carries permissions), so a deactivated user or a
changed role takes effect immediately.
"""

import uuid
from dataclasses import dataclass

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.access import AccessDenied, AccessScope
from app.core.config import Settings, get_settings
from app.core.db import get_session
from app.core.db import get_sessionmaker as _get_sessionmaker
from app.core.models import User
from app.core.security import TokenError, decode_access_token

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/v1/auth/login", auto_error=False)

NOT_LOGGED_IN = "Not logged in"


@dataclass(frozen=True)
class CurrentUser:
    id: uuid.UUID
    username: str
    display_name: str
    roles: tuple[str, ...]
    departments: tuple[str, ...]
    scope: AccessScope

    def has_any_role(self, roles: list[str]) -> bool:
        return bool(set(self.roles) & {r.lower() for r in roles})

    def is_document_admin(self, settings: Settings | None = None) -> bool:
        return self.has_any_role((settings or get_settings()).document_admin_roles)

    def public(self, settings: Settings | None = None) -> dict:
        s = settings or get_settings()
        spelled = {d.lower(): d for d in s.departments}  # "general" → "General"
        return {
            "username": self.username,
            "display_name": self.display_name,
            "roles": list(self.roles),
            "departments": [spelled.get(d, d) for d in self.departments],
            "can_manage_documents": self.is_document_admin(s),
        }


def unauthorized(detail: str = NOT_LOGGED_IN) -> HTTPException:
    return HTTPException(status.HTTP_401_UNAUTHORIZED, detail,
                         headers={"WWW-Authenticate": "Bearer"})  # fmt: skip


async def load_user(session: AsyncSession, username: str) -> CurrentUser:
    """The active user with this name, or 401. Never returns a user without access groups."""
    user = (
        await session.execute(select(User).where(User.username == username))
    ).scalar_one_or_none()
    if user is None or not user.is_active:
        raise unauthorized("This account does not exist or is switched off")
    try:
        scope = AccessScope.of(user.username, user.roles, user.departments)
    except AccessDenied as exc:
        raise HTTPException(status.HTTP_403_FORBIDDEN, str(exc)) from exc
    return CurrentUser(
        id=user.id, username=user.username, display_name=user.display_name or user.username,
        roles=scope.roles, departments=scope.departments, scope=scope,
    )  # fmt: skip


async def get_current_user(
    token: str | None = Depends(oauth2_scheme),
    session: AsyncSession = Depends(get_session),
) -> CurrentUser:
    if not token:
        raise unauthorized()
    try:
        username = decode_access_token(token)
    except TokenError as exc:
        raise unauthorized(str(exc)) from exc
    return await load_user(session, username)


async def require_document_admin(
    user: CurrentUser = Depends(get_current_user),
    settings: Settings = Depends(get_settings),
) -> CurrentUser:
    if not user.is_document_admin(settings):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "Only these roles may add or delete documents: "
            + ", ".join(settings.document_admin_roles),
        )
    return user


def get_db_sessionmaker() -> async_sessionmaker[AsyncSession]:
    """Sessions for work that outlives the request (streamed answers, background indexing)."""
    return _get_sessionmaker()


def get_answer_pipeline():
    """The answer pipeline (bge-m3 + re-ranker + qwen3). Replaced by a fake in tests."""
    from app.generation.answer import get_answerer

    return get_answerer()


def get_question_tracer():
    """Langfuse tracing (Step 7); does nothing when Langfuse is off. Replaced by a fake in tests."""
    from app.observability.tracing import get_tracer

    return get_tracer()


def get_input_guard():
    """The input guardrails (DeBERTa + toxicity models). Replaced by a fake in tests."""
    from app.guardrails.input_guard import get_input_guard as real

    return real()


def base_url(request: Request, settings: Settings) -> str:
    return (settings.public_api_url or str(request.base_url)).rstrip("/")
