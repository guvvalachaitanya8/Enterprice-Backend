"""Administrative review moderation API endpoints (ADMIN, MANAGER)."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.dependencies.auth import DbSessionDep, require_roles
from app.models.product_review import ReviewStatus
from app.models.user import User, UserRole
from app.schemas.review import (
    ReviewListResponse,
    ReviewModerateRequest,
    ReviewResponse,
    ReviewSortBy,
)
from app.services.review_service import ReviewNotFoundError, ReviewService

router = APIRouter(prefix="/admin/reviews", tags=["Admin Reviews"])

ReviewModeratorDep = Annotated[
    User,
    Depends(require_roles(UserRole.ADMIN, UserRole.MANAGER)),
]


def get_review_service(session: DbSessionDep) -> ReviewService:
    """Provide a ReviewService scoped to the current request session."""
    return ReviewService(session)


ReviewServiceDep = Annotated[ReviewService, Depends(get_review_service)]


@router.get(
    "",
    response_model=ReviewListResponse,
    summary="List and filter reviews for moderation (ADMIN, MANAGER)",
)
async def list_admin_reviews(
    _actor: ReviewModeratorDep,
    service: ReviewServiceDep,
    review_status: Annotated[ReviewStatus | None, Query(alias="status")] = None,
    product_id: Annotated[uuid.UUID | None, Query()] = None,
    rating: Annotated[int | None, Query(ge=1, le=5)] = None,
    search: Annotated[str | None, Query(max_length=200)] = None,
    sort_by: Annotated[ReviewSortBy, Query()] = ReviewSortBy.NEWEST,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> ReviewListResponse:
    """Return paginated reviews across all statuses with moderation filters."""
    return await service.list_admin_reviews(
        status=review_status,
        product_id=product_id,
        rating=rating,
        search=search,
        sort_by=sort_by,
        page=page,
        page_size=page_size,
    )


@router.get(
    "/{review_id}",
    response_model=ReviewResponse,
    summary="Get review details for moderation (ADMIN, MANAGER)",
    responses={status.HTTP_404_NOT_FOUND: {"description": "Review not found."}},
)
async def get_admin_review(
    review_id: uuid.UUID,
    _actor: ReviewModeratorDep,
    service: ReviewServiceDep,
) -> ReviewResponse:
    """Retrieve a single review regardless of status."""
    try:
        return await service.get_admin_review(review_id=review_id)
    except ReviewNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc


@router.patch(
    "/{review_id}/moderate",
    response_model=ReviewResponse,
    summary="Moderate a customer review (ADMIN, MANAGER)",
    responses={status.HTTP_404_NOT_FOUND: {"description": "Review not found."}},
)
async def moderate_review(
    review_id: uuid.UUID,
    payload: ReviewModerateRequest,
    _actor: ReviewModeratorDep,
    service: ReviewServiceDep,
) -> ReviewResponse:
    """Transition a review to PUBLISHED, REJECTED, HIDDEN, or PENDING."""
    try:
        return await service.moderate_review(review_id=review_id, payload=payload)
    except ReviewNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
