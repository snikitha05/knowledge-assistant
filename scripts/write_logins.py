"""Write the monitoring and chat addresses + logins to a private file and open it: `make logins`.

Passwords come from .env and are never printed to the terminal or the chat. The file
(`logins_file`, data/logins.txt) is in a git-ignored folder and readable only by you.
"""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.core.config import get_settings  # noqa: E402


def signup_text(s) -> str:
    code = s.signup_invite_code.get_secret_value()
    if not (s.signup_enabled and code):
        return "Sign up (demo accounts)   closed (no invite code set; run `make setup`)"
    return f"""Sign up (demo accounts)   http://localhost:{s.ui_port}{s.ui_signup_path}
    invite code: {code}
    Share the link and this code with the people you invite. Their account sees the
    General and IT documents plus their own files, and is deleted after {s.demo_account_days} days.
    Link that fills the code in: http://localhost:{s.ui_port}{s.ui_signup_path}?code={code}"""


def render(s) -> str:
    users = "\n".join(f"    {u['username']:<14} password: {u['password']:<18} ({u['display_name']})"
                      for u in s.demo_users)  # fmt: skip
    return f"""Knowledge Assistant: addresses and logins (this Mac only)
Keep this file private. It is not saved in git.

Chat screen        http://localhost:{s.ui_port}
{users}

{signup_text(s)}

Grafana (dashboards and alerts)   {s.grafana_url}
    username: {s.grafana_admin_user}
    password: {s.grafana_admin_password.get_secret_value()}
    Dashboards: {s.grafana_url}/dashboards/f/  (folder "Knowledge Assistant")
      Overview              {s.grafana_url}/d/ka-overview
      Answer speed          {s.grafana_url}/d/ka-pipeline
      Safety and ingestion  {s.grafana_url}/d/ka-safety
    Alert rules: {s.grafana_url}/alerting/list

Langfuse (one trace per question)   {s.langfuse_host}
    email:    {s.langfuse_admin_email}
    password: {s.langfuse_admin_password.get_secret_value()}
    Traces: {s.langfuse_host}/project/{s.langfuse_init_project_id}/traces
    (Langfuse only runs after `make up-all`.)

Prometheus (raw numbers, no login)   http://localhost:9090
API documentation (no login to view)  http://localhost:8000/docs
"""


def main() -> int:
    s = get_settings()
    path = s.logins_file if s.logins_file.is_absolute() else ROOT / s.logins_file
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render(s))
    path.chmod(0o600)
    print(f"Logins written to {path} (private, not in git).")
    if sys.platform == "darwin" and "--no-open" not in sys.argv:
        subprocess.run(["open", "-e", str(path)], check=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
