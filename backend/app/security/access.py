"""Single-owner, same-origin access boundary. No browser-stored app token."""
import base64
import binascii
import secrets

from fastapi import Request
from fastapi.responses import JSONResponse

from backend.app.config import Settings


OWNER = "owner"


def valid_credentials(header: str, password: str) -> bool:
    if not password:
        return False
    try:
        scheme, encoded = header.split(" ", 1)
        if scheme.lower() != "basic" or len(encoded) > 4096:
            return False
        username, supplied = base64.b64decode(encoded, validate=True).split(b":", 1)
    except (ValueError, binascii.Error):
        return False
    return bool(secrets.compare_digest(username, OWNER.encode()) & secrets.compare_digest(supplied, password.encode()))


def protect_headers(response):
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


async def owner_access(request: Request, call_next, settings: Settings):
    # Health is deliberately minimal and public so the container can probe it.
    if request.method == "GET" and request.url.path == "/api/health":
        return protect_headers(await call_next(request))
    if not valid_credentials(request.headers.get("authorization", ""), settings.benchmark_admin_password):
        return protect_headers(JSONResponse(
            {"detail": "Owner authentication required"}, 401,
            headers={"WWW-Authenticate": 'Basic realm="Senyao Benchmark", charset="UTF-8"'},
        ))
    origin = request.headers.get("origin")
    allowed_origins = {item.strip() for item in settings.allowed_web_origins.split(",") if item.strip()}
    cross_site = request.headers.get("sec-fetch-site") in {"cross-site", "same-site"}
    sensitive = request.url.path.startswith("/api") or request.method not in {"GET", "HEAD", "OPTIONS"}
    if (origin is not None and origin not in allowed_origins) or (cross_site and sensitive):
        return protect_headers(JSONResponse({"detail": "Cross-origin request denied"}, 403))
    return protect_headers(await call_next(request))
