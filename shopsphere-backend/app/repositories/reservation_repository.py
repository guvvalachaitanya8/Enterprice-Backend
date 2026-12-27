"""Database repository for InventoryReservation persistence and locking."""

import uuid
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.inventory_reservation import (
    InventoryReservation,
    ReservationStatus,
)


class ReservationRepository:
    """Encapsulates parameterized async queries for stock reservations."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_by_id(
        self,
        reservation_id: uuid.UUID,
    ) -> InventoryReservation | None:
        """Fetch a reservation by primary key (unlocked read)."""
        result = await self._session.execute(
            select(InventoryReservation).where(
                InventoryReservation.id == reservation_id
            )
        )
        return result.scalar_one_or_none()

    async def get_by_id_for_update(
        self,
        reservation_id: uuid.UUID,
    ) -> InventoryReservation | None:
        """Lock and fetch a reservation row by primary key."""
        stmt = (
            select(InventoryReservation)
            .where(InventoryReservation.id == reservation_id)
            .with_for_update()
        )
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_idempotency_key(
        self,
        idempotency_key: str,
    ) -> InventoryReservation | None:
        """Look up a reservation by its unique idempotency key."""
        result = await self._session.execute(
            select(InventoryReservation).where(
                InventoryReservation.idempotency_key == idempotency_key
            )
        )
        return result.scalar_one_or_none()

    async def create(
        self,
        *,
        inventory_id: uuid.UUID,
        user_id: uuid.UUID,
        quantity: int,
        idempotency_key: str,
        expires_at: datetime,
        order_id: uuid.UUID | None = None,
    ) -> InventoryReservation:
        """Insert a new ACTIVE reservation record inside the active transaction."""
        reservation = InventoryReservation(
            inventory_id=inventory_id,
            user_id=user_id,
            order_id=order_id,
            quantity=quantity,
            status=ReservationStatus.ACTIVE,
            idempotency_key=idempotency_key,
            expires_at=expires_at,
        )
        self._session.add(reservation)
        await self._session.flush()
        await self._session.refresh(reservation)
        return reservation

    async def list_by_user(
        self,
        *,
        user_id: uuid.UUID,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[InventoryReservation], int]:
        """Return paginated reservations belonging strictly to ``user_id``."""
        condition = InventoryReservation.user_id == user_id

        count_stmt = select(func.count(InventoryReservation.id)).where(condition)
        total = int((await self._session.execute(count_stmt)).scalar_one())

        offset = (page - 1) * page_size
        items_stmt = (
            select(InventoryReservation)
            .where(condition)
            .order_by(
                InventoryReservation.created_at.desc(),
                InventoryReservation.id.desc(),
            )
            .offset(offset)
            .limit(page_size)
        )
        items = list((await self._session.execute(items_stmt)).scalars().all())
        return items, total

    async def find_expired_active_candidates(
        self,
        *,
        now: datetime,
        batch_size: int,
    ) -> list[tuple[uuid.UUID, uuid.UUID]]:
        """Return ``(reservation_id, inventory_id)`` pairs for overdue holds."""
        stmt = (
            select(
                InventoryReservation.id,
                InventoryReservation.inventory_id,
            )
            .where(
                InventoryReservation.status == ReservationStatus.ACTIVE,
                InventoryReservation.expires_at <= now,
            )
            .order_by(
                InventoryReservation.inventory_id.asc(),
                InventoryReservation.id.asc(),
            )
            .limit(batch_size)
        )
        rows = (await self._session.execute(stmt)).all()
        return [(row[0], row[1]) for row in rows]

    async def lock_reservations_by_ids_skip_locked(
        self,
        reservation_ids: list[uuid.UUID],
    ) -> list[InventoryReservation]:
        """Lock candidate reservations with SKIP LOCKED to avoid double-expiry."""
        if not reservation_ids:
            return []
        stmt = (
            select(InventoryReservation)
            .where(InventoryReservation.id.in_(reservation_ids))
            .order_by(InventoryReservation.id.asc())
            .with_for_update(skip_locked=True)
        )
        return list((await self._session.execute(stmt)).scalars().all())

    async def find_active_by_order_id(
        self,
        order_id: uuid.UUID,
    ) -> list[tuple[uuid.UUID, uuid.UUID]]:
        """Return ``(reservation_id, inventory_id)`` pairs for an order's holds."""
        stmt = (
            select(
                InventoryReservation.id,
                InventoryReservation.inventory_id,
            )
            .where(
                InventoryReservation.order_id == order_id,
                InventoryReservation.status == ReservationStatus.ACTIVE,
            )
            .order_by(
                InventoryReservation.inventory_id.asc(),
                InventoryReservation.id.asc(),
            )
        )
        rows = (await self._session.execute(stmt)).all()
        return [(row[0], row[1]) for row in rows]

    async def lock_reservations_by_ids(
        self,
        reservation_ids: list[uuid.UUID],
    ) -> list[InventoryReservation]:
        """Lock reservations in deterministic UUID order inside a transaction."""
        if not reservation_ids:
            return []
        stmt = (
            select(InventoryReservation)
            .where(InventoryReservation.id.in_(reservation_ids))
            .order_by(InventoryReservation.id.asc())
            .with_for_update()
        )
        return list((await self._session.execute(stmt)).scalars().all())

    async def find_by_order_id(
        self,
        order_id: uuid.UUID,
    ) -> list[tuple[uuid.UUID, uuid.UUID]]:
        """Return ``(reservation_id, inventory_id)`` pairs for all order holds."""
        stmt = (
            select(
                InventoryReservation.id,
                InventoryReservation.inventory_id,
            )
            .where(InventoryReservation.order_id == order_id)
            .order_by(
                InventoryReservation.inventory_id.asc(),
                InventoryReservation.id.asc(),
            )
        )
        rows = (await self._session.execute(stmt)).all()
        return [(row[0], row[1]) for row in rows]
