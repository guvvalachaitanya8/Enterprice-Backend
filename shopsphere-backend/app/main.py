"""FastAPI application factory, lifecycle management, and router registration."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.health import router as health_router
from app.api.v1 import api_v1_router
from app.core.config import get_settings
from app.core.redis import close_redis
from app.db.session import dispose_engine

logger = logging.getLogger(__name__)


def _configure_logging(debug: bool) -> None:
    """Apply baseline logging configuration for application diagnostics."""
    level = logging.DEBUG if debug else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
    )


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Manage startup initialization and clean resource disposal on shutdown."""
    settings = get_settings()
    _configure_logging(settings.debug)
    logger.info(
        "Starting %s v%s (env=%s, database_configured=%s, redis_configured=%s)",
        settings.app_name,
        settings.app_version,
        settings.app_env,
        settings.is_database_configured,
        settings.is_redis_configured,
    )
    try:
        yield
    finally:
        logger.info(
            "Shutting down %s; closing Redis and disposing database engine.",
            settings.app_name,
        )
        await close_redis()
        await dispose_engine()


def create_app() -> FastAPI:
    """Build and configure the FastAPI application instance."""
    settings = get_settings()

    application = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        description=(
            "Enterprise e-commerce backend built with FastAPI, SQLAlchemy 2.x, "
            "Psycopg 3, PostgreSQL, and Alembic."
        ),
        debug=settings.debug,
        docs_url="/docs",
        redoc_url="/redoc",
        openapi_url="/openapi.json",
        lifespan=lifespan,
    )

    application.include_router(health_router)
    application.include_router(api_v1_router, prefix=settings.api_v1_prefix)

    return application


app = create_app()
