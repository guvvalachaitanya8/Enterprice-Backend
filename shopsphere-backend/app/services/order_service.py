"""Order retrieval, cancellation, and administrative transition service."""

import math
import uuid
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.order import Order, OrderStatus
from app.models.user import User
from app.repositories.order_repository import (
    OrderRepository,
    OrderSortField,
    SortDirection,
)
from app.schemas.order import (
    OrderListResponse,
    OrderResponse,
    OrderSummaryResponse,
)
from app.services.order_state_machine import (
    InvalidOrderTransitionError,
    OrderStateMachine,
)
from app.services.outbox_service import OutboxService
from app.services.reservation_service import ReservationService


class OrderError(Exception):
    """Base domain error for order operations."""


class OrderNotFoundError(OrderError):
    """Raised when the requested order does not exist or is not owned by caller."""


class OrderTransitionConflictError(OrderError):
    """Raised when a requested status transition violates the order state machine."""


def _to_summary(order: Order) -> OrderSummaryResponse:
    return OrderSummaryResponse(
        id=order.id,
        order_number=order.order_number,
        user_id=order.user_id,
        status=order.status,
        payment_status=order.payment_status,
        currency=order.currency,
        total_amount=order.total_amount,
        item_count=sum(item.quantity for item in order.items),
        created_at=order.created_at,
        updated_at=order.updated_at,
    )


class OrderService:
    """Manages customer and administrative order queries and lifecycle changes."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self._order_repo = OrderRepository(session)
        self._reservation_service = ReservationService(session)
        self._outbox_service = OutboxService(session)

    async def list_customer_orders(
        self,
        *,
        user: User,
        status: OrderStatus | None = None,
        sort_by: OrderSortField = "created_at",
        sort_dir: SortDirection = "desc",
        page: int = 1,
        page_size: int = 20,
    ) -> OrderListResponse:
        """Return paginated orders strictly scoped to the authenticated customer."""
        orders, total = await self._order_repo.list_orders(
            user_id=user.id,
            status=status,
            sort_by=sort_by,
            sort_dir=sort_dir,
            page=page,
            page_size=page_size,
        )
        total_pages = math.ceil(total / page_size) if total > 0 else 0
        return OrderListResponse(
            items=[_to_summary(order) for order in orders],
            total=total,
            page=page,
            page_size=page_size,
            total_pages=total_pages,
        )

    async def get_customer_order(
        self,
        *,
        user: User,
        order_id: uuid.UUID,
    ) -> OrderResponse:
        """Fetch an order with items and history strictly owned by ``user``."""
        order = await self._order_repo.get_by_id(
            order_id,
            user_id=user.id,
            with_details=True,
        )
        if order is None:
            raise OrderNotFoundError("Order was not found.")
        return OrderResponse.model_validate(order)

    async def cancel_customer_order(
        self,
        *,
        user: User,
        order_id: uuid.UUID,
        reason: str | None = None,
    ) -> OrderResponse:
        """Cancel the caller's order and release any active reservations atomically."""
        order = await self._order_repo.get_by_id_for_update(
            order_id,
            user_id=user.id,
        )
        if order is None:
            raise OrderNotFoundError("Order was not found.")

        return await self._apply_transition(
            order=order,
            target_status=OrderStatus.CANCELLED,
            actor=user,
            reason=reason or "Cancelled by customer.",
        )

    async def list_admin_orders(
        self,
        *,
        status: OrderStatus | None = None,
        user_id: uuid.UUID | None = None,
        sort_by: OrderSortField = "created_at",
        sort_dir: SortDirection = "desc",
        page: int = 1,
        page_size: int = 20,
    ) -> OrderListResponse:
        """Return paginated orders across all customers for ADMIN / MANAGER."""
        orders, total = await self._order_repo.list_orders(
            user_id=user_id,
            status=status,
            sort_by=sort_by,
            sort_dir=sort_dir,
            page=page,
            page_size=page_size,
        )
        total_pages = math.ceil(total / page_size) if total > 0 else 0
        return OrderListResponse(
            items=[_to_summary(order) for order in orders],
            total=total,
            page=page,
            page_size=page_size,
            total_pages=total_pages,
        )

    async def get_admin_order(self, *, order_id: uuid.UUID) -> OrderResponse:
        """Fetch any order with full snapshots and status history for staff."""
        order = await self._order_repo.get_by_id(order_id, with_details=True)
        if order is None:
            raise OrderNotFoundError("Order was not found.")
        return OrderResponse.model_validate(order)

    async def update_order_status_admin(
        self,
        *,
        order_id: uuid.UUID,
        target_status: OrderStatus,
        actor: User,
        reason: str | None = None,
    ) -> OrderResponse:
        """Transition an order's status via the state machine and record audit log."""
        order = await self._order_repo.get_by_id_for_update(order_id)
        if order is None:
            raise OrderNotFoundError("Order was not found.")

        return await self._apply_transition(
            order=order,
            target_status=target_status,
            actor=actor,
            reason=reason,
        )

    async def _apply_transition(
        self,
        *,
        order: Order,
        target_status: OrderStatus,
        actor: User,
        reason: str | None,
    ) -> OrderResponse:
        try:
            OrderStateMachine.validate_transition(
                current=order.status,
                target=target_status,
                payment_status=order.payment_status,
            )
        except InvalidOrderTransitionError as exc:
            await self._session.rollback()
            raise OrderTransitionConflictError(str(exc)) from exc

        previous_status = order.status
        now = datetime.now(UTC)
        order.status = target_status
        if target_status == OrderStatus.CONFIRMED and order.confirmed_at is None:
            order.confirmed_at = now
        elif target_status == OrderStatus.CANCELLED:
            order.cancelled_at = now
            await self._reservation_service.release_order_reservations_in_transaction(
                order_id=order.id,
                actor_id=actor.id,
                reason=reason or "Order cancelled; active reservation released.",
            )

        await self._order_repo.add_status_history(
            order_id=order.id,
            previous_status=previous_status,
            new_status=target_status,
            changed_by=actor.id,
            reason=reason,
        )
        if target_status in {
            OrderStatus.SHIPPED,
            OrderStatus.DELIVERED,
            OrderStatus.CANCELLED,
        }:
            event_type = f"order.{target_status.value.lower()}"
            await self._outbox_service.record_event_in_transaction(
                event_type=event_type,
                aggregate_type="order",
                aggregate_id=str(order.id),
                idempotency_key=f"{event_type}:{order.id}",
                payload={
                    "order_id": str(order.id),
                    "order_number": order.order_number,
                    "user_id": str(order.user_id),
                    "status": target_status.value,
                    "reason": reason,
                },
            )
        await self._session.commit()

        refreshed = await self._order_repo.get_by_id(order.id, with_details=True)
        assert refreshed is not None
        return OrderResponse.model_validate(refreshed)
