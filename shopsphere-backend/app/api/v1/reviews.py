"""Public and customer-authenticated product review API endpoints."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.dependencies.auth import DbSessionDep, require_roles
from app.models.user import User, UserRole
from app.schemas.auth import MessageResponse
from app.schemas.review import (
    RatingSummaryResponse,
    ReviewCreateRequest,
    ReviewListResponse,
    ReviewResponse,
    ReviewSortBy,
    ReviewUpdateRequest,
)
from app.services.review_service import (
    ReviewConflictError,
    ReviewForbiddenError,
    ReviewNotFoundError,
    ReviewService,
    ReviewValidationError,
)

router = APIRouter(tags=["Reviews"])

CustomerOnlyDep = Annotated[User, Depends(require_roles(UserRole.CUSTOMER))]


def get_review_service(session: DbSessionDep) -> ReviewService:
    """Provide a ReviewService scoped to the current request session."""
    return ReviewService(session)


ReviewServiceDep = Annotated[ReviewService, Depends(get_review_service)]


@router.post(
    "/products/{product_id}/reviews",
    response_model=ReviewResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Submit a verified product review (CUSTOMER only)",
    responses={
        status.HTTP_400_BAD_REQUEST: {"description": "Order item mismatch."},
        status.HTTP_403_FORBIDDEN: {"description": "No qualifying delivered purchase."},
        status.HTTP_404_NOT_FOUND: {"description": "Product or order item not found."},
        status.HTTP_409_CONFLICT: {"description": "Duplicate review for this product."},
    },
)
async def create_product_review(
    product_id: uuid.UUID,
    payload: ReviewCreateRequest,
    user: CustomerOnlyDep,
    service: ReviewServiceDep,
) -> ReviewResponse:
    """Create a review in PENDING moderation state after server-side verification."""
    try:
        return await service.create_review(
            product_id=product_id,
            user=user,
            payload=payload,
        )
    except ReviewNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except ReviewForbiddenError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc
    except ReviewConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    except ReviewValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc


@router.get(
    "/products/{product_id}/reviews",
    response_model=ReviewListResponse,
    summary="List published reviews for a product (Public)",
    responses={status.HTTP_404_NOT_FOUND: {"description": "Product not found."}},
)
async def list_product_reviews(
    product_id: uuid.UUID,
    service: ReviewServiceDep,
    sort_by: Annotated[ReviewSortBy, Query()] = ReviewSortBy.NEWEST,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> ReviewListResponse:
    """Return paginated PUBLISHED reviews for the specified product."""
    try:
        return await service.list_public_reviews(
            product_id=product_id,
            sort_by=sort_by,
            page=page,
            page_size=page_size,
        )
    except ReviewNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc


@router.get(
    "/products/{product_id}/rating-summary",
    response_model=RatingSummaryResponse,
    summary="Get product rating summary (Public)",
    responses={status.HTTP_404_NOT_FOUND: {"description": "Product not found."}},
)
async def get_product_rating_summary(
    product_id: uuid.UUID,
    service: ReviewServiceDep,
) -> RatingSummaryResponse:
    """Return average rating and star distribution over PUBLISHED reviews."""
    try:
        return await service.get_rating_summary(product_id=product_id)
    except ReviewNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc


@router.get(
    "/users/me/reviews",
    response_model=ReviewListResponse,
    summary="List current customer's reviews (CUSTOMER only)",
)
async def list_my_reviews(
    user: CustomerOnlyDep,
    service: ReviewServiceDep,
    sort_by: Annotated[ReviewSortBy, Query()] = ReviewSortBy.NEWEST,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> ReviewListResponse:
    """Return paginated reviews submitted by the authenticated customer."""
    return await service.list_customer_reviews(
        user=user,
        sort_by=sort_by,
        page=page,
        page_size=page_size,
    )


@router.patch(
    "/reviews/{review_id}",
    response_model=ReviewResponse,
    summary="Update own review (CUSTOMER only)",
    responses={
        status.HTTP_400_BAD_REQUEST: {"description": "Invalid update payload."},
        status.HTTP_403_FORBIDDEN: {
            "description": "Cannot edit another user's review."
        },
        status.HTTP_404_NOT_FOUND: {"description": "Review not found."},
    },
)
async def update_review(
    review_id: uuid.UUID,
    payload: ReviewUpdateRequest,
    user: CustomerOnlyDep,
    service: ReviewServiceDep,
) -> ReviewResponse:
    """Update rating/title/body of the caller's own review."""
    try:
        return await service.update_own_review(
            review_id=review_id,
            user=user,
            payload=payload,
        )
    except ReviewNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except ReviewForbiddenError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc
    except ReviewValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc


@router.delete(
    "/reviews/{review_id}",
    response_model=MessageResponse,
    summary="Delete own review (CUSTOMER only)",
    responses={
        status.HTTP_403_FORBIDDEN: {
            "description": "Cannot delete another user's review."
        },
        status.HTTP_404_NOT_FOUND: {"description": "Review not found."},
    },
)
async def delete_review(
    review_id: uuid.UUID,
    user: CustomerOnlyDep,
    service: ReviewServiceDep,
) -> MessageResponse:
    """Delete a review authored by the authenticated customer."""
    try:
        await service.delete_own_review(review_id=review_id, user=user)
    except ReviewNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except ReviewForbiddenError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc
    return MessageResponse(message="Review deleted successfully.")
