"""Refund service handling partial/full refunds with idempotency and balance checks."""

import uuid
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.order import Order
from app.models.payment import Payment, PaymentRecordStatus
from app.models.refund import Refund, RefundStatus
from app.models.user import User
from app.repositories.order_repository import OrderRepository
from app.repositories.payment_repository import PaymentRepository
from app.schemas.refund import CreateRefundRequest, RefundResponse
from app.services.cart_pricing_service import quantize_money
from app.services.outbox_service import OutboxService
from app.services.payment_service import (
    PaymentConflictError,
    PaymentNotFoundError,
    normalize_idempotency_key,
)
from app.services.payment_state_machine import PaymentStateMachine
from app.services.razorpay_service import RazorpayService, to_minor_units


class RefundService:
    """Manages ADMIN/MANAGER partial and full refunds via Razorpay."""

    def __init__(
        self,
        session: AsyncSession,
        razorpay: RazorpayService | None = None,
    ) -> None:
        self._session = session
        self._razorpay = razorpay or RazorpayService()
        self._payment_repo = PaymentRepository(session)
        self._order_repo = OrderRepository(session)
        self._outbox_service = OutboxService(session)

    async def create_refund(
        self,
        *,
        payment_id: uuid.UUID,
        payload: CreateRefundRequest,
        actor: User,
        idempotency_key: str | None,
    ) -> tuple[RefundResponse, bool]:
        """Create a partial or full refund for a captured payment."""
        key = normalize_idempotency_key(idempotency_key)

        # 1. Fast idempotency replay scoped to payment_id.
        existing = await self._payment_repo.get_refund_by_idempotency_key(
            payment_id,
            key,
        )
        if existing is not None:
            if payload.amount is not None and quantize_money(
                existing.amount
            ) != quantize_money(payload.amount):
                raise PaymentConflictError(
                    "Idempotency-Key was already used with a different refund amount."
                )
            return RefundResponse.model_validate(existing), True

        unlocked = await self._payment_repo.get_by_id(payment_id, with_refunds=False)
        if unlocked is None:
            raise PaymentNotFoundError("Payment was not found.")

        order = await self._order_repo.get_by_id_for_update(unlocked.order_id)
        if order is None:
            raise PaymentNotFoundError("Associated order was not found.")

        payment = await self._payment_repo.get_by_id_for_update(payment_id)
        if payment is None:
            raise PaymentNotFoundError("Payment was not found.")

        if payment.status not in {
            PaymentRecordStatus.CAPTURED,
            PaymentRecordStatus.PARTIALLY_REFUNDED,
        }:
            raise PaymentConflictError("Only captured payments can be refunded.")
        if not payment.gateway_payment_id:
            raise PaymentConflictError(
                "Payment is missing a gateway payment ID and cannot be refunded."
            )

        committed = await self._payment_repo.sum_committed_refunds(payment.id)
        refundable = quantize_money(Decimal(payment.amount) - committed)
        if refundable <= Decimal("0.00"):
            raise PaymentConflictError("Payment has no remaining refundable balance.")

        refund_amount = (
            quantize_money(payload.amount) if payload.amount is not None else refundable
        )
        if refund_amount > refundable:
            raise PaymentConflictError(
                f"Refund amount exceeds remaining refundable balance ({refundable})."
            )

        gw_refund = await self._razorpay.create_refund(
            gateway_payment_id=payment.gateway_payment_id,
            amount_paise=to_minor_units(refund_amount),
            notes={
                "shop_payment_id": str(payment.id),
                "shop_order_id": str(order.id),
                "reason": payload.reason[:120],
            },
        )
        gw_refund_id = str(gw_refund.get("id", "")).strip() or None
        gw_status = str(gw_refund.get("status", "pending")).lower()

        if gw_status == "processed":
            local_status = RefundStatus.PROCESSED
        elif gw_status == "failed":
            local_status = RefundStatus.FAILED
        else:
            local_status = RefundStatus.PENDING

        try:
            refund = await self._payment_repo.create_refund(
                payment_id=payment.id,
                requested_by=actor.id,
                gateway_refund_id=gw_refund_id,
                amount=refund_amount,
                status=local_status,
                reason=payload.reason,
                idempotency_key=key,
            )
            if local_status == RefundStatus.PROCESSED:
                refund.processed_at = datetime.now(UTC)
                await self._session.flush()
                await self.sync_payment_refund_status(payment=payment, order=order)
                await self._outbox_service.record_event_in_transaction(
                    event_type="refund.processed",
                    aggregate_type="refund",
                    aggregate_id=str(refund.id),
                    idempotency_key=f"refund.processed:{refund.id}",
                    payload={
                        "refund_id": str(refund.id),
                        "payment_id": str(payment.id),
                        "order_id": str(order.id),
                        "order_number": order.order_number,
                        "user_id": str(order.user_id),
                        "amount": str(quantize_money(refund.amount)),
                        "currency": payment.currency,
                    },
                )
            await self._session.commit()
        except IntegrityError as exc:
            await self._session.rollback()
            replayed = await self._payment_repo.get_refund_by_idempotency_key(
                payment_id,
                key,
            )
            if replayed is not None:
                return RefundResponse.model_validate(replayed), True
            raise PaymentConflictError(
                "Could not record refund due to a conflicting update."
            ) from exc

        return RefundResponse.model_validate(refund), False

    async def sync_payment_refund_status(
        self,
        *,
        payment: Payment,
        order: Order,
    ) -> None:
        """Update Payment & Order status strictly from PROCESSED refunds."""
        processed_total = await self._payment_repo.sum_committed_refunds(
            payment.id,
            statuses=(RefundStatus.PROCESSED,),
        )
        if processed_total <= Decimal("0.00"):
            return

        if processed_total >= quantize_money(Decimal(payment.amount)):
            target = PaymentRecordStatus.REFUNDED
        else:
            target = PaymentRecordStatus.PARTIALLY_REFUNDED

        PaymentStateMachine.validate_transition(payment.status, target)
        payment.status = target
        order.payment_status = PaymentStateMachine.derive_order_payment_status(
            current_order_status=order.payment_status,
            payment_status=payment.status,
        )

    async def apply_refund_webhook_in_transaction(
        self,
        *,
        refund: Refund,
        new_status: RefundStatus,
        payment: Payment,
        order: Order,
    ) -> None:
        """Apply authoritative refund webhook status without regressing PROCESSED."""
        if refund.status == RefundStatus.PROCESSED:
            return
        if new_status == RefundStatus.PENDING and refund.status == RefundStatus.FAILED:
            return
        refund.status = new_status
        if new_status == RefundStatus.PROCESSED:
            refund.processed_at = refund.processed_at or datetime.now(UTC)
            await self._session.flush()
            await self.sync_payment_refund_status(payment=payment, order=order)
            await self._outbox_service.record_event_in_transaction(
                event_type="refund.processed",
                aggregate_type="refund",
                aggregate_id=str(refund.id),
                idempotency_key=f"refund.processed:{refund.id}",
                payload={
                    "refund_id": str(refund.id),
                    "payment_id": str(payment.id),
                    "order_id": str(order.id),
                    "order_number": order.order_number,
                    "user_id": str(order.user_id),
                    "amount": str(quantize_money(refund.amount)),
                    "currency": payment.currency,
                },
            )
