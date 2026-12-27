"""Celery worker task draining transactional outbox events safely."""

import uuid
from typing import Any

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.cache import CacheService
from app.core.config import get_settings
from app.db.session import get_session_factory
from app.models.outbox_event import OutboxEvent
from app.repositories.user_repository import UserRepository
from app.services.notification_service import NotificationService
from app.services.outbox_service import OutboxHandler, OutboxService
from app.workers.celery_app import celery_app, run_async


async def _resolve_user_email(
    session: AsyncSession, payload: dict[str, Any]
) -> str | None:
    email = payload.get("user_email")
    if isinstance(email, str) and email.strip():
        return email.strip()
    raw_user_id = payload.get("user_id")
    if not isinstance(raw_user_id, str):
        return None
    try:
        user_id = uuid.UUID(raw_user_id)
    except ValueError:
        return None
    user = await UserRepository(session).get_by_id(user_id)
    return user.email if user is not None else None


def build_default_outbox_handlers(
    session: AsyncSession,
    *,
    notifications: NotificationService | None = None,
    cache: CacheService | None = None,
) -> dict[str, OutboxHandler]:
    """Build idempotent outbox handlers with notifications and cache invalidation."""
    notif = notifications or NotificationService()
    cache_svc = cache or CacheService()
    settings = get_settings()

    async def handle_order_created(event: OutboxEvent) -> None:
        await cache_svc.invalidate_analytics_cache()
        email = await _resolve_user_email(session, event.payload)
        if not email:
            return
        await notif.send_order_confirmation(
            to_email=email,
            order_id=str(event.payload.get("order_id", event.aggregate_id)),
            order_number=str(event.payload.get("order_number", "")),
            total_amount=str(event.payload.get("total_amount", "0.00")),
            currency=str(event.payload.get("currency", "INR")),
        )

    async def handle_order_confirmed(event: OutboxEvent) -> None:
        await cache_svc.invalidate_analytics_cache()
        email = await _resolve_user_email(session, event.payload)
        if not email:
            return
        await notif.send_shipping_update(
            to_email=email,
            order_id=str(event.payload.get("order_id", event.aggregate_id)),
            order_number=str(event.payload.get("order_number", "")),
            status_label="CONFIRMED",
            note="Payment confirmed. Your order is being prepared.",
        )

    async def handle_payment_captured(event: OutboxEvent) -> None:
        await cache_svc.invalidate_analytics_cache()
        email = await _resolve_user_email(session, event.payload)
        if not email:
            return
        await notif.send_payment_success(
            to_email=email,
            payment_id=str(event.payload.get("payment_id", event.aggregate_id)),
            order_number=str(event.payload.get("order_number", "")),
            amount=str(event.payload.get("amount", "0.00")),
            currency=str(event.payload.get("currency", "INR")),
        )

    async def handle_payment_failed(event: OutboxEvent) -> None:
        await cache_svc.invalidate_analytics_cache()
        email = await _resolve_user_email(session, event.payload)
        if not email:
            return
        await notif.send_payment_failure(
            to_email=email,
            payment_id=str(event.payload.get("payment_id", event.aggregate_id)),
            order_number=str(event.payload.get("order_number", "")),
            reason=event.payload.get("failure_code"),
        )

    async def handle_refund_processed(event: OutboxEvent) -> None:
        await cache_svc.invalidate_analytics_cache()
        email = await _resolve_user_email(session, event.payload)
        if not email:
            return
        await notif.send_refund_completed(
            to_email=email,
            refund_id=str(event.payload.get("refund_id", event.aggregate_id)),
            order_number=str(event.payload.get("order_number", "")),
            amount=str(event.payload.get("amount", "0.00")),
            currency=str(event.payload.get("currency", "INR")),
        )

    async def handle_order_status_change(event: OutboxEvent) -> None:
        await cache_svc.invalidate_analytics_cache()
        email = await _resolve_user_email(session, event.payload)
        if not email:
            return
        await notif.send_shipping_update(
            to_email=email,
            order_id=str(event.payload.get("order_id", event.aggregate_id)),
            order_number=str(event.payload.get("order_number", "")),
            status_label=str(event.payload.get("status", "UPDATED")),
            note=event.payload.get("reason"),
        )

    async def handle_low_stock(event: OutboxEvent) -> None:
        recipient = event.payload.get("recipient") or settings.low_stock_alert_email
        if not recipient:
            return
        await notif.send_low_stock_alert(
            to_email=str(recipient),
            inventory_id=str(event.payload.get("inventory_id", event.aggregate_id)),
            product_id=str(event.payload.get("product_id", "")),
            sellable_stock=int(event.payload.get("sellable_stock", 0)),
            reorder_level=int(event.payload.get("reorder_level", 0)),
            sku=event.payload.get("sku"),
            bucket_key=event.idempotency_key,
        )

    return {
        "order.created": handle_order_created,
        "order.confirmed": handle_order_confirmed,
        "order.shipped": handle_order_status_change,
        "order.delivered": handle_order_status_change,
        "order.cancelled": handle_order_status_change,
        "payment.captured": handle_payment_captured,
        "payment.failed": handle_payment_failed,
        "refund.processed": handle_refund_processed,
        "inventory.low_stock": handle_low_stock,
    }


async def _run_dispatch_pending_outbox(batch_size: int | None) -> dict[str, int]:
    session_factory = get_session_factory()
    async with session_factory() as session:
        handlers = build_default_outbox_handlers(session)
        service = OutboxService(session)
        return await service.process_pending_events(
            handlers=handlers,
            batch_size=batch_size,
        )


@celery_app.task(
    name="app.workers.tasks.outbox.dispatch_pending_outbox_events",
    autoretry_for=(SQLAlchemyError, OSError),
    retry_backoff=True,
    retry_backoff_max=300,
    retry_jitter=True,
    max_retries=3,
)
def dispatch_pending_outbox_events(batch_size: int | None = None) -> dict[str, int]:
    """Claim and dispatch due PENDING transactional outbox events."""
    return run_async(_run_dispatch_pending_outbox(batch_size))
