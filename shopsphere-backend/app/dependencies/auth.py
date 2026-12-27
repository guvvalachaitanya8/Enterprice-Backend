"""Reusable FastAPI authentication and RBAC authorization dependencies."""

from collections.abc import Callable
from typing import Annotated

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db
from app.models.user import User, UserRole
from app.repositories.user_repository import UserRepository
from app.services.auth_service import AuthService
from app.services.token_service import (
    TokenConfigurationError,
    TokenError,
    TokenPayload,
    TokenService,
    TokenType,
)

# HTTPBearer integrates directly with Swagger UI's "Authorize" button.
bearer_scheme = HTTPBearer(
    auto_error=False,
    description="Enter your JWT access token (Swagger adds the 'Bearer ' prefix).",
)

DbSessionDep = Annotated[AsyncSession, Depends(get_db)]
BearerCredentialsDep = Annotated[
    HTTPAuthorizationCredentials | None,
    Depends(bearer_scheme),
]


def get_token_service() -> TokenService:
    """Provide a configured TokenService instance."""
    return TokenService()


TokenServiceDep = Annotated[TokenService, Depends(get_token_service)]


def get_auth_service(
    session: DbSessionDep,
    token_service: TokenServiceDep,
) -> AuthService:
    """Provide an AuthService bound to the current request's database session."""
    return AuthService(session=session, token_service=token_service)


AuthServiceDep = Annotated[AuthService, Depends(get_auth_service)]


def _unauthorized(detail: str = "Could not validate credentials.") -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


async def get_access_token_payload(
    credentials: BearerCredentialsDep,
    token_service: TokenServiceDep,
) -> TokenPayload:
    """Validate the Bearer header and JWT access token before touching the DB.

    Rejecting missing, malformed, expired, or forged tokens prior to opening
    a database session keeps unauthenticated traffic off the connection pool.
    """
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise _unauthorized("Authentication credentials were not provided.")

    try:
        return token_service.decode_token(
            credentials.credentials,
            expected_type=TokenType.ACCESS,
        )
    except TokenConfigurationError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication service is not configured.",
        ) from exc
    except TokenError as exc:
        raise _unauthorized("Invalid or expired access token.") from exc


AccessTokenPayloadDep = Annotated[TokenPayload, Depends(get_access_token_payload)]


async def get_current_user(
    payload: AccessTokenPayloadDep,
    session: DbSessionDep,
) -> User:
    """Load the user record associated with a validated access token."""
    user_repo = UserRepository(session)
    user = await user_repo.get_by_id(payload.sub)
    if user is None:
        raise _unauthorized("Could not validate credentials.")

    return user


CurrentUserDep = Annotated[User, Depends(get_current_user)]


async def get_current_active_user(current_user: CurrentUserDep) -> User:
    """Reject authenticated users whose accounts have been deactivated."""
    if not current_user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Inactive user account.",
        )
    return current_user


CurrentActiveUserDep = Annotated[User, Depends(get_current_active_user)]


def require_roles(*allowed_roles: UserRole) -> Callable[..., User]:
    """Build a FastAPI dependency restricting access to the specified roles."""
    if not allowed_roles:
        raise ValueError("require_roles must specify at least one UserRole.")

    allowed_set = frozenset(allowed_roles)

    async def _role_checker(current_user: CurrentActiveUserDep) -> User:
        if current_user.role not in allowed_set:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Insufficient permissions to access this resource.",
            )
        return current_user

    return _role_checker
