"""Log in with a username and password; get a token to send as `Authorization: Bearer …`."""

from fastapi import APIRouter, Depends, Request
from fastapi.security import OAuth2PasswordRequestForm
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUser, get_current_user, load_user, unauthorized
from app.core.config import Settings, get_settings
from app.core.db import get_session
from app.core.logging import get_logger
from app.core.models import User
from app.core.security import burn_password_check, create_access_token, verify_password
from app.guardrails.rate_limit import ip_key, limiter, login_ip_limit

router = APIRouter(prefix="/auth", tags=["login"])
log = get_logger(__name__)

WRONG_LOGIN = "Wrong username or password"


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int  # seconds
    user: dict


@router.post("/login", response_model=TokenOut, summary="Log in (username + password)")
@limiter.limit(login_ip_limit, key_func=ip_key)
async def login(
    request: Request,
    form: OAuth2PasswordRequestForm = Depends(),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> TokenOut:
    """Form fields `username` and `password`. Returns a token valid for `jwt_expire_minutes`.
    The same message is given for an unknown user and a wrong password."""
    username = form.username.strip()
    user = (
        await session.execute(select(User).where(User.username == username))
    ).scalar_one_or_none()
    if user is None:
        burn_password_check(form.password)
        ok = False
    else:
        ok = verify_password(form.password, user.password_hash) and user.is_active
    if not ok:
        log.warning("login_failed", username=username[:128])
        raise unauthorized(WRONG_LOGIN)
    current = await load_user(session, user.username)
    log.info("login_ok", username=user.username)
    return TokenOut(
        access_token=create_access_token(user.username, settings),
        expires_in=settings.jwt_expire_minutes * 60,
        user=current.public(settings),
    )


@router.get("/me", summary="Who am I (roles, departments, what I may do)")
async def me(
    user: CurrentUser = Depends(get_current_user), settings: Settings = Depends(get_settings)
) -> dict:
    return user.public(settings)
