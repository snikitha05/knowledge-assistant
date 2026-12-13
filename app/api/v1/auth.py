"""Log in with a username and password; get a token to send as `Authorization: Bearer …`.

Sign up (Step 9b): people the chat link is shared with can make a **demo account** with the
invite code (`SIGNUP_INVITE_CODE` in .env). A demo account reads what the `staff_member` demo
login reads (`demo_roles`, `demo_departments`) plus its own private files, has smaller "My
documents" limits, and expires after `demo_account_days` (then the cleanup deletes it and its
files). An empty invite code closes sign-up.
"""

import hmac
import re
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.security import OAuth2PasswordRequestForm
from pydantic import BaseModel
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUser, get_current_user, load_user, unauthorized
from app.core.config import Settings, get_settings
from app.core.db import get_session
from app.core.logging import get_logger
from app.core.models import User
from app.core.security import (
    PasswordError,
    burn_password_check,
    create_access_token,
    hash_password,
    verify_password,
)
from app.guardrails.rate_limit import ip_key, limiter, login_ip_limit, signup_ip_limit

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


# ---------- sign up (demo accounts) ----------

SIGNUP_CLOSED = "Sign-up is closed. Ask the person who shared this link for an account."
WRONG_CODE = "That invite code is not right. Ask the person who shared this link for it."
SIGNUP_LOCK_KEY = 0x5167_6E55_7000  # pg_advisory_xact_lock: one sign-up at a time (the cap)


class SignupIn(BaseModel):
    username: str
    password: str
    invite_code: str
    display_name: str | None = None


def signup_open(settings: Settings) -> bool:
    return settings.signup_enabled and bool(settings.signup_invite_code.get_secret_value())


def code_ok(given: str, settings: Settings) -> bool:
    """Constant-time comparison; spaces and letter case don't matter (codes are typed)."""
    want = settings.signup_invite_code.get_secret_value().strip().upper()
    return hmac.compare_digest(given.strip().upper().encode(), want.encode())


@router.get("/signup", summary="Is sign-up open? (no login needed)")
async def signup_info(settings: Settings = Depends(get_settings)) -> dict:
    return {
        "open": signup_open(settings),
        "demo_account_days": settings.demo_account_days,
        "username_rule": "3–32 characters: lower-case letters, digits, dot, dash, underscore; "
                         "starting with a letter or digit",
        "password_min_length": settings.password_min_length,
    }  # fmt: skip


@router.post("/signup", response_model=TokenOut, status_code=201,
             summary="Create a demo account with the invite code (no login needed)")  # fmt: skip
@limiter.limit(signup_ip_limit, key_func=ip_key)
async def signup(
    request: Request,
    body: SignupIn,
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> TokenOut:
    """Returns a login token straight away, like `POST /auth/login`."""
    if not signup_open(settings):
        raise HTTPException(403, SIGNUP_CLOSED)
    if not code_ok(body.invite_code, settings):
        log.warning("signup_wrong_code")
        raise HTTPException(403, WRONG_CODE)
    username = body.username.strip().lower()
    if not re.fullmatch(settings.signup_username_pattern, username):
        raise HTTPException(422, "Choose a username of 3–32 characters: lower-case letters, "
                                 "digits, dot, dash or underscore.")  # fmt: skip
    display = " ".join((body.display_name or "").split())[: settings.signup_display_name_max_chars]
    try:
        password_hash = hash_password(body.password, settings)
    except PasswordError as exc:
        raise HTTPException(422, f"Please choose another password: {exc}.") from exc

    await session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": SIGNUP_LOCK_KEY})
    taken = (
        await session.execute(select(User.id).where(func.lower(User.username) == username))
    ).first()
    if taken is not None:
        raise HTTPException(409, "That username is taken. Please choose another one.")
    now = datetime.now(UTC)
    active_demos = (
        await session.execute(
            select(func.count()).select_from(User)
            .where(User.is_demo.is_(True), User.is_active.is_(True), User.expires_at > now)
        )
    ).scalar_one()  # fmt: skip
    if active_demos >= settings.signup_max_demo_users:
        log.warning("signup_cap_reached", demo_users=active_demos)
        raise HTTPException(403, "There are no free demo accounts right now. Please try again "
                                 "later.")  # fmt: skip
    user = User(
        username=username, display_name=display or username, roles=list(settings.demo_roles),
        departments=list(settings.demo_departments), password_hash=password_hash,
        is_active=True, is_demo=True, expires_at=now + timedelta(days=settings.demo_account_days),
    )  # fmt: skip
    session.add(user)
    await session.commit()
    current = await load_user(session, username)
    log.info("signup_ok", username=username, expires_at=user.expires_at.isoformat())
    return TokenOut(
        access_token=create_access_token(username, settings),
        expires_in=settings.jwt_expire_minutes * 60,
        user=current.public(settings),
    )
