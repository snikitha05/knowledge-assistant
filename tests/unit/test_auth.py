"""Passwords (bcrypt) and tokens (JWT): login tokens and signed file links."""

import time

import jwt
import pytest
from pydantic import SecretStr

from app.core.config import get_settings
from app.core.security import (
    PasswordError,
    TokenError,
    create_access_token,
    create_file_token,
    decode_access_token,
    decode_file_token,
    hash_password,
    verify_password,
)


@pytest.fixture
def fast_bcrypt(monkeypatch):
    monkeypatch.setattr(get_settings(), "bcrypt_rounds", 4)


def test_password_hash_and_verify(fast_bcrypt):
    h = hash_password("correct horse")
    assert h.startswith("$2") and "correct horse" not in h
    assert verify_password("correct horse", h)
    assert not verify_password("wrong horse", h)
    assert hash_password("correct horse") != h  # salted


def test_password_rules(fast_bcrypt):
    with pytest.raises(PasswordError):
        hash_password("short")
    with pytest.raises(PasswordError):
        hash_password("x" * 73)  # bcrypt would silently ignore the rest
    assert not verify_password("x" * 73, hash_password("x" * 72))


def test_verify_handles_missing_or_bad_hash():
    assert not verify_password("anything", None)
    assert not verify_password("anything", "")
    assert not verify_password("anything", "not-a-bcrypt-hash")


def test_access_token_round_trip():
    assert decode_access_token(create_access_token("hr_manager")) == "hr_manager"


def test_tampered_or_foreign_tokens_rejected():
    token = create_access_token("staff_member")
    head, body, sig = token.split(".")
    with pytest.raises(TokenError):
        decode_access_token(f"{head}.{body}.{sig[:-2]}xx")
    forged = jwt.encode({"sub": "hr_manager", "typ": "access", "iss": "knowledge-assistant",
                         "iat": int(time.time()), "exp": int(time.time()) + 60},
                        "another-secret-" + "y" * 40, algorithm="HS256")  # fmt: skip
    with pytest.raises(TokenError):
        decode_access_token(forged)
    unsigned = jwt.encode({"sub": "hr_manager", "typ": "access"}, None, algorithm="none")
    with pytest.raises(TokenError):
        decode_access_token(unsigned)
    with pytest.raises(TokenError):
        decode_access_token("garbage")


def test_expired_token_rejected(monkeypatch):
    monkeypatch.setattr(get_settings(), "jwt_expire_minutes", -1)
    token = create_access_token("hr_manager")
    with pytest.raises(TokenError, match="expired"):
        decode_access_token(token)


def test_file_token_is_not_a_login_and_vice_versa():
    file_token = create_file_token("staff_member", "doc-1")
    with pytest.raises(TokenError):
        decode_access_token(file_token)  # a leaked file link cannot be used to log in
    with pytest.raises(TokenError):
        decode_file_token(create_access_token("staff_member"), "doc-1")


def test_file_token_only_for_its_document():
    token = create_file_token("staff_member", "doc-1")
    assert decode_file_token(token, "doc-1") == "staff_member"
    with pytest.raises(TokenError, match="different document"):
        decode_file_token(token, "doc-2")


def test_missing_secret_refuses_to_sign(monkeypatch):
    monkeypatch.setattr(get_settings(), "jwt_secret", SecretStr(""))
    with pytest.raises(RuntimeError, match="JWT_SECRET"):
        create_access_token("hr_manager")
