"""Authentication API endpoints (register, login, refresh, logout, me)."""

from fastapi import APIRouter, HTTPException, status

from app.dependencies.auth import AuthServiceDep, CurrentActiveUserDep
from app.schemas.auth import (
    LoginRequest,
    LogoutRequest,
    MessageResponse,
    RefreshTokenRequest,
    RegisterRequest,
    TokenPairResponse,
)
from app.schemas.user import UserResponse
from app.services.auth_service import (
    EmailAlreadyExistsError,
    InvalidCredentialsError,
    InvalidRefreshTokenError,
)
from app.services.token_service import TokenConfigurationError

router = APIRouter(prefix="/auth", tags=["Authentication"])


@router.post(
    "/register",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Register a new customer account",
    responses={
        status.HTTP_409_CONFLICT: {
            "description": "Email address is already registered."
        }
    },
)
async def register(
    payload: RegisterRequest,
    auth_service: AuthServiceDep,
) -> UserResponse:
    """Create a new customer account with the default ``CUSTOMER`` role."""
    try:
        user = await auth_service.register_customer(payload)
    except EmailAlreadyExistsError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc

    return UserResponse.model_validate(user)


@router.post(
    "/login",
    response_model=TokenPairResponse,
    summary="Authenticate and issue access & refresh tokens",
    responses={
        status.HTTP_401_UNAUTHORIZED: {"description": "Invalid email or password."}
    },
)
async def login(
    payload: LoginRequest,
    auth_service: AuthServiceDep,
) -> TokenPairResponse:
    """Verify credentials with Argon2id and return a JWT token pair."""
    try:
        return await auth_service.authenticate_and_issue_tokens(payload)
    except TokenConfigurationError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication service is not configured.",
        ) from exc
    except InvalidCredentialsError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc


@router.post(
    "/refresh",
    response_model=TokenPairResponse,
    summary="Rotate refresh token and issue a new token pair",
    responses={
        status.HTTP_401_UNAUTHORIZED: {
            "description": "Invalid, expired, revoked, or reused refresh token."
        }
    },
)
async def refresh_tokens(
    payload: RefreshTokenRequest,
    auth_service: AuthServiceDep,
) -> TokenPairResponse:
    """Validate and rotate a refresh token; revoke the token family on reuse."""
    try:
        return await auth_service.refresh_tokens(payload.refresh_token)
    except TokenConfigurationError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication service is not configured.",
        ) from exc
    except InvalidRefreshTokenError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc


@router.post(
    "/logout",
    response_model=MessageResponse,
    summary="Revoke a refresh token",
    responses={status.HTTP_401_UNAUTHORIZED: {"description": "Invalid refresh token."}},
)
async def logout(
    payload: LogoutRequest,
    auth_service: AuthServiceDep,
) -> MessageResponse:
    """Revoke the provided refresh token so it can no longer be rotated."""
    try:
        await auth_service.logout(payload.refresh_token)
    except TokenConfigurationError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication service is not configured.",
        ) from exc
    except InvalidRefreshTokenError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    return MessageResponse(message="Successfully logged out.")


@router.get(
    "/me",
    response_model=UserResponse,
    summary="Get the currently authenticated user's profile",
    responses={
        status.HTTP_401_UNAUTHORIZED: {"description": "Missing or invalid token."},
        status.HTTP_403_FORBIDDEN: {"description": "Inactive user account."},
    },
)
async def read_auth_me(current_user: CurrentActiveUserDep) -> UserResponse:
    """Return the authenticated user's profile without sensitive fields."""
    return UserResponse.model_validate(current_user)
