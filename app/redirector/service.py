"""Business logic for resolving short codes (the "decode" side)."""
from dataclasses import dataclass
from datetime import datetime, timezone

from app.cache.redis_cache import NEGATIVE, CachedUrl, UrlCache
from app.db.repository import UrlRepository


@dataclass(frozen=True)
class Resolution:
    status: str               # "found" | "missing" | "expired"
    entry: CachedUrl | None
    cache: str                # "HIT" | "MISS" -> exposed as the X-Cache header


class RedirectService:
    def __init__(self, urls: UrlRepository, cache: UrlCache):
        self._urls = urls
        self._cache = cache

    async def resolve(self, code: str) -> Resolution:
        # 1. Cache-aside: Redis first (~sub-ms), PostgreSQL only on a miss.
        cached = await self._cache.get(code)
        if cached == NEGATIVE:
            return Resolution("missing", None, "HIT")
        if isinstance(cached, CachedUrl):
            return self._check_expiry(cached, "HIT")

        # 2. Miss: read PostgreSQL through the short_code index, then fill the cache.
        record = await self._urls.get_by_code(code)
        if record is None:
            await self._cache.set_missing(code)  # stops repeated misses from hitting the DB
            return Resolution("missing", None, "MISS")
        entry = CachedUrl(record.long_url, record.redirect_type, record.expires_at)
        await self._cache.set(code, entry)
        return self._check_expiry(entry, "MISS")

    @staticmethod
    def _check_expiry(entry: CachedUrl, cache: str) -> Resolution:
        # Lazy expiry: an expired link stops working at once, even before the cron job deletes it.
        if entry.expires_at and entry.expires_at <= datetime.now(timezone.utc):
            return Resolution("expired", entry, cache)
        return Resolution("found", entry, cache)

    async def record_click(self, code: str) -> None:
        await self._cache.incr_click(code)
