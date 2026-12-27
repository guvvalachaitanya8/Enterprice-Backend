"""Root, liveness, and readiness health-check endpoints."""

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import Settings, get_settings
from app.core.redis import ping_redis
from app.db.session import check_database_connection

logger = logging.getLogger(__name__)

router = APIRouter(tags=["Health"])

SettingsDep = Annotated[Settings, Depends(get_settings)]


class RootResponse(BaseModel):
    """Service metadata returned by the root endpoint."""

    name: str
    version: str
    environment: str
    status: str
    docs: str
    redoc: str


class HealthResponse(BaseModel):
    """Application liveness payload (does not require PostgreSQL)."""

    status: str
    app: str
    version: str
    environment: str


class ReadinessResponse(BaseModel):
    """Readiness payload confirming PostgreSQL connectivity and cache status."""

    status: str
    database: str
    cache: str = "unconfigured"


@router.get(
    "/",
    response_model=RootResponse,
    summary="Service overview",
)
async def root(settings: SettingsDep) -> RootResponse:
    """Return basic service metadata and links to interactive API docs."""
    return RootResponse(
        name=settings.app_name,
        version=settings.app_version,
        environment=settings.app_env,
        status="running",
        docs="/docs",
        redoc="/redoc",
    )


@router.get(
    "/health",
    response_model=HealthResponse,
    summary="Application liveness check",
)
@router.get(
    "/health/live",
    response_model=HealthResponse,
    summary="Application liveness probe",
)
async def health_check(settings: SettingsDep) -> HealthResponse:
    """Confirm the API process is running without querying PostgreSQL."""
    return HealthResponse(
        status="healthy",
        app=settings.app_name,
        version=settings.app_version,
        environment=settings.app_env,
    )


@router.get(
    "/health/ready",
    response_model=ReadinessResponse,
    summary="Database and cache readiness check",
    responses={
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "model": ReadinessResponse,
            "description": "PostgreSQL database is unavailable or unconfigured.",
        }
    },
)
async def readiness_check(
    settings: SettingsDep,
) -> ReadinessResponse | JSONResponse:
    """Verify PostgreSQL connectivity and report non-fatal Redis cache status."""
    cache_status = "unconfigured"
    if settings.is_redis_configured:
        cache_status = "connected" if await ping_redis() else "disconnected"

    try:
        await check_database_connection()
    except (SQLAlchemyError, OSError, RuntimeError) as exc:
        logger.warning("Database readiness check failed (%s).", type(exc).__name__)
        payload = ReadinessResponse(
            status="unavailable",
            database="disconnected",
            cache=cache_status,
        )
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content=payload.model_dump(),
        )

    return ReadinessResponse(
        status="ready",
        database="connected",
        cache=cache_status,
    )
