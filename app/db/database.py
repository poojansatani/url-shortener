"""PostgreSQL connection pool and schema bootstrap."""
import asyncio
import logging
from pathlib import Path

import asyncpg

log = logging.getLogger(__name__)

SCHEMA_FILE = Path(__file__).with_name("schema.sql")
SCHEMA_LOCK_ID = 727_001  # pg_advisory_lock key: only one process migrates at a time


async def create_pool(dsn: str, min_size: int, max_size: int, attempts: int = 30) -> asyncpg.Pool:
    """Connect with retries, because the database may still be booting."""
    for attempt in range(1, attempts + 1):
        try:
            return await asyncpg.create_pool(dsn, min_size=min_size, max_size=max_size)
        except (OSError, asyncpg.PostgresError) as exc:
            if attempt == attempts:
                raise
            log.warning("database not ready (%s), retry %s/%s", exc, attempt, attempts)
            await asyncio.sleep(2)
    raise RuntimeError("unreachable")


async def ensure_schema(pool: asyncpg.Pool) -> None:
    sql = SCHEMA_FILE.read_text(encoding="utf-8")
    async with pool.acquire() as conn:
        await conn.execute("SELECT pg_advisory_lock($1)", SCHEMA_LOCK_ID)
        try:
            await conn.execute(sql)
        finally:
            await conn.execute("SELECT pg_advisory_unlock($1)", SCHEMA_LOCK_ID)
