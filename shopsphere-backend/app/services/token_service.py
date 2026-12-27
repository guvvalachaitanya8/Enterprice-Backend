"""JWT access and refresh token creation and validation service."""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum

import jwt
from jwt import ExpiredSignatureError
from jwt import InvalidTokenError as PyJWTInvalidTokenError

from app.core.config import Settings, get_settings


class TokenType(StrEnum):
    """Supported JWT token types preventing cross-use confusion."""

    ACCESS = "access"
    REFRESH = "refresh"


class TokenError(Exception):
    """Base error raised for JWT creation or validation failures."""


class TokenConfigurationError(TokenError):
    """Raised when JWT signing settings are missing or invalid."""


class InvalidTokenError(TokenError):
    """Raised when a token is malformed, unsigned, tampered, or wrong type."""


class TokenExpiredError(TokenError):
    """Raised when a token's ``exp`` claim is in the past."""


@dataclass(frozen=True, slots=True)
class TokenPayload:
    """Validated claims extracted from a ShopSphere JWT."""

    sub: uuid.UUID
    token_type: TokenType
    jti: str
    iat: datetime
    exp: datetime


@dataclass(frozen=True, slots=True)
class IssuedToken:
    """Signed JWT string paired with its structured claims."""

    token: str
    payload: TokenPayload


class TokenService:
    """Encapsulates JWT issuance, signature verification, and claim checks."""

    def __init__(self, settings: Settings | None = None) -> None:
        self._settings = settings or get_settings()

    def _require_secret_key(self) -> str:
        """Extract the signing key strictly from validated settings."""
        if self._settings.jwt_secret_key is None:
            raise TokenConfigurationError(
                "JWT_SECRET_KEY is not configured. Set it in .env before issuing "
                "or verifying tokens."
            )
        return self._settings.jwt_secret_key.get_secret_value()

    def _issue_token(
        self,
        *,
        user_id: uuid.UUID,
        token_type: TokenType,
        expires_delta: timedelta,
    ) -> IssuedToken:
        secret = self._require_secret_key()
        now = datetime.now(UTC).replace(microsecond=0)
        expires_at = now + expires_delta
        jti = uuid.uuid4().hex

        claims = {
            "sub": str(user_id),
            "type": token_type.value,
            "iat": now,
            "exp": expires_at,
            "jti": jti,
        }
        encoded = jwt.encode(claims, secret, algorithm=self._settings.jwt_algorithm)
        payload = TokenPayload(
            sub=user_id,
            token_type=token_type,
            jti=jti,
            iat=now,
            exp=expires_at,
        )
        return IssuedToken(token=encoded, payload=payload)

    def create_access_token(self, user_id: uuid.UUID) -> IssuedToken:
        """Issue a short-lived JWT access token."""
        return self._issue_token(
            user_id=user_id,
            token_type=TokenType.ACCESS,
            expires_delta=timedelta(minutes=self._settings.access_token_expire_minutes),
        )

    def create_refresh_token(self, user_id: uuid.UUID) -> IssuedToken:
        """Issue a longer-lived JWT refresh token tracked by its ``jti``."""
        return self._issue_token(
            user_id=user_id,
            token_type=TokenType.REFRESH,
            expires_delta=timedelta(days=self._settings.refresh_token_expire_days),
        )

    @property
    def access_token_expires_in_seconds(self) -> int:
        """Return configured access token lifetime in seconds."""
        return self._settings.access_token_expire_minutes * 60

    def decode_token(self, token: str, *, expected_type: TokenType) -> TokenPayload:
        """Verify signature, expiration, required claims, and token type."""
        secret = self._require_secret_key()
        try:
            decoded = jwt.decode(
                token,
                secret,
                algorithms=[self._settings.jwt_algorithm],
                options={"require": ["sub", "type", "iat", "exp", "jti"]},
            )
        except ExpiredSignatureError as exc:
            raise TokenExpiredError("Token has expired.") from exc
        except PyJWTInvalidTokenError as exc:
            raise InvalidTokenError("Token is invalid.") from exc

        raw_type = decoded.get("type")
        if raw_type != expected_type.value:
            raise InvalidTokenError("Invalid token type.")

        raw_sub = decoded.get("sub")
        raw_jti = decoded.get("jti")
        raw_iat = decoded.get("iat")
        raw_exp = decoded.get("exp")

        if (
            not isinstance(raw_sub, str)
            or not isinstance(raw_jti, str)
            or not raw_jti.strip()
        ):
            raise InvalidTokenError("Invalid token claims.")

        try:
            subject_id = uuid.UUID(raw_sub)
            issued_at = datetime.fromtimestamp(int(raw_iat), tz=UTC)
            expires_at = datetime.fromtimestamp(int(raw_exp), tz=UTC)
        except (ValueError, TypeError, OverflowError) as exc:
            raise InvalidTokenError("Invalid token claims.") from exc

        return TokenPayload(
            sub=subject_id,
            token_type=expected_type,
            jti=raw_jti,
            iat=issued_at,
            exp=expires_at,
        )
