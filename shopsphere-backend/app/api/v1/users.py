"""Authenticated user profile endpoints."""

from fastapi import APIRouter, status

from app.dependencies.auth import CurrentActiveUserDep
from app.schemas.user import UserResponse

router = APIRouter(prefix="/users", tags=["Users"])


@router.get(
    "/me",
    response_model=UserResponse,
    summary="Get current user profile",
    responses={
        status.HTTP_401_UNAUTHORIZED: {"description": "Missing or invalid token."},
        status.HTTP_403_FORBIDDEN: {"description": "Inactive user account."},
    },
)
async def read_current_user_profile(
    current_user: CurrentActiveUserDep,
) -> UserResponse:
    """Return the authenticated active user's safe profile details."""
    return UserResponse.model_validate(current_user)
