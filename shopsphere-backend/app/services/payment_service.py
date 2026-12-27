"""Payment orchestration service handling gateway orders, state sync, and history."""

import math
import uuid
from datetime import UTC, datetime

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.order import Order, OrderStatus, PaymentStatus
from app.models.payment import Payment, PaymentGateway, PaymentRecordStatus
from app.models.user import User
from app.repositories.order_repository import OrderRepository
from app.repositories.payment_repository import PaymentRepository
from app.schemas.payment import (
    CreatePaymentOrderRequest,
    CreatePaymentOrderResponse,
    PaymentListResponse,
    PaymentResponse,
)
from app.services.cart_pricing_service import quantize_money
from app.services.outbox_service import OutboxService
from app.services.payment_state_machine import (
    InvalidPaymentTransitionError,
    PaymentStateMachine,
)
from app.services.razorpay_service import (
    RazorpayService,
    to_minor_units,
)
from app.services.reservation_service import ReservationService


class PaymentError(Exception):
    """Base domain error for payment operations."""


class PaymentValidationError(PaymentError):
    """Raised when headers or input parameters are invalid."""


class PaymentNotFoundError(PaymentError):
    """Raised when an order or payment does not exist or is not owned by caller."""


class PaymentConflictError(PaymentError):
    """Raised on cancelled/paid orders, idempotency mismatches, or bad transitions."""


def normalize_idempotency_key(raw_key: str | None) -> str:
    """Validate and normalize an ``Idempotency-Key`` HTTP header."""
    if raw_key is None:
        raise PaymentValidationError("Idempotency-Key header is required.")
    key = raw_key.strip()
    if not key:
        raise PaymentValidationError("Idempotency-Key header cannot be blank.")
    if len(key) > 128:
        raise PaymentValidationError(
            "Idempotency-Key header must not exceed 128 characters."
        )
    if any(ch.isspace() or ord(ch) < 33 or ord(ch) > 126 for ch in key):
        raise PaymentValidationError(
            "Idempotency-Key header must contain only printable ASCII characters."
        )
    return key


class PaymentService:
    """Coordinates payment order creation, state transitions, and payment queries."""

    def __init__(
        self,
        session: AsyncSession,
        razorpay: RazorpayService | None = None,
    ) -> None:
        self._session = session
        self._razorpay = razorpay or RazorpayService()
        self._order_repo = OrderRepository(session)
        self._payment_repo = PaymentRepository(session)
        self._reservation_service = ReservationService(session)
        self._outbox_service = OutboxService(session)

    async def create_payment_order(
        self,
        *,
        user: User,
        payload: CreatePaymentOrderRequest,
        idempotency_key: str | None,
    ) -> tuple[CreatePaymentOrderResponse, bool]:
        """Create a Razorpay order from DB order totals with idempotency protection."""
        key = normalize_idempotency_key(idempotency_key)
        # Validate gateway credentials before touching the gateway.
        public_key_id = self._razorpay.get_public_key_id()

        # 1. Fast idempotency replay check scoped to the authenticated user.
        existing = await self._payment_repo.get_by_user_and_idempotency_key(
            user.id,
            key,
        )
        if existing is not None:
            if existing.order_id != payload.order_id:
                raise PaymentConflictError(
                    "Idempotency-Key was already used for a different order."
                )
            return self._to_checkout_response(existing, public_key_id), True

        # 2. Verify order ownership and payable eligibility.
        order = await self._order_repo.get_by_id(
            payload.order_id,
            user_id=user.id,
            with_details=False,
        )
        if order is None:
            raise PaymentNotFoundError("Order was not found.")
        if order.status == OrderStatus.CANCELLED:
            raise PaymentConflictError("Cannot initiate payment for a cancelled order.")
        if order.payment_status in {
            PaymentStatus.PAID,
            PaymentStatus.PARTIALLY_REFUNDED,
            PaymentStatus.REFUNDED,
        }:
            raise PaymentConflictError("Order has already been paid.")

        amount = quantize_money(order.total_amount)
        amount_paise = to_minor_units(amount)

        # 3. Call Razorpay gateway using strictly server-side DB amount & currency.
        gateway_order = await self._razorpay.create_order(
            amount_paise=amount_paise,
            currency=order.currency,
            receipt=order.order_number,
            notes={
                "shop_order_id": str(order.id),
                "order_number": order.order_number,
            },
        )
        gateway_order_id = str(gateway_order.get("id", "")).strip()
        if not gateway_order_id:
            raise PaymentConflictError("Payment gateway did not return an order ID.")

        try:
            payment = await self._payment_repo.create_payment(
                order_id=order.id,
                user_id=user.id,
                gateway=PaymentGateway.RAZORPAY,
                gateway_order_id=gateway_order_id,
                amount=amount,
                currency=order.currency,
                idempotency_key=key,
            )
            if order.payment_status == PaymentStatus.UNPAID:
                order.payment_status = PaymentStatus.PENDING
            await self._session.commit()
        except IntegrityError as exc:
            await self._session.rollback()
            replayed = await self._payment_repo.get_by_user_and_idempotency_key(
                user.id,
                key,
            )
            if replayed is not None:
                if replayed.order_id != payload.order_id:
                    raise PaymentConflictError(
                        "Idempotency-Key was already used for a different order."
                    ) from exc
                return self._to_checkout_response(replayed, public_key_id), True
            raise PaymentConflictError(
                "Could not record payment order due to a conflicting update."
            ) from exc

        return self._to_checkout_response(payment, public_key_id), False

    def _to_checkout_response(
        self,
        payment: Payment,
        public_key_id: str,
    ) -> CreatePaymentOrderResponse:
        return CreatePaymentOrderResponse(
            payment_id=payment.id,
            order_id=payment.order_id,
            gateway=payment.gateway,
            gateway_order_id=payment.gateway_order_id,
            razorpay_key_id=public_key_id,
            amount=quantize_money(payment.amount),
            amount_paise=to_minor_units(payment.amount),
            currency=payment.currency,
            status=payment.status,
        )

    async def apply_authorized_in_transaction(
        self,
        *,
        payment: Payment,
        order: Order,
        gateway_payment_id: str,
    ) -> None:
        """Advance payment to AUTHORIZED without consuming inventory yet."""
        if payment.status in {
            PaymentRecordStatus.CAPTURED,
            PaymentRecordStatus.PARTIALLY_REFUNDED,
            PaymentRecordStatus.REFUNDED,
        }:
            return
        PaymentStateMachine.validate_transition(
            payment.status,
            PaymentRecordStatus.AUTHORIZED,
        )
        if payment.gateway_payment_id and (
            payment.gateway_payment_id != gateway_payment_id
        ):
            raise PaymentConflictError(
                "Payment is already linked to a different gateway payment ID."
            )
        payment.gateway_payment_id = gateway_payment_id
        payment.status = PaymentRecordStatus.AUTHORIZED
        order.payment_status = PaymentStateMachine.derive_order_payment_status(
            current_order_status=order.payment_status,
            payment_status=payment.status,
        )

    async def apply_capture_in_transaction(
        self,
        *,
        payment: Payment,
        order: Order,
        gateway_payment_id: str,
        actor_id: uuid.UUID,
        source: str,
    ) -> bool:
        """Mark payment CAPTURED and confirm stock exactly once (no commit).

        Returns True when state changed, False on idempotent duplicate capture.
        """
        if payment.gateway_payment_id and (
            payment.gateway_payment_id != gateway_payment_id
        ):
            raise PaymentConflictError(
                "Payment is already linked to a different gateway payment ID."
            )

        # Already captured or refunded: idempotent no-op.
        if payment.status in {
            PaymentRecordStatus.CAPTURED,
            PaymentRecordStatus.PARTIALLY_REFUNDED,
            PaymentRecordStatus.REFUNDED,
        }:
            return False

        try:
            PaymentStateMachine.validate_transition(
                payment.status,
                PaymentRecordStatus.CAPTURED,
            )
        except InvalidPaymentTransitionError as exc:
            raise PaymentConflictError(str(exc)) from exc

        now = datetime.now(UTC)
        payment.gateway_payment_id = gateway_payment_id
        payment.status = PaymentRecordStatus.CAPTURED
        payment.paid_at = payment.paid_at or now
        payment.failure_code = None
        payment.failure_description = None

        order.payment_status = PaymentStateMachine.derive_order_payment_status(
            current_order_status=order.payment_status,
            payment_status=payment.status,
        )

        # Late payment on an already-cancelled order: keep CANCELLED, flag ops/refund.
        if order.status == OrderStatus.CANCELLED:
            await self._order_repo.add_status_history(
                order_id=order.id,
                previous_status=order.status,
                new_status=order.status,
                changed_by=actor_id,
                reason=(
                    f"Late payment captured via {source} for cancelled order; "
                    "manual refund required."
                ),
            )
            return True

        (
            _,
            late_recovery_needed,
        ) = await self._reservation_service.confirm_order_reservations_in_transaction(
            order_id=order.id,
            actor_id=actor_id,
            reason=f"Payment captured via {source}; reserved stock deducted.",
        )

        if late_recovery_needed:
            await self._order_repo.add_status_history(
                order_id=order.id,
                previous_status=order.status,
                new_status=order.status,
                changed_by=actor_id,
                reason=(
                    f"Late payment captured via {source} after reservation "
                    "expired/released; manual fulfillment check or refund required."
                ),
            )
            return True

        if order.status == OrderStatus.PENDING:
            previous_status = order.status
            order.status = OrderStatus.CONFIRMED
            order.confirmed_at = order.confirmed_at or now
            await self._order_repo.add_status_history(
                order_id=order.id,
                previous_status=previous_status,
                new_status=OrderStatus.CONFIRMED,
                changed_by=actor_id,
                reason=f"Order confirmed after payment capture ({source}).",
            )
            await self._outbox_service.record_event_in_transaction(
                event_type="order.confirmed",
                aggregate_type="order",
                aggregate_id=str(order.id),
                idempotency_key=f"order.confirmed:{order.id}",
                payload={
                    "order_id": str(order.id),
                    "order_number": order.order_number,
                    "user_id": str(order.user_id),
                },
            )
        await self._outbox_service.record_event_in_transaction(
            event_type="payment.captured",
            aggregate_type="payment",
            aggregate_id=str(payment.id),
            idempotency_key=f"payment.captured:{payment.id}",
            payload={
                "payment_id": str(payment.id),
                "order_id": str(order.id),
                "order_number": order.order_number,
                "user_id": str(order.user_id),
                "amount": str(quantize_money(payment.amount)),
                "currency": payment.currency,
            },
        )
        return True

    async def apply_failure_in_transaction(
        self,
        *,
        payment: Payment,
        order: Order,
        gateway_payment_id: str | None,
        failure_code: str | None,
        failure_description: str | None,
        actor_id: uuid.UUID,
    ) -> bool:
        """Record payment failure without ever overwriting a captured payment."""
        if payment.status in {
            PaymentRecordStatus.CAPTURED,
            PaymentRecordStatus.PARTIALLY_REFUNDED,
            PaymentRecordStatus.REFUNDED,
        }:
            return False

        if payment.status == PaymentRecordStatus.FAILED:
            return False

        if gateway_payment_id and not payment.gateway_payment_id:
            payment.gateway_payment_id = gateway_payment_id
        payment.status = PaymentRecordStatus.FAILED
        payment.failure_code = failure_code[:64] if failure_code else None
        payment.failure_description = (
            failure_description[:255] if failure_description else None
        )

        order.payment_status = PaymentStateMachine.derive_order_payment_status(
            current_order_status=order.payment_status,
            payment_status=payment.status,
        )

        # Release active reservations only when order is still PENDING and has no
        # other non-failed payment attempt in flight.
        if order.status == OrderStatus.PENDING:
            has_other = await self._payment_repo.has_other_active_payment(
                order_id=order.id,
                exclude_payment_id=payment.id,
            )
            if not has_other:
                release_fn = (
                    self._reservation_service.release_order_reservations_in_transaction
                )
                await release_fn(
                    order_id=order.id,
                    actor_id=actor_id,
                    reason="Reservation released after confirmed payment failure.",
                )
        await self._outbox_service.record_event_in_transaction(
            event_type="payment.failed",
            aggregate_type="payment",
            aggregate_id=str(payment.id),
            idempotency_key=f"payment.failed:{payment.id}",
            payload={
                "payment_id": str(payment.id),
                "order_id": str(order.id),
                "order_number": order.order_number,
                "user_id": str(order.user_id),
                "failure_code": payment.failure_code,
            },
        )
        return True

    async def list_my_payments(
        self,
        *,
        user: User,
        page: int = 1,
        page_size: int = 20,
    ) -> PaymentListResponse:
        """Return paginated payments belonging strictly to ``user``."""
        items, total = await self._payment_repo.list_payments(
            user_id=user.id,
            page=page,
            page_size=page_size,
        )
        return PaymentListResponse(
            items=[PaymentResponse.model_validate(p) for p in items],
            total=total,
            page=page,
            page_size=page_size,
            total_pages=math.ceil(total / page_size) if total > 0 else 0,
        )

    async def get_payment_detail(
        self,
        *,
        payment_id: uuid.UUID,
        user: User | None = None,
    ) -> PaymentResponse:
        """Fetch a payment record, optionally scoped strictly to ``user``."""
        payment = await self._payment_repo.get_by_id(
            payment_id,
            user_id=user.id if user is not None else None,
            with_refunds=True,
        )
        if payment is None:
            raise PaymentNotFoundError("Payment was not found.")
        return PaymentResponse.model_validate(payment)

    async def list_admin_payments(
        self,
        *,
        order_id: uuid.UUID | None = None,
        status: PaymentRecordStatus | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> PaymentListResponse:
        """Return paginated payments across all customers for staff."""
        items, total = await self._payment_repo.list_payments(
            order_id=order_id,
            status=status,
            page=page,
            page_size=page_size,
        )
        return PaymentListResponse(
            items=[PaymentResponse.model_validate(p) for p in items],
            total=total,
            page=page,
            page_size=page_size,
            total_pages=math.ceil(total / page_size) if total > 0 else 0,
        )
