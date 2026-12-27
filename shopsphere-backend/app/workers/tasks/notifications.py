"""Celery task wrappers for transactional email notifications."""

from celery import Task

from app.services.notification_service import (
    NotificationService,
    TransientNotificationError,
)
from app.workers.celery_app import celery_app, run_async


@celery_app.task(
    bind=True,
    name="app.workers.tasks.notifications.send_order_confirmation",
    autoretry_for=(TransientNotificationError,),
    retry_backoff=True,
    retry_backoff_max=600,
    retry_jitter=True,
    max_retries=5,
)
def send_order_confirmation(
    self: Task,
    *,
    to_email: str,
    order_id: str,
    order_number: str,
    total_amount: str,
    currency: str,
) -> dict[str, bool]:
    """Deliver an order confirmation email with duplicate protection."""
    service = NotificationService()
    sent = run_async(
        service.send_order_confirmation(
            to_email=to_email,
            order_id=order_id,
            order_number=order_number,
            total_amount=total_amount,
            currency=currency,
        )
    )
    return {"sent": sent}


@celery_app.task(
    bind=True,
    name="app.workers.tasks.notifications.send_payment_status_notification",
    autoretry_for=(TransientNotificationError,),
    retry_backoff=True,
    retry_backoff_max=600,
    retry_jitter=True,
    max_retries=5,
)
def send_payment_status_notification(
    self: Task,
    *,
    to_email: str,
    payment_id: str,
    order_number: str,
    outcome: str,
    amount: str | None = None,
    currency: str | None = None,
    reason: str | None = None,
) -> dict[str, bool]:
    """Deliver payment success or failure emails safely."""
    service = NotificationService()
    if outcome == "captured":
        sent = run_async(
            service.send_payment_success(
                to_email=to_email,
                payment_id=payment_id,
                order_number=order_number,
                amount=amount or "0.00",
                currency=currency or "INR",
            )
        )
    else:
        sent = run_async(
            service.send_payment_failure(
                to_email=to_email,
                payment_id=payment_id,
                order_number=order_number,
                reason=reason,
            )
        )
    return {"sent": sent}


@celery_app.task(
    bind=True,
    name="app.workers.tasks.notifications.send_refund_notification",
    autoretry_for=(TransientNotificationError,),
    retry_backoff=True,
    retry_backoff_max=600,
    retry_jitter=True,
    max_retries=5,
)
def send_refund_notification(
    self: Task,
    *,
    to_email: str,
    refund_id: str,
    order_number: str,
    amount: str,
    currency: str,
) -> dict[str, bool]:
    """Deliver a refund-completed email notification."""
    service = NotificationService()
    sent = run_async(
        service.send_refund_completed(
            to_email=to_email,
            refund_id=refund_id,
            order_number=order_number,
            amount=amount,
            currency=currency,
        )
    )
    return {"sent": sent}


@celery_app.task(
    bind=True,
    name="app.workers.tasks.notifications.send_shipping_update_notification",
    autoretry_for=(TransientNotificationError,),
    retry_backoff=True,
    retry_backoff_max=600,
    retry_jitter=True,
    max_retries=5,
)
def send_shipping_update_notification(
    self: Task,
    *,
    to_email: str,
    order_id: str,
    order_number: str,
    status_label: str,
    note: str | None = None,
) -> dict[str, bool]:
    """Deliver an order shipping or delivery status email."""
    service = NotificationService()
    sent = run_async(
        service.send_shipping_update(
            to_email=to_email,
            order_id=order_id,
            order_number=order_number,
            status_label=status_label,
            note=note,
        )
    )
    return {"sent": sent}


@celery_app.task(
    bind=True,
    name="app.workers.tasks.notifications.send_low_stock_alert_notification",
    autoretry_for=(TransientNotificationError,),
    retry_backoff=True,
    retry_backoff_max=600,
    retry_jitter=True,
    max_retries=3,
)
def send_low_stock_alert_notification(
    self: Task,
    *,
    to_email: str,
    inventory_id: str,
    product_id: str,
    sellable_stock: int,
    reorder_level: int,
    sku: str | None = None,
    bucket_key: str | None = None,
) -> dict[str, bool]:
    """Deliver an inventory low-stock alert email to operations staff."""
    service = NotificationService()
    sent = run_async(
        service.send_low_stock_alert(
            to_email=to_email,
            inventory_id=inventory_id,
            product_id=product_id,
            sellable_stock=sellable_stock,
            reorder_level=reorder_level,
            sku=sku,
            bucket_key=bucket_key,
        )
    )
    return {"sent": sent}
