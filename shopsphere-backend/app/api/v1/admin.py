"""RBAC-protected administrative and management demonstration endpoints."""

from typing import Annotated

from fastapi import APIRouter, Depends, status

from app.dependencies.auth import require_roles
from app.models.user import User, UserRole
from app.schemas.user import DashboardResponse

router = APIRouter(tags=["Administration"])

AdminUserDep = Annotated[User, Depends(require_roles(UserRole.ADMIN))]
ManagementUserDep = Annotated[
    User,
    Depends(require_roles(UserRole.ADMIN, UserRole.MANAGER)),
]


@router.get(
    "/admin/dashboard",
    response_model=DashboardResponse,
    summary="Admin dashboard (ADMIN only)",
    responses={
        status.HTTP_401_UNAUTHORIZED: {"description": "Missing or invalid token."},
        status.HTTP_403_FORBIDDEN: {"description": "Requires ADMIN role."},
    },
)
async def admin_dashboard(current_user: AdminUserDep) -> DashboardResponse:
    """Protected endpoint accessible exclusively to ``ADMIN`` accounts."""
    return DashboardResponse(
        message="Welcome to the ShopSphere admin dashboard.",
        area="admin",
        user_id=current_user.id,
        role=current_user.role,
    )


@router.get(
    "/management/dashboard",
    response_model=DashboardResponse,
    summary="Management dashboard (ADMIN and MANAGER)",
    responses={
        status.HTTP_401_UNAUTHORIZED: {"description": "Missing or invalid token."},
        status.HTTP_403_FORBIDDEN: {"description": "Requires ADMIN or MANAGER role."},
    },
)
async def management_dashboard(current_user: ManagementUserDep) -> DashboardResponse:
    """Protected endpoint accessible to ``ADMIN`` and ``MANAGER`` accounts."""
    return DashboardResponse(
        message="Welcome to the ShopSphere management dashboard.",
        area="management",
        user_id=current_user.id,
        role=current_user.role,
    )
