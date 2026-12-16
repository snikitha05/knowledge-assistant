"""A free public link to the app running on this Mac: `make share`, `make share-stop`,
`make share-status`.

start  1. starts the Docker services and Ollama, makes sure the demo logins have their .env
          passwords (`make seed-users`);
       2. starts `tailscale` and `share-proxy` (Caddy). The first time only, it prints a link to
          log in to Tailscale (free Personal plan) and, if Funnel isn't allowed yet, a link to
          allow it. The address https://<share_hostname>.<tailnet>.ts.net then never changes;
       3. restarts the API and chat screen with that address (source links, allowed origins)
          and sign-up closed, keeps the Mac awake (`caffeinate`), checks the public address
          answers, and writes the link + the reviewer's login + a "How to evaluate" note to
          data/logins.txt (private), then opens it.
stop   stops Tailscale and Caddy (the login is kept for next time), lets the Mac sleep again,
       and restarts the API and chat screen for this Mac only (http://localhost:8001, sign-up
       as before).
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


def last_match(text: str, pattern: str) -> str | None:
    """The last match in a log (e.g. the newest Tailscale login link)."""
    found = re.findall(pattern, text)
    return found[-1] if found else None


def address_of(status: dict) -> str | None:
    """https://<machine>.<tailnet>.ts.net from `tailscale status --json` (None before login)."""
    name = (status.get("Self") or {}).get("DNSName", "").rstrip(".")
    return f"https://{name}" if name else None


def funnel_on(funnel_status: dict, url: str) -> bool:
    """Does `tailscale funnel status --json` show Funnel on for this address (port 443)?"""
    host = url.split("://", 1)[-1]
    return bool((funnel_status.get("AllowFunnel") or {}).get(f"{host}:443"))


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
    """Is the address in public DNS yet? Asked over HTTPS, so a "not found" cached by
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


def tailscale(*args: str, timeout: float = 30) -> subprocess.CompletedProcess:
    return run([*COMPOSE, "exec", "-T", "tailscale", "tailscale", *args],
               capture_output=True, timeout=timeout)  # fmt: skip


def tailscale_json(*args: str) -> dict:
    try:
        out = tailscale(*args, "--json").stdout
        return json.loads(out) if out.strip() else {}
    except (subprocess.TimeoutExpired, ValueError):
        return {}


def run_showing_links(cmd: list[str], s: Settings, what: str) -> None:
    """Run a Tailscale command that may wait for the owner to open a link; show each link."""
    proc = subprocess.Popen(cmd, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            stdin=subprocess.DEVNULL, text=True)  # fmt: skip
    shown = set()
    for line in proc.stdout or []:
        link = last_match(line, s.share_login_url_pattern)
        if link and link not in shown:
            print(f"\n  ACTION NEEDED (first time only): open this link and {what}:\n"
                  f"  {link}\n", flush=True)  # fmt: skip
            shown.add(link)
    try:
        proc.wait(timeout=s.share_login_wait_seconds)
    except subprocess.TimeoutExpired:
        proc.kill()


def ensure_login(s: Settings) -> str:
    """Log the container in to Tailscale (the first time, print the link and wait for it);
    return the fixed public address."""
    for _ in range(20):  # tailscaled needs a moment after the container starts
        status = tailscale_json("status")
        if status.get("BackendState"):
            break
        time.sleep(1)
    if not (status.get("BackendState") == "Running" and address_of(status)):
        run_showing_links([*COMPOSE, "exec", "-T", "tailscale", "tailscale", "up",
                           f"--hostname={s.share_hostname}"], s, "log in to Tailscale")  # fmt: skip
        status = tailscale_json("status")
    if url := address_of(status):
        return url
    sys.exit("Not logged in to Tailscale. Run `make share` again for a new link.")


def ensure_funnel(s: Settings, url: str) -> None:
    """Switch Funnel on (kept in Tailscale's state). The first time, Tailscale may print a link
    to allow Funnel and HTTPS for the tailnet; it is shown and waited for."""
    if funnel_on(tailscale_json("funnel", "status"), url):
        return
    run_showing_links([*COMPOSE, "exec", "-T", "tailscale", "tailscale", "funnel", "--bg", "--yes",
                       f"http://127.0.0.1:{s.share_proxy_port}"], s, "allow Funnel")  # fmt: skip
    if not funnel_on(tailscale_json("funnel", "status"), url):
        sys.exit("Funnel is not on. Run `make share` again (it prints the link to allow it).")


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

    print("Starting Tailscale Funnel…")
    run([*COMPOSE, "up", "-d", *s.share_compose_services], check=True, capture_output=True)
    url = ensure_login(s)
    ensure_funnel(s, url)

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
    print(f"Checking {url} answers (the very first time, DNS can take up to 10 minutes)…")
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
    running = run([*COMPOSE, "ps", "-q", "tailscale"], capture_output=True).stdout.strip()
    url = state.get("url")
    if not (running and url):
        print("Public link is OFF (start it with `make share`).")
        return 1
    ok = wait_ok(f"{url}/health", 1, s.share_check_timeout_seconds)
    print(f"Public link is ON since {state.get('started')}: {url}")
    if ok:
        print("It answers.")
    elif not published(url, s):
        print("The address is not in public DNS yet (the first time can take 10 minutes).")
    else:
        print("It does not answer from this Mac: run `make share` again.")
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
