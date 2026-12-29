"""Same-origin console, loopback defaults, per-tenant capability keys."""

import re
from secrets import compare_digest

from fastapi import Request
from fastapi.responses import JSONResponse

LOOPBACK = {"localhost", "127.0.0.1", "::1", "[::1]"}


def parse_keys(raw: str, host: str):
    result = {}
    for item in raw.split(",") if raw else []:
        name, sep, secret = item.partition("=")
        if (
            not sep
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,48}", name)
            or name in result
            or len(secret) < 24
            or not secret.isascii()
            or secret in result.values()
        ):
            raise ValueError("Use distinct TENANT_KEYS in tenant=secret format (24+ ASCII characters)")
        result[name] = secret
    if not result and host not in LOOPBACK:
        raise ValueError("Non-loopback mode requires TENANT_KEYS")
    return result


def protect(app, keys, max_bytes: int):
    @app.middleware("http")
    async def identity(request: Request, call_next):
        if not keys and request.url.hostname not in LOOPBACK:
            return JSONResponse({"error": "local_host_only"}, 403)
        if request.url.path.startswith("/api/"):
            supplied = request.headers.get("X-API-Key", "")
            if keys:
                tenant = next(
                    (
                        name
                        for name, key in keys.items()
                        if supplied.isascii() and compare_digest(key, supplied)
                    ),
                    None,
                )
                if tenant is None:
                    return JSONResponse({"error": "invalid_key"}, 401)
            else:
                if request.method not in {"GET", "HEAD"} and not supplied:
                    return JSONResponse({"error": "write_header_required"}, 403)
                tenant = "local"
            request.state.tenant = tenant
            if request.method in {"POST", "PUT", "PATCH"}:
                if (
                    request.headers.get("transfer-encoding")
                    or not request.headers.get("content-length", "").isdigit()
                ):
                    return JSONResponse({"error": "length_required"}, 411)
                if int(request.headers["content-length"]) > max_bytes:
                    return JSONResponse({"error": "request_too_large"}, 413)
        reply = await call_next(request)
        reply.headers["X-Content-Type-Options"] = "nosniff"
        reply.headers["X-Frame-Options"] = "DENY"
        reply.headers["Referrer-Policy"] = "no-referrer"
        reply.headers["Cache-Control"] = "no-store"
        reply.headers["Content-Security-Policy"] = (
            "default-src 'self'; frame-ancestors 'none'; base-uri 'self'; object-src 'none'; style-src 'self' 'unsafe-inline'"
        )
        return reply
