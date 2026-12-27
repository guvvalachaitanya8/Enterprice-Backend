"""Low-stock detection and duplicate-safe inventory alert service."""

import logging
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.repositories.inventory_repository import InventoryRepository
from app.repositories.outbox_repository import OutboxRepository
from app.repositories.product_repository import ProductRepository
from app.services.notification_service import NotificationService

logger = logging.getLogger(__name__)


class InventoryAlertService:
    """Scans sellable stock against reorder levels and prevents duplicate alerts."""

    def __init__(
        self,
        session: AsyncSession,
        *,
        settings: Settings | None = None,
        notification_service: NotificationService | None = None,
    ) -> None:
        self._session = session
        self._settings = settings or get_settings()
        self._inventory_repo = InventoryRepository(session)
        self._product_repo = ProductRepository(session)
        self._outbox_repo = OutboxRepository(session)
        self._notifications = notification_service

    async def scan_low_stock(
        self,
        *,
        page_size: int = 100,
        now: datetime | None = None,
        dispatch_inline: bool = False,
    ) -> dict[str, int]:
        """Detect low-stock inventories and emit at most one alert per day/level."""
        effective_now = now or datetime.now(UTC)
        date_bucket = effective_now.strftime("%Y-%m-%d")

        stats = {"scanned": 0, "alerts_created": 0, "duplicates_skipped": 0}
        page = 1

        while True:
            items, total = await self._inventory_repo.list_low_stock(
                page=page,
                page_size=page_size,
            )
            if not items:
                break

            for inventory in items:
                stats["scanned"] += 1
                sellable = inventory.sellable_stock
                dedup_key = (
                    f"inventory.low_stock:{inventory.id}:{sellable}:{date_bucket}"
                )
                existing = await self._outbox_repo.get_by_idempotency_key(dedup_key)
                if existing is not None:
                    stats["duplicates_skipped"] += 1
                    continue

                product = await self._product_repo.get_by_id(
                    inventory.product_id,
                    only_active=False,
                )
                sku = product.sku if product is not None else None
                payload = {
                    "inventory_id": str(inventory.id),
                    "product_id": str(inventory.product_id),
                    "sku": sku,
                    "sellable_stock": sellable,
                    "reorder_level": inventory.reorder_level,
                    "alert_date": date_bucket,
                    "recipient": self._settings.low_stock_alert_email,
                }
                await self._outbox_repo.create_event(
                    event_type="inventory.low_stock",
                    aggregate_type="inventory",
                    aggregate_id=str(inventory.id),
                    idempotency_key=dedup_key,
                    payload=payload,
                )
                stats["alerts_created"] += 1

                if (
                    dispatch_inline
                    and self._notifications is not None
                    and self._settings.low_stock_alert_email
                ):
                    await self._notifications.send_low_stock_alert(
                        to_email=self._settings.low_stock_alert_email,
                        inventory_id=str(inventory.id),
                        product_id=str(inventory.product_id),
                        sellable_stock=sellable,
                        reorder_level=inventory.reorder_level,
                        sku=sku,
                        bucket_key=dedup_key,
                    )

            if page * page_size >= total:
                break
            page += 1

        await self._session.commit()
        logger.info(
            "Low-stock scan completed: scanned=%d created=%d skipped=%d.",
            stats["scanned"],
            stats["alerts_created"],
            stats["duplicates_skipped"],
        )
        return stats
