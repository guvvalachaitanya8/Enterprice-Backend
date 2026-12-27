"""Transactional outbox recording and safe retryable event dispatcher."""

import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.models.outbox_event import OutboxEvent, OutboxStatus
from app.repositories.outbox_repository import OutboxRepository

logger = logging.getLogger(__name__)

OutboxHandler = Callable[[OutboxEvent], Awaitable[None]]

_MAX_ERROR_LENGTH = 500


def _sanitize_error(exc: Exception) -> str:
    """Return a concise, safe error string without leaking secrets."""
    return f"{type(exc).__name__}: {str(exc)[:_MAX_ERROR_LENGTH]}"


def compute_backoff_delay_seconds(attempts: int) -> int:
    """Exponential backoff capped at 1 hour (30s, 60s, 120s, 240s, ...)."""
    exponent = max(0, attempts - 1)
    return int(min(30 * (2**exponent), 3600))


class OutboxService:
    """Records domain events transactionally and dispatches them safely."""

    def __init__(
        self,
        session: AsyncSession,
        *,
        settings: Settings | None = None,
    ) -> None:
        self._session = session
        self._settings = settings or get_settings()
        self._repo = OutboxRepository(session)

    async def record_event_in_transaction(
        self,
        *,
        event_type: str,
        aggregate_type: str,
        aggregate_id: str,
        payload: dict[str, Any],
        idempotency_key: str | None = None,
    ) -> OutboxEvent:
        """Persist an outbox event in the caller's active DB transaction.

        Does NOT commit — if the enclosing business transaction rolls back, this
        event rolls back atomically with it.
        """
        if idempotency_key is not None:
            existing = await self._repo.get_by_idempotency_key(idempotency_key)
            if existing is not None:
                return existing
        return await self._repo.create_event(
            event_type=event_type,
            aggregate_type=aggregate_type,
            aggregate_id=aggregate_id,
            payload=payload,
            idempotency_key=idempotency_key,
        )

    async def process_pending_events(
        self,
        *,
        handlers: dict[str, OutboxHandler],
        batch_size: int | None = None,
        max_attempts: int | None = None,
        now: datetime | None = None,
    ) -> dict[str, int]:
        """Claim and dispatch due PENDING outbox events with bounded retries."""
        effective_now = now or datetime.now(UTC)
        limit = batch_size or self._settings.outbox_batch_size
        attempt_cap = max_attempts or self._settings.outbox_max_attempts

        events = await self._repo.claim_pending_batch(
            now=effective_now,
            batch_size=limit,
        )
        # Commit claim state so concurrent workers skip these rows cleanly.
        await self._session.commit()

        stats = {"claimed": len(events), "processed": 0, "retried": 0, "failed": 0}
        if not events:
            return stats

        for event in events:
            handler = handlers.get(event.event_type)
            if handler is None:
                event.status = OutboxStatus.FAILED
                event.last_error = f"No handler registered for '{event.event_type}'."
                stats["failed"] += 1
                logger.warning(
                    "Outbox event %s marked FAILED: unregistered event_type=%s.",
                    event.id,
                    event.event_type,
                )
                continue

            try:
                await handler(event)
            except Exception as exc:
                sanitized = _sanitize_error(exc)
                event.last_error = sanitized
                if event.attempts >= attempt_cap:
                    event.status = OutboxStatus.FAILED
                    stats["failed"] += 1
                    logger.error(
                        "Outbox event %s permanently FAILED after %d attempt(s): %s",
                        event.id,
                        event.attempts,
                        sanitized,
                    )
                else:
                    delay = compute_backoff_delay_seconds(event.attempts)
                    event.status = OutboxStatus.PENDING
                    event.available_at = effective_now + timedelta(seconds=delay)
                    stats["retried"] += 1
                    logger.warning(
                        "Outbox event %s retry scheduled in %ds (attempt %d/%d): %s",
                        event.id,
                        delay,
                        event.attempts,
                        attempt_cap,
                        sanitized,
                    )
            else:
                event.status = OutboxStatus.PROCESSED
                event.processed_at = datetime.now(UTC)
                event.last_error = None
                stats["processed"] += 1

        await self._session.commit()
        return stats
