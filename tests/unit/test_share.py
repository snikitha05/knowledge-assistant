"""The public link (`make share`) and the demo logins moved out of the code."""

import json
import re
from pathlib import Path

import httpx
import pytest
import yaml

from app.core.config import Settings
from scripts import setup_env, share, write_logins
from scripts.share_check import brand_problems
from ui.run import branding, merged_origins

ROOT = Path(__file__).parents[2]
CADDY_SHARE = (ROOT / "infra" / "caddy" / "Caddyfile.share").read_text()
CADDY_PROD = (ROOT / "infra" / "caddy" / "Caddyfile").read_text()
COMPOSE = yaml.safe_load((ROOT / "docker-compose.yml").read_text())["services"]
URL = "https://northwind-assistant.tail1234ab.ts.net"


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


def test_two_reviewer_logins_show_permissions_and_neither_is_an_admin():
    s = settings()
    users = {u["username"]: u for u in s.demo_users}
    staff, hr = users[s.share_login_user], users[s.share_hr_login_user]
    # staff login reads exactly like staff_member; HR login every department like hr_manager
    assert (staff["roles"], staff["departments"]) == (
        users["staff_member"]["roles"], users["staff_member"]["departments"])  # fmt: skip
    assert hr["departments"] == users["hr_manager"]["departments"] == ["all"]
    assert "hr" in hr["roles"] and "hr" not in staff["roles"]
    for u in (staff, hr):
        assert not set(u["roles"]) & set(s.document_admin_roles)  # can't change company files


def test_permission_questions_need_hr_access():
    """The note's permission questions are about HR-only or Finance documents (so the staff login
    is refused); its other questions are all readable by the staff login."""
    from app.core.access import AccessScope

    s = settings()
    users = {u["username"]: u for u in s.demo_users}
    staff = AccessScope.of("x", users[s.share_login_user]["roles"],
                           users[s.share_login_user]["departments"])  # fmt: skip
    hr = AccessScope.of("y", users[s.share_hr_login_user]["roles"],
                        users[s.share_hr_login_user]["departments"])  # fmt: skip
    assert hr.all_departments() and not staff.all_departments()
    assert {"hr", "finance"}.isdisjoint(staff.departments)
    assert len(s.share_permission_questions) == 2 and "salary" in s.share_permission_questions[0]


# --- the share script ---------------------------------------------------------------------------


def test_newest_login_link_is_found():
    logs = ("To authenticate, visit:\n\thttps://login.tailscale.com/a/aaa111\n"
            "To authenticate, visit:\n\thttps://login.tailscale.com/a/bbb222\n")  # fmt: skip
    pattern = settings().share_login_url_pattern
    assert share.last_match(logs, pattern) == "https://login.tailscale.com/a/bbb222"
    funnel = "Funnel is not enabled. Visit https://login.tailscale.com/f/funnel?node=nX1CNTRL now"
    assert share.last_match(funnel, pattern).endswith("node=nX1CNTRL")
    assert share.last_match("no link yet", pattern) is None
    assert share.last_match("https://evil.example.com/login.tailscale.com/a/x", pattern) is None


def test_address_comes_from_tailscale_status():
    status = {"BackendState": "Running", "Self": {"DNSName": URL[8:] + "."}}
    assert share.address_of(status) == URL
    assert share.address_of({"BackendState": "NeedsLogin", "Self": {"DNSName": ""}}) is None
    assert share.address_of({}) is None


def test_funnel_on_reads_funnel_status():
    on = {"AllowFunnel": {URL[8:] + ":443": True}}
    assert share.funnel_on(on, URL)
    assert not share.funnel_on({"AllowFunnel": {"other.tail1234ab.ts.net:443": True}}, URL)
    assert not share.funnel_on({}, URL)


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
        found = {"Status": 0, "Answer": [{"data": "203.0.113.7"}]}
        return httpx.Response(200, json=found if params["name"].startswith("northwind") else
                              {"Status": 3})  # fmt: skip

    monkeypatch.setattr(share.httpx, "get", fake_get)
    s = settings()
    assert share.published(URL, s)
    assert seen == {"url": s.share_dns_over_https_url,
                    "params": {"name": URL[8:], "type": "A"}}  # fmt: skip
    assert not share.published("https://not-yet-there.tail1234ab.ts.net", s)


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


# --- Caddy and the Tailscale containers --------------------------------------------------------


def test_share_proxy_hides_the_same_private_pages_as_production():
    private = re.compile(r"@private path (.+)")
    assert private.search(CADDY_SHARE).group(1) == private.search(CADDY_PROD).group(1)
    assert "respond @private" in CADDY_SHARE


def test_share_proxy_routes_to_the_mac_and_passes_the_visitors_address():
    s = settings()
    assert f"reverse_proxy @api host.docker.internal:{s.api_port}" in CADDY_SHARE
    assert f"reverse_proxy host.docker.internal:{s.ui_port}" in CADDY_SHARE
    # Only tailscaled (127.0.0.1) is trusted, read from the right: a visitor can't fake an address
    assert "trusted_proxies static 127.0.0.1/32 ::1/128" in CADDY_SHARE
    assert "trusted_proxies_strict" in CADDY_SHARE
    assert CADDY_SHARE.count("header_up X-Forwarded-For {client_ip}") == 2
    assert "Cf-Connecting-Ip" not in CADDY_SHARE and "admin off" in CADDY_SHARE


def test_funnel_reaches_caddy_inside_the_tailscale_container():
    s = settings()
    assert COMPOSE["share-proxy"]["network_mode"] == "service:tailscale"
    assert re.search(rf"^:{s.share_proxy_port} \{{", CADDY_SHARE, re.MULTILINE)
    assert set(s.share_compose_services) == {"tailscale", "share-proxy"}


def test_tailscale_keeps_its_login_and_waits_for_it():
    ts = COMPOSE["tailscale"]
    entry = ts["entrypoint"]
    # plain tailscaled: the image's containerboot gives a login 60 s and then restarts with a
    # new identity (the first login of 2026-12-16 was lost that way)
    assert entry[0] == "tailscaled" and "--tun=userspace-networking" in entry
    statedir = next(a.split("=", 1)[1] for a in entry if a.startswith("--statedir="))
    assert any(v.endswith(f":{statedir}") and v.startswith("tailscale_state:")
               for v in ts["volumes"])  # fmt: skip
    assert "TS_HOSTNAME" not in str(ts)  # the name is set by `tailscale up --hostname=…`
    assert settings().share_hostname == "northwind-assistant"


# --- the logins file and the note for the reviewer --------------------------------------------


def test_logins_file_has_the_link_both_logins_and_note(monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD_EVALUATOR", "abcde-fghjk-mnpqr-stuvw")
    monkeypatch.setenv("DEMO_PASSWORD_EVALUATOR_HR", "hrhrh-hrhrh-hrhrh-hrhrh")
    s = settings()
    text = write_logins.share_text(s, {"url": URL, "started": "2026-12-16 22:06"})
    assert URL in text
    for user, password in ((s.share_login_user, "abcde-fghjk-mnpqr-stuvw"),
                           (s.share_hr_login_user, "hrhrh-hrhrh-hrhrh-hrhrh")):  # fmt: skip
        assert f"Username:  {user}" in text and f"Password:  {password}" in text
    assert all(q in text for q in s.share_permission_questions)
    assert "Logout" in text
    assert all(q in text for q in s.share_try_questions)
    assert "How to evaluate this project" in text and "make share-stop" in text
    assert "stays the same" in text and "Northwind Knowledge Assistant" in text


def test_logins_file_says_when_the_link_is_off():
    text = write_logins.share_text(settings(), {})
    assert "OFF" in text and "ts.net" not in text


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


# --- branding: Northwind, not Chainlit ----------------------------------------------------------


def test_chat_screen_name_matches_settings():
    import tomllib

    ui = tomllib.loads((ROOT / ".chainlit" / "config.toml").read_text())["UI"]
    s = settings()
    assert ui["name"] == s.ui_app_name == "Northwind Knowledge Assistant"
    assert ui["description"] == s.ui_app_description
    assert (ROOT / "chainlit.md").read_text().startswith(f"# {s.ui_app_name}")


def test_logos_favicon_and_preview_picture_are_ours():
    from PIL import Image

    for name in ("favicon.svg", "logo_light.svg", "logo_dark.svg"):
        svg = (ROOT / "public" / name).read_text()
        assert "Northwind" in svg and "chainlit" not in svg.lower()
    s = settings()
    with Image.open(ROOT / s.ui_meta_image_path.lstrip("/")) as og:
        assert og.size == (1200, 630) and og.format == "PNG"  # link-preview size


def test_link_preview_points_at_the_public_address():
    s = settings(public_api_url=URL)
    b = branding(s)
    assert b["name"] == s.ui_app_name and b["description"] == s.ui_app_description
    assert b["custom_meta_url"] == URL
    assert b["custom_meta_image_url"] == URL + s.ui_meta_image_path
    local = branding(settings())  # http://localhost: no preview address (Chainlit's is not used)
    assert "custom_meta_url" not in local and local["name"] == s.ui_app_name


def test_brand_check_spots_chainlit_leftovers():
    s = settings()
    good = f'<title>{s.ui_app_name}</title><meta property="og:image" content="{URL}/public/og.png">'
    assert brand_problems(good, s) == []
    bad = ("<title>Assistant</title><meta property=\"og:image\" content=\"https://chainlit-cloud"
           ".s3.eu-west-3.amazonaws.com/logo/chainlit_banner.png\">")  # fmt: skip
    assert brand_problems(bad, s) == ["page title", "link preview points at Chainlit"]
