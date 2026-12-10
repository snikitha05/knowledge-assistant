"""Dependency checks used by GET /ready. Each returns None when healthy or raises on failure."""

import asyncpg
import httpx
import redis.asyncio as aioredis

from app.core.config import Settings


async def check_postgres(settings: Settings) -> None:
    timeout = settings.ready_check_timeout_seconds
    conn = await asyncpg.connect(settings.postgres_dsn, timeout=timeout)
    try:
        value = await conn.fetchval("SELECT 1")
        if value != 1:
            raise RuntimeError("unexpected result from SELECT 1")
    finally:
        await conn.close()


async def check_redis(settings: Settings) -> None:
    client = aioredis.Redis(
        host=settings.redis_host,
        port=settings.redis_port,
        db=settings.redis_db,
        password=settings.redis_password.get_secret_value() or None,
        socket_timeout=settings.ready_check_timeout_seconds,
        socket_connect_timeout=settings.ready_check_timeout_seconds,
    )
    try:
        if not await client.ping():
            raise RuntimeError("PING failed")
    finally:
        await client.aclose()


async def check_qdrant(settings: Settings) -> None:
    async with httpx.AsyncClient(timeout=settings.ready_check_timeout_seconds) as client:
        resp = await client.get(f"{settings.qdrant_url.rstrip('/')}/readyz")
        resp.raise_for_status()


async def check_ollama(settings: Settings) -> None:
    async with httpx.AsyncClient(timeout=settings.ready_check_timeout_seconds) as client:
        resp = await client.get(f"{settings.ollama_base_url.rstrip('/')}/api/tags")
        resp.raise_for_status()
        names = {m.get("name") for m in resp.json().get("models", [])}
        if settings.llm_model not in names:
            raise RuntimeError(f"model '{settings.llm_model}' is not pulled in Ollama")


CHECKS = {
    "qdrant": check_qdrant,
    "postgres": check_postgres,
    "redis": check_redis,
    "ollama": check_ollama,
}
