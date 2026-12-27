"""Pydantic request and response schemas for authentication endpoints."""

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from app.core.security import normalize_email


class RegisterRequest(BaseModel):
    """Customer registration payload.

    ``extra="forbid"`` rejects unexpected fields (such as ``role``) so clients
    cannot attempt privilege escalation during signup.
    """

    model_config = ConfigDict(extra="forbid")

    full_name: str = Field(min_length=2, max_length=120)
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)

    @field_validator("full_name")
    @classmethod
    def validate_full_name(cls, value: str) -> str:
        """Trim surrounding whitespace and reject blank names."""
        cleaned = " ".join(value.split())
        if len(cleaned) < 2:
            raise ValueError("Full name must contain at least 2 characters.")
        return cleaned

    @field_validator("email")
    @classmethod
    def validate_and_normalize_email(cls, value: EmailStr) -> str:
        """Normalize validated emails to lowercase for consistent uniqueness."""
        return normalize_email(str(value))

    @field_validator("password")
    @classmethod
    def validate_password_strength(cls, value: str) -> str:
        """Enforce baseline password complexity for new customer accounts."""
        has_upper = any(ch.isupper() for ch in value)
        has_lower = any(ch.islower() for ch in value)
        has_digit = any(ch.isdigit() for ch in value)
        has_special = any(not ch.isalnum() and not ch.isspace() for ch in value)
        if not (has_upper and has_lower and has_digit and has_special):
            raise ValueError(
                "Password must include uppercase, lowercase, digit, and special "
                "characters."
            )
        return value


class LoginRequest(BaseModel):
    """Email and password authentication payload."""

    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    password: str = Field(min_length=1, max_length=128)

    @field_validator("email")
    @classmethod
    def validate_and_normalize_email(cls, value: EmailStr) -> str:
        """Normalize validated emails to lowercase before lookup."""
        return normalize_email(str(value))


class RefreshTokenRequest(BaseModel):
    """Payload containing the refresh token to rotate."""

    model_config = ConfigDict(extra="forbid")

    refresh_token: str = Field(min_length=1, max_length=2048)


class LogoutRequest(BaseModel):
    """Payload containing the refresh token to revoke."""

    model_config = ConfigDict(extra="forbid")

    refresh_token: str = Field(min_length=1, max_length=2048)


class TokenPairResponse(BaseModel):
    """Access and refresh JWT pair issued on login or rotation."""

    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int


class MessageResponse(BaseModel):
    """Generic status message response."""

    message: str
