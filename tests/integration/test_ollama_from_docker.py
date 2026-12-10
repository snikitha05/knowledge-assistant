import subprocess

import pytest

from app.core.config import get_settings

pytestmark = pytest.mark.integration


def test_containers_can_reach_native_ollama():
    """A throwaway container calls the Mac's Ollama via host.docker.internal."""
    settings = get_settings()
    out = subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "redis:7-alpine",
            "wget",
            "-qO-",
            f"{settings.ollama_docker_base_url}/api/tags",
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert out.returncode == 0, out.stderr
    assert settings.llm_model in out.stdout
