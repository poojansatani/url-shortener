"""Redirector service (read path). Run: uvicorn app.redirector.main:app

Kept separate from the shortener because reads outnumber writes ~100:1, so this
service is scaled on its own (more replicas behind the load balancer).

    GET /{code}        301 or 302 to the long URL; 404 unknown; 410 expired
    GET /health        liveness + dependency check
"""
import logging
from contextlib import asynccontextmanager

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from redis.asyncio import Redis

from app.cache.redis_cache import UrlCache
from app.core.config import get_settings
from app.core.logging import setup_logging
from app.db.database import create_pool
from app.db.repository import UrlRepository
from app.redirector.service import RedirectService

settings = get_settings()
setup_logging(settings.instance_name)
log = logging.getLogger("redirector")


@asynccontextmanager
async def lifespan(app: FastAPI):
    pool = await create_pool(settings.database_url, settings.db_pool_min, settings.db_pool_max)
    redis = Redis.from_url(settings.redis_url, decode_responses=True)
    cache = UrlCache(redis, settings.cache_ttl_seconds, settings.negative_cache_ttl_seconds)
    app.state.pool = pool
    app.state.redis = redis
    app.state.service = RedirectService(UrlRepository(pool), cache)
    log.info("redirector ready")
    try:
        yield
    finally:
        await redis.aclose()
        await pool.close()


app = FastAPI(title="URL Shortener - redirector service", lifespan=lifespan, docs_url=None, redoc_url=None)


@app.middleware("http")
async def served_by(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Served-By"] = settings.instance_name
    return response


@app.get("/health")
async def health(request: Request, response: Response) -> dict:
    try:
        await request.app.state.pool.fetchval("SELECT 1")
        await request.app.state.redis.ping()
        status = "ok"
    except Exception as exc:  # noqa: BLE001
        status = f"error: {exc}"
        response.status_code = 503
    return {"status": status, "instance": settings.instance_name}


@app.get("/{code}")
async def redirect(code: str, request: Request, background: BackgroundTasks):
    service: RedirectService = request.app.state.service
    result = await service.resolve(code)
    headers = {"X-Cache": result.cache}

    if result.status == "missing":
        raise HTTPException(404, "short link not found", headers=headers)
    if result.status == "expired":
        raise HTTPException(410, "short link has expired", headers=headers)

    entry = result.entry
    if entry.redirect_type == 301:
        # Permanent: the browser caches it and never asks us again (fast, but no tracking).
        headers["Cache-Control"] = "public, max-age=31536000"
    else:
        # Temporary: every click comes back to us, so we can count it and expire it.
        headers["Cache-Control"] = "private, no-store"
    background.add_task(service.record_click, code)  # counted after the response is sent
    return RedirectResponse(entry.long_url, status_code=entry.redirect_type, headers=headers)
