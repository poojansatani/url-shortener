"""Business logic for creating short links (the "encode" side)."""
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from app.cache.redis_cache import CachedUrl, UrlCache
from app.core.config import Settings
from app.core.encoder import snowflake_to_short_code
from app.core.snowflake import SnowflakeGenerator
from app.core.validators import ValidationError, validate_alias, validate_long_url
from app.db.repository import ShortCodeTakenError, UrlRecord, UrlRepository, User


class PremiumRequiredError(Exception):
    pass


class AliasTakenError(Exception):
    pass


class CollisionRetriesExhaustedError(Exception):
    pass


class ShortenerService:
    def __init__(
        self,
        settings: Settings,
        generator: SnowflakeGenerator,
        urls: UrlRepository,
        cache: UrlCache,
    ):
        self._settings = settings
        self._generator = generator
        self._urls = urls
        self._cache = cache
        self._own_host = urlsplit(settings.base_url).hostname

    async def shorten(
        self,
        long_url: str,
        user: User | None,
        custom_alias: str | None = None,
        ttl_seconds: int | None = None,
        redirect_type: int = 302,
    ) -> UrlRecord:
        s = self._settings
        long_url = validate_long_url(long_url, s.max_url_length, self._own_host)

        expires_at = None
        if ttl_seconds is not None:
            if ttl_seconds > s.max_ttl_seconds:
                raise ValidationError(f"ttl_seconds can be at most {s.max_ttl_seconds}")
            if redirect_type == 301:
                # Browsers cache 301 forever, so they would keep redirecting after expiry.
                raise ValidationError("expiring links must use 302; browsers cache 301 permanently")
            expires_at = datetime.now(timezone.utc) + timedelta(seconds=ttl_seconds)

        common = dict(
            long_url=long_url,
            user_id=user.id if user else None,
            redirect_type=redirect_type,
            expires_at=expires_at,
        )

        if custom_alias:
            if not (user and user.is_premium):
                raise PremiumRequiredError("custom aliases need a premium API key (X-API-Key)")
            alias = validate_alias(custom_alias)
            try:
                record = await self._urls.insert(
                    snowflake_id=self._generator.next_id(), short_code=alias, is_custom=True, **common
                )
            except ShortCodeTakenError as exc:
                raise AliasTakenError(f"alias '{alias}' is already taken") from exc
        else:
            record = await self._insert_generated(common)

        # Write-through: fresh links are usually clicked right away, so warm the cache now.
        # This also overwrites any negative ("not found") entry for the same code.
        await self._cache.set(
            record.short_code, CachedUrl(record.long_url, record.redirect_type, record.expires_at)
        )
        return record

    async def _insert_generated(self, common: dict) -> UrlRecord:
        for _ in range(self._settings.max_collision_retries):
            snowflake_id = self._generator.next_id()
            code = snowflake_to_short_code(snowflake_id, self._settings.short_code_length)
            try:
                return await self._urls.insert(
                    snowflake_id=snowflake_id, short_code=code, is_custom=False, **common
                )
            except ShortCodeTakenError:
                continue  # hash collision (or clash with an alias): new Snowflake ID, new hash
        raise CollisionRetriesExhaustedError("could not find a free short code")

    def short_url(self, code: str) -> str:
        return f"{self._settings.base_url.rstrip('/')}/{code}"
