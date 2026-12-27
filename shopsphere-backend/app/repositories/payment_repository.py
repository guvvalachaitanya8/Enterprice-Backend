"""Database repository for Payment, Refund, and WebhookEvent records."""

import uuid
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.payment import Payment, PaymentGateway, PaymentRecordStatus
from app.models.refund import Refund, RefundStatus
from app.models.webhook_event import WebhookEvent, WebhookProcessingStatus


class PaymentRepository:
    """Encapsulates parameterized async SQLAlchemy queries for payments."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    def _with_refunds(self, stmt):
        return stmt.options(selectinload(Payment.refunds))

    async def get_by_id(
        self,
        payment_id: uuid.UUID,
        *,
        user_id: uuid.UUID | None = None,
        with_refunds: bool = True,
    ) -> Payment | None:
        """Fetch a payment by ID, optionally scoped to ``user_id``."""
        stmt = select(Payment).where(Payment.id == payment_id)
        if user_id is not None:
            stmt = stmt.where(Payment.user_id == user_id)
        if with_refunds:
            stmt = self._with_refunds(stmt)
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def get_by_id_for_update(self, payment_id: uuid.UUID) -> Payment | None:
        """Lock and fetch a payment row via SELECT ... FOR UPDATE."""
        stmt = select(Payment).where(Payment.id == payment_id).with_for_update()
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def get_by_gateway_order_id(
        self,
        gateway_order_id: str,
        *,
        with_refunds: bool = True,
    ) -> Payment | None:
        """Look up a payment by Razorpay order ID."""
        stmt = select(Payment).where(Payment.gateway_order_id == gateway_order_id)
        if with_refunds:
            stmt = self._with_refunds(stmt)
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def get_by_gateway_order_id_for_update(
        self,
        gateway_order_id: str,
    ) -> Payment | None:
        """Lock and fetch a payment row by Razorpay order ID."""
        stmt = (
            select(Payment)
            .where(Payment.gateway_order_id == gateway_order_id)
            .with_for_update()
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def get_by_gateway_payment_id(
        self,
        gateway_payment_id: str,
    ) -> Payment | None:
        """Look up a payment by Razorpay payment ID."""
        stmt = select(Payment).where(Payment.gateway_payment_id == gateway_payment_id)
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def get_by_user_and_idempotency_key(
        self,
        user_id: uuid.UUID,
        idempotency_key: str,
    ) -> Payment | None:
        """Look up a payment by customer-scoped idempotency key."""
        stmt = select(Payment).where(
            Payment.user_id == user_id,
            Payment.idempotency_key == idempotency_key,
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def has_other_active_payment(
        self,
        *,
        order_id: uuid.UUID,
        exclude_payment_id: uuid.UUID,
    ) -> bool:
        """Return True if another non-failed payment exists for the order."""
        stmt = select(func.count(Payment.id)).where(
            Payment.order_id == order_id,
            Payment.id != exclude_payment_id,
            Payment.status.in_(
                [
                    PaymentRecordStatus.CREATED,
                    PaymentRecordStatus.PENDING,
                    PaymentRecordStatus.AUTHORIZED,
                    PaymentRecordStatus.CAPTURED,
                    PaymentRecordStatus.PARTIALLY_REFUNDED,
                    PaymentRecordStatus.REFUNDED,
                ]
            ),
        )
        return int((await self._session.execute(stmt)).scalar_one()) > 0

    async def create_payment(
        self,
        *,
        order_id: uuid.UUID,
        user_id: uuid.UUID,
        gateway_order_id: str,
        amount: Decimal,
        currency: str,
        idempotency_key: str,
        gateway: PaymentGateway = PaymentGateway.RAZORPAY,
    ) -> Payment:
        """Insert a new CREATED payment attempt record."""
        payment = Payment(
            order_id=order_id,
            user_id=user_id,
            gateway=gateway,
            gateway_order_id=gateway_order_id,
            amount=amount,
            currency=currency,
            status=PaymentRecordStatus.CREATED,
            idempotency_key=idempotency_key,
        )
        self._session.add(payment)
        await self._session.flush()
        return payment

    async def list_payments(
        self,
        *,
        user_id: uuid.UUID | None = None,
        order_id: uuid.UUID | None = None,
        status: PaymentRecordStatus | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[Payment], int]:
        """Return paginated payment records with optional filters."""
        filters = []
        if user_id is not None:
            filters.append(Payment.user_id == user_id)
        if order_id is not None:
            filters.append(Payment.order_id == order_id)
        if status is not None:
            filters.append(Payment.status == status)

        count_stmt = select(func.count(Payment.id))
        if filters:
            count_stmt = count_stmt.where(*filters)
        total = int((await self._session.execute(count_stmt)).scalar_one())

        offset = (page - 1) * page_size
        stmt = select(Payment).options(selectinload(Payment.refunds))
        if filters:
            stmt = stmt.where(*filters)
        stmt = (
            stmt.order_by(Payment.created_at.desc(), Payment.id.desc())
            .offset(offset)
            .limit(page_size)
        )
        items = list((await self._session.execute(stmt)).scalars().all())
        return items, total

    async def get_refund_by_idempotency_key(
        self,
        payment_id: uuid.UUID,
        idempotency_key: str,
    ) -> Refund | None:
        """Look up a refund by payment-scoped idempotency key."""
        stmt = select(Refund).where(
            Refund.payment_id == payment_id,
            Refund.idempotency_key == idempotency_key,
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def get_refund_by_gateway_id_for_update(
        self,
        gateway_refund_id: str,
    ) -> Refund | None:
        """Lock and fetch a refund by Razorpay refund ID."""
        stmt = (
            select(Refund)
            .where(Refund.gateway_refund_id == gateway_refund_id)
            .with_for_update()
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def sum_committed_refunds(
        self,
        payment_id: uuid.UUID,
        *,
        statuses: tuple[RefundStatus, ...] = (
            RefundStatus.PENDING,
            RefundStatus.PROCESSED,
        ),
    ) -> Decimal:
        """Sum refund amounts for ``payment_id`` matching ``statuses``."""
        stmt = select(func.coalesce(func.sum(Refund.amount), Decimal("0.00"))).where(
            Refund.payment_id == payment_id,
            Refund.status.in_(statuses),
        )
        val = (await self._session.execute(stmt)).scalar_one()
        return Decimal(val)

    async def create_refund(
        self,
        *,
        payment_id: uuid.UUID,
        requested_by: uuid.UUID | None,
        amount: Decimal,
        reason: str,
        idempotency_key: str,
        gateway_refund_id: str | None = None,
        status: RefundStatus = RefundStatus.PENDING,
    ) -> Refund:
        """Insert a new refund record inside the active transaction."""
        refund = Refund(
            payment_id=payment_id,
            requested_by=requested_by,
            gateway_refund_id=gateway_refund_id,
            amount=amount,
            status=status,
            reason=reason,
            idempotency_key=idempotency_key,
        )
        self._session.add(refund)
        await self._session.flush()
        return refund

    async def get_webhook_event_by_gateway_id(
        self,
        gateway_event_id: str,
    ) -> WebhookEvent | None:
        """Look up a recorded webhook event by Razorpay event ID."""
        stmt = select(WebhookEvent).where(
            WebhookEvent.gateway_event_id == gateway_event_id
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def get_webhook_event_by_hash_no_id(
        self,
        payload_hash: str,
    ) -> WebhookEvent | None:
        """Look up a webhook event without an event ID by SHA-256 payload hash."""
        stmt = select(WebhookEvent).where(
            WebhookEvent.gateway_event_id.is_(None),
            WebhookEvent.payload_hash == payload_hash,
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def create_webhook_event(
        self,
        *,
        gateway_event_id: str | None,
        event_type: str,
        payload_hash: str,
    ) -> WebhookEvent:
        """Persist a newly received webhook delivery event."""
        event = WebhookEvent(
            gateway_event_id=gateway_event_id,
            event_type=event_type,
            payload_hash=payload_hash,
            processing_status=WebhookProcessingStatus.RECEIVED,
        )
        self._session.add(event)
        await self._session.flush()
        return event

    async def list_pending_payments_for_reconciliation(
        self,
        *,
        limit: int = 50,
    ) -> list[Payment]:
        """Return non-terminal payments linked to a gateway payment ID."""
        stmt = (
            select(Payment)
            .where(
                Payment.status.in_(
                    [
                        PaymentRecordStatus.PENDING,
                        PaymentRecordStatus.AUTHORIZED,
                    ]
                ),
                Payment.gateway_payment_id.is_not(None),
            )
            .order_by(Payment.updated_at.asc(), Payment.id.asc())
            .limit(limit)
        )
        return list((await self._session.execute(stmt)).scalars().all())

    async def list_pending_refunds_for_reconciliation(
        self,
        *,
        limit: int = 50,
    ) -> list[Refund]:
        """Return PENDING refunds that already have a Razorpay refund ID."""
        stmt = (
            select(Refund)
            .where(
                Refund.status == RefundStatus.PENDING,
                Refund.gateway_refund_id.is_not(None),
            )
            .order_by(Refund.created_at.asc(), Refund.id.asc())
            .limit(limit)
        )
        return list((await self._session.execute(stmt)).scalars().all())
