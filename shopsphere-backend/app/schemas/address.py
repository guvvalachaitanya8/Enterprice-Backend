"""Validated Pydantic schemas for shipping and billing address snapshots."""

import re

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

_INDIAN_COUNTRY_ALIASES = frozenset({"india", "in"})
_INDIAN_PIN_RE = re.compile(r"^[1-9][0-9]{5}$")
_INTL_POSTAL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 -]{1,10}[A-Za-z0-9]$")
_INDIAN_PHONE_RE = re.compile(r"^(?:\+91)?[6-9][0-9]{9}$")
_INTL_PHONE_RE = re.compile(r"^\+?[0-9]{7,15}$")
_PHONE_STRIP_RE = re.compile(r"[\s\-()]")


def _clean_text(value: str) -> str:
    return value.strip()


class AddressSnapshot(BaseModel):
    """Structured shipping or billing address frozen onto an order.

    ``extra="forbid"`` prevents storing unexpected fields such as payment card
    details or credentials inside order address snapshots.
    """

    model_config = ConfigDict(extra="forbid")

    full_name: str = Field(min_length=2, max_length=120)
    phone: str = Field(min_length=7, max_length=24)
    address_line_1: str = Field(min_length=3, max_length=200)
    address_line_2: str | None = Field(default=None, max_length=200)
    city: str = Field(min_length=2, max_length=100)
    state: str = Field(min_length=2, max_length=100)
    postal_code: str = Field(min_length=3, max_length=12)
    country: str = Field(min_length=2, max_length=80)

    @field_validator(
        "full_name",
        "address_line_1",
        "city",
        "state",
        "postal_code",
        "country",
    )
    @classmethod
    def strip_required_text(cls, value: str) -> str:
        cleaned = _clean_text(value)
        if not cleaned:
            raise ValueError("Field cannot be blank.")
        return cleaned

    @field_validator("address_line_2")
    @classmethod
    def normalize_optional_line(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = _clean_text(value)
        return cleaned or None

    @field_validator("phone")
    @classmethod
    def normalize_phone(cls, value: str) -> str:
        cleaned = _PHONE_STRIP_RE.sub("", value.strip())
        if not cleaned:
            raise ValueError("Phone number cannot be blank.")
        return cleaned

    @model_validator(mode="after")
    def validate_country_specific_fields(self) -> "AddressSnapshot":
        is_india = self.country.lower() in _INDIAN_COUNTRY_ALIASES

        if is_india:
            if not _INDIAN_PIN_RE.match(self.postal_code):
                raise ValueError("Indian postal code must be a valid 6-digit PIN code.")
            if not _INDIAN_PHONE_RE.match(self.phone):
                raise ValueError(
                    "Indian phone number must be 10 digits (optionally prefixed +91)."
                )
        else:
            if not _INTL_POSTAL_RE.match(self.postal_code):
                raise ValueError("Postal code must be 3 to 12 alphanumeric characters.")
            if not _INTL_PHONE_RE.match(self.phone):
                raise ValueError(
                    "Phone number must contain 7 to 15 digits (optional leading +)."
                )
        return self
