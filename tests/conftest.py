import os

# Unit tests count rate limits in memory and never load the guardrail models at start-up.
# (Set before the app modules are imported: the limiter is created on import.)
os.environ.setdefault("RATE_LIMIT_STORAGE", "memory://")
os.environ.setdefault("GUARD_WARMUP", "false")
# No Langfuse traces and no background database polling in tests (Step 7).
os.environ.setdefault("LANGFUSE_ENABLED", "false")
os.environ.setdefault("METRICS_POLL_ENABLED", "false")
# No background demo-account cleanup in tests (Step 9b); tests call it directly.
os.environ.setdefault("DEMO_CLEANUP_INTERVAL_SECONDS", "0")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from pydantic import SecretStr  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.guardrails import input_guard as input_guard_module  # noqa: E402
from app.guardrails.rate_limit import limiter  # noqa: E402
from app.main import create_app  # noqa: E402

TEST_JWT_SECRET = "test-secret-" + "x" * 40


@pytest.fixture(autouse=True)
def jwt_secret(monkeypatch):
    """Tests sign tokens with their own secret (no .env needed, e.g. in CI)."""
    monkeypatch.setattr(get_settings(), "jwt_secret", SecretStr(TEST_JWT_SECRET))


def rules_only_input_guard():
    """The real input guard without its two models (pattern rules, masking, topic limits)."""
    from app.guardrails.injection import InjectionDetector
    from app.guardrails.input_guard import InputGuard
    from app.guardrails.messages import load_messages
    from app.guardrails.pii import PiiMasker
    from app.guardrails.topic import TopicGuard
    from app.guardrails.toxicity import ToxicityDetector

    s = get_settings()
    return InputGuard(s, injection=InjectionDetector(s, None), toxicity=ToxicityDetector(s, None),
                      topic=TopicGuard(s),
                      masker=PiiMasker(s, s.pii_input_entities, s.pii_input_min_score),
                      messages=load_messages())  # fmt: skip


@pytest.fixture(autouse=True)
def light_guardrails(request, monkeypatch):
    """No 1 GB model downloads in unit tests, and a fresh rate-limit count for every test.
    Red-team and integration tests use the real models."""
    limiter.reset()
    limiter.enabled = get_settings().guard_rate_limit  # whatever an earlier test switched
    if request.node.get_closest_marker("redteam") or request.node.get_closest_marker("integration"):
        yield
        return
    built = []

    def lazy_guard():  # built only when a test asks (the worker container has no prompts/)
        if not built:
            built.append(rules_only_input_guard())
        return built[0]

    monkeypatch.setattr(input_guard_module, "get_input_guard", lazy_guard)
    yield


@pytest.fixture
def client() -> TestClient:
    return TestClient(create_app())
