"""Celery tasks for read-only payment and pending refund reconciliation."""

from sqlalchemy.exc import SQLAlchemyError

from app.db.session import get_session_factory
from app.services.payment_reconciliation_service import PaymentReconciliationService
from app.services.razorpay_service import RazorpayGatewayError
from app.workers.celery_app import celery_app, run_async


async def _run_reconcile_pending_payments(limit: int) -> dict[str, int]:
    session_factory = get_session_factory()
    async with session_factory() as session:
        service = PaymentReconciliationService(session)
        return await service.reconcile_pending_payments(limit=limit)


async def _run_reconcile_pending_refunds(limit: int) -> dict[str, int]:
    session_factory = get_session_factory()
    async with session_factory() as session:
        service = PaymentReconciliationService(session)
        return await service.reconcile_pending_refunds(limit=limit)


@celery_app.task(
    name="app.workers.tasks.payments.reconcile_pending_payments",
    autoretry_for=(RazorpayGatewayError, SQLAlchemyError, OSError),
    retry_backoff=True,
    retry_backoff_max=600,
    retry_jitter=True,
    max_retries=3,
)
def reconcile_pending_payments(limit: int = 50) -> dict[str, int]:
    """Reconcile non-terminal payments against authoritative Razorpay GET lookups."""
    return run_async(_run_reconcile_pending_payments(limit))


@celery_app.task(
    name="app.workers.tasks.payments.reconcile_pending_refunds",
    autoretry_for=(RazorpayGatewayError, SQLAlchemyError, OSError),
    retry_backoff=True,
    retry_backoff_max=600,
    retry_jitter=True,
    max_retries=3,
)
def reconcile_pending_refunds(limit: int = 50) -> dict[str, int]:
    """Check PENDING refund statuses safely without re-initiating refunds."""
    return run_async(_run_reconcile_pending_refunds(limit))
