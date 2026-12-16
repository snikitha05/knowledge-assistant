"""Step 10: production images, compose file, Caddy, start-up helpers, versions, runbooks, CI."""

import re
from pathlib import Path

import pytest
import yaml

from app import healthcheck, serve
from app.core.config import Settings
from scripts import prod_version

ROOT = Path(__file__).parents[2]


class _ComposeLoader(yaml.SafeLoader):
    """Compose's own tags (`!override`, `!reset`) read as plain values."""


for _tag in ("!override", "!reset"):
    _ComposeLoader.add_constructor(
        _tag, lambda loader, node: loader.construct_sequence(node)
        if isinstance(node, yaml.SequenceNode) else loader.construct_scalar(node)
    )  # fmt: skip

PROD = yaml.safe_load((ROOT / "docker-compose.prod.yml").read_text())
LOCAL = yaml.load((ROOT / "docker-compose.prod.local.yml").read_text(), Loader=_ComposeLoader)  # noqa: S506
SERVICES = PROD["services"]
DOCKERFILE = (ROOT / "docker" / "Dockerfile").read_text()
CADDYFILE = (ROOT / "infra" / "caddy" / "Caddyfile").read_text()
ONE_SHOT = {"ollama-pull"}


def _to_mb(value: str) -> float:
    value = str(value).lower()
    return float(value[:-1]) * {"g": 1024, "m": 1}[value[-1]]


def _stages() -> dict[str, str]:
    """FROM … AS name → the text of that stage."""
    parts = re.split(r"^FROM ", DOCKERFILE, flags=re.MULTILINE)[1:]
    out = {}
    for part in parts:
        head = part.splitlines()[0]
        name = head.split(" AS ")[-1].strip() if " AS " in head else head.strip()
        out[name] = part
    return out


# ---------------------------------------------------------------- compose


def test_every_prod_service_has_memory_limit_restart_and_healthcheck():
    for name, svc in SERVICES.items():
        assert "mem_limit" in svc, name
        if name in ONE_SHOT:
            assert svc["restart"] == "no"
            continue
        assert svc.get("restart") == "unless-stopped", name
        has_check = "healthcheck" in svc
        assert has_check or name in {"api", "ui", "worker"}, f"{name} has no healthcheck"


def test_app_images_have_their_own_healthcheck_in_the_dockerfile():
    stages = _stages()
    for target in ("api", "worker", "ui"):
        assert "HEALTHCHECK" in stages[target], target


def test_only_caddy_is_reachable_from_outside():
    for name, svc in SERVICES.items():
        for port in svc.get("ports", []):
            if name == "caddy":
                continue
            assert str(port).startswith("127.0.0.1:"), f"{name} publishes {port}"
    assert {"80:80", "443:443"} <= set(SERVICES["caddy"]["ports"])


def test_app_images_are_versioned_for_rollback():
    for name in ("api", "worker", "ui", "backup"):
        assert "${APP_VERSION" in SERVICES[name]["image"], name
    assert SERVICES["backup"]["image"].startswith("knowledge-assistant-api:")


def test_ollama_is_a_service_on_the_server_only():
    assert SERVICES["ollama"]["profiles"] == ["ollama"]
    assert SERVICES["ollama-pull"]["profiles"] == ["ollama"]
    assert "ollama" not in LOCAL["services"]
    for name in ("api", "worker"):
        env = LOCAL["services"][name]["environment"]
        assert env["OLLAMA_BASE_URL"] == "http://host.docker.internal:11434"


def test_memory_fits_the_target_server_and_the_mac_trial():
    server = sum(_to_mb(s["mem_limit"]) for n, s in SERVICES.items() if n not in ONE_SHOT)
    assert server <= 22 * 1024  # 24 GB Oracle ARM VM, leaving room for the OS
    assert _to_mb(SERVICES["api"]["mem_limit"]) >= 6 * 1024  # four models in float32 on the CPU


def test_hardening_and_no_secret_values_in_the_compose_file():
    for name, svc in SERVICES.items():
        if name in ONE_SHOT:
            continue
        assert "no-new-privileges:true" in svc.get("security_opt", []), name
        for key, value in (svc.get("environment") or {}).items():
            if any(w in key for w in ("PASSWORD", "SECRET", "KEY", "AUTH")):
                assert str(value).startswith("${"), f"{name}.{key} must come from .env"


def test_api_container_settings():
    env = SERVICES["api"]["environment"]
    assert env["API_HOST"] == "0.0.0.0" and env["API_MIGRATE_ON_START"] == "true"
    assert env["PUBLIC_API_URL"].startswith("https://")
    assert "uploads:/app/data/uploads" in SERVICES["api"]["volumes"]
    assert "uploads:/app/data/uploads" in SERVICES["worker"]["volumes"]
    assert SERVICES["backup"]["environment"]["BACKUP_PG_VIA_DOCKER"] == "false"
    assert SERVICES["ui"]["environment"]["UI_API_URL"] == "http://api:8000"


def test_prometheus_prod_scrapes_the_api_container():
    cfg = yaml.safe_load((ROOT / "infra/prometheus/prometheus.prod.yml").read_text())
    targets = [t for job in cfg["scrape_configs"] for sc in job["static_configs"]
               for t in sc["targets"]]  # fmt: skip
    assert "api:8000" in targets
    assert "prometheus.prod.yml" in " ".join(SERVICES["prometheus"]["command"])


# ---------------------------------------------------------------- Dockerfile


def test_dockerfile_is_multi_stage_and_runs_as_non_root():
    stages = _stages()
    for target in ("api", "worker", "ui"):
        text = stages[target]
        assert re.search(r"^USER app$", text, re.MULTILINE), f"{target} must run as `app`"
        assert "COPY --from=uv" not in text, f"{target} must not contain uv"
        assert "/opt/venv" in text
    assert "useradd --uid 10001" in stages["runtime"]
    assert "--no-default-groups" in stages["build-core"]  # no pytest/ruff/ragas in the images
    assert "--only-group ui" in stages["build-ui"]


def test_only_the_worker_has_tesseract_and_only_the_api_has_pg_dump():
    stages = _stages()
    assert "tesseract-ocr-eng" in stages["worker"]
    assert "tesseract" not in stages["api"] and "tesseract" not in stages["ui"]
    assert "postgresql-client-17" in stages["api"]


def test_dockerignore_keeps_secrets_and_data_out_of_images():
    ignored = (ROOT / ".dockerignore").read_text().split()
    for entry in (".env", "data", "backups", ".git", ".venv"):
        assert entry in ignored


# ---------------------------------------------------------------- Caddy


def test_caddy_routes_and_hides_private_pages():
    assert "{$DOMAIN}" in CADDYFILE
    assert "reverse_proxy @api api:8000" in CADDYFILE
    assert "reverse_proxy ui:8001" in CADDYFILE
    private = re.search(r"@private path (.+)", CADDYFILE).group(1).split()
    for path in ("/metrics", "/docs", "/openapi.json", "/ready"):
        assert path in private
    assert "Strict-Transport-Security" in CADDYFILE
    assert "flush_interval -1" in CADDYFILE  # answers stream word by word


# ---------------------------------------------------------------- start-up helpers


def test_api_command_uses_settings():
    s = Settings(_env_file=None, api_host="0.0.0.0", api_port=8123)
    cmd = serve.api_command(s)
    assert cmd[:2] == ["uvicorn", "app.main:app"]
    assert cmd[cmd.index("--host") + 1] == "0.0.0.0" and cmd[cmd.index("--port") + 1] == "8123"
    assert "--reload" not in cmd and "--proxy-headers" in cmd


def test_ui_command_goes_through_the_compat_launcher():
    s = Settings(_env_file=None, ui_host="0.0.0.0", ui_port=8001)
    assert serve.ui_command(s)[:3] == ["python", "-m", "ui.run"]


def test_chainlit_origins_add_the_public_address():
    s = Settings(_env_file=None, ui_port=8001, ui_allow_origins=["https://chat.example.com/"])
    origins = serve.chainlit_origins(s)
    assert origins == ["http://localhost:8001", "http://127.0.0.1:8001", "https://chat.example.com"]
    text = 'a = 1\nallow_origins = ["http://localhost:8001"]\nb = 2\n'
    out = serve.with_origins(text, origins)
    assert (
        'allow_origins = ["http://localhost:8001", "http://127.0.0.1:8001", '
        '"https://chat.example.com"]'
        in out
        and out.startswith("a = 1")
        and "b = 2" in out
    )
    with pytest.raises(ValueError):
        serve.with_origins("nothing here", origins)


def test_the_real_chainlit_config_has_an_origins_line():
    serve.with_origins((ROOT / ".chainlit/config.toml").read_text(), ["https://x"])


def test_serve_refuses_unknown_commands(capsys):
    assert serve.main(["serve", "nope"]) == 2
    assert healthcheck.main(["hc"]) == 2


def test_healthcheck_urls_and_failure():
    s = Settings(_env_file=None, api_port=8000, ui_port=8001)
    assert healthcheck.url_for("api", s) == "http://127.0.0.1:8000/health"
    assert healthcheck.url_for("ui", s) == "http://127.0.0.1:8001/"
    assert healthcheck.check("http://127.0.0.1:9/", 0.5) is False


def test_otel_compat_gives_chainlit_the_old_name():
    from opentelemetry.sdk._logs import export

    import ui.otel_compat  # noqa: F401

    assert export.LogExporter is export.LogRecordExporter or hasattr(export, "LogExporter")


# ---------------------------------------------------------------- versions (rollback)


def test_set_version_remembers_the_previous_one():
    text = "A=1\nAPP_VERSION=old\nB=2\n"
    out = prod_version.set_version(text, "new")
    assert prod_version.read(out, "APP_VERSION") == "new"
    assert prod_version.read(out, "PREVIOUS_APP_VERSION") == "old"
    assert "A=1" in out and "B=2" in out
    again = prod_version.set_version(out, "new")  # same version again: previous stays
    assert prod_version.read(again, "PREVIOUS_APP_VERSION") == "old"
    assert prod_version.read(prod_version.set_version("", "v1"), "PREVIOUS_APP_VERSION") == ""


# ---------------------------------------------------------------- runbooks and Makefile


def _make_targets() -> set[str]:
    text = (ROOT / "Makefile").read_text()
    return set(re.findall(r"^([a-zA-Z][a-zA-Z0-9_-]*):", text, re.MULTILINE))


def test_runbooks_exist_and_their_commands_exist():
    targets = _make_targets()
    books = {p.name for p in (ROOT / "docs" / "runbooks").glob("*.md")}
    assert {"README.md", "restart.md", "restore-backup.md", "add-documents.md",
            "rollback.md"} <= books  # fmt: skip
    for book in (ROOT / "docs" / "runbooks").glob("*.md"):
        for target in re.findall(r"\bmake ([a-z][a-z0-9-]*[a-z0-9])\b(?!-)", book.read_text()):
            assert target in targets, f"{book.name} mentions `make {target}`, which doesn't exist"


def test_ci_workflow_runs_tests_redteam_and_quality_check():
    wf = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text())
    triggers = wf.get("on") or wf.get(True)  # YAML 1.1 reads `on` as True
    assert "push" in triggers and "pull_request" in triggers
    text = (ROOT / ".github" / "workflows" / "ci.yml").read_text()
    for needle in ("ruff check", "pytest", "tests/redteam", "security_check"):
        assert needle in text, needle
    quality = (ROOT / ".github" / "workflows" / "quality.yml").read_text()
    assert "eval.ci_check" in quality and "app/retrieval/**" in quality
    images = (ROOT / ".github" / "workflows" / "images.yml").read_text()
    assert "--skip-packages --skip-repo" in images


def test_security_updates_are_not_cached_forever():
    """A rebuild reused a cached `apt-get upgrade` layer with an old, vulnerable package
    (2026-12-17); the build date is now part of that step."""
    dockerfile = (ROOT / "docker" / "Dockerfile").read_text()
    step = dockerfile.split("ARG SECURITY_UPDATES", 1)[1].split("\n\n", 1)[0]
    assert "${SECURITY_UPDATES}" in step and "apt-get upgrade" in step
    assert "--build-arg SECURITY_UPDATES=$$(date +%F)" in (ROOT / "Makefile").read_text()
    workflow = (ROOT / ".github" / "workflows" / "images.yml").read_text()
    assert "--build-arg SECURITY_UPDATES=$(date +%F)" in workflow
