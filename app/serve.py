"""Start the API or the chat screen inside the production containers (Step 10).

    python -m app.serve api   →  uvicorn on API_HOST:API_PORT (no --reload), after the migrations
    python -m app.serve ui    →  Chainlit on UI_HOST:UI_PORT, allowing UI_ALLOW_ORIGINS

Everything comes from settings (app/core/config.py), so the Dockerfile has no host, port or
address of its own. On the Mac, `make run` / `make ui` stay as they are.
"""

import os
import re
import subprocess
import sys
from pathlib import Path

from app.core.config import Settings, get_settings

CHAINLIT_CONFIG = Path(".chainlit/config.toml")
_ORIGINS_LINE = re.compile(r"^allow_origins\s*=.*$", re.MULTILINE)


def api_command(s: Settings) -> list[str]:
    return [
        "uvicorn", "app.main:app", "--host", s.api_host, "--port", str(s.api_port),
        "--no-access-log", "--proxy-headers", "--forwarded-allow-ips", s.api_forwarded_allow_ips,
        "--timeout-graceful-shutdown", str(s.api_graceful_shutdown_seconds),
    ]  # fmt: skip


def ui_command(s: Settings) -> list[str]:
    return ["python", "-m", "ui.run", "--host", s.ui_host, "--port", str(s.ui_port), "--headless"]


def chainlit_origins(s: Settings) -> list[str]:
    """The chat screen's own local addresses plus the public ones (e.g. https://your-domain)."""
    local = [f"http://localhost:{s.ui_port}", f"http://127.0.0.1:{s.ui_port}"]
    return list(dict.fromkeys(local + [o.rstrip("/") for o in s.ui_allow_origins if o]))


def with_origins(config_text: str, origins: list[str]) -> str:
    line = "allow_origins = [" + ", ".join(f'"{o}"' for o in origins) + "]"
    if not _ORIGINS_LINE.search(config_text):
        raise ValueError("allow_origins line not found in .chainlit/config.toml")
    return _ORIGINS_LINE.sub(line, config_text, count=1)


def main(argv: list[str]) -> int:
    s = get_settings()
    if argv[1:] == ["api"]:
        if s.api_migrate_on_start:
            subprocess.run(["alembic", "upgrade", "head"], check=True)
        cmd = api_command(s)
    elif argv[1:] == ["ui"]:
        CHAINLIT_CONFIG.write_text(with_origins(CHAINLIT_CONFIG.read_text(), chainlit_origins(s)))
        cmd = ui_command(s)
    else:
        print("usage: python -m app.serve api|ui", file=sys.stderr)
        return 2
    os.execvp(cmd[0], cmd)  # replaces this process: signals go straight to the server
    return 0  # pragma: no cover


if __name__ == "__main__":
    sys.exit(main(sys.argv))
