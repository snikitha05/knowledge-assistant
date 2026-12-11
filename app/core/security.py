"""Passwords (bcrypt) and tokens (JWT).

Two kinds of token, both signed with `jwt_secret`:
- **access** tokens: returned by `POST /api/v1/auth/login`, sent as `Authorization: Bearer …`.
- **file** tokens: short-lived links to one original document for one user (`?sig=…`), so a
  citation link can be opened in a browser tab, which cannot send a Bearer header.
"""

import uuid
from datetime import UTC, datetime, timedelta

import bcrypt
import jwt

from app.core.config import Settings, get_settings

ACCESS = "access"
FILE = "file"
BCRYPT_MAX_BYTES = 72  # bcrypt ignores anything longer; refuse instead of silently truncating


class TokenError(Exception):
    """The token is missing, expired, tampered with, or of the wrong kind."""


class PasswordError(ValueError):
    """The new password does not meet the rules."""


def check_password_rules(password: str, settings: Settings | None = None) -> None:
    s = settings or get_settings()
    if len(password) < s.password_min_length:
        raise PasswordError(f"the password must be at least {s.password_min_length} characters")
    if len(password.encode()) > BCRYPT_MAX_BYTES:
        raise PasswordError(f"the password must be at most {BCRYPT_MAX_BYTES} bytes")


def hash_password(password: str, settings: Settings | None = None) -> str:
    s = settings or get_settings()
    check_password_rules(password, s)
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt(rounds=s.bcrypt_rounds)).decode()


def verify_password(password: str, password_hash: str | None) -> bool:
    if not password_hash or len(password.encode()) > BCRYPT_MAX_BYTES:
        return False
    try:
        return bcrypt.checkpw(password.encode(), password_hash.encode())
    except ValueError:  # not a bcrypt hash
        return False


# A real hash to compare against when the user does not exist, so a wrong username takes as long
# as a wrong password (no way to discover which usernames exist by timing).
_DUMMY_HASH = bcrypt.hashpw(b"not-a-real-password", bcrypt.gensalt(rounds=4)).decode()


def burn_password_check(password: str) -> None:
    verify_password(password, _DUMMY_HASH)


def _secret(s: Settings) -> str:
    secret = s.jwt_secret.get_secret_value()
    if len(secret) < 32:
        raise RuntimeError("JWT_SECRET is missing or too short; run `make setup`")
    return secret


def _encode(claims: dict, minutes: int, s: Settings) -> str:
    now = datetime.now(UTC)
    payload = {**claims, "iss": s.jwt_issuer, "iat": now, "exp": now + timedelta(minutes=minutes),
               "jti": uuid.uuid4().hex}  # fmt: skip
    return jwt.encode(payload, _secret(s), algorithm=s.jwt_algorithm)


def _decode(token: str, kind: str, s: Settings) -> dict:
    try:
        claims = jwt.decode(
            token, _secret(s), algorithms=[s.jwt_algorithm], issuer=s.jwt_issuer,
            options={"require": ["exp", "iat", "iss", "sub", "typ"]},
        )  # fmt: skip
    except jwt.ExpiredSignatureError as exc:
        raise TokenError("the login has expired; please log in again") from exc
    except jwt.PyJWTError as exc:
        raise TokenError("invalid token") from exc
    if claims.get("typ") != kind:
        raise TokenError("wrong kind of token")
    return claims


def create_access_token(username: str, settings: Settings | None = None) -> str:
    s = settings or get_settings()
    return _encode({"sub": username, "typ": ACCESS}, s.jwt_expire_minutes, s)


def decode_access_token(token: str, settings: Settings | None = None) -> str:
    """Returns the username. Roles are always re-read from the database, never from the token."""
    return _decode(token, ACCESS, settings or get_settings())["sub"]


def create_file_token(username: str, doc_id: str, settings: Settings | None = None) -> str:
    s = settings or get_settings()
    claims = {"sub": username, "doc": str(doc_id), "typ": FILE}
    return _encode(claims, s.file_link_expire_minutes, s)


def decode_file_token(token: str, doc_id: str, settings: Settings | None = None) -> str:
    """Returns the username if the link was made for this document."""
    claims = _decode(token, FILE, settings or get_settings())
    if claims.get("doc") != str(doc_id):
        raise TokenError("this link is for a different document")
    return claims["sub"]
