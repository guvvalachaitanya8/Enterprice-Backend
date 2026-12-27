"""create payments refunds and webhook events tables

Revision ID: f4c55848b10d
Revises: 5101cd298bae
Create Date: 2026-12-27 07:46:07.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f4c55848b10d"
down_revision: str | None = "5101cd298bae"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Apply schema changes for this revision."""
    op.create_table(
        "payments",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("order_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("user_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column(
            "gateway",
            sa.Enum(
                "RAZORPAY",
                name="payment_gateway",
                native_enum=False,
                create_constraint=True,
                length=32,
            ),
            server_default="RAZORPAY",
            nullable=False,
        ),
        sa.Column("gateway_order_id", sa.String(length=64), nullable=False),
        sa.Column("gateway_payment_id", sa.String(length=64), nullable=True),
        sa.Column("amount", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column(
            "currency",
            sa.String(length=3),
            server_default="INR",
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.Enum(
                "CREATED",
                "PENDING",
                "AUTHORIZED",
                "CAPTURED",
                "FAILED",
                "REFUNDED",
                "PARTIALLY_REFUNDED",
                name="payment_record_status",
                native_enum=False,
                create_constraint=True,
                length=32,
            ),
            server_default="CREATED",
            nullable=False,
        ),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("failure_code", sa.String(length=64), nullable=True),
        sa.Column("failure_description", sa.String(length=255), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("paid_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "amount > 0",
            name=op.f("ck_payments_positive_amount"),
        ),
        sa.ForeignKeyConstraint(
            ["order_id"],
            ["orders.id"],
            name=op.f("fk_payments_order_id_orders"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_payments_user_id_users"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_payments")),
        sa.UniqueConstraint(
            "user_id",
            "idempotency_key",
            name="uq_payments_user_idempotency_key",
        ),
    )
    op.create_index(
        op.f("ix_payments_gateway_order_id"),
        "payments",
        ["gateway_order_id"],
        unique=True,
    )
    op.create_index(
        op.f("ix_payments_gateway_payment_id"),
        "payments",
        ["gateway_payment_id"],
        unique=True,
    )
    op.create_index(
        "ix_payments_order_created",
        "payments",
        ["order_id", "created_at"],
        unique=False,
    )
    op.create_index(
        op.f("ix_payments_order_id"),
        "payments",
        ["order_id"],
        unique=False,
    )
    op.create_index(op.f("ix_payments_status"), "payments", ["status"], unique=False)
    op.create_index(
        "ix_payments_user_created",
        "payments",
        ["user_id", "created_at"],
        unique=False,
    )
    op.create_index(
        op.f("ix_payments_user_id"),
        "payments",
        ["user_id"],
        unique=False,
    )

    op.create_table(
        "refunds",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("payment_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("requested_by", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("gateway_refund_id", sa.String(length=64), nullable=True),
        sa.Column("amount", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "PENDING",
                "PROCESSED",
                "FAILED",
                name="refund_status",
                native_enum=False,
                create_constraint=True,
                length=32,
            ),
            server_default="PENDING",
            nullable=False,
        ),
        sa.Column("reason", sa.String(length=255), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "amount > 0",
            name=op.f("ck_refunds_positive_amount"),
        ),
        sa.ForeignKeyConstraint(
            ["payment_id"],
            ["payments.id"],
            name=op.f("fk_refunds_payment_id_payments"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["requested_by"],
            ["users.id"],
            name=op.f("fk_refunds_requested_by_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_refunds")),
        sa.UniqueConstraint(
            "payment_id",
            "idempotency_key",
            name="uq_refunds_payment_idempotency_key",
        ),
    )
    op.create_index(
        op.f("ix_refunds_gateway_refund_id"),
        "refunds",
        ["gateway_refund_id"],
        unique=True,
    )
    op.create_index(
        op.f("ix_refunds_payment_id"),
        "refunds",
        ["payment_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_refunds_requested_by"),
        "refunds",
        ["requested_by"],
        unique=False,
    )
    op.create_index(op.f("ix_refunds_status"), "refunds", ["status"], unique=False)

    op.create_table(
        "webhook_events",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("gateway_event_id", sa.String(length=128), nullable=True),
        sa.Column("event_type", sa.String(length=100), nullable=False),
        sa.Column("payload_hash", sa.String(length=64), nullable=False),
        sa.Column(
            "processing_status",
            sa.Enum(
                "RECEIVED",
                "PROCESSED",
                "IGNORED",
                "FAILED",
                name="webhook_processing_status",
                native_enum=False,
                create_constraint=True,
                length=32,
            ),
            server_default="RECEIVED",
            nullable=False,
        ),
        sa.Column(
            "received_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("failure_reason", sa.String(length=255), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_webhook_events")),
    )
    op.create_index(
        op.f("ix_webhook_events_event_type"),
        "webhook_events",
        ["event_type"],
        unique=False,
    )
    op.create_index(
        op.f("ix_webhook_events_gateway_event_id"),
        "webhook_events",
        ["gateway_event_id"],
        unique=True,
    )
    op.create_index(
        op.f("ix_webhook_events_payload_hash"),
        "webhook_events",
        ["payload_hash"],
        unique=False,
    )
    op.create_index(
        op.f("ix_webhook_events_processing_status"),
        "webhook_events",
        ["processing_status"],
        unique=False,
    )
    op.create_index(
        "ix_webhook_events_status_received",
        "webhook_events",
        ["processing_status", "received_at"],
        unique=False,
    )
    op.create_index(
        "uq_webhook_events_payload_hash_no_event_id",
        "webhook_events",
        ["payload_hash"],
        unique=True,
        postgresql_where=sa.text("gateway_event_id IS NULL"),
        sqlite_where=sa.text("gateway_event_id IS NULL"),
    )


def downgrade() -> None:
    """Revert schema changes for this revision."""
    op.drop_index(
        "uq_webhook_events_payload_hash_no_event_id",
        table_name="webhook_events",
        postgresql_where=sa.text("gateway_event_id IS NULL"),
        sqlite_where=sa.text("gateway_event_id IS NULL"),
    )
    op.drop_index(
        "ix_webhook_events_status_received",
        table_name="webhook_events",
    )
    op.drop_index(
        op.f("ix_webhook_events_processing_status"),
        table_name="webhook_events",
    )
    op.drop_index(
        op.f("ix_webhook_events_payload_hash"),
        table_name="webhook_events",
    )
    op.drop_index(
        op.f("ix_webhook_events_gateway_event_id"),
        table_name="webhook_events",
    )
    op.drop_index(
        op.f("ix_webhook_events_event_type"),
        table_name="webhook_events",
    )
    op.drop_table("webhook_events")

    op.drop_index(op.f("ix_refunds_status"), table_name="refunds")
    op.drop_index(op.f("ix_refunds_requested_by"), table_name="refunds")
    op.drop_index(op.f("ix_refunds_payment_id"), table_name="refunds")
    op.drop_index(op.f("ix_refunds_gateway_refund_id"), table_name="refunds")
    op.drop_table("refunds")

    op.drop_index(op.f("ix_payments_user_id"), table_name="payments")
    op.drop_index("ix_payments_user_created", table_name="payments")
    op.drop_index(op.f("ix_payments_status"), table_name="payments")
    op.drop_index(op.f("ix_payments_order_id"), table_name="payments")
    op.drop_index("ix_payments_order_created", table_name="payments")
    op.drop_index(op.f("ix_payments_gateway_payment_id"), table_name="payments")
    op.drop_index(op.f("ix_payments_gateway_order_id"), table_name="payments")
    op.drop_table("payments")
