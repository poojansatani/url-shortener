"""Create a user and print their API key once.

    docker compose exec shortener-1 python -m app.scripts.create_user --name demo --premium
"""
import argparse
import asyncio
import secrets

from app.core.config import get_settings
from app.db.database import create_pool, ensure_schema
from app.db.repository import UserRepository


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--name", required=True)
    parser.add_argument("--premium", action="store_true")
    args = parser.parse_args()

    settings = get_settings()
    pool = await create_pool(settings.database_url, 1, 1)
    await ensure_schema(pool)
    api_key = "sk_" + secrets.token_urlsafe(24)
    user = await UserRepository(pool).create(args.name, api_key, args.premium)
    await pool.close()
    print(f"user id={user.id} name={user.name} premium={user.is_premium}")
    print(f"API key (shown once, store it safely): {api_key}")


if __name__ == "__main__":
    asyncio.run(main())
