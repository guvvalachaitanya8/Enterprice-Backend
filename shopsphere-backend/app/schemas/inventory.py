"""Pydantic v2 schemas for Inventory management and movement history."""

import uuid
from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models.inventory_movement import MovementType


class StockAdjustmentAction(StrEnum):
    """Supported manual inventory adjustment actions."""

    ADD = "ADD"
    REMOVE = "REMOVE"
    SET = "SET"


class InventoryInitializeRequest(BaseModel):
    """Payload to initialize the single inventory record for a product."""

    model_config = ConfigDict(extra="forbid")

    quantity_available: int = Field(default=0, ge=0)
    reorder_level: int = Field(default=5, ge=0)
    reason: str = Field(
        default="Initial inventory setup",
        min_length=3,
        max_length=500,
    )

    @field_validator("reason")
    @classmethod
    def clean_reason(cls, value: str) -> str:
        cleaned = " ".join(value.split())
        if len(cleaned) < 3:
            raise ValueError("Reason must contain at least 3 characters.")
        return cleaned


class InventoryAdjustRequest(BaseModel):
    """Payload for ADMIN/MANAGER manual inventory adjustment."""

    model_config = ConfigDict(extra="forbid")

    action: StockAdjustmentAction
    quantity: int = Field(ge=0)
    reason: str = Field(min_length=3, max_length=500)

    @field_validator("reason")
    @classmethod
    def clean_reason(cls, value: str) -> str:
        cleaned = " ".join(value.split())
        if len(cleaned) < 3:
            raise ValueError("Reason must contain at least 3 characters.")
        return cleaned


class InventoryMovementResponse(BaseModel):
    """Auditable inventory movement record."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    inventory_id: uuid.UUID
    movement_type: MovementType
    quantity: int
    reference_id: uuid.UUID | None
    reason: str
    created_by: uuid.UUID
    created_at: datetime


class InventoryResponse(BaseModel):
    """Inventory state including computed ``sellable_stock``."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    product_id: uuid.UUID
    quantity_available: int
    quantity_reserved: int
    sellable_stock: int
    reorder_level: int
    created_at: datetime
    updated_at: datetime


class LowStockListResponse(BaseModel):
    """Paginated low-stock inventory listing."""

    items: list[InventoryResponse]
    total: int
    page: int
    page_size: int
    total_pages: int
