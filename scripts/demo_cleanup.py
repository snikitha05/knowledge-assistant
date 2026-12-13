"""Delete expired demo accounts (from Sign up) and their private files: `make demo-cleanup`.

The API also does this by itself every `demo_cleanup_interval_seconds`.
"""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.api.demo_cleanup import cleanup_expired_demo_users  # noqa: E402
from app.core.config import get_settings  # noqa: E402
from app.core.db import make_engine, make_sessionmaker  # noqa: E402
from app.core.logging import configure_logging  # noqa: E402
from scripts.ingest_folder import print_table  # noqa: E402


async def main() -> int:
    s = get_settings()
    configure_logging("WARNING")
    engine = make_engine(s)
    try:
        removed = await cleanup_expired_demo_users(make_sessionmaker(engine), s)
    finally:
        await engine.dispose()
    if not removed:
        print("No expired demo accounts.")
        return 0
    print_table([[u, n] for u, n in removed], ["Demo account removed", "Files deleted"])
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
