"""Business logic for verified product reviews, rating summaries, and moderation."""

import math
import uuid
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.cache import CacheService, rating_summary_key
from app.models.order import OrderStatus, PaymentStatus
from app.models.product_review import ProductReview, ReviewStatus
from app.models.user import User
from app.repositories.product_repository import ProductRepository
from app.repositories.review_repository import ReviewRepository
from app.schemas.review import (
    RatingDistribution,
    RatingSummaryResponse,
    ReviewCreateRequest,
    ReviewListResponse,
    ReviewModerateRequest,
    ReviewResponse,
    ReviewSortBy,
    ReviewUpdateRequest,
)

_TWO_PLACES = Decimal("0.01")


class ReviewError(Exception):
    """Base domain error for product review operations."""


class ReviewNotFoundError(ReviewError):
    """Raised when a product, order item, or review cannot be found."""


class ReviewForbiddenError(ReviewError):
    """Raised when the user is not allowed to create/modify/delete a review."""


class ReviewConflictError(ReviewError):
    """Raised on duplicate review submission."""


class ReviewValidationError(ReviewError):
    """Raised when an order item or update payload is invalid."""


def _q2(value: Decimal) -> Decimal:
    return value.quantize(_TWO_PLACES, rounding=ROUND_HALF_UP)


def _pct(count: int, total: int) -> Decimal:
    if total <= 0:
        return Decimal("0.00")
    return _q2((Decimal(count) * Decimal("100")) / Decimal(total))


def _to_response(review: ProductReview) -> ReviewResponse:
    reviewer_name = review.user.full_name if review.user is not None else "Customer"
    return ReviewResponse(
        id=review.id,
        product_id=review.product_id,
        user_id=review.user_id,
        reviewer_name=reviewer_name,
        order_item_id=review.order_item_id,
        rating=review.rating,
        title=review.title,
        body=review.body,
        status=review.status,
        verified_purchase=review.verified_purchase,
        created_at=review.created_at,
        updated_at=review.updated_at,
    )


class ReviewService:
    """Enforces verified purchases, ownership isolation, and review moderation."""

    def __init__(
        self,
        session: AsyncSession,
        cache: CacheService | None = None,
    ) -> None:
        self._session = session
        self._repo = ReviewRepository(session)
        self._product_repo = ProductRepository(session)
        self._cache = cache or CacheService()

    async def _require_product(self, product_id: uuid.UUID) -> None:
        product = await self._product_repo.get_by_id(product_id, only_active=False)
        if product is None:
            raise ReviewNotFoundError("Product was not found.")

    async def _verify_purchase(
        self,
        *,
        user: User,
        product_id: uuid.UUID,
        order_item_id: uuid.UUID | None,
    ) -> uuid.UUID:
        """Confirm a qualifying DELIVERED purchase strictly server-side."""
        if order_item_id is not None:
            loaded = await self._repo.get_order_item_with_order(order_item_id)
            if loaded is None:
                raise ReviewNotFoundError("Referenced order item was not found.")
            order_item, order = loaded
            if order.user_id != user.id:
                raise ReviewForbiddenError(
                    "You cannot review an order item that belongs to another customer."
                )
            if order_item.product_id != product_id:
                raise ReviewValidationError(
                    "Referenced order item does not match the specified product."
                )
            if order.status != OrderStatus.DELIVERED:
                raise ReviewForbiddenError(
                    "Only delivered orders qualify for product reviews."
                )
            if order.payment_status in {PaymentStatus.FAILED, PaymentStatus.UNPAID}:
                raise ReviewForbiddenError(
                    "Unpaid or failed orders do not qualify for product reviews."
                )
            return order_item.id

        qualifying = await self._repo.find_qualifying_order_item(
            user_id=user.id,
            product_id=product_id,
        )
        if qualifying is None:
            raise ReviewForbiddenError(
                "Only customers with a delivered purchase of this product may "
                "review it."
            )
        return qualifying.id

    async def create_review(
        self,
        *,
        product_id: uuid.UUID,
        user: User,
        payload: ReviewCreateRequest,
    ) -> ReviewResponse:
        """Create a verified review in PENDING moderation state."""
        await self._require_product(product_id)

        existing = await self._repo.get_by_user_and_product(user.id, product_id)
        if existing is not None:
            raise ReviewConflictError("You have already reviewed this product.")

        verified_order_item_id = await self._verify_purchase(
            user=user,
            product_id=product_id,
            order_item_id=payload.order_item_id,
        )

        try:
            review = await self._repo.create(
                product_id=product_id,
                user_id=user.id,
                order_item_id=verified_order_item_id,
                rating=payload.rating,
                title=payload.title,
                body=payload.body,
                verified_purchase=True,
                status=ReviewStatus.PENDING,
            )
            await self._session.commit()
        except IntegrityError as exc:
            await self._session.rollback()
            raise ReviewConflictError(
                "You have already reviewed this product."
            ) from exc

        loaded = await self._repo.get_by_id(review.id, with_user=True)
        assert loaded is not None
        await self._cache.invalidate_rating_summary_cache(product_id)
        return _to_response(loaded)

    async def list_public_reviews(
        self,
        *,
        product_id: uuid.UUID,
        sort_by: ReviewSortBy = ReviewSortBy.NEWEST,
        page: int = 1,
        page_size: int = 20,
    ) -> ReviewListResponse:
        """Return paginated PUBLISHED reviews for a product."""
        await self._require_product(product_id)
        items, total = await self._repo.list_reviews(
            product_id=product_id,
            status=ReviewStatus.PUBLISHED,
            sort_by=sort_by,
            page=page,
            page_size=page_size,
        )
        total_pages = math.ceil(total / page_size) if total > 0 else 0
        return ReviewListResponse(
            items=[_to_response(item) for item in items],
            total=total,
            page=page,
            page_size=page_size,
            total_pages=total_pages,
        )

    async def get_rating_summary(
        self,
        *,
        product_id: uuid.UUID,
    ) -> RatingSummaryResponse:
        """Return aggregated rating summary over PUBLISHED reviews (cached)."""
        await self._require_product(product_id)

        cache_key = rating_summary_key(product_id)
        cached = await self._cache.get_json(cache_key)
        if isinstance(cached, dict):
            return RatingSummaryResponse.model_validate(cached)

        agg = await self._repo.get_rating_summary_aggregate(product_id)
        total = agg["total_reviews"]
        avg_rating = _q2(agg["avg_rating"]) if total > 0 else Decimal("0.00")

        summary = RatingSummaryResponse(
            product_id=product_id,
            average_rating=avg_rating,
            total_reviews=total,
            distribution=RatingDistribution(
                five_star_count=agg["five_star"],
                four_star_count=agg["four_star"],
                three_star_count=agg["three_star"],
                two_star_count=agg["two_star"],
                one_star_count=agg["one_star"],
                five_star_percentage=_pct(agg["five_star"], total),
                four_star_percentage=_pct(agg["four_star"], total),
                three_star_percentage=_pct(agg["three_star"], total),
                two_star_percentage=_pct(agg["two_star"], total),
                one_star_percentage=_pct(agg["one_star"], total),
            ),
        )
        await self._cache.set_json(cache_key, summary.model_dump(mode="json"))
        return summary

    async def list_customer_reviews(
        self,
        *,
        user: User,
        sort_by: ReviewSortBy = ReviewSortBy.NEWEST,
        page: int = 1,
        page_size: int = 20,
    ) -> ReviewListResponse:
        """Return paginated reviews authored strictly by ``user``."""
        items, total = await self._repo.list_reviews(
            user_id=user.id,
            sort_by=sort_by,
            page=page,
            page_size=page_size,
        )
        total_pages = math.ceil(total / page_size) if total > 0 else 0
        return ReviewListResponse(
            items=[_to_response(item) for item in items],
            total=total,
            page=page,
            page_size=page_size,
            total_pages=total_pages,
        )

    async def update_own_review(
        self,
        *,
        review_id: uuid.UUID,
        user: User,
        payload: ReviewUpdateRequest,
    ) -> ReviewResponse:
        """Update a customer's own review and reset PUBLISHED edits to PENDING."""
        review = await self._repo.get_by_id(review_id, with_user=True)
        if review is None:
            raise ReviewNotFoundError("Review was not found.")
        if review.user_id != user.id:
            raise ReviewForbiddenError("You can only edit your own reviews.")

        fields_set = payload.model_fields_set
        if not fields_set:
            raise ReviewValidationError("At least one field must be provided.")

        changed = False
        if "rating" in fields_set:
            if payload.rating is None:
                raise ReviewValidationError("rating cannot be null.")
            review.rating = payload.rating
            changed = True
        if "title" in fields_set:
            review.title = payload.title
            changed = True
        if "body" in fields_set:
            if payload.body is None:
                raise ReviewValidationError("body cannot be null.")
            review.body = payload.body
            changed = True

        if changed and review.status == ReviewStatus.PUBLISHED:
            review.status = ReviewStatus.PENDING

        await self._session.commit()
        loaded = await self._repo.get_by_id(review.id, with_user=True)
        assert loaded is not None
        await self._cache.invalidate_rating_summary_cache(loaded.product_id)
        return _to_response(loaded)

    async def delete_own_review(
        self,
        *,
        review_id: uuid.UUID,
        user: User,
    ) -> None:
        """Delete a review authored strictly by ``user``."""
        review = await self._repo.get_by_id(review_id, with_user=False)
        if review is None:
            raise ReviewNotFoundError("Review was not found.")
        if review.user_id != user.id:
            raise ReviewForbiddenError("You can only delete your own reviews.")
        product_id = review.product_id
        await self._repo.delete(review)
        await self._session.commit()
        await self._cache.invalidate_rating_summary_cache(product_id)

    async def list_admin_reviews(
        self,
        *,
        status: ReviewStatus | None = None,
        product_id: uuid.UUID | None = None,
        rating: int | None = None,
        search: str | None = None,
        sort_by: ReviewSortBy = ReviewSortBy.NEWEST,
        page: int = 1,
        page_size: int = 20,
    ) -> ReviewListResponse:
        """List reviews across all statuses for moderation."""
        items, total = await self._repo.list_reviews(
            status=status,
            product_id=product_id,
            rating=rating,
            search=search,
            sort_by=sort_by,
            page=page,
            page_size=page_size,
        )
        total_pages = math.ceil(total / page_size) if total > 0 else 0
        return ReviewListResponse(
            items=[_to_response(item) for item in items],
            total=total,
            page=page,
            page_size=page_size,
            total_pages=total_pages,
        )

    async def get_admin_review(self, *, review_id: uuid.UUID) -> ReviewResponse:
        """Fetch any review regardless of moderation state for staff."""
        review = await self._repo.get_by_id(review_id, with_user=True)
        if review is None:
            raise ReviewNotFoundError("Review was not found.")
        return _to_response(review)

    async def moderate_review(
        self,
        *,
        review_id: uuid.UUID,
        payload: ReviewModerateRequest,
    ) -> ReviewResponse:
        """Apply an admin/manager moderation state change to a review."""
        review = await self._repo.get_by_id(review_id, with_user=True)
        if review is None:
            raise ReviewNotFoundError("Review was not found.")
        review.status = payload.status
        await self._session.commit()
        loaded = await self._repo.get_by_id(review.id, with_user=True)
        assert loaded is not None
        await self._cache.invalidate_rating_summary_cache(loaded.product_id)
        return _to_response(loaded)
