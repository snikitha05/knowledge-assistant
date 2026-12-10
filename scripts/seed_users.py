"""Create (or update) the demo users from `demo_users` in app/core/config.py. Safe to repeat.

Usage: uv run python scripts/seed_users.py
"""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.access import seed_users  # noqa: E402
from app.core.config import get_settings  # noqa: E402
from app.core.db import make_engine, make_sessionmaker  # noqa: E402
from app.core.logging import configure_logging  # noqa: E402
from scripts.ingest_folder import print_table  # noqa: E402


async def main() -> int:
    s = get_settings()
    configure_logging("WARNING")
    engine = make_engine(s)
    done = dict(await seed_users(make_sessionmaker(engine), s))
    await engine.dispose()
    rows = [[u["username"], ", ".join(u["roles"]), ", ".join(u["departments"]), done[u["username"]]]
            for u in s.demo_users]  # fmt: skip
    print_table(rows, ["User", "Roles", "Departments", "Result"])
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
