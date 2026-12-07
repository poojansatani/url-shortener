from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class ShortenRequest(BaseModel):
    long_url: str = Field(..., examples=["https://example.com/a/very/long/path?with=query"])
    custom_alias: str | None = Field(None, description="Premium users only, e.g. 'my-link'")
    ttl_seconds: int | None = Field(None, gt=0, description="Link expires after this many seconds")
    redirect_type: Literal[301, 302] = Field(
        302, description="302 keeps click tracking and expiry working; 301 is cached by browsers"
    )


class ShortenResponse(BaseModel):
    short_url: str
    short_code: str
    long_url: str
    is_custom: bool
    redirect_type: int
    created_at: datetime
    expires_at: datetime | None
    worker_id: int | None = Field(None, description="Snowflake worker that generated the ID")


class UrlStats(BaseModel):
    short_code: str
    long_url: str
    click_count: int
    pending_clicks: int = Field(0, description="Counted in Redis, not yet flushed to PostgreSQL")
    redirect_type: int
    created_at: datetime
    expires_at: datetime | None
