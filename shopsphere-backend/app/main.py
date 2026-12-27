"""FastAPI application factory, lifecycle management, and router registration."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.health import router as health_router
from app.api.v1 import api_v1_router
from app.core.config import get_settings
from app.core.logging import configure_logging, request_id_ctx
from app.core.middleware import (
    RateLimitMiddleware,
    RequestContextMiddleware,
    RequestSizeLimitMiddleware,
    SecurityHeadersMiddleware,
)
from app.core.redis import close_redis
from app.db.session import dispose_engine

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Manage startup initialization and clean resource disposal on shutdown."""
    settings = get_settings()
    effective_level = "DEBUG" if settings.debug else settings.log_level
    configure_logging(
        log_level=effective_level,
        json_format=settings.app_env in {"production", "staging"},
    )
    logger.info(
        "Starting %s v%s (env=%s, database_configured=%s, redis_configured=%s)",
        settings.app_name,
        settings.app_version,
        settings.app_env,
        settings.is_database_configured,
        settings.is_redis_configured,
        extra={"event": "app.startup"},
    )
    try:
        yield
    finally:
        logger.info(
            "Shutting down %s; closing Redis and disposing database engine.",
            settings.app_name,
            extra={"event": "app.shutdown"},
        )
        await close_redis()
        await dispose_engine()


def create_app() -> FastAPI:
    """Build and configure the FastAPI application instance."""
    settings = get_settings()
    enable_docs = settings.docs_enabled

    application = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        description=(
            "Enterprise e-commerce backend built with FastAPI, SQLAlchemy 2.x, "
            "Psycopg 3, PostgreSQL, Redis, Celery, and Alembic."
        ),
        debug=settings.debug,
        docs_url="/docs" if enable_docs else None,
        redoc_url="/redoc" if enable_docs else None,
        openapi_url="/openapi.json" if enable_docs else None,
        lifespan=lifespan,
    )

    # Middleware order: Starlette runs the last added middleware FIRST on ingress.
    application.add_middleware(RateLimitMiddleware)
    application.add_middleware(RequestSizeLimitMiddleware)
    application.add_middleware(SecurityHeadersMiddleware)

    allowed_origins = settings.cors_origins_list
    if allowed_origins:
        application.add_middleware(
            CORSMiddleware,
            allow_origins=allowed_origins,
            allow_credentials="*" not in allowed_origins,
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
            allow_headers=[
                "Authorization",
                "Content-Type",
                "Idempotency-Key",
                "X-Request-ID",
                "X-Razorpay-Signature",
                "X-Razorpay-Event-Id",
            ],
            expose_headers=["X-Request-ID", "Retry-After"],
        )

    application.add_middleware(RequestContextMiddleware)

    @application.exception_handler(Exception)
    async def _unhandled_exception_handler(
        request: Request, exc: Exception
    ) -> JSONResponse:
        req_id = getattr(request.state, "request_id", None) or request_id_ctx.get()
        logger.error(
            "Unhandled application error (%s).",
            type(exc).__name__,
            extra={"event": "app.unhandled_error", "meta": {"request_id": req_id}},
            exc_info=settings.app_env != "production",
        )
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={
                "detail": "An unexpected internal server error occurred.",
                "request_id": req_id,
            },
        )

    application.include_router(health_router)
    application.include_router(api_v1_router, prefix=settings.api_v1_prefix)

    return application


app = create_app()
