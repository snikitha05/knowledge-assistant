"""Redis cache for retrieval results, so a repeated question is answered almost instantly.

Key = sha256 of (normalised question, the user's sorted roles and departments, rewrite prompt
version, index version). Users with different access groups therefore never share an entry.
The index version is a Redis counter that the indexer bumps whenever documents change; bumping
it makes every older entry unreachable, and the old entries are also deleted straight away.

Redis problems never break search: they are logged and the search runs normally.
"""

import hashlib
import json
import re
import unicodedata

from app.core.access import AccessScope
from app.core.config import Settings, get_settings
from app.core.logging import get_logger

log = get_logger(__name__)
_NON_WORD = re.compile(r"[^\w£$€%]+", re.UNICODE)


def normalise_question(question: str) -> str:
    """Lower-case, Unicode-normalised, punctuation removed, spaces collapsed."""
    text = unicodedata.normalize("NFKC", question).lower().replace("'", "").replace("’", "")
    return " ".join(_NON_WORD.sub(" ", text).split())


class RetrievalCache:
    def __init__(self, redis, settings: Settings | None = None):
        self.redis = redis  # a redis.asyncio.Redis (or a compatible fake in tests)
        self.settings = settings or get_settings()

    def key(self, question: str, scope: AccessScope, prompt_tag: str, index_version: str) -> str:
        raw = "\n".join([normalise_question(question), scope.cache_key_part(), prompt_tag,
                         f"index={index_version}"])  # fmt: skip
        return self.settings.retrieval_cache_prefix + hashlib.sha256(raw.encode()).hexdigest()

    async def index_version(self) -> str:
        try:
            value = await self.redis.get(self.settings.retrieval_index_version_key)
        except Exception as exc:
            log.warning("cache_unavailable", error=f"{type(exc).__name__}: {exc}")
            return "unavailable"
        if isinstance(value, bytes):
            value = value.decode()
        return str(value or "0")

    async def get(self, key: str) -> dict | None:
        if not self.settings.retrieval_cache_enabled:
            return None
        try:
            raw = await self.redis.get(key)
        except Exception as exc:
            log.warning("cache_get_failed", error=f"{type(exc).__name__}: {exc}")
            return None
        if raw is None:
            return None
        try:
            return json.loads(raw)
        except ValueError:
            return None

    async def set(self, key: str, value: dict) -> None:
        if not self.settings.retrieval_cache_enabled:
            return
        try:
            await self.redis.set(
                key, json.dumps(value), ex=self.settings.retrieval_cache_ttl_seconds
            )
        except Exception as exc:
            log.warning("cache_set_failed", error=f"{type(exc).__name__}: {exc}")

    async def invalidate(self) -> int:
        """Documents changed: bump the index version and delete every cached result."""
        s = self.settings
        try:
            await self.redis.incr(s.retrieval_index_version_key)
            keys = [k async for k in self.redis.scan_iter(match=s.retrieval_cache_prefix + "*")]
            if keys:
                await self.redis.delete(*keys)
        except Exception as exc:
            log.warning("cache_invalidate_failed", error=f"{type(exc).__name__}: {exc}")
            return 0
        log.info("retrieval_cache_cleared", entries=len(keys))
        return len(keys)


def make_redis(settings: Settings | None = None):
    import redis.asyncio as redis

    return redis.from_url((settings or get_settings()).redis_url)
