"""Read-only payment and pending refund reconciliation service."""

import logging

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.payment import PaymentRecordStatus
from app.models.refund import RefundStatus
from app.repositories.order_repository import OrderRepository
from app.repositories.payment_repository import PaymentRepository
from app.services.payment_service import PaymentConflictError, PaymentService
from app.services.razorpay_service import (
    RazorpayConfigurationError,
    RazorpayGatewayError,
    RazorpayService,
)
from app.services.refund_service import RefundService

logger = logging.getLogger(__name__)


class PaymentReconciliationService:
    """Syncs pending payments and refunds from authoritative Razorpay GET APIs.

    Never executes non-idempotent charges or blind refunds, and never regresses
    CAPTURED payments or PROCESSED refunds.
    """

    def __init__(
        self,
        session: AsyncSession,
        razorpay: RazorpayService | None = None,
    ) -> None:
        self._session = session
        self._razorpay = razorpay or RazorpayService()
        self._payment_repo = PaymentRepository(session)
        self._order_repo = OrderRepository(session)
        self._payment_service = PaymentService(session, razorpay=self._razorpay)
        self._refund_service = RefundService(session, razorpay=self._razorpay)

    async def reconcile_pending_payments(self, *, limit: int = 50) -> dict[str, int]:
        """Poll Razorpay for non-terminal payments and apply safe state updates."""
        stats = {
            "checked": 0,
            "captured": 0,
            "failed": 0,
            "unchanged": 0,
            "errors": 0,
        }
        candidates = await self._payment_repo.list_pending_payments_for_reconciliation(
            limit=limit
        )
        for candidate in candidates:
            stats["checked"] += 1
            gateway_payment_id = candidate.gateway_payment_id
            if not gateway_payment_id:
                stats["unchanged"] += 1
                continue

            try:
                gw_payment = await self._razorpay.fetch_payment(gateway_payment_id)
            except (RazorpayGatewayError, RazorpayConfigurationError) as exc:
                stats["errors"] += 1
                logger.warning(
                    "Payment reconciliation lookup failed for payment=%s (%s).",
                    candidate.id,
                    type(exc).__name__,
                )
                continue

            order = await self._order_repo.get_by_id_for_update(candidate.order_id)
            payment = await self._payment_repo.get_by_id_for_update(candidate.id)
            if order is None or payment is None:
                await self._session.rollback()
                stats["unchanged"] += 1
                continue

            # Never regress terminal states even if a late response disagrees.
            if payment.status in {
                PaymentRecordStatus.CAPTURED,
                PaymentRecordStatus.PARTIALLY_REFUNDED,
                PaymentRecordStatus.REFUNDED,
            }:
                await self._session.rollback()
                stats["unchanged"] += 1
                continue

            gw_status = str(gw_payment.get("status", "")).lower()
            try:
                if gw_status == "captured":
                    changed = await self._payment_service.apply_capture_in_transaction(
                        payment=payment,
                        order=order,
                        gateway_payment_id=gateway_payment_id,
                        actor_id=order.user_id,
                        source="reconciliation",
                    )
                    await self._session.commit()
                    stats["captured" if changed else "unchanged"] += 1
                elif gw_status == "failed":
                    changed = await self._payment_service.apply_failure_in_transaction(
                        payment=payment,
                        order=order,
                        gateway_payment_id=gateway_payment_id,
                        failure_code=gw_payment.get("error_code"),
                        failure_description=gw_payment.get("error_description"),
                        actor_id=order.user_id,
                    )
                    await self._session.commit()
                    stats["failed" if changed else "unchanged"] += 1
                else:
                    await self._session.rollback()
                    stats["unchanged"] += 1
            except PaymentConflictError as exc:
                await self._session.rollback()
                stats["errors"] += 1
                logger.warning(
                    "Payment reconciliation conflict for payment=%s (%s).",
                    candidate.id,
                    exc,
                )

        return stats

    async def reconcile_pending_refunds(self, *, limit: int = 50) -> dict[str, int]:
        """Poll Razorpay for PENDING refunds and apply authoritative transitions."""
        stats = {
            "checked": 0,
            "processed": 0,
            "failed": 0,
            "unchanged": 0,
            "errors": 0,
        }
        candidates = await self._payment_repo.list_pending_refunds_for_reconciliation(
            limit=limit
        )
        for candidate in candidates:
            stats["checked"] += 1
            gateway_refund_id = candidate.gateway_refund_id
            if not gateway_refund_id:
                stats["unchanged"] += 1
                continue

            try:
                gw_refund = await self._razorpay.fetch_refund(gateway_refund_id)
            except (RazorpayGatewayError, RazorpayConfigurationError) as exc:
                stats["errors"] += 1
                logger.warning(
                    "Refund reconciliation lookup failed for refund=%s (%s).",
                    candidate.id,
                    type(exc).__name__,
                )
                continue

            unlocked_payment = await self._payment_repo.get_by_id(
                candidate.payment_id,
                with_refunds=False,
            )
            if unlocked_payment is None:
                stats["unchanged"] += 1
                continue

            order = await self._order_repo.get_by_id_for_update(
                unlocked_payment.order_id
            )
            payment = await self._payment_repo.get_by_id_for_update(unlocked_payment.id)
            refund = await self._payment_repo.get_refund_by_gateway_id_for_update(
                gateway_refund_id
            )
            if order is None or payment is None or refund is None:
                await self._session.rollback()
                stats["unchanged"] += 1
                continue

            gw_status = str(gw_refund.get("status", "")).lower()
            if gw_status == "processed":
                target = RefundStatus.PROCESSED
            elif gw_status == "failed":
                target = RefundStatus.FAILED
            else:
                await self._session.rollback()
                stats["unchanged"] += 1
                continue

            prev = refund.status
            await self._refund_service.apply_refund_webhook_in_transaction(
                refund=refund,
                new_status=target,
                payment=payment,
                order=order,
            )
            await self._session.commit()
            if prev != refund.status and refund.status == RefundStatus.PROCESSED:
                stats["processed"] += 1
            elif prev != refund.status and refund.status == RefundStatus.FAILED:
                stats["failed"] += 1
            else:
                stats["unchanged"] += 1

        return stats
