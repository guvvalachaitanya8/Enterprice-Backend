"""Automated tests for root, health, readiness, and documentation endpoints.

These tests run cleanly without a live PostgreSQL instance by isolating
database connectivity checks via monkeypatching.
"""

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.exc import SQLAlchemyError

from app.api import health as health_module
from app.core.config import get_settings
from app.main import app


@pytest.fixture
async def client():
    """Yield an async HTTPX client wired directly to the FastAPI ASGI app."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
        yield ac


async def test_root_endpoint(client: AsyncClient) -> None:
    """Root endpoint should return service metadata and docs links."""
    settings = get_settings()

    response = await client.get("/")

    assert response.status_code == 200
    assert response.json() == {
        "name": settings.app_name,
        "version": settings.app_version,
        "environment": settings.app_env,
        "status": "running",
        "docs": "/docs",
        "redoc": "/redoc",
    }


async def test_health_endpoint(client: AsyncClient) -> None:
    """Liveness endpoint should succeed without requiring PostgreSQL."""
    settings = get_settings()

    response = await client.get("/health")

    assert response.status_code == 200
    assert response.json() == {
        "status": "healthy",
        "app": settings.app_name,
        "version": settings.app_version,
        "environment": settings.app_env,
    }


async def test_health_ready_when_database_connected(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Readiness endpoint should return 200 when SELECT 1 succeeds."""

    async def _fake_check() -> None:
        return None

    monkeypatch.setattr(health_module, "check_database_connection", _fake_check)

    response = await client.get("/health/ready")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ready",
        "database": "connected",
        "cache": "unconfigured",
    }


async def test_health_ready_when_database_unavailable(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Readiness endpoint should return 503 safely without leaking DB details."""

    async def _failing_check() -> None:
        raise SQLAlchemyError("postgresql+psycopg://secret_user:secret_pass@db/main")

    monkeypatch.setattr(health_module, "check_database_connection", _failing_check)

    response = await client.get("/health/ready")

    assert response.status_code == 503
    assert response.json() == {
        "status": "unavailable",
        "database": "disconnected",
        "cache": "unconfigured",
    }
    assert "secret_pass" not in response.text
    assert "secret_user" not in response.text


async def test_openapi_and_docs_endpoints(client: AsyncClient) -> None:
    """Swagger UI, ReDoc, and OpenAPI schema should be available."""
    settings = get_settings()

    openapi_response = await client.get("/openapi.json")
    docs_response = await client.get("/docs")
    redoc_response = await client.get("/redoc")

    assert openapi_response.status_code == 200
    assert openapi_response.json()["info"]["version"] == settings.app_version
    assert openapi_response.json()["info"]["title"] == settings.app_name
    assert docs_response.status_code == 200
    assert redoc_response.status_code == 200
