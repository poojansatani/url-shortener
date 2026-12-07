"""Shortener service (write path). Run: uvicorn app.shortener.main:app

Endpoints:
    POST /shorten                 create a short link
    GET  /api/urls/{code}/stats   click count and metadata
    GET  /api/health              liveness + dependency check
"""
import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, HTTPException, Request, Response
from redis.asyncio import Redis

from app.cache.redis_cache import UrlCache
from app.core.config import get_settings
from app.core.logging import setup_logging
from app.core.snowflake import SnowflakeGenerator, WorkerIdUnavailableError
from app.core.validators import ValidationError
from app.core.worker_id import ZooKeeperWorkerIdAllocator
from app.db.database import create_pool, ensure_schema
from app.db.repository import UrlRepository, UserRepository
from app.shortener.schemas import ShortenRequest, ShortenResponse, UrlStats
from app.shortener.service import (
    AliasTakenError,
    CollisionRetriesExhaustedError,
    PremiumRequiredError,
    ShortenerService,
)

settings = get_settings()
setup_logging(settings.instance_name)
log = logging.getLogger("shortener")


@asynccontextmanager
async def lifespan(app: FastAPI):
    pool = await create_pool(settings.database_url, settings.db_pool_min, settings.db_pool_max)
    await ensure_schema(pool)
    redis = Redis.from_url(settings.redis_url, decode_responses=True)

    generator = SnowflakeGenerator()
    allocator = None
    if settings.static_worker_id is not None:
        generator.set_worker_id(settings.static_worker_id)
    else:
        allocator = ZooKeeperWorkerIdAllocator(
            settings.zookeeper_hosts, settings.zookeeper_root, generator, settings.instance_name
        )
        await asyncio.to_thread(allocator.start)

    cache = UrlCache(redis, settings.cache_ttl_seconds, settings.negative_cache_ttl_seconds)
    app.state.pool = pool
    app.state.redis = redis
    app.state.generator = generator
    app.state.urls = UrlRepository(pool)
    app.state.users = UserRepository(pool)
    if settings.premium_api_key:
        await app.state.users.ensure("premium", settings.premium_api_key, is_premium=True)
    if settings.premium_api_key_sha256:
        await app.state.users.ensure_hash("premium", settings.premium_api_key_sha256, is_premium=True)
    app.state.service = ShortenerService(settings, generator, app.state.urls, cache)
    log.info("shortener ready, worker id %s", generator.worker_id)
    try:
        yield
    finally:
        if allocator:
            await asyncio.to_thread(allocator.stop)
        await redis.aclose()
        await pool.close()


app = FastAPI(title="URL Shortener - shortener service", lifespan=lifespan)


@app.middleware("http")
async def served_by(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Served-By"] = settings.instance_name  # shows round-robin in action
    return response


@app.post("/shorten", response_model=ShortenResponse, status_code=201)
async def shorten(
    body: ShortenRequest,
    request: Request,
    x_api_key: str | None = Header(None),
) -> ShortenResponse:
    user = None
    if x_api_key:
        user = await request.app.state.users.get_by_api_key(x_api_key)
        if user is None:
            raise HTTPException(401, "invalid API key")

    service: ShortenerService = request.app.state.service
    try:
        record = await service.shorten(
            body.long_url, user, body.custom_alias, body.ttl_seconds, body.redirect_type
        )
    except ValidationError as exc:
        raise HTTPException(422, str(exc)) from exc
    except PremiumRequiredError as exc:
        raise HTTPException(403, str(exc)) from exc
    except AliasTakenError as exc:
        raise HTTPException(409, str(exc)) from exc
    except (WorkerIdUnavailableError, CollisionRetriesExhaustedError) as exc:
        raise HTTPException(503, str(exc)) from exc

    return ShortenResponse(
        short_url=service.short_url(record.short_code),
        short_code=record.short_code,
        long_url=record.long_url,
        is_custom=record.is_custom,
        redirect_type=record.redirect_type,
        created_at=record.created_at,
        expires_at=record.expires_at,
        worker_id=request.app.state.generator.worker_id,
    )


@app.get("/api/urls/{code}/stats", response_model=UrlStats)
async def stats(code: str, request: Request) -> UrlStats:
    record = await request.app.state.urls.get_by_code(code)
    if record is None:
        raise HTTPException(404, "short link not found")
    pending = await request.app.state.redis.get(f"clicks:{code}")
    return UrlStats(
        short_code=record.short_code,
        long_url=record.long_url,
        click_count=record.click_count,
        pending_clicks=int(pending or 0),
        redirect_type=record.redirect_type,
        created_at=record.created_at,
        expires_at=record.expires_at,
    )


@app.get("/api/health")
async def health(request: Request, response: Response) -> dict:
    checks = {"worker_id": request.app.state.generator.worker_id}
    try:
        await request.app.state.pool.fetchval("SELECT 1")
        await request.app.state.redis.ping()
        checks["status"] = "ok" if checks["worker_id"] is not None else "no-worker-id"
    except Exception as exc:  # noqa: BLE001
        checks["status"] = f"error: {exc}"
    if checks["status"] != "ok":
        response.status_code = 503
    checks["instance"] = settings.instance_name
    return checks
