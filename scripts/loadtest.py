"""Load test: 50 people using the assistant at once (Step 10, `make loadtest`).

1. Creates temporary accounts `loadtest_01` … (staff access, a random password kept only in a
   private file under data/ for the run).
2. Runs Locust headless (loadtest/locustfile.py) against the API for a few minutes.
3. Writes a plain-English report (docs/loadtest/<date>.md) from Locust's numbers.
4. Deletes the accounts again (with their conversations), even if the run failed.

    uv run --group load python scripts/loadtest.py [--users 50] [--minutes 3] [--host URL]

Every simulated person comes from this one computer, so they share one IP address; the per-IP
limits (login, chat) would treat them as one very busy person. Start the API for the test with
the per-IP limits raised (the Makefile does: `make loadtest-api`); the per-user limits stay.
"""

import argparse
import asyncio
import csv
import json
import os
import secrets
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import delete, select  # noqa: E402

from app.core.config import Settings, get_settings  # noqa: E402
from app.core.db import make_engine, make_sessionmaker  # noqa: E402
from app.core.logging import configure_logging  # noqa: E402
from app.core.models import User  # noqa: E402
from app.core.security import hash_password  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / "data" / "loadtest"


def usernames(s: Settings, n: int) -> list[str]:
    return [f"{s.loadtest_user_prefix}{i:02d}" for i in range(1, n + 1)]


def _ours(s: Settings):
    return User.username.like(f"{s.loadtest_user_prefix}%")


async def create_users(s: Settings, n: int) -> list[dict]:
    password = secrets.token_urlsafe(18)
    hashed = await asyncio.to_thread(hash_password, password)  # one hash, shared: fast
    engine = make_engine(s)
    try:
        async with make_sessionmaker(engine)() as session:
            await session.execute(delete(User).where(_ours(s)))
            for name in usernames(s, n):
                session.add(User(username=name, display_name=f"Load test {name[-2:]}",
                                 roles=s.loadtest_roles, departments=s.loadtest_departments,
                                 password_hash=hashed, is_active=True))  # fmt: skip
            await session.commit()
    finally:
        await engine.dispose()
    return [{"username": u, "password": password} for u in usernames(s, n)]


async def delete_users(s: Settings) -> int:
    engine = make_engine(s)
    try:
        async with make_sessionmaker(engine)() as session:
            found = (await session.execute(
                select(User.id).where(_ours(s))
            )).all()  # fmt: skip
            await session.execute(delete(User).where(_ours(s)))
            await session.commit()
            return len(found)
    finally:
        await engine.dispose()


def read_stats(path: Path) -> list[dict]:
    with path.open() as f:
        return list(csv.DictReader(f))


def _num(row: dict, key: str) -> float:
    try:
        return float(row.get(key) or 0)
    except ValueError:
        return 0.0


def report(stats: list[dict], failures: list[dict], args, s: Settings, started: datetime) -> str:
    def secs(ms: float) -> str:
        return f"{ms / 1000:.1f} s" if ms >= 1000 else f"{ms:.0f} ms"

    rows = [r for r in stats if r["Name"] != "Aggregated"]
    total = next((r for r in stats if r["Name"] == "Aggregated"), None)
    lines = [
        f"# Load test: {args.users} people at once ({started:%Y-%m-%d %H:%M} UTC)",
        "",
        f"- Address tested: `{args.host}` (API {s.app_version}, model `{s.llm_model}`)",
        f"- {args.users} simulated people, started {s.loadtest_spawn_rate:g} per second, for "
        f"{args.minutes:g} minutes, {s.loadtest_wait_min_seconds:g}-"
        f"{s.loadtest_wait_max_seconds:g} s between each person's actions.",
        "- Mix: questions 40%, document list 20%, past conversations 20%, my documents 10%, "
        "health 10%.",
        "",
        "| What | Requests | Failed | Median | 95% under | Slowest |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for r in sorted(rows, key=lambda r: r["Name"]):
        lines.append(
            f"| {r['Name']} | {int(_num(r, 'Request Count'))} | {int(_num(r, 'Failure Count'))} | "
            f"{secs(_num(r, '50%'))} | {secs(_num(r, '95%'))} | "
            f"{secs(_num(r, 'Max Response Time'))} |"
        )
    if total:
        n, bad = _num(total, "Request Count"), _num(total, "Failure Count")
        share = 100 * bad / n if n else 0
        lines += ["", f"**All requests:** {int(n)}, failed {int(bad)} ({share:.1f}%), "
                      f"{_num(total, 'Requests/s'):.1f} per second."]  # fmt: skip
    answers = next((r for r in rows if r["Name"] == "chat: full answer"), None)
    if answers:
        per_min = _num(answers, "Request Count") / args.minutes
        lines += [f"**Questions answered:** {int(_num(answers, 'Request Count'))} "
                  f"({per_min:.1f} a minute)."]  # fmt: skip
    if failures:
        lines += ["", "## Failures", "", "| What | Error | Times |", "|---|---|---:|"]
        for f in failures:
            lines.append(f"| {f['Name']} | {f['Error'][:120]} | {f['Occurrences']} |")
    lines.append("")
    return "\n".join(lines)


def main() -> int:
    s = get_settings()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--users", type=int, default=s.loadtest_users)
    ap.add_argument("--minutes", type=float, default=s.loadtest_minutes)
    ap.add_argument("--host", default=s.loadtest_host)
    ap.add_argument("--note", default="", help="a line added to the report (e.g. the set-up)")
    args = ap.parse_args()
    configure_logging("WARNING")

    WORK.mkdir(parents=True, exist_ok=True)
    users_file = WORK / "accounts.json"
    started = datetime.now(UTC)
    print(f"Creating {args.users} temporary accounts …")
    accounts = asyncio.run(create_users(s, args.users))
    users_file.write_text(json.dumps(accounts))
    users_file.chmod(0o600)
    prefix = WORK / "locust"
    env = {**os.environ,
           "LOADTEST_USERS_FILE": str(users_file),
           "LOADTEST_QUESTIONS": json.dumps(s.loadtest_questions),
           "LOADTEST_WAIT_MIN": str(s.loadtest_wait_min_seconds),
           "LOADTEST_WAIT_MAX": str(s.loadtest_wait_max_seconds),
           "LOADTEST_CHAT_TIMEOUT": str(s.loadtest_chat_timeout_seconds),
           "LOADTEST_API_PREFIX": s.api_prefix}  # fmt: skip
    cmd = [sys.executable, "-m", "locust", "-f", str(ROOT / "loadtest" / "locustfile.py"),
           "--headless", "--host", args.host, "-u", str(args.users),
           "-r", str(s.loadtest_spawn_rate), "--run-time", f"{int(args.minutes * 60)}s",
           "--stop-timeout", str(int(s.loadtest_chat_timeout_seconds)),
           "--csv", str(prefix), "--only-summary"]  # fmt: skip
    print(f"Running {args.users} people for {args.minutes:g} minutes against {args.host} …")
    try:
        code = subprocess.run(cmd, env=env, cwd=ROOT).returncode
    finally:
        users_file.unlink(missing_ok=True)
        removed = asyncio.run(delete_users(s))
        print(f"Deleted {removed} temporary accounts.")

    stats = read_stats(Path(f"{prefix}_stats.csv"))
    failures = read_stats(Path(f"{prefix}_failures.csv"))
    text = report(stats, failures, args, s, started)
    if args.note:
        text = text.replace("\n\n|", f"\n- {args.note}\n\n|", 1)
    out_dir = ROOT / s.loadtest_report_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"{started:%Y%m%d_%H%M}_{args.users}users.md"
    out.write_text(text)
    print("\n" + text + f"\nReport saved: {out.relative_to(ROOT)}")
    return code


if __name__ == "__main__":
    sys.exit(main())
