"""The public link (`make share`) and the demo logins moved out of the code."""

import json
import re
from pathlib import Path

import httpx
import pytest
import yaml

from app.core.config import Settings
from scripts import setup_env, share, write_logins
from ui.run import merged_origins

ROOT = Path(__file__).parents[2]
CADDY_SHARE = (ROOT / "infra" / "caddy" / "Caddyfile.share").read_text()
CADDY_PROD = (ROOT / "infra" / "caddy" / "Caddyfile").read_text()
COMPOSE = yaml.safe_load((ROOT / "docker-compose.yml").read_text())["services"]
URL = "https://brave-quiet-river-lamp.trycloudflare.com"


def settings(**kw) -> Settings:
    return Settings(_env_file=None, **kw)


@pytest.fixture(autouse=True)
def no_demo_passwords_in_env(monkeypatch):
    """Chainlit loads .env into os.environ when imported (other UI tests), so clear the real
    demo passwords: each test sets only what it needs."""
    for u in Settings(_env_file=None).demo_users:
        monkeypatch.delenv(f"DEMO_PASSWORD_{u['username'].upper()}", raising=False)


# --- demo logins: passwords only in .env ------------------------------------------------------


def test_no_password_is_written_in_the_code():
    s = settings()
    assert all("password" not in u for u in s.demo_users)
    config = (ROOT / "app" / "core" / "config.py").read_text()
    assert "hr-demo-2026" not in config and "staff-demo-2026" not in config
    assert all(s.demo_password(u["username"]) == "" for u in s.demo_users)  # nothing by default


def test_demo_password_comes_from_the_environment(monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD_EVALUATOR", "abcde-fghjk-mnpqr-stuvw")
    s = settings()
    assert s.demo_password("evaluator") == "abcde-fghjk-mnpqr-stuvw"
    assert s.demo_password("nobody") == ""
    assert "abcde" not in repr(s)  # a SecretStr: never shown in logs or errors


def test_env_example_has_a_placeholder_for_every_demo_login():
    example = (ROOT / ".env.example").read_text()
    for u in settings().demo_users:
        assert f"DEMO_PASSWORD_{u['username'].upper()}=CHANGE_ME_PASSWORD" in example


def test_setup_makes_strong_passwords_that_can_be_typed():
    out = setup_env.render("A=CHANGE_ME_PASSWORD\nB=CHANGE_ME_PASSWORD\n")
    a, b = (line.split("=", 1)[1] for line in out.splitlines())
    pattern = r"^[a-z2-9]{5}(-[a-z2-9]{5}){3}$"
    assert re.match(pattern, a) and re.match(pattern, b) and a != b
    assert not set(a) & set("01ilo")  # no look-alike characters


def test_evaluator_reads_everything_but_is_not_an_admin():
    s = settings()
    users = {u["username"]: u for u in s.demo_users}
    ev = users[s.share_login_user]
    assert ev["departments"] == ["all"] and "hr" in ev["roles"]
    assert not set(ev["roles"]) & set(s.document_admin_roles)  # can't change company files


# --- the share script ---------------------------------------------------------------------------


def test_tunnel_address_is_the_last_one_printed():
    logs = (
        "INF Requesting new quick Tunnel on trycloudflare.com...\n"
        "INF |  https://old-name-one-two.trycloudflare.com   |\n"
        f"INF |  {URL}   |\n"
    )
    assert share.find_url(logs, settings().share_url_pattern) == URL
    assert share.find_url("no address yet", settings().share_url_pattern) is None
    # "trycloudflare.com" alone (no https:// name) is never taken for the address
    assert share.find_url("Requesting new quick Tunnel on trycloudflare.com", r"x^") is None


def test_public_env_sets_the_address_and_closes_sign_up():
    env = share.public_env(URL, settings())
    assert env["PUBLIC_API_URL"] == URL
    assert json.loads(env["UI_ALLOW_ORIGINS"]) == [URL]
    assert env["SIGNUP_ENABLED"] == "false"
    assert "SIGNUP_ENABLED" not in share.public_env(URL, settings(share_signup_open=True))
    assert share.public_env(None, settings()) == {}  # back to this Mac only


def test_settings_read_the_public_env(monkeypatch):
    for key, value in share.public_env(URL, settings()).items():
        monkeypatch.setenv(key, value)
    s = settings()
    assert s.public_api_url == URL and s.ui_allow_origins == [URL] and not s.signup_enabled


def test_only_this_projects_servers_are_ever_stopped():
    assert share.is_ours("/x/.venv/bin/python3 /x/.venv/bin/uvicorn app.main:app --port 8000")
    assert share.is_ours("uv run python -m ui.run --host 127.0.0.1 --port 8001 --headless")
    assert not share.is_ours("/Applications/Something.app/Contents/MacOS/server --port 8000")
    assert not share.is_ours("")


def test_servers_listen_on_this_mac_only():
    s = settings()
    for cmd in (share.api_command(s), share.ui_command(s)):
        assert cmd[cmd.index("--host") + 1] == "127.0.0.1"
    api = share.api_command(s)
    assert "--reload" not in api and api[api.index("--port") + 1] == str(s.api_port)


def test_published_uses_dns_over_https(monkeypatch):
    seen = {}

    def fake_get(url, params, headers, timeout):
        seen.update(url=url, params=params)
        found = {"Status": 0, "Answer": [{"data": "104.16.0.1"}]}
        return httpx.Response(200, json=found if params["name"].startswith("brave") else
                              {"Status": 3})  # fmt: skip

    monkeypatch.setattr(share.httpx, "get", fake_get)
    s = settings()
    assert share.published(URL, s)
    assert seen == {"url": s.share_dns_over_https_url,
                    "params": {"name": URL[8:], "type": "A"}}  # fmt: skip
    assert not share.published("https://not-yet-there.trycloudflare.com", s)


def test_published_is_false_when_the_dns_check_fails(monkeypatch):
    def broken(*a, **kw):
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(share.httpx, "get", broken)
    assert not share.published(URL, settings())


def test_state_round_trip(tmp_path):
    s = settings(share_state_file=tmp_path / "share" / "state.json")
    assert share.load_state(s) == {}
    share.save_state(s, {"url": URL, "api_pid": 1})
    assert share.load_state(s)["url"] == URL
    share.save_state(s, {})
    assert share.load_state(s) == {} and not (tmp_path / "share" / "state.json").exists()


def test_main_rejects_unknown_commands():
    assert share.main(["share.py"]) == 2
    assert share.main(["share.py", "delete-everything"]) == 2


# --- Caddy and the tunnel containers ------------------------------------------------------------


def test_share_proxy_hides_the_same_private_pages_as_production():
    private = re.compile(r"@private path (.+)")
    assert private.search(CADDY_SHARE).group(1) == private.search(CADDY_PROD).group(1)
    assert "respond @private" in CADDY_SHARE


def test_share_proxy_routes_to_the_mac_and_passes_the_visitors_address():
    s = settings()
    assert f"reverse_proxy @api host.docker.internal:{s.api_port}" in CADDY_SHARE
    assert f"reverse_proxy host.docker.internal:{s.ui_port}" in CADDY_SHARE
    # Cloudflare sets Cf-Connecting-Ip (visitors can't): per-IP rate limits count each visitor
    forwarded = "header_up X-Forwarded-For {http.request.header.Cf-Connecting-Ip}"
    assert CADDY_SHARE.count(forwarded) == 2
    assert "admin off" in CADDY_SHARE


def test_tunnel_points_at_the_share_proxy():
    command = COMPOSE["tunnel"]["command"]
    target = command[command.index("--url") + 1]
    port = re.search(r"^:(\d+) \{", CADDY_SHARE, re.MULTILINE).group(1)
    assert target == f"http://share-proxy:{port}"
    assert set(settings().share_compose_services) == {"share-proxy", "tunnel"}


# --- the logins file and the note for the reviewer --------------------------------------------


def test_logins_file_has_the_link_login_and_note(monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD_EVALUATOR", "abcde-fghjk-mnpqr-stuvw")
    s = settings()
    text = write_logins.share_text(s, {"url": URL, "started": "2026-12-16 22:06"})
    assert URL in text and f"Username:  {s.share_login_user}" in text
    assert "Password:  abcde-fghjk-mnpqr-stuvw" in text
    assert all(q in text for q in s.share_try_questions)
    assert "How to evaluate this project" in text and "make share-stop" in text


def test_logins_file_says_when_the_link_is_off():
    text = write_logins.share_text(settings(), {})
    assert "OFF" in text and "trycloudflare" not in text


def test_logins_file_lists_every_demo_login_without_code_passwords(monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD_HR_MANAGER", "hhhhh-hhhhh-hhhhh-hhhhh")
    monkeypatch.setattr(write_logins, "share_state", lambda s: {})
    text = write_logins.render(settings())
    assert "hhhhh-hhhhh-hhhhh-hhhhh" in text
    assert "staff_member" in text and "(not set: run make setup)" in text
    assert "evaluator" in text


@pytest.mark.parametrize(
    ("current", "extra", "expected"),
    [
        (["http://localhost:8001"], [URL + "/"], ["http://localhost:8001", URL]),
        (["http://localhost:8001"], [], ["http://localhost:8001"]),
        (["*"], [URL], ["*"]),
        ([URL], [URL], [URL]),
    ],
)
def test_chat_screen_allows_the_public_address_in_memory(current, extra, expected):
    assert merged_origins(current, extra) == expected


def test_logins_file_says_sign_up_is_closed_while_sharing(monkeypatch):
    monkeypatch.setenv("SIGNUP_INVITE_CODE", "AAAA-BBBB-CCCC")
    s = settings()
    assert "closed while the public link is on" in write_logins.signup_text(s, sharing=True)
    assert "AAAA-BBBB-CCCC" not in write_logins.signup_text(s, sharing=True)
    assert "AAAA-BBBB-CCCC" in write_logins.signup_text(s, sharing=False)
    assert "AAAA-BBBB-CCCC" in write_logins.signup_text(settings(share_signup_open=True), True)
