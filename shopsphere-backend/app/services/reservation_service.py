"""Concurrency-safe stock reservation, lifecycle transition, and expiration service."""

import logging
import math
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.models.inventory_movement import MovementType
from app.models.inventory_reservation import (
    InventoryReservation,
    ReservationStatus,
)
from app.models.user import User, UserRole
from app.repositories.inventory_repository import InventoryRepository
from app.repositories.reservation_repository import ReservationRepository
from app.schemas.reservation import (
    ReservationListResponse,
    ReservationResponse,
    ReserveStockRequest,
)

logger = logging.getLogger(__name__)


class ReservationError(Exception):
    """Base error for reservation domain operations."""


class ReservationNotFoundError(ReservationError):
    """Raised when the requested reservation or inventory does not exist."""


class ReservationForbiddenError(ReservationError):
    """Raised when a user attempts to access or modify another user's reservation."""


class InsufficientStockError(ReservationError):
    """Raised when sellable stock is lower than the requested quantity."""


class ReservationConflictError(ReservationError):
    """Raised on invalid state transitions, expiration, or idempotency mismatches."""


def _ensure_utc(value: datetime) -> datetime:
    """Attach UTC tzinfo when backends (such as SQLite) return naive datetimes."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _is_privileged(user: User) -> bool:
    return user.role in {UserRole.ADMIN, UserRole.MANAGER}


class ReservationService:
    """Handles atomic reservations, idempotency, confirmation, release, and expiry."""

    def __init__(
        self,
        session: AsyncSession,
        settings: Settings | None = None,
    ) -> None:
        self._session = session
        self._settings = settings or get_settings()
        self._inventory_repo = InventoryRepository(session)
        self._reservation_repo = ReservationRepository(session)

    async def reserve_stock(
        self,
        *,
        product_id: uuid.UUID,
        payload: ReserveStockRequest,
        user: User,
    ) -> InventoryReservation:
        """Reserve sellable stock atomically under row-level inventory lock.

        Lock order: ``inventories`` row (FOR UPDATE) -> reservation insert.
        """
        # 1. Fast idempotency check before locking.
        existing = await self._reservation_repo.get_by_idempotency_key(
            payload.idempotency_key
        )
        if existing is not None:
            return await self._validate_idempotent_replay(
                existing=existing,
                product_id=product_id,
                quantity=payload.quantity,
                user_id=user.id,
            )

        # 2. Lock the parent inventory row to serialize concurrent reservations.
        inventory = await self._inventory_repo.get_by_product_id_for_update(product_id)
        if inventory is None:
            raise ReservationNotFoundError("Inventory record was not found.")

        # 3. Validate sellable stock atomically inside the locked transaction.
        if inventory.sellable_stock < payload.quantity:
            raise InsufficientStockError(
                "Insufficient sellable stock for the requested quantity."
            )

        ttl_minutes = (
            payload.expires_in_minutes
            if payload.expires_in_minutes is not None
            else self._settings.reservation_ttl_minutes
        )
        expires_at = datetime.now(UTC) + timedelta(minutes=ttl_minutes)

        try:
            inventory.quantity_reserved += payload.quantity
            reservation = await self._reservation_repo.create(
                inventory_id=inventory.id,
                user_id=user.id,
                quantity=payload.quantity,
                idempotency_key=payload.idempotency_key,
                expires_at=expires_at,
            )
            await self._inventory_repo.record_movement(
                inventory_id=inventory.id,
                movement_type=MovementType.STOCK_RESERVED,
                quantity=payload.quantity,
                reference_id=reservation.id,
                reason="Stock reserved by customer checkout hold.",
                created_by=user.id,
            )
            await self._session.commit()
            await self._session.refresh(reservation)
        except IntegrityError as exc:
            await self._session.rollback()
            # Concurrent duplicate idempotency_key retry: return existing if matching.
            replayed = await self._reservation_repo.get_by_idempotency_key(
                payload.idempotency_key
            )
            if replayed is not None:
                return await self._validate_idempotent_replay(
                    existing=replayed,
                    product_id=product_id,
                    quantity=payload.quantity,
                    user_id=user.id,
                )
            raise ReservationConflictError(
                "Could not complete reservation due to conflicting stock state."
            ) from exc

        return reservation

    async def _validate_idempotent_replay(
        self,
        *,
        existing: InventoryReservation,
        product_id: uuid.UUID,
        quantity: int,
        user_id: uuid.UUID,
    ) -> InventoryReservation:
        if existing.user_id != user_id:
            raise ReservationConflictError(
                "Idempotency key is already in use by another request."
            )
        inventory = await self._inventory_repo.get_by_id(existing.inventory_id)
        if inventory is None or inventory.product_id != product_id:
            raise ReservationConflictError(
                "Idempotency key was already used for a different product."
            )
        if existing.quantity != quantity:
            raise ReservationConflictError(
                "Idempotency key was already used with a different quantity."
            )
        return existing

    async def confirm_reservation(
        self,
        *,
        reservation_id: uuid.UUID,
        actor: User,
    ) -> InventoryReservation:
        """Transition ACTIVE -> CONFIRMED, deducting physical and reserved stock.

        Canonical lock order: ``inventories`` (FOR UPDATE) ->
        ``inventory_reservations`` (FOR UPDATE) to prevent deadlocks.
        """
        unlocked = await self._reservation_repo.get_by_id(reservation_id)
        if unlocked is None:
            raise ReservationNotFoundError("Reservation was not found.")

        inventory = await self._inventory_repo.get_by_id_for_update(
            unlocked.inventory_id
        )
        if inventory is None:
            raise ReservationNotFoundError("Inventory record was not found.")

        reservation = await self._reservation_repo.get_by_id_for_update(reservation_id)
        if reservation is None:
            raise ReservationNotFoundError("Reservation was not found.")

        if reservation.user_id != actor.id and not _is_privileged(actor):
            raise ReservationForbiddenError(
                "You do not have permission to confirm this reservation."
            )

        if reservation.status != ReservationStatus.ACTIVE:
            raise ReservationConflictError(
                f"Cannot confirm reservation in '{reservation.status.value}' status."
            )

        now = datetime.now(UTC)
        if _ensure_utc(reservation.expires_at) <= now:
            # Atomically expire and release reserved stock, committing BEFORE raising
            # so the cleanup persists instead of rolling back.
            inventory.quantity_reserved -= reservation.quantity
            reservation.status = ReservationStatus.EXPIRED
            await self._inventory_repo.record_movement(
                inventory_id=inventory.id,
                movement_type=MovementType.RESERVATION_RELEASED,
                quantity=reservation.quantity,
                reference_id=reservation.id,
                reason="Reservation expired before confirmation.",
                created_by=actor.id,
            )
            await self._session.commit()
            raise ReservationConflictError("Reservation has expired.")

        inventory.quantity_available -= reservation.quantity
        inventory.quantity_reserved -= reservation.quantity
        reservation.status = ReservationStatus.CONFIRMED
        await self._inventory_repo.record_movement(
            inventory_id=inventory.id,
            movement_type=MovementType.STOCK_SOLD,
            quantity=reservation.quantity,
            reference_id=reservation.id,
            reason="Reservation confirmed and stock deducted.",
            created_by=actor.id,
        )
        await self._session.commit()
        await self._session.refresh(reservation)
        return reservation

    async def release_reservation(
        self,
        *,
        reservation_id: uuid.UUID,
        actor: User,
    ) -> InventoryReservation:
        """Transition ACTIVE -> RELEASED and return units to sellable stock."""
        unlocked = await self._reservation_repo.get_by_id(reservation_id)
        if unlocked is None:
            raise ReservationNotFoundError("Reservation was not found.")

        inventory = await self._inventory_repo.get_by_id_for_update(
            unlocked.inventory_id
        )
        if inventory is None:
            raise ReservationNotFoundError("Inventory record was not found.")

        reservation = await self._reservation_repo.get_by_id_for_update(reservation_id)
        if reservation is None:
            raise ReservationNotFoundError("Reservation was not found.")

        if reservation.user_id != actor.id and not _is_privileged(actor):
            raise ReservationForbiddenError(
                "You do not have permission to release this reservation."
            )

        if reservation.status != ReservationStatus.ACTIVE:
            raise ReservationConflictError(
                f"Cannot release reservation in '{reservation.status.value}' status."
            )

        inventory.quantity_reserved -= reservation.quantity
        reservation.status = ReservationStatus.RELEASED
        await self._inventory_repo.record_movement(
            inventory_id=inventory.id,
            movement_type=MovementType.RESERVATION_RELEASED,
            quantity=reservation.quantity,
            reference_id=reservation.id,
            reason="Reservation manually released.",
            created_by=actor.id,
        )
        await self._session.commit()
        await self._session.refresh(reservation)
        return reservation

    async def list_my_reservations(
        self,
        *,
        user: User,
        page: int = 1,
        page_size: int = 20,
    ) -> ReservationListResponse:
        """Return paginated reservations owned by the authenticated user."""
        items, total = await self._reservation_repo.list_by_user(
            user_id=user.id,
            page=page,
            page_size=page_size,
        )
        total_pages = math.ceil(total / page_size) if total > 0 else 0
        return ReservationListResponse(
            items=[ReservationResponse.model_validate(item) for item in items],
            total=total,
            page=page,
            page_size=page_size,
            total_pages=total_pages,
        )

    async def expire_stale_reservations(
        self,
        *,
        batch_size: int = 100,
        actor_user_id: uuid.UUID | None = None,
    ) -> int:
        """Claim and expire overdue ACTIVE reservations safely across workers.

        Follows the canonical lock order (``inventories`` sorted by UUID, then
        ``inventory_reservations`` with ``FOR UPDATE SKIP LOCKED``) so cleanup
        workers never deadlock against confirm/release calls or double-release.
        """
        now = datetime.now(UTC)
        candidates = await self._reservation_repo.find_expired_active_candidates(
            now=now,
            batch_size=batch_size,
        )
        if not candidates:
            return 0

        # Lock affected inventory rows in sorted UUID order first.
        inventory_ids = sorted({inv_id for _, inv_id in candidates})
        locked_inventories = {}
        for inv_id in inventory_ids:
            inv = await self._inventory_repo.get_by_id_for_update(inv_id)
            if inv is not None:
                locked_inventories[inv_id] = inv

        candidate_ids = [res_id for res_id, _ in candidates]
        expired_batch = (
            await self._reservation_repo.lock_reservations_by_ids_skip_locked(
                candidate_ids
            )
        )

        released_count = 0
        for reservation in expired_batch:
            if (
                reservation.status != ReservationStatus.ACTIVE
                or _ensure_utc(reservation.expires_at) > now
            ):
                continue
            inventory = locked_inventories.get(reservation.inventory_id)
            if inventory is None:
                continue

            inventory.quantity_reserved -= reservation.quantity
            reservation.status = ReservationStatus.EXPIRED
            await self._inventory_repo.record_movement(
                inventory_id=inventory.id,
                movement_type=MovementType.RESERVATION_RELEASED,
                quantity=reservation.quantity,
                reference_id=reservation.id,
                reason="Reservation automatically expired.",
                created_by=actor_user_id or reservation.user_id,
            )
            released_count += 1

        await self._session.commit()
        logger.info("Expired %d stale inventory reservation(s).", released_count)
        return released_count

    async def reserve_items_in_transaction(
        self,
        *,
        items: list[tuple[uuid.UUID, int, str]],
        order_id: uuid.UUID,
        user: User,
    ) -> list[InventoryReservation]:
        """Atomically reserve multiple products inside the caller's transaction.

        Each tuple in ``items`` is ``(product_id, quantity, idempotency_key)``.
        Inventories are locked in ascending ``inventory.id`` order to prevent
        deadlocks across concurrent multi-item checkouts. No stock is modified
        until every requested item is verified to exist and have sufficient
        sellable stock. Does **not** commit.
        """
        if not items:
            return []

        product_ids = sorted({pid for pid, _, _ in items})
        inventory_by_product = {}
        for pid in product_ids:
            unlocked_inv = await self._inventory_repo.get_by_product_id(pid)
            if unlocked_inv is None:
                raise ReservationNotFoundError(
                    "Inventory record was not initialized for a product in cart."
                )
            inventory_by_product[pid] = unlocked_inv.id

        # Canonical lock order: lock inventory rows sorted by inventory.id ASC.
        locked_inventories = {}
        for inv_id in sorted(set(inventory_by_product.values())):
            locked = await self._inventory_repo.get_by_id_for_update(inv_id)
            if locked is None:
                raise ReservationNotFoundError("Inventory record was not found.")
            locked_inventories[inv_id] = locked

        # Validate total demand per inventory BEFORE mutating any row.
        required_by_inventory: dict[uuid.UUID, int] = {}
        for pid, qty, _ in items:
            if qty <= 0:
                raise ReservationConflictError(
                    "Reservation quantity must be greater than zero."
                )
            inv_id = inventory_by_product[pid]
            required_by_inventory[inv_id] = required_by_inventory.get(inv_id, 0) + qty

        for inv_id, total_qty in required_by_inventory.items():
            if locked_inventories[inv_id].sellable_stock < total_qty:
                raise InsufficientStockError(
                    "Insufficient sellable stock for one or more cart items."
                )

        expires_at = datetime.now(UTC) + timedelta(
            minutes=self._settings.reservation_ttl_minutes
        )
        reservations: list[InventoryReservation] = []
        for pid, qty, idem_key in items:
            inventory = locked_inventories[inventory_by_product[pid]]
            inventory.quantity_reserved += qty
            reservation = await self._reservation_repo.create(
                inventory_id=inventory.id,
                user_id=user.id,
                order_id=order_id,
                quantity=qty,
                idempotency_key=idem_key,
                expires_at=expires_at,
            )
            await self._inventory_repo.record_movement(
                inventory_id=inventory.id,
                movement_type=MovementType.STOCK_RESERVED,
                quantity=qty,
                reference_id=order_id,
                reason="Stock reserved during checkout.",
                created_by=user.id,
            )
            reservations.append(reservation)

        return reservations

    async def release_order_reservations_in_transaction(
        self,
        *,
        order_id: uuid.UUID,
        actor_id: uuid.UUID,
        reason: str = "Order cancelled; active reservation released.",
    ) -> int:
        """Release all ACTIVE reservations for ``order_id`` without committing.

        Follows the canonical lock order (``inventories`` sorted by UUID, then
        ``inventory_reservations`` sorted by UUID) so repeated or concurrent
        cancellations never release the same stock twice.
        """
        candidates = await self._reservation_repo.find_active_by_order_id(order_id)
        if not candidates:
            return 0

        locked_inventories = {}
        for inv_id in sorted({inv_id for _, inv_id in candidates}):
            inv = await self._inventory_repo.get_by_id_for_update(inv_id)
            if inv is not None:
                locked_inventories[inv_id] = inv

        reservations = await self._reservation_repo.lock_reservations_by_ids(
            [res_id for res_id, _ in candidates]
        )

        released_count = 0
        for reservation in reservations:
            if reservation.status != ReservationStatus.ACTIVE:
                continue
            inventory = locked_inventories.get(reservation.inventory_id)
            if inventory is None:
                continue

            inventory.quantity_reserved -= reservation.quantity
            reservation.status = ReservationStatus.RELEASED
            await self._inventory_repo.record_movement(
                inventory_id=inventory.id,
                movement_type=MovementType.RESERVATION_RELEASED,
                quantity=reservation.quantity,
                reference_id=order_id,
                reason=reason,
                created_by=actor_id,
            )
            released_count += 1

        return released_count

    async def confirm_order_reservations_in_transaction(
        self,
        *,
        order_id: uuid.UUID,
        actor_id: uuid.UUID,
        reason: str = "Payment captured; reserved stock permanently deducted.",
    ) -> tuple[int, bool]:
        """Confirm ACTIVE unexpired reservations for ``order_id`` without committing.

        Returns ``(confirmed_count, late_recovery_needed)``:
        - Normal capture: deducts ``quantity_available`` and ``quantity_reserved``,
          sets reservation to ``CONFIRMED``, records ``STOCK_SOLD``.
        - Duplicate callback: reservations already ``CONFIRMED`` -> ``(0, False)``.
        - Late capture after expiry/release: leaves stock untouched and returns
          ``(0, True)`` so the order/payment workflow can flag manual recovery
          or refund without ever driving inventory negative.
        """
        candidates = await self._reservation_repo.find_by_order_id(order_id)
        if not candidates:
            return 0, True

        locked_inventories = {}
        for inv_id in sorted({inv_id for _, inv_id in candidates}):
            inv = await self._inventory_repo.get_by_id_for_update(inv_id)
            if inv is not None:
                locked_inventories[inv_id] = inv

        reservations = await self._reservation_repo.lock_reservations_by_ids(
            [res_id for res_id, _ in candidates]
        )

        # Duplicate capture: every reservation is already CONFIRMED.
        if reservations and all(
            r.status == ReservationStatus.CONFIRMED for r in reservations
        ):
            return 0, False

        now = datetime.now(UTC)
        # If any hold expired or was already released/cancelled, avoid partial deduction
        # and signal late-payment recovery to ops/refunds.
        if any(
            r.status != ReservationStatus.ACTIVE or _ensure_utc(r.expires_at) <= now
            for r in reservations
        ):
            for reservation in reservations:
                if (
                    reservation.status == ReservationStatus.ACTIVE
                    and _ensure_utc(reservation.expires_at) <= now
                ):
                    inventory = locked_inventories.get(reservation.inventory_id)
                    if inventory is not None:
                        inventory.quantity_reserved -= reservation.quantity
                        reservation.status = ReservationStatus.EXPIRED
                        await self._inventory_repo.record_movement(
                            inventory_id=inventory.id,
                            movement_type=MovementType.RESERVATION_RELEASED,
                            quantity=reservation.quantity,
                            reference_id=order_id,
                            reason="Reservation expired before payment capture.",
                            created_by=actor_id,
                        )
            return 0, True

        confirmed_count = 0
        for reservation in reservations:
            inventory = locked_inventories.get(reservation.inventory_id)
            if inventory is None:
                return 0, True
            inventory.quantity_available -= reservation.quantity
            inventory.quantity_reserved -= reservation.quantity
            reservation.status = ReservationStatus.CONFIRMED
            await self._inventory_repo.record_movement(
                inventory_id=inventory.id,
                movement_type=MovementType.STOCK_SOLD,
                quantity=reservation.quantity,
                reference_id=order_id,
                reason=reason,
                created_by=actor_id,
            )
            confirmed_count += 1

        return confirmed_count, False
