"""ProductReview ORM model supporting verified purchases and moderation."""

import enum
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.types import Uuid

from app.db.base import Base

if TYPE_CHECKING:
    from app.models.order_item import OrderItem
    from app.models.product import Product
    from app.models.user import User


def _utcnow() -> datetime:
    """Return the current timezone-aware UTC timestamp."""
    return datetime.now(UTC)


class ReviewStatus(enum.StrEnum):
    """Moderation lifecycle states for a customer product review."""

    PENDING = "PENDING"
    PUBLISHED = "PUBLISHED"
    REJECTED = "REJECTED"
    HIDDEN = "HIDDEN"


class ProductReview(Base):
    """Customer review linked to a product and optionally an exact order item.

    Uniqueness policy: one review per customer per product.
    ``verified_purchase`` is always derived server-side from delivered orders.
    """

    __tablename__ = "product_reviews"
    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "product_id",
            name="uq_product_reviews_user_product",
        ),
        CheckConstraint(
            "rating >= 1 AND rating <= 5",
            name="valid_rating_range",
        ),
        Index(
            "ix_product_reviews_product_status_created",
            "product_id",
            "status",
            "created_at",
        ),
        Index(
            "ix_product_reviews_product_status_rating",
            "product_id",
            "status",
            "rating",
        ),
        Index("ix_product_reviews_user_created", "user_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    product_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("products.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    order_item_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("order_items.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    rating: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str | None] = mapped_column(String(160), nullable=True)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[ReviewStatus] = mapped_column(
        Enum(
            ReviewStatus,
            name="review_status_enum",
            native_enum=False,
            create_constraint=True,
            length=32,
        ),
        nullable=False,
        default=ReviewStatus.PENDING,
        server_default=text("'PENDING'"),
        index=True,
    )
    verified_purchase: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        onupdate=_utcnow,
        server_default=func.now(),
    )

    product: Mapped["Product"] = relationship()
    user: Mapped["User"] = relationship()
    order_item: Mapped["OrderItem | None"] = relationship()
