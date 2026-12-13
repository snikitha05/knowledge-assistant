"""Postgres access with SQLAlchemy (async, asyncpg driver)."""

from collections.abc import AsyncIterator

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from app.core.config import Settings, get_settings


class Base(DeclarativeBase):
    pass


def make_engine(settings: Settings | None = None) -> AsyncEngine:
    s = settings or get_settings()
    return create_async_engine(s.database_url, pool_pre_ping=True, pool_size=s.db_pool_size,
                               max_overflow=s.db_pool_max_overflow,
                               pool_timeout=s.db_pool_timeout_seconds)  # fmt: skip


def make_sessionmaker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


_sessionmaker: async_sessionmaker[AsyncSession] | None = None


def get_sessionmaker() -> async_sessionmaker[AsyncSession]:
    global _sessionmaker
    if _sessionmaker is None:
        _sessionmaker = make_sessionmaker(make_engine())
    return _sessionmaker


async def close_db() -> None:
    """Close the shared connection pool (app shutdown). The next use opens a new one."""
    global _sessionmaker
    if _sessionmaker is not None:
        engine = _sessionmaker.kw.get("bind")
        _sessionmaker = None
        if engine is not None:
            await engine.dispose()


async def get_session() -> AsyncIterator[AsyncSession]:
    """FastAPI dependency."""
    async with get_sessionmaker()() as session:
        yield session
