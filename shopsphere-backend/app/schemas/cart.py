"""Pydantic v2 schemas for Shopping Cart, line items, and checkout validation."""

import uuid
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field

from app.models.cart import CartStatus


class CartItemAddRequest(BaseModel):
    """Payload to add a product to the authenticated user's active cart.

    ``extra="forbid"`` rejects client-supplied ownership or pricing fields
    (such as ``user_id`` or ``unit_price``).
    """

    model_config = ConfigDict(extra="forbid")

    product_id: uuid.UUID
    quantity: int = Field(gt=0)


class CartItemUpdateRequest(BaseModel):
    """Payload to set an exact quantity for an existing cart item."""

    model_config = ConfigDict(extra="forbid")

    quantity: int = Field(gt=0)


class CartProductSummary(BaseModel):
    """Product snapshot details displayed inside a cart line item."""

    id: uuid.UUID
    name: str
    slug: str
    sku: str
    currency: str
    current_price: Decimal
    is_active: bool
    primary_image_url: str | None = None


class CartItemResponse(BaseModel):
    """Serialized cart line item with Decimal line total."""

    id: uuid.UUID
    product_id: uuid.UUID
    quantity: int
    unit_price: Decimal
    line_total: Decimal
    product: CartProductSummary
    created_at: datetime
    updated_at: datetime


class CartResponse(BaseModel):
    """Full shopping cart response with Decimal subtotal and item count."""

    id: uuid.UUID
    status: CartStatus
    currency: str
    total_item_count: int
    subtotal: Decimal
    items: list[CartItemResponse]
    created_at: datetime
    updated_at: datetime


class CartItemValidationResult(BaseModel):
    """Advisory validation result for a single cart item."""

    item_id: uuid.UUID
    product_id: uuid.UUID
    product_name: str
    is_valid: bool
    quantity: int
    sellable_stock: int
    snapshot_unit_price: Decimal
    current_unit_price: Decimal | None
    price_changed: bool
    issues: list[str]


class CartValidationResponse(BaseModel):
    """Advisory pre-checkout validation report for the active cart."""

    cart_id: uuid.UUID
    cart_status: CartStatus
    is_valid: bool
    is_advisory: bool = True
    currency: str
    subtotal: Decimal
    total_item_count: int
    issues: list[str] = Field(default_factory=list)
    items: list[CartItemValidationResult]
