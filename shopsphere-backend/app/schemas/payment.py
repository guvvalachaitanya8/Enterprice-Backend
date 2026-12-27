"""Pydantic v2 schemas for Razorpay payment creation, verification, and history."""

import uuid
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field

from app.models.payment import PaymentGateway, PaymentRecordStatus
from app.schemas.refund import RefundResponse


class CreatePaymentOrderRequest(BaseModel):
    """Request to create a Razorpay gateway order for an existing ShopSphere order.

    ``extra="forbid"`` rejects client-supplied amounts, currencies, or user IDs.
    """

    model_config = ConfigDict(extra="forbid")

    order_id: uuid.UUID


class CreatePaymentOrderResponse(BaseModel):
    """Safe frontend checkout payload containing only public Razorpay key ID."""

    payment_id: uuid.UUID
    order_id: uuid.UUID
    gateway: PaymentGateway
    gateway_order_id: str
    razorpay_key_id: str
    amount: Decimal
    amount_paise: int
    currency: str
    status: PaymentRecordStatus


class VerifyPaymentRequest(BaseModel):
    """Frontend callback payload verified server-side via HMAC-SHA256."""

    model_config = ConfigDict(extra="forbid")

    razorpay_order_id: str = Field(min_length=4, max_length=64)
    razorpay_payment_id: str = Field(min_length=4, max_length=64)
    razorpay_signature: str = Field(min_length=16, max_length=128)


class PaymentResponse(BaseModel):
    """Serialized payment reconciliation record (never exposes secrets)."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    order_id: uuid.UUID
    user_id: uuid.UUID
    gateway: PaymentGateway
    gateway_order_id: str
    gateway_payment_id: str | None
    amount: Decimal
    currency: str
    status: PaymentRecordStatus
    idempotency_key: str
    failure_code: str | None
    failure_description: str | None
    created_at: datetime
    updated_at: datetime
    paid_at: datetime | None
    refunds: list[RefundResponse] = Field(default_factory=list)


class PaymentListResponse(BaseModel):
    """Paginated list of payment records."""

    items: list[PaymentResponse]
    total: int
    page: int
    page_size: int
    total_pages: int


class WebhookAckResponse(BaseModel):
    """Acknowledgement returned to Razorpay webhook delivery."""

    status: str
    event_id: str | None = None
    event_type: str | None = None
    duplicate: bool = False
