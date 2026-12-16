"""Guards the 16 GB Mac setup: Ollama stays native and every Docker service has a memory limit."""

from pathlib import Path

import yaml

from app.core.config import Settings

COMPOSE = yaml.safe_load((Path(__file__).parents[2] / "docker-compose.yml").read_text())
SERVICES = COMPOSE["services"]


def _to_mb(value: str) -> float:
    value = str(value).lower()
    units = {"g": 1024, "m": 1, "k": 1 / 1024}
    return float(value[:-1]) * units[value[-1]]


def test_no_ollama_container():
    assert "ollama" not in SERVICES
    assert not any("ollama" in str(svc.get("image", "")) for svc in SERVICES.values())


def test_every_service_has_a_memory_limit():
    missing = [name for name, svc in SERVICES.items() if "mem_limit" not in svc]
    assert not missing, f"services without mem_limit: {missing}"


def test_total_memory_caps_fit_docker_allotment():
    default = sum(_to_mb(s["mem_limit"]) for s in SERVICES.values() if "profiles" not in s)
    assert default <= 5 * 1024  # includes the ingestion worker (2 GB)
    profiles = {p for s in SERVICES.values() for p in s.get("profiles", [])}
    for profile in profiles:  # default services + one optional profile at a time
        extra = sum(_to_mb(s["mem_limit"]) for s in SERVICES.values()
                    if profile in s.get("profiles", []))  # fmt: skip
        # Docker Desktop has 8 GB; caps are limits, real use is lower
        assert default + extra <= 8 * 1024, profile


def test_share_profile_is_small_and_never_publishes_ports():
    share = {n: s for n, s in SERVICES.items() if "share" in s.get("profiles", [])}
    assert set(share) == {"share-proxy", "tailscale"}
    assert sum(_to_mb(s["mem_limit"]) for s in share.values()) <= 256
    assert not any("ports" in s for s in share.values())  # reached only through Tailscale Funnel
    assert all(":latest" not in s["image"] and ":" in s["image"] for s in share.values())


def test_containers_use_host_ollama_url():
    assert Settings(_env_file=None).ollama_docker_base_url == "http://host.docker.internal:11434"


def test_worker_image_has_tesseract_and_compose_reaches_services():
    dockerfile = (Path(__file__).parents[2] / "worker" / "Dockerfile").read_text()
    assert "tesseract-ocr" in dockerfile and "tesseract-ocr-eng" in dockerfile
    env = SERVICES["worker"]["environment"]
    assert env["POSTGRES_HOST"] == "postgres" and env["REDIS_HOST"] == "redis"
    assert "./data/uploads:/app/data/uploads" in SERVICES["worker"]["volumes"]


def test_langfuse_web_has_the_heap_it_needs():
    """With a 768 MB heap, langfuse-web ran out of memory and restarted in a loop whenever a
    score was sent or a page opened (measured use: ~1.0 GB). The heap must stay ≥ 1280 MB, and
    the container needs room above the heap for Node itself (~0.4 GB)."""
    web = SERVICES["langfuse-web"]
    heap = int(web["environment"]["NODE_OPTIONS"].split("--max-old-space-size=")[1].split()[0])
    assert heap >= 1280
    assert _to_mb(web["mem_limit"]) >= heap + 400


def test_make_wait_ignores_langfuse_stopped_on_purpose():
    """`make langfuse-off` leaves Langfuse containers "Exited (137)", the same code as a crash.
    `make wait` (used by `make up` and `make share`) failed on them until 2026-12-17; stopped
    containers now count only for the services `make up` starts."""
    makefile = (Path(__file__).parents[2] / "Makefile").read_text()
    wait = makefile.split("\nwait:", 1)[1].split("\n\n", 1)[0]
    assert "config --services" in wait  # the services `make up` starts
    assert "ps -a --format '{{.Status}}' $$core" in wait  # stopped ones only among those
    assert "ps --format '{{.Status}}'" in wait  # every running one must be healthy
    assert "langfuse-web langfuse-worker clickhouse minio" in makefile  # what langfuse-off stops
