"""Database repository for server-side refresh token tracking and revocation."""

import uuid
from datetime import datetime

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.refresh_token import RefreshToken


class TokenRepository:
    """Encapsulates async SQLAlchemy operations for ``refresh_tokens``."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(
        self,
        *,
        user_id: uuid.UUID,
        jti: str,
        token_family_id: uuid.UUID,
        expires_at: datetime,
    ) -> RefreshToken:
        """Persist metadata for a newly issued refresh token (never raw JWT)."""
        record = RefreshToken(
            user_id=user_id,
            jti=jti,
            token_family_id=token_family_id,
            expires_at=expires_at,
        )
        self._session.add(record)
        await self._session.flush()
        return record

    async def get_by_jti(self, jti: str) -> RefreshToken | None:
        """Look up a refresh token record by its unique ``jti`` claim."""
        result = await self._session.execute(
            select(RefreshToken).where(RefreshToken.jti == jti)
        )
        return result.scalar_one_or_none()

    async def get_by_jti_for_update(self, jti: str) -> RefreshToken | None:
        """Look up a refresh token with a row-level lock for safe rotation.

        On PostgreSQL, ``FOR UPDATE`` serializes concurrent refresh calls for
        the same token so only one caller can rotate it while any second caller
        observes ``revoked_at`` and triggers family revocation.
        """
        result = await self._session.execute(
            select(RefreshToken).where(RefreshToken.jti == jti).with_for_update()
        )
        return result.scalar_one_or_none()

    async def revoke_token(
        self,
        record: RefreshToken,
        *,
        revoked_at: datetime,
        replaced_by_jti: str | None = None,
    ) -> None:
        """Mark a single refresh token record as revoked."""
        if record.revoked_at is None:
            record.revoked_at = revoked_at
        if replaced_by_jti is not None:
            record.replaced_by_jti = replaced_by_jti
        await self._session.flush()

    async def revoke_family(
        self,
        token_family_id: uuid.UUID,
        *,
        revoked_at: datetime,
    ) -> int:
        """Revoke all active refresh tokens belonging to a token family."""
        stmt = (
            update(RefreshToken)
            .where(
                RefreshToken.token_family_id == token_family_id,
                RefreshToken.revoked_at.is_(None),
            )
            .values(revoked_at=revoked_at)
        )
        result = await self._session.execute(stmt)
        await self._session.flush()
        return int(result.rowcount or 0)
