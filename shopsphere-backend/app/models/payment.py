"""Payment ORM model storing Razorpay transaction metadata and snapshots."""

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from typing import TYPE_CHECKING

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Numeric,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.types import Uuid

from app.db.base import Base

if TYPE_CHECKING:
    from app.models.order import Order
    from app.models.refund import Refund
    from app.models.user import User


def _utcnow() -> datetime:
    """Return the current timezone-aware UTC timestamp."""
    return datetime.now(UTC)


class PaymentGateway(StrEnum):
    """Supported payment gateways."""

    RAZORPAY = "RAZORPAY"


class PaymentRecordStatus(StrEnum):
    """Lifecycle states for a gateway payment attempt."""

    CREATED = "CREATED"
    PENDING = "PENDING"
    AUTHORIZED = "AUTHORIZED"
    CAPTURED = "CAPTURED"
    FAILED = "FAILED"
    REFUNDED = "REFUNDED"
    PARTIALLY_REFUNDED = "PARTIALLY_REFUNDED"


class Payment(Base):
    """Stores gateway reconciliation metadata without sensitive credentials."""

    __tablename__ = "payments"
    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "idempotency_key",
            name="uq_payments_user_idempotency_key",
        ),
        CheckConstraint("amount > 0", name="positive_amount"),
        Index("ix_payments_order_created", "order_id", "created_at"),
        Index("ix_payments_user_created", "user_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    order_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("orders.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    gateway: Mapped[PaymentGateway] = mapped_column(
        Enum(
            PaymentGateway,
            name="payment_gateway",
            native_enum=False,
            create_constraint=True,
            length=32,
        ),
        nullable=False,
        default=PaymentGateway.RAZORPAY,
        server_default=PaymentGateway.RAZORPAY.value,
    )
    gateway_order_id: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        unique=True,
        index=True,
    )
    gateway_payment_id: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
        unique=True,
        index=True,
    )
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    currency: Mapped[str] = mapped_column(
        String(3),
        nullable=False,
        default="INR",
        server_default="INR",
    )
    status: Mapped[PaymentRecordStatus] = mapped_column(
        Enum(
            PaymentRecordStatus,
            name="payment_record_status",
            native_enum=False,
            create_constraint=True,
            length=32,
        ),
        nullable=False,
        default=PaymentRecordStatus.CREATED,
        server_default=PaymentRecordStatus.CREATED.value,
        index=True,
    )
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    failure_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    failure_description: Mapped[str | None] = mapped_column(String(255), nullable=True)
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
    paid_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    order: Mapped["Order"] = relationship()
    user: Mapped["User"] = relationship()
    refunds: Mapped[list["Refund"]] = relationship(
        back_populates="payment",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="Refund.created_at, Refund.id",
    )
