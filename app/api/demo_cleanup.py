"""Delete expired demo accounts (made with Sign up, Step 9b) together with their private files.

An expired account already can't log in (app/api/deps.py); this removes what it left behind:
its files (search index, database, stored files), then the user row (conversations, messages
and feedback go with it: ON DELETE CASCADE). Runs every `demo_cleanup_interval_seconds` inside
the API, and on demand with `make demo-cleanup`.
"""

import asyncio
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.core.models import User

log = get_logger(__name__)


async def cleanup_expired_demo_users(
    sm: async_sessionmaker[AsyncSession], settings: Settings | None = None, *, store=None,
    now: datetime | None = None,
) -> list[tuple[str, int]]:  # fmt: skip
    """Returns (username, files deleted) for every account removed."""
    from app.api.removal import clear_search_cache, remove_user_files

    s = settings or get_settings()
    now = now or datetime.now(UTC)
    removed: list[tuple[str, int]] = []
    async with sm() as session:
        users = (
            await session.execute(
                select(User).where(User.is_demo.is_(True), User.expires_at <= now)
            )
        ).scalars().all()  # fmt: skip
        for user in users:
            username = user.username
            files = await remove_user_files(session, user.id, s, store=store)
            await session.delete(user)
            await session.commit()
            removed.append((username, files))
    if any(files for _, files in removed):
        await clear_search_cache(s)
    if removed:
        log.info("demo_accounts_removed", accounts=len(removed),
                 files=sum(f for _, f in removed))  # fmt: skip
    return removed


async def _loop(sm, settings: Settings) -> None:
    while True:
        try:
            await cleanup_expired_demo_users(sm, settings)
        except Exception:  # never stop the loop; try again next time
            log.exception("demo_cleanup_failed")
        await asyncio.sleep(settings.demo_cleanup_interval_seconds)


def start(settings: Settings | None = None) -> asyncio.Task | None:
    s = settings or get_settings()
    if s.demo_cleanup_interval_seconds <= 0:
        return None
    from app.core.db import get_sessionmaker

    return asyncio.create_task(_loop(get_sessionmaker(), s))


async def stop(task: asyncio.Task | None) -> None:
    if task is None:
        return
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
