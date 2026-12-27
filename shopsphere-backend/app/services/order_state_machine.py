"""Dedicated state machine enforcing allowed order status transitions."""

from app.models.order import OrderStatus, PaymentStatus

ALLOWED_TRANSITIONS: dict[OrderStatus, frozenset[OrderStatus]] = {
    OrderStatus.PENDING: frozenset({OrderStatus.CONFIRMED, OrderStatus.CANCELLED}),
    OrderStatus.CONFIRMED: frozenset({OrderStatus.PROCESSING, OrderStatus.CANCELLED}),
    OrderStatus.PROCESSING: frozenset({OrderStatus.SHIPPED}),
    OrderStatus.SHIPPED: frozenset({OrderStatus.DELIVERED}),
    OrderStatus.DELIVERED: frozenset(),
    OrderStatus.CANCELLED: frozenset(),
}

# Payment statuses that prohibit direct cancellation without refund workflow (Phase 7).
_NON_CANCELLABLE_PAYMENT_STATUSES: frozenset[PaymentStatus] = frozenset(
    {
        PaymentStatus.PAID,
        PaymentStatus.REFUNDED,
        PaymentStatus.PARTIALLY_REFUNDED,
    }
)


class InvalidOrderTransitionError(Exception):
    """Raised when a requested order status transition violates lifecycle rules."""


class OrderStateMachine:
    """Validates order status transitions and cancellation business rules."""

    @staticmethod
    def can_transition(current: OrderStatus, target: OrderStatus) -> bool:
        """Return True if transitioning ``current -> target`` is permitted."""
        return target in ALLOWED_TRANSITIONS.get(current, frozenset())

    @staticmethod
    def can_cancel(status: OrderStatus, payment_status: PaymentStatus) -> bool:
        """Return True when cancellation is permitted by status and payment rules."""
        if not OrderStateMachine.can_transition(status, OrderStatus.CANCELLED):
            return False
        return not (
            status == OrderStatus.CONFIRMED
            and payment_status in _NON_CANCELLABLE_PAYMENT_STATUSES
        )

    @staticmethod
    def validate_transition(
        *,
        current: OrderStatus,
        target: OrderStatus,
        payment_status: PaymentStatus,
    ) -> None:
        """Raise ``InvalidOrderTransitionError`` if transition is not allowed."""
        if current == target:
            raise InvalidOrderTransitionError(
                f"Order is already in '{current.value}' status."
            )
        if not OrderStateMachine.can_transition(current, target):
            raise InvalidOrderTransitionError(
                f"Cannot transition order from '{current.value}' to '{target.value}'."
            )
        if target == OrderStatus.CANCELLED and not OrderStateMachine.can_cancel(
            current, payment_status
        ):
            raise InvalidOrderTransitionError(
                "Paid or refunded confirmed orders cannot be cancelled directly."
            )
