"""Configurable async notification service with HTML/text templates and dedup."""

import asyncio
import contextlib
import html
import logging
import smtplib
from dataclasses import dataclass
from email.message import EmailMessage
from typing import Protocol

from redis.exceptions import RedisError

from app.core.config import Settings, get_settings
from app.core.redis import get_redis_client

logger = logging.getLogger(__name__)

_DEDUP_KEY_PREFIX = "notifications:sent:"
_DEDUP_TTL_SECONDS = 7 * 24 * 3600  # 7 days


class NotificationError(Exception):
    """Base error for notification delivery."""


class TransientNotificationError(NotificationError):
    """Raised on temporary SMTP / transport errors eligible for retry."""


@dataclass(frozen=True, slots=True)
class RenderedEmail:
    """Rendered transactional email with both plain-text and HTML bodies."""

    subject: str
    text_body: str
    html_body: str


class EmailProvider(Protocol):
    """Protocol implemented by SMTP and test email providers."""

    async def send(
        self,
        *,
        to_email: str,
        subject: str,
        text_body: str,
        html_body: str,
    ) -> None: ...


class SMTPEmailProvider:
    """Non-blocking SMTP email sender using environment-configured credentials."""

    def __init__(self, settings: Settings | None = None) -> None:
        self._settings = settings or get_settings()

    def _send_sync(
        self,
        *,
        to_email: str,
        subject: str,
        text_body: str,
        html_body: str,
    ) -> None:
        host = self._settings.smtp_host
        if not host:
            logger.info(
                "SMTP_HOST is unconfigured; skipping email delivery (subject=%s).",
                subject[:80],
            )
            return

        msg = EmailMessage()
        msg["From"] = self._settings.smtp_from_email
        msg["To"] = to_email
        msg["Subject"] = subject
        msg.set_content(text_body)
        msg.add_alternative(html_body, subtype="html")

        try:
            with smtplib.SMTP(
                host=host,
                port=self._settings.smtp_port,
                timeout=self._settings.smtp_timeout_seconds,
            ) as smtp:
                smtp.ehlo()
                if self._settings.smtp_use_tls:
                    smtp.starttls()
                    smtp.ehlo()
                if (
                    self._settings.smtp_username is not None
                    and self._settings.smtp_password is not None
                ):
                    smtp.login(
                        self._settings.smtp_username,
                        self._settings.smtp_password.get_secret_value(),
                    )
                smtp.send_message(msg)
        except (smtplib.SMTPException, OSError, TimeoutError) as exc:
            raise TransientNotificationError(
                f"SMTP delivery failed ({type(exc).__name__})."
            ) from exc

    async def send(
        self,
        *,
        to_email: str,
        subject: str,
        text_body: str,
        html_body: str,
    ) -> None:
        await asyncio.to_thread(
            self._send_sync,
            to_email=to_email,
            subject=subject,
            text_body=text_body,
            html_body=html_body,
        )


def _wrap_html(title: str, paragraphs: list[str]) -> str:
    safe_title = html.escape(title)
    body_html = "".join(
        f"<p style='margin:0 0 12px;color:#334155;font-size:15px;line-height:1.5;'>"
        f"{html.escape(p)}</p>"
        for p in paragraphs
    )
    return (
        "<!doctype html>"
        "<html lang='en'><body style='margin:0;padding:24px;"
        "background:#f8fafc;font-family:Segoe UI,Arial,sans-serif;'>"
        "<div style='max-width:560px;margin:0 auto;background:#ffffff;"
        "border:1px solid #e2e8f0;border-radius:8px;padding:24px;'>"
        f"<h1 style='margin:0 0 16px;font-size:20px;color:#0f172a;'>{safe_title}</h1>"
        f"{body_html}"
        "<hr style='border:none;border-top:1px solid #e2e8f0;margin:20px 0;'/>"
        "<p style='margin:0;font-size:12px;color:#64748b;'>ShopSphere Notifications</p>"
        "</div></body></html>"
    )


def render_order_confirmation(
    *,
    order_number: str,
    total_amount: str,
    currency: str,
) -> RenderedEmail:
    title = f"Order Confirmed: {order_number}"
    lines = [
        f"Thank you for shopping with ShopSphere. Your order {order_number} "
        "has been received.",
        f"Order total: {currency} {total_amount}.",
        "We will send another update once payment is processed and your order ships.",
    ]
    return RenderedEmail(
        subject=title,
        text_body="\n\n".join(lines),
        html_body=_wrap_html(title, lines),
    )


def render_payment_success(
    *,
    order_number: str,
    amount: str,
    currency: str,
) -> RenderedEmail:
    title = f"Payment Received: {order_number}"
    lines = [
        f"Your payment of {currency} {amount} for order {order_number} was successful.",
        "Your order is now queued for fulfillment.",
    ]
    return RenderedEmail(
        subject=title,
        text_body="\n\n".join(lines),
        html_body=_wrap_html(title, lines),
    )


def render_payment_failure(
    *,
    order_number: str,
    reason: str | None = None,
) -> RenderedEmail:
    title = f"Payment Unsuccessful: {order_number}"
    lines = [
        f"We could not complete the payment for order {order_number}.",
        f"Reason: {reason}"
        if reason
        else "Please retry payment from your orders page.",
    ]
    return RenderedEmail(
        subject=title,
        text_body="\n\n".join(lines),
        html_body=_wrap_html(title, lines),
    )


def render_refund_completed(
    *,
    order_number: str,
    amount: str,
    currency: str,
) -> RenderedEmail:
    title = f"Refund Processed: {order_number}"
    lines = [
        f"A refund of {currency} {amount} for order {order_number} has been processed.",
        "Funds typically reflect in your account within 5 to 7 business days.",
    ]
    return RenderedEmail(
        subject=title,
        text_body="\n\n".join(lines),
        html_body=_wrap_html(title, lines),
    )


def render_shipping_update(
    *,
    order_number: str,
    status_label: str,
    note: str | None = None,
) -> RenderedEmail:
    title = f"Order Update ({status_label}): {order_number}"
    lines = [
        f"Your order {order_number} status is now: {status_label}.",
    ]
    if note:
        lines.append(note)
    return RenderedEmail(
        subject=title,
        text_body="\n\n".join(lines),
        html_body=_wrap_html(title, lines),
    )


def render_low_stock_alert(
    *,
    product_id: str,
    sellable_stock: int,
    reorder_level: int,
    sku: str | None = None,
) -> RenderedEmail:
    item_ref = f"SKU {sku}" if sku else f"Product {product_id}"
    title = f"Low Stock Alert: {item_ref}"
    lines = [
        f"Inventory for {item_ref} (ID: {product_id}) is at or below reorder level.",
        f"Sellable stock: {sellable_stock} | Reorder level: {reorder_level}.",
        "Please review stock replenishment promptly.",
    ]
    return RenderedEmail(
        subject=title,
        text_body="\n\n".join(lines),
        html_body=_wrap_html(title, lines),
    )


class NotificationService:
    """Delivers transactional emails safely with duplicate-send protection."""

    def __init__(
        self,
        *,
        provider: EmailProvider | None = None,
        settings: Settings | None = None,
        dedup_store: set[str] | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._provider = provider or SMTPEmailProvider(self._settings)
        self._memory_dedup = dedup_store

    async def _claim_dedup_key(self, dedup_key: str) -> bool:
        """Return True if this notification has not been sent yet."""
        full_key = f"{_DEDUP_KEY_PREFIX}{dedup_key}"
        if self._memory_dedup is not None:
            if full_key in self._memory_dedup:
                return False
            self._memory_dedup.add(full_key)
            return True

        client = get_redis_client(self._settings)
        if client is None:
            return True
        try:
            acquired = await client.set(full_key, "1", ex=_DEDUP_TTL_SECONDS, nx=True)
            return bool(acquired)
        except (RedisError, OSError, RuntimeError, TimeoutError) as exc:
            logger.warning(
                "Notification dedup check unavailable (%s); continuing.",
                type(exc).__name__,
            )
            return True

    async def _release_dedup_key(self, dedup_key: str) -> None:
        """Release dedup marker if delivery fails so retries can succeed."""
        full_key = f"{_DEDUP_KEY_PREFIX}{dedup_key}"
        if self._memory_dedup is not None:
            self._memory_dedup.discard(full_key)
            return
        client = get_redis_client(self._settings)
        if client is None:
            return
        with contextlib.suppress(RedisError, OSError, RuntimeError, TimeoutError):
            await client.delete(full_key)

    async def send_email(
        self,
        *,
        to_email: str,
        email: RenderedEmail,
        dedup_key: str | None = None,
    ) -> bool:
        """Send a rendered email once per ``dedup_key``.

        Returns True when sent, False when suppressed as a duplicate.
        """
        if dedup_key is not None:
            allowed = await self._claim_dedup_key(dedup_key)
            if not allowed:
                logger.info("Duplicate notification suppressed (key=%s).", dedup_key)
                return False

        try:
            await self._provider.send(
                to_email=to_email,
                subject=email.subject,
                text_body=email.text_body,
                html_body=email.html_body,
            )
        except Exception:
            if dedup_key is not None:
                await self._release_dedup_key(dedup_key)
            raise

        logger.info("Notification dispatched (key=%s).", dedup_key or "none")
        return True

    async def send_order_confirmation(
        self,
        *,
        to_email: str,
        order_id: str,
        order_number: str,
        total_amount: str,
        currency: str,
    ) -> bool:
        email = render_order_confirmation(
            order_number=order_number,
            total_amount=total_amount,
            currency=currency,
        )
        return await self.send_email(
            to_email=to_email,
            email=email,
            dedup_key=f"order.created:{order_id}",
        )

    async def send_payment_success(
        self,
        *,
        to_email: str,
        payment_id: str,
        order_number: str,
        amount: str,
        currency: str,
    ) -> bool:
        email = render_payment_success(
            order_number=order_number,
            amount=amount,
            currency=currency,
        )
        return await self.send_email(
            to_email=to_email,
            email=email,
            dedup_key=f"payment.captured:{payment_id}",
        )

    async def send_payment_failure(
        self,
        *,
        to_email: str,
        payment_id: str,
        order_number: str,
        reason: str | None = None,
    ) -> bool:
        email = render_payment_failure(order_number=order_number, reason=reason)
        return await self.send_email(
            to_email=to_email,
            email=email,
            dedup_key=f"payment.failed:{payment_id}",
        )

    async def send_refund_completed(
        self,
        *,
        to_email: str,
        refund_id: str,
        order_number: str,
        amount: str,
        currency: str,
    ) -> bool:
        email = render_refund_completed(
            order_number=order_number,
            amount=amount,
            currency=currency,
        )
        return await self.send_email(
            to_email=to_email,
            email=email,
            dedup_key=f"refund.processed:{refund_id}",
        )

    async def send_shipping_update(
        self,
        *,
        to_email: str,
        order_id: str,
        order_number: str,
        status_label: str,
        note: str | None = None,
    ) -> bool:
        email = render_shipping_update(
            order_number=order_number,
            status_label=status_label,
            note=note,
        )
        return await self.send_email(
            to_email=to_email,
            email=email,
            dedup_key=f"order.status:{order_id}:{status_label.upper()}",
        )

    async def send_low_stock_alert(
        self,
        *,
        to_email: str,
        inventory_id: str,
        product_id: str,
        sellable_stock: int,
        reorder_level: int,
        sku: str | None = None,
        bucket_key: str | None = None,
    ) -> bool:
        email = render_low_stock_alert(
            product_id=product_id,
            sellable_stock=sellable_stock,
            reorder_level=reorder_level,
            sku=sku,
        )
        dedup = bucket_key or f"inventory.low_stock:{inventory_id}:{sellable_stock}"
        return await self.send_email(
            to_email=to_email,
            email=email,
            dedup_key=dedup,
        )
