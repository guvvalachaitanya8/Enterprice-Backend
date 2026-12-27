"""Security headers, request ID, size limit, and rate-limit middleware."""

import logging
import re
import time
import uuid

from fastapi import Request, Response, status
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.config import get_settings
from app.core.logging import request_id_ctx
from app.core.metrics import metrics_collector
from app.core.rate_limit import check_rate_limit

logger = logging.getLogger("shopsphere.http")

_REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_NO_STORE_PREFIXES = ("/api/v1/auth", "/api/v1/payments")


def _extract_client_ip(request: Request) -> str:
    """Resolve client IP safely (first X-Forwarded-For hop only when present)."""
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        first_hop = forwarded.split(",")[0].strip()
        if first_hop:
            return first_hop[:64]
    if request.client and request.client.host:
        return request.client.host[:64]
    return "unknown"


class RequestContextMiddleware(BaseHTTPMiddleware):
    """Assigns correlation IDs, measures latency, and writes structured access logs."""

    async def dispatch(
        self, request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        incoming = request.headers.get("x-request-id", "").strip()
        req_id = (
            incoming
            if incoming and _REQUEST_ID_PATTERN.fullmatch(incoming)
            else uuid.uuid4().hex
        )
        token = request_id_ctx.set(req_id)
        request.state.request_id = req_id
        started = time.monotonic()
        try:
            response = await call_next(request)
        finally:
            duration_ms = round((time.monotonic() - started) * 1000, 2)
            request_id_ctx.reset(token)

        response.headers["X-Request-ID"] = req_id
        metrics_collector.record_request(
            status_code=response.status_code,
            duration_ms=duration_ms,
        )
        logger.info(
            "http_request",
            extra={
                "event": "http.request",
                "meta": {
                    "method": request.method,
                    "path": request.url.path,
                    "status_code": response.status_code,
                    "duration_ms": duration_ms,
                    "request_id": req_id,
                },
            },
        )
        return response


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Adds baseline HTTP security headers to every API response."""

    async def dispatch(
        self, request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        response = await call_next(request)
        settings = get_settings()

        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault(
            "Referrer-Policy", "strict-origin-when-cross-origin"
        )
        response.headers.setdefault(
            "Permissions-Policy", "geolocation=(), microphone=(), camera=()"
        )
        if settings.app_env == "production":
            response.headers.setdefault(
                "Strict-Transport-Security",
                f"max-age={settings.hsts_max_age_seconds}; includeSubDomains",
            )
        if request.url.path.startswith(_NO_STORE_PREFIXES):
            response.headers["Cache-Control"] = "no-store"
            response.headers["Pragma"] = "no-cache"

        return response


class RequestSizeLimitMiddleware:
    """Pure ASGI middleware rejecting oversized HTTP bodies before full buffering."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        max_bytes = get_settings().max_request_body_bytes
        headers = {k.lower(): v for k, v in scope.get("headers", [])}
        content_length_raw = headers.get(b"content-length")
        if content_length_raw is not None:
            try:
                declared = int(content_length_raw.decode("latin-1"))
            except ValueError:
                response = JSONResponse(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    content={"detail": "Invalid Content-Length header."},
                )
                await response(scope, receive, send)
                return
            if declared > max_bytes:
                response = JSONResponse(
                    status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                    content={"detail": "Request payload exceeds maximum allowed size."},
                )
                await response(scope, receive, send)
                return

        if scope.get("method") not in {"POST", "PUT", "PATCH"}:
            await self.app(scope, receive, send)
            return

        body_chunks: list[bytes] = []
        received = 0
        more_body = True
        while more_body:
            message = await receive()
            if message["type"] == "http.disconnect":
                await self.app(scope, receive, send)
                return
            chunk = message.get("body", b"")
            received += len(chunk)
            if received > max_bytes:
                response = JSONResponse(
                    status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                    content={"detail": "Request payload exceeds maximum allowed size."},
                )
                await response(scope, receive, send)
                return
            body_chunks.append(chunk)
            more_body = bool(message.get("more_body", False))

        cached_body = b"".join(body_chunks)
        sent = False

        async def replay_receive() -> Message:
            nonlocal sent
            if not sent:
                sent = True
                return {
                    "type": "http.request",
                    "body": cached_body,
                    "more_body": False,
                }
            return {"type": "http.disconnect"}

        await self.app(scope, replay_receive, send)


class RateLimitMiddleware(BaseHTTPMiddleware):
    """Enforces rate limits on authentication and sensitive public endpoints."""

    async def dispatch(
        self, request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        settings = get_settings()
        if not settings.rate_limit_enabled:
            return await call_next(request)

        path = request.url.path
        prefix = settings.api_v1_prefix
        auth_paths = {
            f"{prefix}/auth/login",
            f"{prefix}/auth/register",
            f"{prefix}/auth/refresh",
            f"{prefix}/auth/logout",
        }
        webhook_path = f"{prefix}/webhooks/razorpay"

        bucket: str | None = None
        limit = 0
        if path in auth_paths and request.method == "POST":
            bucket = "auth"
            limit = settings.auth_rate_limit_per_minute
        elif path == webhook_path and request.method == "POST":
            bucket = "webhook"
            limit = max(settings.public_rate_limit_per_minute * 3, 60)
        elif request.method == "GET" and (
            path.startswith(f"{prefix}/products")
            or path.startswith(f"{prefix}/categories")
        ):
            bucket = "public"
            limit = settings.public_rate_limit_per_minute

        if bucket is not None:
            client_ip = _extract_client_ip(request)
            result = await check_rate_limit(
                bucket=bucket,
                identifier=client_ip,
                limit=limit,
                window_seconds=60,
                settings=settings,
            )
            if not result.allowed:
                logger.warning(
                    "rate_limit_exceeded",
                    extra={
                        "event": "security.rate_limit_exceeded",
                        "meta": {"bucket": bucket, "path": path},
                    },
                )
                return JSONResponse(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    content={"detail": "Too many requests. Please try again later."},
                    headers={
                        "Retry-After": str(result.retry_after_seconds),
                        "X-RateLimit-Limit": str(result.limit),
                        "X-RateLimit-Remaining": "0",
                    },
                )

        return await call_next(request)
