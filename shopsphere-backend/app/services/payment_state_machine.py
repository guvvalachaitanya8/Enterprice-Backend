"""Dedicated payment state machine keeping Payment and Order statuses aligned."""

from app.models.order import PaymentStatus
from app.models.payment import PaymentRecordStatus

ALLOWED_PAYMENT_TRANSITIONS: dict[
    PaymentRecordStatus, frozenset[PaymentRecordStatus]
] = {
    PaymentRecordStatus.CREATED: frozenset(
        {
            PaymentRecordStatus.PENDING,
            PaymentRecordStatus.AUTHORIZED,
            PaymentRecordStatus.CAPTURED,
            PaymentRecordStatus.FAILED,
        }
    ),
    PaymentRecordStatus.PENDING: frozenset(
        {
            PaymentRecordStatus.AUTHORIZED,
            PaymentRecordStatus.CAPTURED,
            PaymentRecordStatus.FAILED,
        }
    ),
    PaymentRecordStatus.AUTHORIZED: frozenset(
        {
            PaymentRecordStatus.CAPTURED,
            PaymentRecordStatus.FAILED,
        }
    ),
    # CAPTURED can never regress to FAILED, AUTHORIZED, PENDING, or CREATED.
    PaymentRecordStatus.CAPTURED: frozenset(
        {
            PaymentRecordStatus.PARTIALLY_REFUNDED,
            PaymentRecordStatus.REFUNDED,
        }
    ),
    # Allows out-of-order failed->captured reconciliation on authoritative confirmation.
    PaymentRecordStatus.FAILED: frozenset(
        {
            PaymentRecordStatus.AUTHORIZED,
            PaymentRecordStatus.CAPTURED,
        }
    ),
    PaymentRecordStatus.PARTIALLY_REFUNDED: frozenset(
        {
            PaymentRecordStatus.PARTIALLY_REFUNDED,
            PaymentRecordStatus.REFUNDED,
        }
    ),
    PaymentRecordStatus.REFUNDED: frozenset(),
}

_PROTECTED_ORDER_PAYMENT_STATUSES: frozenset[PaymentStatus] = frozenset(
    {
        PaymentStatus.PAID,
        PaymentStatus.PARTIALLY_REFUNDED,
        PaymentStatus.REFUNDED,
    }
)


class InvalidPaymentTransitionError(Exception):
    """Raised when a payment status transition violates lifecycle rules."""


class PaymentStateMachine:
    """Enforces safe payment transitions and maps them to Order.payment_status."""

    @staticmethod
    def can_transition(
        current: PaymentRecordStatus,
        target: PaymentRecordStatus,
    ) -> bool:
        """Return True if ``current -> target`` is valid."""
        return target in ALLOWED_PAYMENT_TRANSITIONS.get(current, frozenset())

    @staticmethod
    def validate_transition(
        current: PaymentRecordStatus,
        target: PaymentRecordStatus,
    ) -> None:
        """Raise ``InvalidPaymentTransitionError`` when transition is disallowed."""
        if current == target:
            return
        if not PaymentStateMachine.can_transition(current, target):
            raise InvalidPaymentTransitionError(
                f"Cannot transition payment from '{current.value}' to '{target.value}'."
            )

    @staticmethod
    def derive_order_payment_status(
        *,
        current_order_status: PaymentStatus,
        payment_status: PaymentRecordStatus,
    ) -> PaymentStatus:
        """Compute the safe Order.payment_status without regressing paid orders."""
        if payment_status == PaymentRecordStatus.REFUNDED:
            return PaymentStatus.REFUNDED
        if payment_status == PaymentRecordStatus.PARTIALLY_REFUNDED:
            return PaymentStatus.PARTIALLY_REFUNDED
        if payment_status == PaymentRecordStatus.CAPTURED:
            return PaymentStatus.PAID
        if payment_status == PaymentRecordStatus.FAILED:
            if current_order_status in _PROTECTED_ORDER_PAYMENT_STATUSES:
                return current_order_status
            return PaymentStatus.FAILED
        if current_order_status in _PROTECTED_ORDER_PAYMENT_STATUSES:
            return current_order_status
        return PaymentStatus.PENDING
