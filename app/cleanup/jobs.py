"""Cron jobs: delete expired links and flush click counters. Run: python -m app.cleanup.jobs

Each job takes a PostgreSQL advisory lock first, so even if several cleanup containers
run, only one of them does the work for a given tick.
"""
import asyncio
import logging

import asyncpg
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from redis.asyncio import Redis

from app.cache.redis_cache import UrlCache
from app.core.config import get_settings
from app.core.logging import setup_logging
from app.db.database import create_pool, ensure_schema
from app.db.repository import UrlRepository

CLEANUP_LOCK_ID = 727_002
FLUSH_LOCK_ID = 727_003

settings = get_settings()
log = logging.getLogger("cleanup")


async def _with_lock(pool: asyncpg.Pool, lock_id: int, job) -> None:
    async with pool.acquire() as conn:
        if not await conn.fetchval("SELECT pg_try_advisory_lock($1)", lock_id):
            log.info("another instance holds lock %s; skipping", lock_id)
            return
        try:
            await job()
        finally:
            await conn.execute("SELECT pg_advisory_unlock($1)", lock_id)


async def cleanup_expired(pool: asyncpg.Pool, urls: UrlRepository, cache: UrlCache) -> int:
    total = 0

    async def job():
        nonlocal total
        while True:
            codes = await urls.delete_expired_batch(settings.cleanup_batch_size)
            if not codes:
                break
            await cache.delete(*codes)
            total += len(codes)
        log.info("deleted %s expired links", total)

    await _with_lock(pool, CLEANUP_LOCK_ID, job)
    return total


async def flush_clicks(pool: asyncpg.Pool, urls: UrlRepository, cache: UrlCache) -> int:
    flushed = 0

    async def job():
        nonlocal flushed
        counts = await cache.drain_clicks()
        await urls.add_clicks(counts)
        flushed = sum(counts.values())
        if flushed:
            log.info("flushed %s clicks for %s links", flushed, len(counts))

    await _with_lock(pool, FLUSH_LOCK_ID, job)
    return flushed


async def main() -> None:
    setup_logging(settings.instance_name)
    pool = await create_pool(settings.database_url, 1, 3)
    await ensure_schema(pool)
    redis = Redis.from_url(settings.redis_url, decode_responses=True)
    urls = UrlRepository(pool)
    cache = UrlCache(redis, settings.cache_ttl_seconds, settings.negative_cache_ttl_seconds)

    scheduler = AsyncIOScheduler(timezone="UTC")
    scheduler.add_job(
        cleanup_expired, CronTrigger.from_crontab(settings.cleanup_cron),
        args=[pool, urls, cache], id="cleanup_expired", max_instances=1, coalesce=True,
    )
    scheduler.add_job(
        flush_clicks, CronTrigger.from_crontab(settings.click_flush_cron),
        args=[pool, urls, cache], id="flush_clicks", max_instances=1, coalesce=True,
    )
    scheduler.start()
    log.info("cron started: cleanup '%s', click flush '%s'",
             settings.cleanup_cron, settings.click_flush_cron)
    await asyncio.Event().wait()  # run forever


if __name__ == "__main__":
    asyncio.run(main())
