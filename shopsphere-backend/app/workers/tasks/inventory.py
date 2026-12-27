"""Celery scheduled tasks for expired reservation cleanup and low-stock alerts."""

from sqlalchemy.exc import SQLAlchemyError

from app.db.session import get_session_factory
from app.services.inventory_alert_service import InventoryAlertService
from app.services.reservation_service import ReservationService
from app.workers.celery_app import celery_app, run_async


async def _run_cleanup_expired_reservations(batch_size: int) -> dict[str, int]:
    session_factory = get_session_factory()
    async with session_factory() as session:
        service = ReservationService(session)
        expired_count = await service.expire_stale_reservations(batch_size=batch_size)
        return {"expired": expired_count}


async def _run_low_stock_scan(page_size: int) -> dict[str, int]:
    session_factory = get_session_factory()
    async with session_factory() as session:
        service = InventoryAlertService(session)
        return await service.scan_low_stock(page_size=page_size)


@celery_app.task(
    name="app.workers.tasks.inventory.cleanup_expired_reservations",
    autoretry_for=(SQLAlchemyError, OSError),
    retry_backoff=True,
    retry_backoff_max=300,
    retry_jitter=True,
    max_retries=3,
)
def cleanup_expired_reservations(batch_size: int = 100) -> dict[str, int]:
    """Release overdue ACTIVE inventory reservations safely across workers."""
    return run_async(_run_cleanup_expired_reservations(batch_size))


@celery_app.task(
    name="app.workers.tasks.inventory.scan_low_stock_inventory",
    autoretry_for=(SQLAlchemyError, OSError),
    retry_backoff=True,
    retry_backoff_max=300,
    retry_jitter=True,
    max_retries=3,
)
def scan_low_stock_inventory(page_size: int = 100) -> dict[str, int]:
    """Scan inventory rows and create duplicate-protected low-stock outbox alerts."""
    return run_async(_run_low_stock_scan(page_size))
