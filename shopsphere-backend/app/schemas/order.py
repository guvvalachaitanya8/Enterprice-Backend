"""Pydantic v2 schemas for orders, items, history, cancellation, and admin updates."""

import uuid
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models.order import OrderStatus, PaymentStatus
from app.schemas.address import AddressSnapshot


class OrderItemResponse(BaseModel):
    """Serialized immutable order item snapshot."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    product_id: uuid.UUID | None
    product_name_snapshot: str
    sku_snapshot: str
    unit_price: Decimal
    quantity: int
    line_total: Decimal
    created_at: datetime


class OrderStatusHistoryResponse(BaseModel):
    """Serialized append-only order status transition entry."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    previous_status: OrderStatus | None
    new_status: OrderStatus
    changed_by: uuid.UUID | None
    reason: str | None
    created_at: datetime


class OrderResponse(BaseModel):
    """Full order representation returned by checkout and order endpoints."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    order_number: str
    user_id: uuid.UUID
    status: OrderStatus
    payment_status: PaymentStatus
    currency: str
    subtotal: Decimal
    discount_amount: Decimal
    tax_amount: Decimal
    shipping_amount: Decimal
    total_amount: Decimal
    shipping_address: AddressSnapshot
    billing_address: AddressSnapshot | None
    customer_note: str | None
    idempotency_key: str
    created_at: datetime
    updated_at: datetime
    confirmed_at: datetime | None
    cancelled_at: datetime | None
    items: list[OrderItemResponse]
    status_history: list[OrderStatusHistoryResponse]


class OrderSummaryResponse(BaseModel):
    """Compact order listing entry used in paginated responses."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    order_number: str
    user_id: uuid.UUID
    status: OrderStatus
    payment_status: PaymentStatus
    currency: str
    total_amount: Decimal
    item_count: int
    created_at: datetime
    updated_at: datetime


class OrderListResponse(BaseModel):
    """Paginated list of order summaries."""

    items: list[OrderSummaryResponse]
    total: int
    page: int
    page_size: int
    total_pages: int


class OrderCancelRequest(BaseModel):
    """Optional cancellation reason supplied by the customer."""

    model_config = ConfigDict(extra="forbid")

    reason: str | None = Field(default=None, max_length=255)

    @field_validator("reason")
    @classmethod
    def normalize_reason(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None


class AdminOrderStatusUpdateRequest(BaseModel):
    """Payload for ADMIN/MANAGER status transitions.

    ``extra="forbid"`` ensures neither managers nor callers can mutate
    ``payment_status`` or financial fields through this endpoint.
    """

    model_config = ConfigDict(extra="forbid")

    status: OrderStatus
    reason: str | None = Field(default=None, max_length=255)

    @field_validator("reason")
    @classmethod
    def normalize_reason(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None
