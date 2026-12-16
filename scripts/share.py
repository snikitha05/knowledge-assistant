"""A free public link to the app running on this Mac: `make share`, `make share-stop`,
`make share-status`.

start  1. starts the Docker services and Ollama, makes sure the demo logins have their .env
          passwords (`make seed-users`);
       2. starts `share-proxy` (Caddy) and `tunnel` (a free Cloudflare quick tunnel: no account,
          no card) and reads the random https://….trycloudflare.com address it prints;
       3. restarts the API and chat screen with that address (source links, allowed origins)
          and sign-up closed, keeps the Mac awake (`caffeinate`), checks the public address
          answers, and writes the link + the reviewer's login + a "How to evaluate" note to
          data/logins.txt (private), then opens it.
stop   removes the tunnel and Caddy, lets the Mac sleep again, and restarts the API and chat
       screen for this Mac only (http://localhost:8001, sign-up as before).
status says whether the link is on and answering.

Every setting is `share_*` in app/core/config.py. Passwords are never printed.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.core.config import Settings, get_settings  # noqa: E402

COMPOSE = ["docker", "compose", "--profile", "share"]
UV = os.environ.get("UV", "uv")


# --- pure helpers (unit-tested) ---------------------------------------------------------------


def find_url(logs: str, pattern: str) -> str | None:
    """The last tunnel address cloudflared printed (a restarted tunnel prints a new one)."""
    found = re.findall(pattern, logs)
    return found[-1] if found else None


def public_env(url: str | None, s: Settings) -> dict[str, str]:
    """Environment for the API and chat screen: the public address, or this Mac only."""
    if not url:
        return {}
    env = {"PUBLIC_API_URL": url, "UI_ALLOW_ORIGINS": json.dumps([url])}
    if not s.share_signup_open:
        env["SIGNUP_ENABLED"] = "false"
    return env


def is_ours(command: str) -> bool:
    """Only this project's API / chat screen are ever stopped (never another program)."""
    return "app.main:app" in command or "ui.run" in command or "ui/app.py" in command


def api_command(s: Settings) -> list[str]:
    return [UV, "run", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(s.api_port),
            "--no-access-log", "--proxy-headers",
            "--forwarded-allow-ips", s.api_forwarded_allow_ips]  # fmt: skip


def ui_command(s: Settings) -> list[str]:
    return [UV, "run", "python", "-m", "ui.run", "--host", "127.0.0.1",
            "--port", str(s.ui_port), "--headless"]  # fmt: skip


# --- processes --------------------------------------------------------------------------------


def run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=ROOT, text=True, **kw)


def listeners(port: int) -> list[int]:
    out = run(["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"], capture_output=True).stdout
    return [int(p) for p in out.split()]


def command_of(pid: int) -> str:
    return run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True).stdout.strip()


def parent_of(pid: int) -> int:
    out = run(["ps", "-o", "ppid=", "-p", str(pid)], capture_output=True).stdout.strip()
    return int(out) if out else 0


def stop_pid(pid: int, wait: float = 15.0) -> None:
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    end = time.monotonic() + wait
    while time.monotonic() < end:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.3)
    with contextlib.suppress(ProcessLookupError):
        os.kill(pid, signal.SIGKILL)


def stop_port(port: int) -> None:
    """Stop this project's server on `port` (and its `--reload` parent), nothing else."""
    for pid in listeners(port):
        cmd = command_of(pid)
        if not cmd:  # already gone (e.g. ended with its `--reload` parent)
            continue
        if not is_ours(cmd):
            sys.exit(f"Port {port} is used by another program ({cmd[:60]}…); close it first.")
        parent = parent_of(pid)
        if parent > 1 and is_ours(command_of(parent)):
            stop_pid(parent)
        stop_pid(pid)


def start_server(cmd: list[str], log: Path, env: dict[str, str]) -> int:
    log = log.expanduser()
    with log.open("a") as out:
        proc = subprocess.Popen(cmd, cwd=ROOT, stdout=out, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, env={**os.environ, **env},
                                start_new_session=True)  # fmt: skip
    return proc.pid


def wait_ok(url: str, seconds: float, timeout: float) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            if httpx.get(url, timeout=timeout).status_code == 200:
                return True
        except httpx.HTTPError:
            pass
        time.sleep(2)
    return False


def published(url: str, s: Settings) -> bool:
    """Is the tunnel's name in public DNS yet? Asked over HTTPS, so a "not found" cached by
    this Mac or the router can't hide it."""
    host = url.split("://", 1)[-1].split("/", 1)[0]
    try:
        r = httpx.get(s.share_dns_over_https_url, params={"name": host, "type": "A"},
                      headers={"accept": "application/dns-json"},
                      timeout=s.share_check_timeout_seconds)  # fmt: skip
        return r.status_code == 200 and r.json().get("Status") == 0 and bool(r.json().get("Answer"))
    except (httpx.HTTPError, ValueError):
        return False


def wait_public(url: str, s: Settings) -> bool:
    """Wait until the address is in DNS and the app answers through it (progress each poll)."""
    start = time.monotonic()
    while (waited := time.monotonic() - start) < s.share_public_wait_seconds:
        if published(url, s):
            if wait_ok(f"{url}/health", 60, s.share_check_timeout_seconds):
                print(f"  answering after {waited / 60:.0f} min")
                return True
            print("  published; this Mac can't reach it yet (its DNS cache), others can")
            return True
        print(f"  not published yet ({waited / 60:.0f} min)…", flush=True)
        time.sleep(s.share_poll_seconds)
    return False


def restart_app(s: Settings, url: str | None) -> dict[str, int]:
    """(Re)start the API and chat screen, public (url) or for this Mac only (None)."""
    env = public_env(url, s)
    stop_port(s.ui_port)
    stop_port(s.api_port)
    run([UV, "run", "alembic", "upgrade", "head"], check=True, capture_output=True)
    api = start_server(api_command(s), s.share_api_log, env)
    if not wait_ok(f"http://127.0.0.1:{s.api_port}/health", s.share_start_wait_seconds,
                   s.share_check_timeout_seconds):  # fmt: skip
        sys.exit(f"The API did not start; see {s.share_api_log}.")
    ui = start_server(ui_command(s), s.share_ui_log, env)
    if not wait_ok(f"http://127.0.0.1:{s.ui_port}/", s.share_start_wait_seconds,
                   s.share_check_timeout_seconds):  # fmt: skip
        sys.exit(f"The chat screen did not start; see {s.share_ui_log}.")
    return {"api_pid": api, "ui_pid": ui}


# --- state ------------------------------------------------------------------------------------


def state_path(s: Settings) -> Path:
    return s.share_state_file if s.share_state_file.is_absolute() else ROOT / s.share_state_file


def load_state(s: Settings) -> dict:
    path = state_path(s)
    return json.loads(path.read_text()) if path.exists() else {}


def save_state(s: Settings, state: dict) -> None:
    path = state_path(s)
    path.parent.mkdir(parents=True, exist_ok=True)
    if state:
        path.write_text(json.dumps(state, indent=2))
    elif path.exists():
        path.unlink()


def write_logins(open_file: bool) -> None:
    run([UV, "run", "python", "scripts/write_logins.py", *([] if open_file else ["--no-open"])],
        check=True)  # fmt: skip


# --- commands ---------------------------------------------------------------------------------


def tunnel_url(s: Settings) -> str | None:
    end = time.monotonic() + s.share_tunnel_wait_seconds
    while time.monotonic() < end:
        logs = run([*COMPOSE, "logs", "--no-color", "tunnel"], capture_output=True).stdout
        url = find_url(logs, s.share_url_pattern)
        if url:
            return url
        time.sleep(2)
    return None


def start(s: Settings) -> int:
    if not s.demo_password(s.share_login_user):
        sys.exit(f"No password for {s.share_login_user} in .env: run `make setup` first.")
    print("Starting the services…")
    run(["make", "--no-print-directory", "up"], check=True, capture_output=True)
    if not wait_ok(f"{s.ollama_base_url}/api/version", 3, 3):
        ollama = shutil.which("ollama") or str(Path("~/.local/bin/ollama").expanduser())
        with Path("~/.ollama-serve.log").expanduser().open("a") as log:
            subprocess.Popen(
                [ollama, "serve"],
                stdout=log,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                start_new_session=True,
            )
        if not wait_ok(f"{s.ollama_base_url}/api/version", 60, 3):
            sys.exit("Ollama did not start (see ~/.ollama-serve.log).")
    run([UV, "run", "python", "scripts/seed_users.py"], check=True, capture_output=True)

    print("Opening the free Cloudflare tunnel…")
    run([*COMPOSE, "up", "-d", *s.share_compose_services], check=True, capture_output=True)
    url = tunnel_url(s)
    if not url:
        run([*COMPOSE, "rm", "-sf", *s.share_compose_services], capture_output=True)
        sys.exit("Cloudflare did not give an address (is the Mac online?). Try `make share` again.")

    print("Restarting the API and chat screen for the public link (about a minute)…")
    state = {"url": url, **restart_app(s, url), "started": time.strftime("%Y-%m-%d %H:%M")}
    if s.share_keep_awake:
        state["caffeinate_pid"] = subprocess.Popen(
            ["caffeinate", "-dims", "-w", str(state["api_pid"])],
            start_new_session=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ).pid
    save_state(s, state)

    write_logins(open_file=False)
    print("Waiting for Cloudflare to publish the address (a new one took 10–25 minutes)…")
    ok = wait_public(url, s)
    write_logins(open_file=True)
    if not ok:
        print(f"Warning: {url} does not answer yet. Try `make share-status` in a few minutes.")
        return 1
    print(f"\nPublic link is ON: {url}")
    print("The link, the login for your reviewer and a 'How to evaluate' note are in")
    print("data/logins.txt (opened now). Keep this Mac on, awake and online while it is shared.")
    print("Stop sharing with: make share-stop")
    return 0


def stop(s: Settings) -> int:
    state = load_state(s)
    run([*COMPOSE, "rm", "-sf", *s.share_compose_services], capture_output=True)
    if (pid := state.get("caffeinate_pid")) and "caffeinate" in command_of(pid):
        stop_pid(pid)
    save_state(s, {})
    print("Public link is OFF. Restarting the app for this Mac only…")
    restart_app(s, None)
    write_logins(open_file=False)
    print(f"The app still runs here: http://localhost:{s.ui_port}")
    return 0


def status(s: Settings) -> int:
    state = load_state(s)
    running = run([*COMPOSE, "ps", "-q", "tunnel"], capture_output=True).stdout.strip()
    url = state.get("url")
    if not (running and url):
        print("Public link is OFF (start it with `make share`).")
        return 1
    logs = run([*COMPOSE, "logs", "--no-color", "tunnel"], capture_output=True).stdout
    if find_url(logs, s.share_url_pattern) != url:  # e.g. Docker restarted the tunnel
        print("The tunnel restarted with a new address: run `make share` again.")
        return 1
    ok = wait_ok(f"{url}/health", 1, s.share_check_timeout_seconds)
    print(f"Public link is ON since {state.get('started')}: {url}")
    if ok:
        print("It answers.")
    elif not published(url, s):
        print("Cloudflare has not published this address yet (a new one took 10–25 minutes).")
    else:
        print("It is published but does not answer from this Mac: check `make share` ran fully.")
    return 0 if ok else 1


def main(argv: list[str]) -> int:
    s = get_settings()
    commands = {"start": start, "stop": stop, "status": status}
    if len(argv) != 2 or argv[1] not in commands:
        print("usage: python scripts/share.py start|stop|status", file=sys.stderr)
        return 2
    return commands[argv[1]](s)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
