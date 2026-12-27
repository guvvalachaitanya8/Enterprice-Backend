"""Pydantic v2 schemas for product reviews, rating summaries, and moderation."""

import enum
import uuid
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models.product_review import ReviewStatus


class ReviewSortBy(enum.StrEnum):
    """Supported sort orders for public and admin review listings."""

    NEWEST = "newest"
    OLDEST = "oldest"
    HIGHEST_RATING = "highest_rating"
    LOWEST_RATING = "lowest_rating"


class ReviewCreateRequest(BaseModel):
    """Customer payload for creating a review.

    Forbids extra fields so clients can never supply ``verified_purchase`` or
    ``status``.
    """

    model_config = ConfigDict(extra="forbid")

    rating: int = Field(ge=1, le=5, description="Star rating between 1 and 5.")
    title: str | None = Field(
        default=None,
        min_length=1,
        max_length=160,
        description="Optional short review headline.",
    )
    body: str = Field(
        min_length=5,
        max_length=4000,
        description="Detailed product feedback.",
    )
    order_item_id: uuid.UUID | None = Field(
        default=None,
        description=(
            "Optional order item UUID proving purchase; verified server-side "
            "against delivered orders."
        ),
    )

    @field_validator("title")
    @classmethod
    def strip_optional_title(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @field_validator("body")
    @classmethod
    def strip_body(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 5:
            raise ValueError("Review body must contain at least 5 non-space chars.")
        return cleaned


class ReviewUpdateRequest(BaseModel):
    """Customer payload for editing their own review (status cannot be changed)."""

    model_config = ConfigDict(extra="forbid")

    rating: int | None = Field(default=None, ge=1, le=5)
    title: str | None = Field(default=None, max_length=160)
    body: str | None = Field(default=None, min_length=5, max_length=4000)

    @field_validator("title")
    @classmethod
    def strip_optional_title(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @field_validator("body")
    @classmethod
    def strip_optional_body(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if len(cleaned) < 5:
            raise ValueError("Review body must contain at least 5 non-space chars.")
        return cleaned


class ReviewModerateRequest(BaseModel):
    """Administrator/Manager moderation decision payload."""

    model_config = ConfigDict(extra="forbid")

    status: ReviewStatus = Field(
        description="Target moderation state (PUBLISHED, REJECTED, HIDDEN, PENDING)."
    )


class ReviewResponse(BaseModel):
    """Public/customer review view without exposing private user attributes."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    product_id: uuid.UUID
    user_id: uuid.UUID
    reviewer_name: str
    order_item_id: uuid.UUID | None
    rating: int
    title: str | None
    body: str
    status: ReviewStatus
    verified_purchase: bool
    created_at: datetime
    updated_at: datetime


class ReviewListResponse(BaseModel):
    """Paginated review list response."""

    items: list[ReviewResponse]
    total: int
    page: int
    page_size: int
    total_pages: int


class RatingDistribution(BaseModel):
    """Count and percentage breakdown across 1-5 star ratings."""

    five_star_count: int = 0
    four_star_count: int = 0
    three_star_count: int = 0
    two_star_count: int = 0
    one_star_count: int = 0
    five_star_percentage: Decimal = Decimal("0.00")
    four_star_percentage: Decimal = Decimal("0.00")
    three_star_percentage: Decimal = Decimal("0.00")
    two_star_percentage: Decimal = Decimal("0.00")
    one_star_percentage: Decimal = Decimal("0.00")


class RatingSummaryResponse(BaseModel):
    """Aggregated public rating summary strictly over PUBLISHED reviews."""

    product_id: uuid.UUID
    average_rating: Decimal = Decimal("0.00")
    total_reviews: int = 0
    distribution: RatingDistribution
