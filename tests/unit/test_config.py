from pathlib import Path

from app.core.config import Settings
from scripts.setup_env import PLACEHOLDER, render


def test_settings_read_from_environment(monkeypatch):
    monkeypatch.setenv("POSTGRES_PASSWORD", "pw")
    monkeypatch.setenv("POSTGRES_HOST", "db")
    s = Settings(_env_file=None)
    assert s.postgres_dsn == "postgresql://knowledge:pw@db:5432/knowledge"
    assert s.llm_model == "qwen3:8b"


def test_secrets_are_hidden_in_repr(monkeypatch):
    monkeypatch.setenv("REDIS_PASSWORD", "super-secret")
    assert "super-secret" not in repr(Settings(_env_file=None))


def test_setup_env_replaces_every_placeholder():
    example = (Path(__file__).parents[2] / ".env.example").read_text()
    out = render(example)
    settings_lines = [ln for ln in out.splitlines() if ln and not ln.startswith("#")]
    assert not any(ln.endswith(PLACEHOLDER) for ln in settings_lines)
    values = [line.split("=", 1)[1] for line in out.splitlines() if "_PASSWORD=" in line]
    assert values and all(len(v) == 64 for v in values)
    assert len(set(values)) == len(values)


def test_setup_env_never_overwrites(tmp_path):
    from scripts.setup_env import main

    (tmp_path / ".env.example").write_text("A=CHANGE_ME\n")
    (tmp_path / ".env").write_text("A=keep\n")
    main(tmp_path)
    assert (tmp_path / ".env").read_text() == "A=keep\n"


def test_setup_env_adds_only_missing_settings(tmp_path):
    from scripts.setup_env import main

    (tmp_path / ".env.example").write_text("A=CHANGE_ME\nJWT_SECRET=CHANGE_ME\nB=plain\n# C=x\n")
    (tmp_path / ".env").write_text("A=keep\n")
    main(tmp_path)
    lines = (tmp_path / ".env").read_text().splitlines()
    assert lines[0] == "A=keep"  # existing values untouched
    jwt = next(ln for ln in lines if ln.startswith("JWT_SECRET="))
    assert len(jwt.split("=", 1)[1]) == 64
    assert "B=plain" in lines and not any(ln.startswith("C=") for ln in lines)
    before = (tmp_path / ".env").read_text()
    main(tmp_path)  # second run: nothing more to add
    assert (tmp_path / ".env").read_text() == before


def test_env_example_has_login_secrets():
    example = (Path(__file__).parents[2] / ".env.example").read_text()
    assert "JWT_SECRET=CHANGE_ME" in example and "CHAINLIT_AUTH_SECRET=CHANGE_ME" in example
