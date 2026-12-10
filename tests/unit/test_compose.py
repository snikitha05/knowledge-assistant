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
    everything = sum(_to_mb(s["mem_limit"]) for s in SERVICES.values())
    assert default <= 3 * 1024
    assert everything <= 6 * 1024  # Docker Desktop has 8 GB; leave headroom


def test_containers_use_host_ollama_url():
    assert Settings(_env_file=None).ollama_docker_base_url == "http://host.docker.internal:11434"
