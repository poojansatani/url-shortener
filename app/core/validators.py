"""Input rules for long URLs and custom aliases."""
import re
from urllib.parse import urlsplit

ALIAS_PATTERN = re.compile(r"^[A-Za-z0-9_-]{3,32}$")

# Paths the load balancer sends elsewhere, so an alias must never use them.
RESERVED_ALIASES = {
    "api", "shorten", "health", "static", "admin", "docs", "redoc",
    "openapi", "index", "favicon.ico", "robots.txt",
}


class ValidationError(ValueError):
    pass


def validate_long_url(url: str, max_length: int, own_host: str | None = None) -> str:
    url = url.strip()
    if len(url) > max_length:
        raise ValidationError(f"URL is longer than {max_length} characters")
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ValidationError("URL must start with http:// or https:// and have a host")
    if own_host and parts.hostname and parts.hostname.lower() == own_host.lower():
        raise ValidationError("URL already points to this shortener")
    return url


def validate_alias(alias: str) -> str:
    if not ALIAS_PATTERN.fullmatch(alias):
        raise ValidationError("alias must be 3-32 characters: letters, digits, '-' or '_'")
    if alias.lower() in RESERVED_ALIASES:
        raise ValidationError(f"'{alias}' is reserved")
    return alias
