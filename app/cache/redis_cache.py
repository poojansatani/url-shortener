"""Redis cache in front of PostgreSQL (cache-aside on reads, write-through on create).

Keys:
    url:<code>     -> JSON {long_url, redirect_type, expires_at}   TTL = min(cache TTL, time left)
    url:<code>     -> "__none__"   short-lived negative entry for codes that do not exist
    clicks:<code>  -> integer click counter (no TTL; flushed to PostgreSQL by the cron job)

Redis runs with maxmemory-policy volatile-lru, so only keys WITH a TTL (the url:* cache)
are evicted under memory pressure; click counters are never dropped.
"""
import json
from dataclasses import dataclass
from datetime import datetime, timezone

from redis.asyncio import Redis

NEGATIVE = "__none__"


@dataclass(frozen=True)
class CachedUrl:
    long_url: str
    redirect_type: int
    expires_at: datetime | None


def _seconds_left(expires_at: datetime | None) -> float | None:
    if expires_at is None:
        return None
    return (expires_at - datetime.now(timezone.utc)).total_seconds()


class UrlCache:
    def __init__(self, redis: Redis, ttl_seconds: int, negative_ttl_seconds: int):
        self._redis = redis
        self._ttl = ttl_seconds
        self._negative_ttl = negative_ttl_seconds

    async def get(self, code: str) -> CachedUrl | None | str:
        """Return CachedUrl on hit, NEGATIVE if known-missing, None on miss."""
        raw = await self._redis.get(f"url:{code}")
        if raw is None:
            return None
        if raw == NEGATIVE:
            return NEGATIVE
        data = json.loads(raw)
        expires = datetime.fromisoformat(data["expires_at"]) if data["expires_at"] else None
        return CachedUrl(data["long_url"], data["redirect_type"], expires)

    async def set(self, code: str, entry: CachedUrl) -> None:
        ttl = self._ttl
        left = _seconds_left(entry.expires_at)
        if left is not None:
            if left <= 0:
                return
            ttl = min(ttl, max(1, int(left)))
        payload = json.dumps({
            "long_url": entry.long_url,
            "redirect_type": entry.redirect_type,
            "expires_at": entry.expires_at.isoformat() if entry.expires_at else None,
        })
        await self._redis.set(f"url:{code}", payload, ex=ttl)

    async def set_missing(self, code: str) -> None:
        await self._redis.set(f"url:{code}", NEGATIVE, ex=self._negative_ttl)

    async def delete(self, *codes: str) -> None:
        if codes:
            await self._redis.delete(*(f"url:{c}" for c in codes))

    async def incr_click(self, code: str) -> None:
        await self._redis.incr(f"clicks:{code}")

    async def drain_clicks(self, scan_count: int = 1000) -> dict[str, int]:
        """Atomically take every pending click counter (GETDEL) and return them."""
        counts: dict[str, int] = {}
        async for key in self._redis.scan_iter(match="clicks:*", count=scan_count):
            value = await self._redis.getdel(key)
            if value is not None:
                counts[key.split(":", 1)[1]] = int(value)
        return counts
