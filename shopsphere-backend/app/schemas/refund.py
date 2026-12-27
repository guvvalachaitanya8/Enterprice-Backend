"""Pydantic v2 schemas for full and partial payment refunds."""

import uuid
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models.refund import RefundStatus


class CreateRefundRequest(BaseModel):
    """ADMIN/MANAGER request to refund a captured payment (partial or full)."""

    model_config = ConfigDict(extra="forbid")

    amount: Decimal | None = Field(
        default=None,
        gt=Decimal("0.00"),
        decimal_places=2,
        description="Omit to refund the full remaining refundable amount.",
    )
    reason: str = Field(min_length=3, max_length=255)

    @field_validator("reason")
    @classmethod
    def clean_reason(cls, value: str) -> str:
        cleaned = " ".join(value.split())
        if len(cleaned) < 3:
            raise ValueError("Reason must contain at least 3 characters.")
        return cleaned


class RefundResponse(BaseModel):
    """Serialized refund audit record."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    payment_id: uuid.UUID
    requested_by: uuid.UUID | None
    gateway_refund_id: str | None
    amount: Decimal
    status: RefundStatus
    reason: str
    idempotency_key: str
    created_at: datetime
    updated_at: datetime
    processed_at: datetime | None
