"""Server-side Razorpay signature and authoritative payment verification service."""

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.payment import PaymentRecordStatus
from app.models.user import User
from app.repositories.order_repository import OrderRepository
from app.repositories.payment_repository import PaymentRepository
from app.schemas.payment import PaymentResponse, VerifyPaymentRequest
from app.services.payment_service import (
    PaymentConflictError,
    PaymentNotFoundError,
    PaymentService,
)
from app.services.razorpay_service import RazorpayService, to_minor_units


class PaymentVerificationError(Exception):
    """Raised when signature, ownership, amount, or currency verification fails."""


class PaymentVerificationService:
    """Verifies checkout callbacks against HMAC signatures and gateway state."""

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

    async def verify_payment(
        self,
        *,
        user: User,
        payload: VerifyPaymentRequest,
    ) -> PaymentResponse:
        """Verify HMAC signature and authoritative Razorpay amount/currency/status."""
        # 1. Verify HMAC-SHA256 signature first (constant-time).
        is_valid = self._razorpay.verify_payment_signature(
            razorpay_order_id=payload.razorpay_order_id,
            razorpay_payment_id=payload.razorpay_payment_id,
            razorpay_signature=payload.razorpay_signature,
        )
        if not is_valid:
            raise PaymentVerificationError("Invalid payment signature.")

        # 2. Fetch payment and lock parent order first (consistent lock ordering).
        unlocked_payment = await self._payment_repo.get_by_gateway_order_id(
            payload.razorpay_order_id,
            with_refunds=False,
        )
        if unlocked_payment is None or unlocked_payment.user_id != user.id:
            raise PaymentNotFoundError("Payment record was not found.")

        order = await self._order_repo.get_by_id_for_update(unlocked_payment.order_id)
        if order is None:
            raise PaymentNotFoundError("Associated order was not found.")

        payment = await self._payment_repo.get_by_gateway_order_id_for_update(
            payload.razorpay_order_id
        )
        if payment is None or payment.user_id != user.id:
            raise PaymentNotFoundError("Payment record was not found.")

        # Ensure another payment row has not claimed this gateway_payment_id.
        if (
            payment.gateway_payment_id is not None
            and payment.gateway_payment_id != payload.razorpay_payment_id
        ):
            raise PaymentConflictError(
                "Razorpay payment ID does not match existing payment record."
            )

        # Idempotent replay if already captured/refunded with same gateway IDs.
        if payment.status in {
            PaymentRecordStatus.CAPTURED,
            PaymentRecordStatus.PARTIALLY_REFUNDED,
            PaymentRecordStatus.REFUNDED,
        }:
            return await self._payment_service.get_payment_detail(
                payment_id=payment.id,
                user=user,
            )

        # 3. Cross-check authoritative payment data directly from Razorpay.
        gw_payment = await self._razorpay.fetch_payment(payload.razorpay_payment_id)
        if str(gw_payment.get("order_id", "")).strip() != payload.razorpay_order_id:
            raise PaymentVerificationError(
                "Gateway payment does not belong to the specified order."
            )

        expected_paise = to_minor_units(payment.amount)
        gw_amount = gw_payment.get("amount")
        if not isinstance(gw_amount, int) or gw_amount != expected_paise:
            raise PaymentVerificationError("Payment amount mismatch.")

        gw_currency = str(gw_payment.get("currency", "")).upper()
        if gw_currency != payment.currency.upper():
            raise PaymentVerificationError("Payment currency mismatch.")

        gw_status = str(gw_payment.get("status", "")).lower()
        if gw_status == "captured":
            await self._payment_service.apply_capture_in_transaction(
                payment=payment,
                order=order,
                gateway_payment_id=payload.razorpay_payment_id,
                actor_id=user.id,
                source="verify",
            )
        elif gw_status == "authorized":
            await self._payment_service.apply_authorized_in_transaction(
                payment=payment,
                order=order,
                gateway_payment_id=payload.razorpay_payment_id,
            )
        elif gw_status == "failed":
            await self._payment_service.apply_failure_in_transaction(
                payment=payment,
                order=order,
                gateway_payment_id=payload.razorpay_payment_id,
                failure_code=gw_payment.get("error_code"),
                failure_description=gw_payment.get("error_description"),
                actor_id=user.id,
            )
            await self._session.commit()
            raise PaymentVerificationError("Payment failed at the gateway.")
        else:
            raise PaymentVerificationError(
                f"Payment is not yet completed (gateway status: {gw_status})."
            )

        await self._session.commit()
        return await self._payment_service.get_payment_detail(
            payment_id=payment.id,
            user=user,
        )
