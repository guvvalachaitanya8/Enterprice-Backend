"""Celery application configuration, Beat schedule, and structured task logging."""

import asyncio
import logging
import sys
import time
from collections.abc import Coroutine
from typing import Any

from celery import Celery
from celery.signals import task_failure, task_postrun, task_prerun, task_retry

from app.core.config import get_settings

logger = logging.getLogger("shopsphere.worker")

_task_start_times: dict[str, float] = {}


def run_async[T](coro: Coroutine[Any, Any, T]) -> T:
    """Execute an async service coroutine inside a synchronous Celery task.

    On Windows, enforces ``WindowsSelectorEventLoopPolicy`` so Psycopg 3 async
    connections operate reliably.
    """
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    return asyncio.run(coro)


def sanitize_task_error(exc: BaseException | str | None) -> str | None:
    """Strip potentially sensitive details from task failure log messages."""
    if exc is None:
        return None
    if isinstance(exc, BaseException):
        return f"{type(exc).__name__}: {str(exc)[:200]}"
    return str(exc)[:200]


def create_celery_app() -> Celery:
    """Instantiate and configure the Celery application with safe JSON defaults."""
    settings = get_settings()
    broker_url = settings.celery_broker_url or settings.redis_url or "memory://"
    result_backend = settings.celery_result_backend or settings.redis_url

    app = Celery(
        "shopsphere",
        broker=broker_url,
        backend=result_backend,
        include=[
            "app.workers.tasks.notifications",
            "app.workers.tasks.inventory",
            "app.workers.tasks.payments",
            "app.workers.tasks.outbox",
            "app.workers.tasks.reports",
        ],
    )

    app.conf.update(
        # Strict JSON serialization only (never allow pickle).
        task_serializer="json",
        result_serializer="json",
        accept_content=["json"],
        # UTC scheduling & consistency.
        timezone="UTC",
        enable_utc=True,
        # Reliability & fairness.
        task_acks_late=True,
        task_reject_on_worker_lost=True,
        worker_prefetch_multiplier=1,
        task_track_started=True,
        # Sensible bounded execution limits.
        task_soft_time_limit=settings.celery_task_soft_time_limit,
        task_time_limit=settings.celery_task_time_limit,
        result_expires=3600,
        # Avoid blocking forever if broker is temporarily unavailable.
        broker_connection_retry_on_startup=True,
        beat_schedule={
            "dispatch-outbox-events": {
                "task": "app.workers.tasks.outbox.dispatch_pending_outbox_events",
                "schedule": float(settings.outbox_poll_interval_seconds),
            },
            "cleanup-expired-reservations": {
                "task": "app.workers.tasks.inventory.cleanup_expired_reservations",
                "schedule": float(settings.reservation_cleanup_interval_seconds),
            },
            "scan-low-stock-alerts": {
                "task": "app.workers.tasks.inventory.scan_low_stock_inventory",
                "schedule": float(settings.low_stock_scan_interval_seconds),
            },
            "reconcile-pending-payments": {
                "task": "app.workers.tasks.payments.reconcile_pending_payments",
                "schedule": float(settings.payment_reconcile_interval_seconds),
            },
            "reconcile-pending-refunds": {
                "task": "app.workers.tasks.payments.reconcile_pending_refunds",
                "schedule": float(settings.payment_reconcile_interval_seconds),
            },
        },
    )
    return app


celery_app = create_celery_app()


@task_prerun.connect
def _on_task_prerun(
    task_id: str | None = None, task: Any = None, **_kwargs: Any
) -> None:
    if task_id:
        _task_start_times[task_id] = time.monotonic()
    logger.info(
        "task_started task_id=%s task_name=%s retries=%s",
        task_id,
        getattr(task, "name", "unknown"),
        getattr(getattr(task, "request", None), "retries", 0),
    )


@task_postrun.connect
def _on_task_postrun(
    task_id: str | None = None,
    task: Any = None,
    state: str | None = None,
    **_kwargs: Any,
) -> None:
    started = _task_start_times.pop(task_id, None) if task_id else None
    duration_ms = round((time.monotonic() - started) * 1000, 2) if started else None
    logger.info(
        "task_finished task_id=%s task_name=%s status=%s duration_ms=%s retries=%s",
        task_id,
        getattr(task, "name", "unknown"),
        state or "UNKNOWN",
        duration_ms,
        getattr(getattr(task, "request", None), "retries", 0),
    )


@task_retry.connect
def _on_task_retry(
    request: Any = None,
    reason: Any = None,
    **_kwargs: Any,
) -> None:
    logger.warning(
        "task_retry task_id=%s task_name=%s retries=%s reason=%s",
        getattr(request, "id", None),
        getattr(request, "task", "unknown"),
        getattr(request, "retries", 0),
        sanitize_task_error(reason),
    )


@task_failure.connect
def _on_task_failure(
    task_id: str | None = None,
    exception: BaseException | None = None,
    sender: Any = None,
    **_kwargs: Any,
) -> None:
    logger.error(
        "task_failed task_id=%s task_name=%s error=%s",
        task_id,
        getattr(sender, "name", "unknown"),
        sanitize_task_error(exception),
    )


def check_worker_health(timeout: float = 2.0) -> dict[str, Any]:
    """Ping active Celery workers safely without crashing callers."""
    try:
        replies = celery_app.control.ping(timeout=timeout)
        workers = [
            next(iter(item.keys())) for item in replies if isinstance(item, dict)
        ]
        return {
            "status": "healthy" if workers else "unavailable",
            "worker_count": len(workers),
        }
    except Exception as exc:
        logger.warning("Celery worker health check failed (%s).", type(exc).__name__)
        return {"status": "unavailable", "worker_count": 0}
