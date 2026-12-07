"""All SQL lives here, so services stay free of database details."""
import hashlib
from dataclasses import dataclass
from datetime import datetime

import asyncpg


class ShortCodeTakenError(Exception):
    """The short_code already exists (hash collision or alias already used)."""


@dataclass(frozen=True)
class UrlRecord:
    id: int
    short_code: str
    long_url: str
    is_custom: bool
    redirect_type: int
    click_count: int
    created_at: datetime
    expires_at: datetime | None

    @classmethod
    def from_row(cls, row: asyncpg.Record) -> "UrlRecord":
        return cls(**{field: row[field] for field in cls.__dataclass_fields__})


@dataclass(frozen=True)
class User:
    id: int
    name: str
    is_premium: bool


def hash_api_key(api_key: str) -> str:
    return hashlib.sha256(api_key.encode()).hexdigest()


class UrlRepository:
    def __init__(self, pool: asyncpg.Pool):
        self._pool = pool

    async def insert(
        self,
        *,
        snowflake_id: int,
        short_code: str,
        long_url: str,
        user_id: int | None,
        is_custom: bool,
        redirect_type: int,
        expires_at: datetime | None,
    ) -> UrlRecord:
        try:
            row = await self._pool.fetchrow(
                """
                INSERT INTO urls (id, short_code, long_url, user_id, is_custom, redirect_type, expires_at)
                VALUES ($1, $2, $3, $4, $5, $6, $7)
                RETURNING *
                """,
                snowflake_id, short_code, long_url, user_id, is_custom, redirect_type, expires_at,
            )
        except asyncpg.UniqueViolationError as exc:
            raise ShortCodeTakenError(short_code) from exc
        return UrlRecord.from_row(row)

    async def get_by_code(self, short_code: str) -> UrlRecord | None:
        # Uses idx_urls_short_code (index scan, not a table scan).
        row = await self._pool.fetchrow("SELECT * FROM urls WHERE short_code = $1", short_code)
        return UrlRecord.from_row(row) if row else None

    async def delete_expired_batch(self, batch_size: int) -> list[str]:
        """Delete up to batch_size expired rows; small batches keep locks short."""
        rows = await self._pool.fetch(
            """
            DELETE FROM urls
            WHERE id IN (
                SELECT id FROM urls
                WHERE expires_at IS NOT NULL AND expires_at <= now()
                LIMIT $1
                FOR UPDATE SKIP LOCKED
            )
            RETURNING short_code
            """,
            batch_size,
        )
        return [r["short_code"] for r in rows]

    async def add_clicks(self, counts: dict[str, int]) -> None:
        if not counts:
            return
        await self._pool.execute(
            """
            UPDATE urls AS u SET click_count = u.click_count + c.n
            FROM unnest($1::text[], $2::bigint[]) AS c(code, n)
            WHERE u.short_code = c.code
            """,
            list(counts.keys()), list(counts.values()),
        )


class UserRepository:
    def __init__(self, pool: asyncpg.Pool):
        self._pool = pool

    async def get_by_api_key(self, api_key: str) -> User | None:
        row = await self._pool.fetchrow(
            "SELECT id, name, is_premium FROM users WHERE api_key_hash = $1", hash_api_key(api_key)
        )
        return User(row["id"], row["name"], row["is_premium"]) if row else None

    async def ensure(self, name: str, api_key: str, is_premium: bool) -> None:
        """Create the user for this key if it does not exist yet (safe to call on every start)."""
        await self.ensure_hash(name, hash_api_key(api_key), is_premium)

    async def ensure_hash(self, name: str, api_key_hash: str, is_premium: bool) -> None:
        await self._pool.execute(
            """
            INSERT INTO users (name, api_key_hash, is_premium) VALUES ($1, $2, $3)
            ON CONFLICT (api_key_hash) DO NOTHING
            """,
            name, api_key_hash.strip().lower(), is_premium,
        )

    async def create(self, name: str, api_key: str, is_premium: bool) -> User:
        row = await self._pool.fetchrow(
            """
            INSERT INTO users (name, api_key_hash, is_premium) VALUES ($1, $2, $3)
            RETURNING id, name, is_premium
            """,
            name, hash_api_key(api_key), is_premium,
        )
        return User(row["id"], row["name"], row["is_premium"])
