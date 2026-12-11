import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.core.config import get_settings
from app.main import create_app

TEST_JWT_SECRET = "test-secret-" + "x" * 40


@pytest.fixture(autouse=True)
def jwt_secret(monkeypatch):
    """Tests sign tokens with their own secret (no .env needed, e.g. in CI)."""
    monkeypatch.setattr(get_settings(), "jwt_secret", SecretStr(TEST_JWT_SECRET))


@pytest.fixture
def client() -> TestClient:
    return TestClient(create_app())
