"""WebhookEvent ORM model providing durable deduplication and audit tracking."""

import uuid
from datetime import UTC, datetime
from enum import StrEnum

from sqlalchemy import DateTime, Enum, Index, String, func, text
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import Uuid

from app.db.base import Base


def _utcnow() -> datetime:
    """Return the current timezone-aware UTC timestamp."""
    return datetime.now(UTC)


class WebhookProcessingStatus(StrEnum):
    """Processing states for received gateway webhook deliveries."""

    RECEIVED = "RECEIVED"
    PROCESSED = "PROCESSED"
    IGNORED = "IGNORED"
    FAILED = "FAILED"


class WebhookEvent(Base):
    """Tracks received webhook deliveries for idempotent processing."""

    __tablename__ = "webhook_events"
    __table_args__ = (
        Index(
            "uq_webhook_events_payload_hash_no_event_id",
            "payload_hash",
            unique=True,
            postgresql_where=text("gateway_event_id IS NULL"),
            sqlite_where=text("gateway_event_id IS NULL"),
        ),
        Index(
            "ix_webhook_events_status_received",
            "processing_status",
            "received_at",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    gateway_event_id: Mapped[str | None] = mapped_column(
        String(128),
        nullable=True,
        unique=True,
        index=True,
    )
    event_type: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    payload_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    processing_status: Mapped[WebhookProcessingStatus] = mapped_column(
        Enum(
            WebhookProcessingStatus,
            name="webhook_processing_status",
            native_enum=False,
            create_constraint=True,
            length=32,
        ),
        nullable=False,
        default=WebhookProcessingStatus.RECEIVED,
        server_default=WebhookProcessingStatus.RECEIVED.value,
        index=True,
    )
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        server_default=func.now(),
    )
    processed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    failure_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
