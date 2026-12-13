"""Back up Postgres, Qdrant and the uploaded files (Step 10).

uv run python scripts/backup.py            one backup now, then remove ones older than 7 days
uv run python scripts/backup.py --list     show the backups
python -m scripts.backup --loop            the production `backup` service: nightly
python -m scripts.backup --health          its Docker health check
"""

import argparse
import json
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import get_settings  # noqa: E402
from app.core.logging import configure_logging  # noqa: E402
from app.ops import backup as b  # noqa: E402


def show(s) -> int:
    backups = b.list_backups(s)
    if not backups:
        print(f"No backups yet in {s.backup_dir}.")
        return 0
    print(f"{'Backup':<17} {'Size':>9}  Documents  Passages  Files")
    for folder in backups:
        m = json.loads((folder / b.MANIFEST).read_text())
        size = sum(f["bytes"] for f in m["files"].values()) / 1e6
        c = m["counts"]
        print(f"{folder.name:<17} {size:>7.1f} MB  {c['postgres']['documents']:>9}  "
              f"{c['qdrant_points'] or 0:>8}  {c['upload_files'] or 0:>5}")  # fmt: skip
    print(f"Kept for {s.backup_keep_days} days in {s.backup_dir.resolve()}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--list", action="store_true", help="show the backups")
    ap.add_argument("--loop", action="store_true", help="run nightly (production service)")
    ap.add_argument("--health", action="store_true", help="exit 1 if the last backup failed")
    args = ap.parse_args()
    s = get_settings()
    if args.health:
        return 0 if b.healthy(s) else 1
    configure_logging(s.log_level)
    logging.getLogger("httpx").setLevel(logging.WARNING)  # one line per Qdrant call otherwise
    if args.list:
        return show(s)
    if args.loop:
        b.loop(s)
        return 0
    folder = b.run_once(s)
    if folder is None:
        print("Backup FAILED (details above).")
        return 1
    m = json.loads((folder / b.MANIFEST).read_text())
    c = m["counts"]
    print(f"Backup saved: {folder}\n  {c['postgres']['documents']} documents, "
          f"{c['postgres']['users']} users, {c['qdrant_points']} search passages, "
          f"{c['upload_files']} uploaded files, {m['seconds']} s")  # fmt: skip
    return 0


if __name__ == "__main__":
    sys.exit(main())
