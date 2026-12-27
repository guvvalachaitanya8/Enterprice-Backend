"""Pydantic v2 schemas for Product management, sorting, and pagination."""

import re
import uuid
from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.slugs import is_valid_slug
from app.schemas.product_image import ProductImageResponse

_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
_SKU_RE = re.compile(r"^[A-Z0-9][A-Z0-9._-]{1,63}$")


class ProductSortBy(StrEnum):
    """Allowlisted product sort columns."""

    PRICE = "price"
    NAME = "name"
    CREATED_AT = "created_at"


class SortOrder(StrEnum):
    """Sort direction."""

    ASC = "asc"
    DESC = "desc"


def _normalize_slug(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip().lower()
    if not cleaned:
        return None
    if not is_valid_slug(cleaned):
        raise ValueError(
            "Slug must contain only lowercase letters, numbers, and single hyphens."
        )
    return cleaned


def _normalize_sku(value: str) -> str:
    cleaned = value.strip().upper()
    if not _SKU_RE.fullmatch(cleaned):
        raise ValueError(
            "SKU must be 2-64 characters using A-Z, 0-9, '.', '_', or '-'."
        )
    return cleaned


def _normalize_currency(value: str) -> str:
    cleaned = value.strip().upper()
    if not _CURRENCY_RE.fullmatch(cleaned):
        raise ValueError("Currency must be a 3-letter ISO-4217 code (e.g. INR).")
    return cleaned


class ProductCreateRequest(BaseModel):
    """Payload to create a catalogue product using exact Decimal pricing."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=2, max_length=200)
    slug: str | None = Field(default=None, max_length=220)
    description: str = Field(min_length=1, max_length=10000)
    short_description: str = Field(min_length=1, max_length=500)
    sku: str = Field(min_length=2, max_length=64)
    category_id: uuid.UUID
    price: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    compare_at_price: Decimal | None = Field(
        default=None,
        gt=0,
        max_digits=12,
        decimal_places=2,
    )
    currency: str = Field(default="INR", min_length=3, max_length=3)
    brand: str | None = Field(default=None, max_length=120)
    is_active: bool = True
    is_featured: bool = False

    @field_validator("name", "short_description")
    @classmethod
    def clean_single_line(cls, value: str) -> str:
        cleaned = " ".join(value.split())
        if not cleaned:
            raise ValueError("Field must not be blank.")
        return cleaned

    @field_validator("description")
    @classmethod
    def clean_description(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Description must not be blank.")
        return cleaned

    @field_validator("slug")
    @classmethod
    def validate_slug(cls, value: str | None) -> str | None:
        return _normalize_slug(value)

    @field_validator("sku")
    @classmethod
    def validate_sku(cls, value: str) -> str:
        return _normalize_sku(value)

    @field_validator("currency")
    @classmethod
    def validate_currency(cls, value: str) -> str:
        return _normalize_currency(value)

    @field_validator("brand")
    @classmethod
    def clean_brand(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = " ".join(value.split())
        return cleaned or None

    @model_validator(mode="after")
    def validate_compare_at_price(self) -> "ProductCreateRequest":
        if self.compare_at_price is not None and self.compare_at_price < self.price:
            raise ValueError("compare_at_price must be greater than or equal to price.")
        return self


class ProductUpdateRequest(BaseModel):
    """Partial update payload for an existing product."""

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=2, max_length=200)
    slug: str | None = Field(default=None, max_length=220)
    description: str | None = Field(default=None, min_length=1, max_length=10000)
    short_description: str | None = Field(default=None, min_length=1, max_length=500)
    sku: str | None = Field(default=None, min_length=2, max_length=64)
    category_id: uuid.UUID | None = None
    price: Decimal | None = Field(default=None, gt=0, max_digits=12, decimal_places=2)
    compare_at_price: Decimal | None = Field(
        default=None,
        gt=0,
        max_digits=12,
        decimal_places=2,
    )
    currency: str | None = Field(default=None, min_length=3, max_length=3)
    brand: str | None = Field(default=None, max_length=120)
    is_active: bool | None = None
    is_featured: bool | None = None

    @field_validator("name", "short_description")
    @classmethod
    def clean_single_line(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = " ".join(value.split())
        if not cleaned:
            raise ValueError("Field must not be blank.")
        return cleaned

    @field_validator("description")
    @classmethod
    def clean_description(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Description must not be blank.")
        return cleaned

    @field_validator("slug")
    @classmethod
    def validate_slug(cls, value: str | None) -> str | None:
        return _normalize_slug(value)

    @field_validator("sku")
    @classmethod
    def validate_sku(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _normalize_sku(value)

    @field_validator("currency")
    @classmethod
    def validate_currency(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _normalize_currency(value)

    @field_validator("brand")
    @classmethod
    def clean_brand(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = " ".join(value.split())
        return cleaned or None


class ProductStatusUpdateRequest(BaseModel):
    """Payload to activate or deactivate a product."""

    model_config = ConfigDict(extra="forbid")

    is_active: bool


class ProductResponse(BaseModel):
    """Serialized product record including ordered product images."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    slug: str
    description: str
    short_description: str
    sku: str
    category_id: uuid.UUID
    price: Decimal
    compare_at_price: Decimal | None
    currency: str
    brand: str | None
    is_active: bool
    is_featured: bool
    images: list[ProductImageResponse] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime


class ProductListResponse(BaseModel):
    """Paginated product search/filter response."""

    items: list[ProductResponse]
    total: int
    page: int
    page_size: int
    total_pages: int
