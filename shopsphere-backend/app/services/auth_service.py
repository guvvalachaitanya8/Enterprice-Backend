"""Authentication workflow service handling registration, login, and token lifecycle."""

import logging
import uuid
from datetime import UTC, datetime

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import (
    hash_password,
    needs_password_rehash,
    normalize_email,
    verify_dummy_password,
    verify_password,
)
from app.models.user import User, UserRole
from app.repositories.token_repository import TokenRepository
from app.repositories.user_repository import UserRepository
from app.schemas.auth import (
    LoginRequest,
    RegisterRequest,
    TokenPairResponse,
)
from app.services.token_service import (
    TokenError,
    TokenService,
    TokenType,
)

logger = logging.getLogger(__name__)

_GENERIC_AUTH_ERROR = "Invalid email or password."
_GENERIC_REFRESH_ERROR = "Invalid or expired refresh token."


class AuthError(Exception):
    """Base domain error for authentication workflows."""


class EmailAlreadyExistsError(AuthError):
    """Raised when registering with an email that is already in use."""


class InvalidCredentialsError(AuthError):
    """Raised when login credentials are invalid or the account is inactive."""


class InvalidRefreshTokenError(AuthError):
    """Raised when a refresh token is invalid, expired, revoked, or reused."""


def _ensure_utc(value: datetime) -> datetime:
    """Attach UTC tzinfo when backends (such as SQLite) return naive datetimes."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


class AuthService:
    """Coordinates user registration, Argon2 login, rotation, and revocation."""

    def __init__(self, session: AsyncSession, token_service: TokenService) -> None:
        self._session = session
        self._tokens = token_service
        self._user_repo = UserRepository(session)
        self._token_repo = TokenRepository(session)

    async def _issue_token_pair(
        self,
        *,
        user_id: uuid.UUID,
        token_family_id: uuid.UUID,
    ) -> tuple[TokenPairResponse, str]:
        """Issue an access/refresh JWT pair and stage the refresh record in DB."""
        access = self._tokens.create_access_token(user_id)
        refresh = self._tokens.create_refresh_token(user_id)

        await self._token_repo.create(
            user_id=user_id,
            jti=refresh.payload.jti,
            token_family_id=token_family_id,
            expires_at=refresh.payload.exp,
        )

        pair = TokenPairResponse(
            access_token=access.token,
            refresh_token=refresh.token,
            token_type="bearer",
            expires_in=self._tokens.access_token_expires_in_seconds,
        )
        return pair, refresh.payload.jti

    async def register_customer(self, payload: RegisterRequest) -> User:
        """Register a new customer with default ``CUSTOMER`` role."""
        email = normalize_email(str(payload.email))
        existing = await self._user_repo.get_by_email(email)
        if existing is not None:
            raise EmailAlreadyExistsError("An account with this email already exists.")

        password_hash = hash_password(payload.password)
        try:
            user = await self._user_repo.create(
                full_name=payload.full_name,
                email=email,
                hashed_password=password_hash,
                # Role is always server-assigned during public registration.
                role=UserRole.CUSTOMER,
            )
            await self._session.commit()
        except IntegrityError as exc:
            await self._session.rollback()
            raise EmailAlreadyExistsError(
                "An account with this email already exists."
            ) from exc

        logger.info(
            "Customer account registered.",
            extra={
                "event": "auth.register.succeeded",
                "meta": {"user_id": str(user.id), "role": user.role.value},
            },
        )
        return user

    async def authenticate_and_issue_tokens(
        self,
        payload: LoginRequest,
    ) -> TokenPairResponse:
        """Verify credentials via Argon2 and issue a new token family pair."""
        email = normalize_email(str(payload.email))
        user = await self._user_repo.get_by_email(email)

        if user is None:
            # Perform dummy Argon2 verification to equalize response timing.
            verify_dummy_password(payload.password)
            logger.warning(
                "Login rejected: unknown account.",
                extra={"event": "auth.login.failed"},
            )
            raise InvalidCredentialsError(_GENERIC_AUTH_ERROR)

        if not verify_password(payload.password, user.hashed_password):
            logger.warning(
                "Login rejected: invalid credentials.",
                extra={
                    "event": "auth.login.failed",
                    "meta": {"user_id": str(user.id)},
                },
            )
            raise InvalidCredentialsError(_GENERIC_AUTH_ERROR)

        if not user.is_active:
            # Return the same generic message to avoid confirming account status.
            logger.warning(
                "Login rejected: inactive account.",
                extra={
                    "event": "auth.login.failed",
                    "meta": {"user_id": str(user.id)},
                },
            )
            raise InvalidCredentialsError(_GENERIC_AUTH_ERROR)

        if needs_password_rehash(user.hashed_password):
            await self._user_repo.update_password_hash(
                user,
                hash_password(payload.password),
            )

        family_id = uuid.uuid4()
        pair, _ = await self._issue_token_pair(
            user_id=user.id,
            token_family_id=family_id,
        )
        await self._session.commit()
        logger.info(
            "Login succeeded.",
            extra={
                "event": "auth.login.succeeded",
                "meta": {"user_id": str(user.id), "family_id": str(family_id)},
            },
        )
        return pair

    async def refresh_tokens(self, raw_refresh_token: str) -> TokenPairResponse:
        """Rotate a valid refresh token and detect replay reuse atomically."""
        try:
            token_payload = self._tokens.decode_token(
                raw_refresh_token,
                expected_type=TokenType.REFRESH,
            )
        except TokenError as exc:
            raise InvalidRefreshTokenError(_GENERIC_REFRESH_ERROR) from exc

        now = datetime.now(UTC)

        # Acquire a row-level lock on PostgreSQL so concurrent refresh requests
        # using the same token serialize cleanly.
        record = await self._token_repo.get_by_jti_for_update(token_payload.jti)
        if record is None or record.user_id != token_payload.sub:
            raise InvalidRefreshTokenError(_GENERIC_REFRESH_ERROR)

        if record.revoked_at is not None:
            # If this token was already rotated, reuse signals potential theft;
            # revoke the entire token family and COMMIT before raising.
            if record.replaced_by_jti is not None:
                revoked_count = await self._token_repo.revoke_family(
                    record.token_family_id,
                    revoked_at=now,
                )
                await self._session.commit()
                logger.warning(
                    "Refresh token reuse detected for family=%s; revoked %d token(s).",
                    record.token_family_id,
                    revoked_count,
                    extra={
                        "event": "auth.refresh.reuse_detected",
                        "meta": {
                            "user_id": str(record.user_id),
                            "family_id": str(record.token_family_id),
                            "revoked_count": revoked_count,
                        },
                    },
                )
            raise InvalidRefreshTokenError(_GENERIC_REFRESH_ERROR)

        if _ensure_utc(record.expires_at) <= now:
            await self._token_repo.revoke_token(record, revoked_at=now)
            await self._session.commit()
            raise InvalidRefreshTokenError(_GENERIC_REFRESH_ERROR)

        user = await self._user_repo.get_by_id(token_payload.sub)
        if user is None or not user.is_active:
            await self._token_repo.revoke_family(
                record.token_family_id,
                revoked_at=now,
            )
            await self._session.commit()
            raise InvalidRefreshTokenError(_GENERIC_REFRESH_ERROR)

        pair, replacement_jti = await self._issue_token_pair(
            user_id=user.id,
            token_family_id=record.token_family_id,
        )
        await self._token_repo.revoke_token(
            record,
            revoked_at=now,
            replaced_by_jti=replacement_jti,
        )
        await self._session.commit()
        return pair

    async def logout(self, raw_refresh_token: str) -> None:
        """Revoke the supplied refresh token idempotently.

        Already-revoked tokens succeed cleanly without exposing internal state.
        """
        try:
            token_payload = self._tokens.decode_token(
                raw_refresh_token,
                expected_type=TokenType.REFRESH,
            )
        except TokenError as exc:
            raise InvalidRefreshTokenError(_GENERIC_REFRESH_ERROR) from exc

        record = await self._token_repo.get_by_jti_for_update(token_payload.jti)
        if record is None or record.user_id != token_payload.sub:
            return

        if record.revoked_at is None:
            await self._token_repo.revoke_token(record, revoked_at=datetime.now(UTC))
            await self._session.commit()
            logger.info(
                "Refresh token revoked via logout.",
                extra={
                    "event": "auth.logout.succeeded",
                    "meta": {"user_id": str(record.user_id)},
                },
            )
