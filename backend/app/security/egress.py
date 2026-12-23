"""Fail-closed origin policy for outbound model requests."""
from urllib.parse import urlsplit

import httpx

from backend.app.config import get_settings


def provider_origin(value: str) -> str:
    # Reject credentials, queries, fragments and ambiguous URL syntax.
    if not value or any(ch.isspace() or ch in "\\?#" for ch in value):
        raise ValueError("Invalid provider endpoint")
    try:
        parsed = urlsplit(value)
        url = httpx.URL(value)
        if url.scheme not in {"http", "https"} or not url.host or "@" in parsed.netloc:
            raise ValueError("Invalid provider endpoint")
        host = url.raw_host.decode("ascii")
        if ":" in host:
            host = f"[{host}]"
        port = f":{url.port}" if url.port is not None else ""
        return f"{url.scheme}://{host}{port}"
    except (ValueError, UnicodeError, httpx.InvalidURL) as exc:
        raise ValueError("Invalid provider endpoint") from exc


def require_allowed_provider(api_base: str) -> str:
    settings = get_settings()
    origin = provider_origin(api_base)
    if origin.startswith("http://") and not settings.allow_insecure_provider_http:
        raise ValueError("Provider HTTPS is required")
    allowed = set()
    for item in settings.allowed_provider_origins.split(","):
        item = item.strip().rstrip("/")
        if item:
            normalized = provider_origin(item)
            if urlsplit(item).path:
                raise ValueError("ALLOWED_PROVIDER_ORIGINS must contain origins, not paths")
            allowed.add(normalized)
    if origin not in allowed:
        raise ValueError("Provider origin is not authorized; configure ALLOWED_PROVIDER_ORIGINS")
    return api_base.rstrip("/")
