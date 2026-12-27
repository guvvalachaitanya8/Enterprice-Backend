"""Razorpay webhook verifier, deduplicator, and transactional event processor."""

import hashlib
import json
import logging
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.refund import RefundStatus
from app.models.webhook_event import WebhookEvent, WebhookProcessingStatus
from app.repositories.order_repository import OrderRepository
from app.repositories.payment_repository import PaymentRepository
from app.schemas.payment import WebhookAckResponse
from app.services.payment_service import PaymentService
from app.services.razorpay_service import (
    RazorpayService,
    from_minor_units,
    to_minor_units,
)
from app.services.refund_service import RefundService

logger = logging.getLogger(__name__)

_SUPPORTED_EVENTS = frozenset(
    {
        "payment.authorized",
        "payment.captured",
        "payment.failed",
        "refund.created",
        "refund.processed",
        "refund.failed",
    }
)


class WebhookSignatureError(Exception):
    """Raised when the raw Razorpay webhook signature fails verification."""


class WebhookPayloadError(Exception):
    """Raised when the verified webhook body is malformed JSON or missing fields."""


class WebhookService:
    """Verifies raw webhook signatures and processes events idempotently."""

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

    async def process_razorpay_webhook(
        self,
        *,
        raw_body: bytes,
        signature: str | None,
        event_id_header: str | None = None,
    ) -> WebhookAckResponse:
        """Verify raw bytes BEFORE parsing JSON, then process idempotently."""
        if not signature or not self._razorpay.verify_webhook_signature(
            raw_body=raw_body,
            signature=signature,
        ):
            raise WebhookSignatureError("Invalid webhook signature.")

        try:
            payload = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise WebhookPayloadError("Malformed webhook JSON payload.") from exc
        if not isinstance(payload, dict):
            raise WebhookPayloadError("Webhook payload must be a JSON object.")

        event_type = str(payload.get("event", "")).strip()
        if not event_type:
            raise WebhookPayloadError("Webhook payload is missing 'event'.")

        gateway_event_id = (
            event_id_header.strip()[:128]
            if event_id_header and event_id_header.strip()
            else None
        )
        payload_hash = hashlib.sha256(raw_body).hexdigest()

        event = await self._claim_webhook_event(
            gateway_event_id=gateway_event_id,
            event_type=event_type,
            payload_hash=payload_hash,
        )
        if event is None:
            return WebhookAckResponse(
                status="duplicate",
                event_id=gateway_event_id,
                event_type=event_type,
                duplicate=True,
            )

        if event_type not in _SUPPORTED_EVENTS:
            event.processing_status = WebhookProcessingStatus.IGNORED
            event.processed_at = datetime.now(UTC)
            await self._session.commit()
            return WebhookAckResponse(
                status="ignored",
                event_id=gateway_event_id,
                event_type=event_type,
            )

        try:
            await self._dispatch_event(event_type=event_type, payload=payload)
            event.processing_status = WebhookProcessingStatus.PROCESSED
            event.processed_at = datetime.now(UTC)
            event.failure_reason = None
            await self._session.commit()
        except WebhookPayloadError as exc:
            await self._session.rollback()
            await self._record_failure(event.id, str(exc))
            raise
        except Exception as exc:
            await self._session.rollback()
            logger.exception("Webhook processing failed for event_type=%s", event_type)
            await self._record_failure(event.id, f"{type(exc).__name__}")
            raise

        return WebhookAckResponse(
            status="processed",
            event_id=gateway_event_id,
            event_type=event_type,
        )

    async def _claim_webhook_event(
        self,
        *,
        gateway_event_id: str | None,
        event_type: str,
        payload_hash: str,
    ) -> WebhookEvent | None:
        existing = (
            await self._payment_repo.get_webhook_event_by_gateway_id(gateway_event_id)
            if gateway_event_id is not None
            else await self._payment_repo.get_webhook_event_by_hash_no_id(payload_hash)
        )
        if existing is not None:
            # Allow retries ONLY if the prior attempt failed.
            if existing.processing_status == WebhookProcessingStatus.FAILED:
                existing.processing_status = WebhookProcessingStatus.RECEIVED
                existing.failure_reason = None
                await self._session.flush()
                return existing
            return None

        try:
            event = await self._payment_repo.create_webhook_event(
                gateway_event_id=gateway_event_id,
                event_type=event_type,
                payload_hash=payload_hash,
            )
            await self._session.commit()
            return event
        except IntegrityError:
            await self._session.rollback()
            return None

    async def _record_failure(self, event_id, reason: str) -> None:
        event = await self._session.get(WebhookEvent, event_id)
        if event is not None:
            event.processing_status = WebhookProcessingStatus.FAILED
            event.failure_reason = reason[:255]
            await self._session.commit()

    async def _dispatch_event(
        self,
        *,
        event_type: str,
        payload: dict[str, Any],
    ) -> None:
        if event_type.startswith("payment."):
            await self._handle_payment_event(event_type, payload)
        elif event_type.startswith("refund."):
            await self._handle_refund_event(event_type, payload)

    async def _handle_payment_event(
        self,
        event_type: str,
        payload: dict[str, Any],
    ) -> None:
        entity = (
            payload.get("payload", {}).get("payment", {}).get("entity", {})
            if isinstance(payload.get("payload"), dict)
            else {}
        )
        if not isinstance(entity, dict):
            raise WebhookPayloadError("Missing payment entity in webhook payload.")

        gw_order_id = str(entity.get("order_id", "")).strip()
        gw_payment_id = str(entity.get("id", "")).strip()
        if not gw_order_id or not gw_payment_id:
            raise WebhookPayloadError(
                "Payment webhook entity missing 'order_id' or 'id'."
            )

        unlocked = await self._payment_repo.get_by_gateway_order_id(
            gw_order_id,
            with_refunds=False,
        )
        if unlocked is None:
            logger.info("Ignoring webhook for unknown gateway_order_id.")
            return

        order = await self._order_repo.get_by_id_for_update(unlocked.order_id)
        payment = await self._payment_repo.get_by_gateway_order_id_for_update(
            gw_order_id
        )
        if order is None or payment is None:
            return

        # Sanity-check amount/currency on captured events when provided.
        gw_amount = entity.get("amount")
        gw_currency = entity.get("currency")
        if (
            event_type == "payment.captured"
            and isinstance(gw_amount, int)
            and not isinstance(gw_amount, bool)
            and gw_amount != to_minor_units(payment.amount)
        ):
            raise WebhookPayloadError("Webhook payment amount mismatch.")
        if (
            event_type == "payment.captured"
            and isinstance(gw_currency, str)
            and gw_currency.upper() != payment.currency.upper()
        ):
            raise WebhookPayloadError("Webhook payment currency mismatch.")

        if event_type == "payment.authorized":
            await self._payment_service.apply_authorized_in_transaction(
                payment=payment,
                order=order,
                gateway_payment_id=gw_payment_id,
            )
        elif event_type == "payment.captured":
            await self._payment_service.apply_capture_in_transaction(
                payment=payment,
                order=order,
                gateway_payment_id=gw_payment_id,
                actor_id=order.user_id,
                source="webhook",
            )
        elif event_type == "payment.failed":
            await self._payment_service.apply_failure_in_transaction(
                payment=payment,
                order=order,
                gateway_payment_id=gw_payment_id,
                failure_code=entity.get("error_code"),
                failure_description=entity.get("error_description"),
                actor_id=order.user_id,
            )

    async def _handle_refund_event(
        self,
        event_type: str,
        payload: dict[str, Any],
    ) -> None:
        entity = (
            payload.get("payload", {}).get("refund", {}).get("entity", {})
            if isinstance(payload.get("payload"), dict)
            else {}
        )
        if not isinstance(entity, dict):
            raise WebhookPayloadError("Missing refund entity in webhook payload.")

        gw_refund_id = str(entity.get("id", "")).strip()
        gw_payment_id = str(entity.get("payment_id", "")).strip()
        if not gw_refund_id or not gw_payment_id:
            raise WebhookPayloadError(
                "Refund webhook entity missing 'id' or 'payment_id'."
            )

        unlocked_payment = await self._payment_repo.get_by_gateway_payment_id(
            gw_payment_id
        )
        if unlocked_payment is None:
            logger.info("Ignoring refund webhook for unknown gateway_payment_id.")
            return

        order = await self._order_repo.get_by_id_for_update(unlocked_payment.order_id)
        payment = await self._payment_repo.get_by_id_for_update(unlocked_payment.id)
        if order is None or payment is None:
            return

        refund = await self._payment_repo.get_refund_by_gateway_id_for_update(
            gw_refund_id
        )
        if refund is None:
            gw_amount = entity.get("amount")
            if (
                not isinstance(gw_amount, int)
                or isinstance(gw_amount, bool)
                or gw_amount <= 0
            ):
                raise WebhookPayloadError("Refund webhook missing valid 'amount'.")
            refund = await self._payment_repo.create_refund(
                payment_id=payment.id,
                requested_by=None,
                gateway_refund_id=gw_refund_id,
                amount=from_minor_units(gw_amount),
                status=RefundStatus.PENDING,
                reason="Synced from Razorpay refund webhook.",
                idempotency_key=f"webhook:{gw_refund_id}",
            )

        status_map = {
            "refund.created": RefundStatus.PENDING,
            "refund.processed": RefundStatus.PROCESSED,
            "refund.failed": RefundStatus.FAILED,
        }
        await self._refund_service.apply_refund_webhook_in_transaction(
            refund=refund,
            new_status=status_map[event_type],
            payment=payment,
            order=order,
        )
