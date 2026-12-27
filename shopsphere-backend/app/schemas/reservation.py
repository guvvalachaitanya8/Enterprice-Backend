"""Pydantic v2 schemas for stock reservation requests and responses."""

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models.inventory_reservation import ReservationStatus


class ReserveStockRequest(BaseModel):
    """Payload to reserve sellable stock with idempotency protection."""

    model_config = ConfigDict(extra="forbid")

    quantity: int = Field(gt=0)
    idempotency_key: str = Field(min_length=4, max_length=128)
    expires_in_minutes: int | None = Field(default=None, ge=1, le=1440)

    @field_validator("idempotency_key")
    @classmethod
    def clean_idempotency_key(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 4:
            raise ValueError("idempotency_key must contain at least 4 characters.")
        if any(ch.isspace() for ch in cleaned):
            raise ValueError("idempotency_key must not contain whitespace.")
        return cleaned


class ReservationResponse(BaseModel):
    """Serialized stock reservation record."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    inventory_id: uuid.UUID
    user_id: uuid.UUID
    quantity: int
    status: ReservationStatus
    idempotency_key: str
    expires_at: datetime
    created_at: datetime
    updated_at: datetime


class ReservationListResponse(BaseModel):
    """Paginated list of reservations belonging to the current user."""

    items: list[ReservationResponse]
    total: int
    page: int
    page_size: int
    total_pages: int
