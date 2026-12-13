"""Step 10: load-test report and accounts, security-check set-up."""

import re
from argparse import Namespace
from datetime import UTC, datetime
from pathlib import Path

from app.core.config import Settings
from scripts import loadtest, security_check

ROOT = Path(__file__).parents[2]


def test_loadtest_usernames_use_the_prefix():
    s = Settings(_env_file=None, loadtest_user_prefix="loadtest_")
    names = loadtest.usernames(s, 50)
    assert names[0] == "loadtest_01" and names[-1] == "loadtest_50" and len(set(names)) == 50


def test_loadtest_report_reads_locust_numbers():
    s = Settings(_env_file=None)
    stats = [
        {"Name": "chat: full answer", "Request Count": "30", "Failure Count": "0", "50%": "8000",
         "95%": "21000", "Max Response Time": "25000", "Requests/s": "0.2"},
        {"Name": "documents", "Request Count": "100", "Failure Count": "1", "50%": "40",
         "95%": "120", "Max Response Time": "300", "Requests/s": "0.6"},
        {"Name": "Aggregated", "Request Count": "130", "Failure Count": "1", "50%": "50",
         "95%": "20000", "Max Response Time": "25000", "Requests/s": "0.8"},
    ]  # fmt: skip
    failures = [{"Name": "documents", "Error": "HTTPError 500", "Occurrences": "1"}]
    args = Namespace(users=50, minutes=3.0, host="http://localhost:8000")
    text = loadtest.report(stats, failures, args, s, datetime(2026, 12, 13, tzinfo=UTC))
    assert "50 people at once" in text
    assert "| chat: full answer | 30 | 0 | 8.0 s | 21.0 s | 25.0 s |" in text
    assert "| documents | 100 | 1 | 40 ms | 120 ms | 300 ms |" in text
    assert "failed 1 (0.8%)" in text and "10.0 a minute" in text and "HTTPError 500" in text


def test_loadtest_questions_are_ones_the_test_users_may_read():
    s = Settings(_env_file=None)
    assert s.loadtest_departments == ["General", "IT"] and len(s.loadtest_questions) >= 5


def test_security_check_audits_what_the_images_install():
    assert security_check.EXPORTS["core"] == ["--no-default-groups"]
    assert security_check.EXPORTS["ui"] == ["--only-group", "ui"]


def test_every_accepted_security_exception_is_explained():
    s = Settings(_env_file=None)
    doc = (ROOT / "docs" / "security.md").read_text()
    ignored = [line.split()[0] for line in (ROOT / ".trivyignore").read_text().splitlines()
               if line.strip() and not line.startswith("#")]  # fmt: skip
    for vuln in ignored + s.security_pip_audit_ignore:
        assert vuln in doc, f"{vuln} is accepted but not explained in docs/security.md"


def test_opentelemetry_is_a_fixed_version():
    lock = (ROOT / "uv.lock").read_text()
    version = re.search(r'name = "opentelemetry-api"\nversion = "([\d.]+)"', lock).group(1)
    assert tuple(int(x) for x in version.split(".")) >= (1, 45, 2)
