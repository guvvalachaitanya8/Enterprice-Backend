"""Lightweight background report task placeholder for future phases.

Analytics and reporting workflows are intentionally deferred to a later phase;
this module preserves the planned worker package interface.
"""

from typing import Any

from app.workers.celery_app import celery_app


@celery_app.task(name="app.workers.tasks.reports.generate_report_placeholder")
def generate_report_placeholder(report_type: str = "summary") -> dict[str, Any]:
    """No-op placeholder confirming report worker routing is reserved."""
    return {"status": "deferred", "report_type": report_type}
