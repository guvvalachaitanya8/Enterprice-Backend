"""Pydantic v2 schemas for ProductImage URL records."""

import uuid
from datetime import datetime
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, field_validator

_ALLOWED_IMAGE_SCHEMES = {"http", "https"}


def _validate_image_url(value: str) -> str:
    cleaned = value.strip()
    if not cleaned or len(cleaned) > 2048:
        raise ValueError("Image URL must be between 1 and 2048 characters.")
    if any(ch.isspace() for ch in cleaned):
        raise ValueError("Image URL must not contain whitespace.")

    parsed = urlparse(cleaned)
    if parsed.scheme.lower() not in _ALLOWED_IMAGE_SCHEMES:
        raise ValueError("Image URL must use http or https scheme.")
    if not parsed.netloc:
        raise ValueError("Image URL must include a valid host.")
    return cleaned


class ProductImageCreateRequest(BaseModel):
    """Payload to attach a product image URL."""

    model_config = ConfigDict(extra="forbid")

    image_url: str = Field(min_length=1, max_length=2048)
    alt_text: str | None = Field(default=None, max_length=255)
    display_order: int = Field(default=0, ge=0)
    is_primary: bool = False

    @field_validator("image_url")
    @classmethod
    def validate_url(cls, value: str) -> str:
        return _validate_image_url(value)

    @field_validator("alt_text")
    @classmethod
    def clean_alt_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = " ".join(value.split())
        return cleaned or None


class ProductImageUpdateRequest(BaseModel):
    """Partial update payload for an existing product image."""

    model_config = ConfigDict(extra="forbid")

    image_url: str | None = Field(default=None, min_length=1, max_length=2048)
    alt_text: str | None = Field(default=None, max_length=255)
    display_order: int | None = Field(default=None, ge=0)
    is_primary: bool | None = None

    @field_validator("image_url")
    @classmethod
    def validate_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _validate_image_url(value)

    @field_validator("alt_text")
    @classmethod
    def clean_alt_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = " ".join(value.split())
        return cleaned or None


class ProductImageResponse(BaseModel):
    """Serialized product image record."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    product_id: uuid.UUID
    image_url: str
    alt_text: str | None
    display_order: int
    is_primary: bool
    created_at: datetime
