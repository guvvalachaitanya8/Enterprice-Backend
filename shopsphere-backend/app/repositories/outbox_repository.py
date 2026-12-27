"""Repository for transactional OutboxEvent persistence and worker claiming."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.outbox_event import OutboxEvent, OutboxStatus


class OutboxRepository:
    """Parameterized async SQLAlchemy queries for transactional outbox events."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create_event(
        self,
        *,
        event_type: str,
        aggregate_type: str,
        aggregate_id: str,
        payload: dict[str, Any],
        idempotency_key: str | None = None,
        available_at: datetime | None = None,
    ) -> OutboxEvent:
        """Stage a new PENDING outbox event inside the active transaction."""
        kwargs: dict[str, Any] = {
            "event_type": event_type,
            "aggregate_type": aggregate_type,
            "aggregate_id": aggregate_id,
            "idempotency_key": idempotency_key,
            "payload": payload,
            "status": OutboxStatus.PENDING,
        }
        if available_at is not None:
            kwargs["available_at"] = available_at
        event = OutboxEvent(**kwargs)
        self._session.add(event)
        await self._session.flush()
        return event

    async def get_by_id(self, event_id: uuid.UUID) -> OutboxEvent | None:
        """Fetch an outbox event by primary key."""
        stmt = select(OutboxEvent).where(OutboxEvent.id == event_id)
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def get_by_idempotency_key(self, key: str) -> OutboxEvent | None:
        """Look up an outbox event by its unique idempotency key."""
        stmt = select(OutboxEvent).where(OutboxEvent.idempotency_key == key)
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def claim_pending_batch(
        self,
        *,
        now: datetime,
        batch_size: int = 50,
    ) -> list[OutboxEvent]:
        """Claim due PENDING events using ``SELECT ... FOR UPDATE SKIP LOCKED``.

        Marks claimed rows as ``PROCESSING`` and increments ``attempts`` inside
        the caller's transaction so concurrent workers never claim the same row.
        """
        stmt = (
            select(OutboxEvent)
            .where(
                OutboxEvent.status == OutboxStatus.PENDING,
                OutboxEvent.available_at <= now,
            )
            .order_by(OutboxEvent.available_at.asc(), OutboxEvent.created_at.asc())
            .limit(batch_size)
            .with_for_update(skip_locked=True)
        )
        events = list((await self._session.execute(stmt)).scalars().all())
        for event in events:
            event.status = OutboxStatus.PROCESSING
            event.attempts += 1
        if events:
            await self._session.flush()
        return events

    async def list_by_aggregate(
        self,
        *,
        aggregate_type: str,
        aggregate_id: str,
    ) -> list[OutboxEvent]:
        """Return outbox events attached to a specific domain aggregate."""
        stmt = (
            select(OutboxEvent)
            .where(
                OutboxEvent.aggregate_type == aggregate_type,
                OutboxEvent.aggregate_id == aggregate_id,
            )
            .order_by(OutboxEvent.created_at.asc())
        )
        return list((await self._session.execute(stmt)).scalars().all())
