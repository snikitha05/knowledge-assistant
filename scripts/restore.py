"""Restore a backup (Step 10).

    uv run python scripts/restore.py --check latest        prove a backup works: restore it into
                                                           scratch copies, compare, remove them
    uv run python scripts/restore.py --live 20261213_023000   put that backup back over the real
                                                           data (stop the API and worker first)

The checksums of every file are checked before anything is changed.
"""

import argparse
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import get_settings  # noqa: E402
from app.core.logging import configure_logging  # noqa: E402
from app.ops import backup as b  # noqa: E402


def api_running(s) -> bool:
    """A live restore with the API running would fight over the tables: refuse it."""
    try:
        url = f"http://127.0.0.1:{s.api_port}/health"
        with urllib.request.urlopen(url, timeout=2) as resp:  # noqa: S310 (local address)
            return resp.status == 200
    except Exception:
        return False


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="restore into scratch copies")
    mode.add_argument("--live", action="store_true", help="restore over the real data")
    ap.add_argument("backup", help='backup folder name (or "latest")')
    args = ap.parse_args()
    s = get_settings()
    configure_logging("WARNING")
    if args.live and api_running(s):
        print("The API is running: stop it first (see docs/runbooks/restore-backup.md).")
        return 1
    try:
        folder = b.resolve_folder(s, args.backup)
        report = b.restore(folder, "live" if args.live else "check", s)
    except b.BackupError as exc:
        print(f"Restore FAILED: {exc}")
        return 1
    f = report.found
    where = "the real data" if args.live else "scratch copies (now removed)"
    print(f"Restored {folder.name} into {where}:\n"
          f"  {f['postgres']['documents']} documents, {f['postgres']['users']} users, "
          f"{f['postgres']['messages']} chat messages, {f['qdrant_points']} search passages, "
          f"{f['upload_files']} uploaded files")  # fmt: skip
    if not report.ok:
        print("Restore FAILED, differences from the backup:\n  - " + "\n  - ".join(report.problems))
        return 1
    print("Restore OK: every count and the reference document match the backup.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
