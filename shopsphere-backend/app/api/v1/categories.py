"""Category management API endpoints."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.dependencies.auth import DbSessionDep, require_roles
from app.models.user import User, UserRole
from app.schemas.auth import MessageResponse
from app.schemas.category import (
    CategoryCreateRequest,
    CategoryListResponse,
    CategoryResponse,
    CategoryUpdateRequest,
)
from app.services.category_service import (
    CategoryConflictError,
    CategoryNotFoundError,
    CategoryService,
    InvalidCategoryHierarchyError,
)

router = APIRouter(prefix="/categories", tags=["Categories"])

CatalogManagerDep = Annotated[
    User,
    Depends(require_roles(UserRole.ADMIN, UserRole.MANAGER)),
]
AdminOnlyDep = Annotated[User, Depends(require_roles(UserRole.ADMIN))]


def get_category_service(session: DbSessionDep) -> CategoryService:
    """Provide a CategoryService scoped to the current request session."""
    return CategoryService(session)


CategoryServiceDep = Annotated[CategoryService, Depends(get_category_service)]


@router.post(
    "",
    response_model=CategoryResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a category (ADMIN, MANAGER)",
    responses={
        status.HTTP_400_BAD_REQUEST: {"description": "Invalid hierarchy."},
        status.HTTP_404_NOT_FOUND: {"description": "Parent category not found."},
        status.HTTP_409_CONFLICT: {"description": "Duplicate category name or slug."},
    },
)
async def create_category(
    payload: CategoryCreateRequest,
    _actor: CatalogManagerDep,
    service: CategoryServiceDep,
) -> CategoryResponse:
    """Create a new product category."""
    try:
        category = await service.create_category(payload)
    except CategoryNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except InvalidCategoryHierarchyError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except CategoryConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc

    return CategoryResponse.model_validate(category)


@router.get(
    "",
    response_model=CategoryListResponse,
    summary="List categories (Public)",
)
async def list_categories(
    service: CategoryServiceDep,
    parent_id: Annotated[
        uuid.UUID | None,
        Query(description="Filter categories by parent category UUID."),
    ] = None,
    root_only: Annotated[
        bool,
        Query(description="Return only top-level categories (parent_id IS NULL)."),
    ] = False,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> CategoryListResponse:
    """Return paginated active categories."""
    return await service.list_categories(
        parent_id=parent_id,
        root_only=root_only,
        only_active=True,
        page=page,
        page_size=page_size,
    )


@router.get(
    "/{category_id}",
    response_model=CategoryResponse,
    summary="Get category by ID (Public)",
    responses={status.HTTP_404_NOT_FOUND: {"description": "Category not found."}},
)
async def get_category(
    category_id: uuid.UUID,
    service: CategoryServiceDep,
) -> CategoryResponse:
    """Retrieve a single category by UUID."""
    try:
        category = await service.get_category(category_id)
    except CategoryNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc

    return CategoryResponse.model_validate(category)


@router.patch(
    "/{category_id}",
    response_model=CategoryResponse,
    summary="Update a category (ADMIN, MANAGER)",
    responses={
        status.HTTP_400_BAD_REQUEST: {"description": "Invalid/circular hierarchy."},
        status.HTTP_404_NOT_FOUND: {"description": "Category or parent not found."},
        status.HTTP_409_CONFLICT: {"description": "Duplicate category name or slug."},
    },
)
async def update_category(
    category_id: uuid.UUID,
    payload: CategoryUpdateRequest,
    _actor: CatalogManagerDep,
    service: CategoryServiceDep,
) -> CategoryResponse:
    """Partially update category metadata, parent, or active state."""
    try:
        category = await service.update_category(category_id, payload)
    except CategoryNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except InvalidCategoryHierarchyError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except CategoryConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc

    return CategoryResponse.model_validate(category)


@router.delete(
    "/{category_id}",
    response_model=MessageResponse,
    summary="Delete an empty category (ADMIN only)",
    responses={
        status.HTTP_404_NOT_FOUND: {"description": "Category not found."},
        status.HTTP_409_CONFLICT: {
            "description": "Category has child categories or products."
        },
    },
)
async def delete_category(
    category_id: uuid.UUID,
    _actor: AdminOnlyDep,
    service: CategoryServiceDep,
) -> MessageResponse:
    """Delete a category only if no child categories or products reference it."""
    try:
        await service.delete_category(category_id)
    except CategoryNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except CategoryConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc

    return MessageResponse(message="Category deleted successfully.")
