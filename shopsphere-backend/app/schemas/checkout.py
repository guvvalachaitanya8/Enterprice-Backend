"""Pydantic v2 request schema for checkout."""

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.address import AddressSnapshot


class CheckoutRequest(BaseModel):
    """Customer checkout payload.

    ``extra="forbid"`` rejects client-supplied pricing, user IDs, or status fields.
    """

    model_config = ConfigDict(extra="forbid")

    shipping_address: AddressSnapshot
    billing_address: AddressSnapshot | None = None
    customer_note: str | None = Field(default=None, max_length=500)

    @field_validator("customer_note")
    @classmethod
    def normalize_note(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None
