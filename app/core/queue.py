"""Connection to the Redis job queue (arq), shared by the API."""

from arq import create_pool
from arq.connections import ArqRedis, RedisSettings

from app.core.config import get_settings

_pool: ArqRedis | None = None


async def get_queue() -> ArqRedis:
    """FastAPI dependency: the arq Redis pool (created on first use)."""
    global _pool
    if _pool is None:
        s = get_settings()
        _pool = await create_pool(
            RedisSettings.from_dsn(s.redis_url), default_queue_name=s.ingest_queue_name
        )
    return _pool


async def close_queue() -> None:
    global _pool
    if _pool is not None:
        await _pool.aclose()
        _pool = None
