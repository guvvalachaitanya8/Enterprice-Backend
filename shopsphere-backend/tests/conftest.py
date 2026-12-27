"""Shared pytest fixtures providing an isolated test database and auth overrides."""

import secrets
from collections.abc import AsyncGenerator

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import StaticPool

from app.core.config import Settings
from app.core.rate_limit import reset_rate_limiter
from app.core.security import hash_password, normalize_email
from app.db.base import Base
from app.db.session import get_db
from app.dependencies.auth import get_token_service
from app.main import app
from app.models.user import User, UserRole
from app.services.token_service import TokenService


@pytest.fixture(autouse=True)
def _isolate_rate_limiter():
    """Clear in-memory rate-limit counters so tests stay isolated."""
    reset_rate_limiter()
    yield
    reset_rate_limiter()


@pytest.fixture
def test_jwt_secret() -> str:
    """Generate a fresh ephemeral signing secret for each test."""
    return secrets.token_urlsafe(48)


@pytest.fixture
def test_settings(test_jwt_secret: str) -> Settings:
    """Provide isolated test settings without touching .env."""
    return Settings(
        APP_ENV="testing",
        DEBUG=False,
        DATABASE_URL=None,
        JWT_SECRET_KEY=test_jwt_secret,
        JWT_ALGORITHM="HS256",
        ACCESS_TOKEN_EXPIRE_MINUTES=15,
        REFRESH_TOKEN_EXPIRE_DAYS=7,
    )


@pytest.fixture
def token_service(test_settings: Settings) -> TokenService:
    """Provide a TokenService configured with the isolated test secret."""
    return TokenService(settings=test_settings)


@pytest.fixture
async def db_session() -> AsyncGenerator[AsyncSession, None]:
    """Yield an isolated in-memory async SQLite session for each test."""
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(
        bind=engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
    )
    async with session_factory() as session:
        yield session

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()


@pytest.fixture
async def client(
    db_session: AsyncSession,
    token_service: TokenService,
) -> AsyncGenerator[AsyncClient, None]:
    """Yield an HTTPX AsyncClient wired to FastAPI with isolated dependencies."""

    async def _override_get_db() -> AsyncGenerator[AsyncSession, None]:
        try:
            yield db_session
        except Exception:
            await db_session.rollback()
            raise

    def _override_get_token_service() -> TokenService:
        return token_service

    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[get_token_service] = _override_get_token_service

    transport = ASGITransport(app=app)
    try:
        async with AsyncClient(
            transport=transport,
            base_url="http://testserver",
        ) as async_client:
            yield async_client
    finally:
        app.dependency_overrides.clear()


async def seed_user(
    session: AsyncSession,
    *,
    full_name: str,
    email: str,
    password: str,
    role: UserRole = UserRole.CUSTOMER,
    is_active: bool = True,
) -> User:
    """Insert a user directly into the isolated test database for RBAC tests."""
    user = User(
        full_name=full_name,
        email=normalize_email(email),
        hashed_password=hash_password(password),
        role=role,
        is_active=is_active,
    )
    session.add(user)
    await session.commit()
    await session.refresh(user)
    return user
