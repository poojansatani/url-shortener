"""Central configuration, read from environment variables (see .env.example)."""
from functools import lru_cache

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Identity of this process, shown in the X-Served-By header (proves round-robin).
    instance_name: str = "local"

    # Public base URL used to build short links, e.g. https://sho.rt
    # On Render, RENDER_EXTERNAL_URL is set automatically to the service's public URL.
    base_url: str = Field(
        "http://localhost:8080", validation_alias=AliasChoices("BASE_URL", "RENDER_EXTERNAL_URL")
    )

    database_url: str = "postgresql://postgres:postgres@localhost:5432/urlshortener"
    db_pool_min: int = 1
    db_pool_max: int = 10

    redis_url: str = "redis://localhost:6379/0"
    cache_ttl_seconds: int = 24 * 3600      # max time a link stays in cache
    negative_cache_ttl_seconds: int = 60    # cache "not found" to protect the DB

    # ZooKeeper hands out Snowflake worker IDs. Empty -> use STATIC_WORKER_ID (tests only).
    zookeeper_hosts: str = "localhost:2181"
    zookeeper_root: str = "/url-shortener/worker-ids"
    static_worker_id: int | None = None

    # Optional: on start, make sure a premium user with this API key exists. For hosts
    # without a shell (e.g. Render free) where create_user cannot be run.
    premium_api_key: str | None = None
    # Same, but only the SHA-256 hex of the key, so it can live in a public config file.
    premium_api_key_sha256: str | None = None

    short_code_length: int = 7
    max_collision_retries: int = 5
    max_url_length: int = 2048
    max_ttl_seconds: int = 5 * 365 * 24 * 3600

    # Cron schedules for the cleanup service (standard 5-field crontab syntax).
    cleanup_cron: str = "*/5 * * * *"
    click_flush_cron: str = "* * * * *"
    cleanup_batch_size: int = 1000


@lru_cache
def get_settings() -> Settings:
    return Settings()
