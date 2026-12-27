"""create inventory tables

Revision ID: c031c699808a
Revises: a8087c84e838
Create Date: 2026-12-27 05:50:26.186396
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c031c699808a"
down_revision: str | None = "a8087c84e838"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Apply schema changes for this revision."""
    op.create_table(
        "inventories",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("product_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column(
            "quantity_available",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "quantity_reserved",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "reorder_level",
            sa.Integer(),
            server_default=sa.text("5"),
            nullable=False,
        ),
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
        sa.CheckConstraint(
            "quantity_available >= 0",
            name=op.f("ck_inventories_non_negative_available"),
        ),
        sa.CheckConstraint(
            "quantity_reserved >= 0",
            name=op.f("ck_inventories_non_negative_reserved"),
        ),
        sa.CheckConstraint(
            "reorder_level >= 0",
            name=op.f("ck_inventories_non_negative_reorder_level"),
        ),
        sa.CheckConstraint(
            "quantity_reserved <= quantity_available",
            name=op.f("ck_inventories_reserved_lte_available"),
        ),
        sa.ForeignKeyConstraint(
            ["product_id"],
            ["products.id"],
            name=op.f("fk_inventories_product_id_products"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_inventories")),
    )
    op.create_index(
        op.f("ix_inventories_product_id"),
        "inventories",
        ["product_id"],
        unique=True,
    )

    op.create_table(
        "inventory_reservations",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("inventory_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("user_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "ACTIVE",
                "CONFIRMED",
                "RELEASED",
                "EXPIRED",
                name="reservation_status",
                native_enum=False,
                create_constraint=True,
                length=32,
            ),
            server_default="ACTIVE",
            nullable=False,
        ),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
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
        sa.CheckConstraint(
            "quantity > 0",
            name=op.f("ck_inventory_reservations_positive_quantity"),
        ),
        sa.ForeignKeyConstraint(
            ["inventory_id"],
            ["inventories.id"],
            name=op.f("fk_inventory_reservations_inventory_id_inventories"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_inventory_reservations_user_id_users"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_inventory_reservations")),
    )
    op.create_index(
        op.f("ix_inventory_reservations_expires_at"),
        "inventory_reservations",
        ["expires_at"],
        unique=False,
    )
    op.create_index(
        op.f("ix_inventory_reservations_idempotency_key"),
        "inventory_reservations",
        ["idempotency_key"],
        unique=True,
    )
    op.create_index(
        op.f("ix_inventory_reservations_inventory_id"),
        "inventory_reservations",
        ["inventory_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_inventory_reservations_status"),
        "inventory_reservations",
        ["status"],
        unique=False,
    )
    op.create_index(
        "ix_inventory_reservations_status_expires",
        "inventory_reservations",
        ["status", "expires_at"],
        unique=False,
    )
    op.create_index(
        "ix_inventory_reservations_user_created",
        "inventory_reservations",
        ["user_id", "created_at"],
        unique=False,
    )
    op.create_index(
        op.f("ix_inventory_reservations_user_id"),
        "inventory_reservations",
        ["user_id"],
        unique=False,
    )

    op.create_table(
        "inventory_movements",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("inventory_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column(
            "movement_type",
            sa.Enum(
                "STOCK_ADDED",
                "STOCK_REMOVED",
                "STOCK_RESERVED",
                "RESERVATION_RELEASED",
                "STOCK_SOLD",
                "STOCK_ADJUSTED",
                name="inventory_movement_type",
                native_enum=False,
                create_constraint=True,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("reference_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("reason", sa.String(length=500), nullable=False),
        sa.Column("created_by", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "quantity <> 0",
            name=op.f("ck_inventory_movements_non_zero_quantity"),
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_inventory_movements_created_by_users"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["inventory_id"],
            ["inventories.id"],
            name=op.f("fk_inventory_movements_inventory_id_inventories"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_inventory_movements")),
    )
    op.create_index(
        op.f("ix_inventory_movements_created_by"),
        "inventory_movements",
        ["created_by"],
        unique=False,
    )
    op.create_index(
        "ix_inventory_movements_inventory_created",
        "inventory_movements",
        ["inventory_id", "created_at"],
        unique=False,
    )
    op.create_index(
        op.f("ix_inventory_movements_inventory_id"),
        "inventory_movements",
        ["inventory_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_inventory_movements_movement_type"),
        "inventory_movements",
        ["movement_type"],
        unique=False,
    )
    op.create_index(
        op.f("ix_inventory_movements_reference_id"),
        "inventory_movements",
        ["reference_id"],
        unique=False,
    )


def downgrade() -> None:
    """Revert schema changes for this revision."""
    op.drop_index(
        op.f("ix_inventory_movements_reference_id"),
        table_name="inventory_movements",
    )
    op.drop_index(
        op.f("ix_inventory_movements_movement_type"),
        table_name="inventory_movements",
    )
    op.drop_index(
        op.f("ix_inventory_movements_inventory_id"),
        table_name="inventory_movements",
    )
    op.drop_index(
        "ix_inventory_movements_inventory_created",
        table_name="inventory_movements",
    )
    op.drop_index(
        op.f("ix_inventory_movements_created_by"),
        table_name="inventory_movements",
    )
    op.drop_table("inventory_movements")

    op.drop_index(
        op.f("ix_inventory_reservations_user_id"),
        table_name="inventory_reservations",
    )
    op.drop_index(
        "ix_inventory_reservations_user_created",
        table_name="inventory_reservations",
    )
    op.drop_index(
        "ix_inventory_reservations_status_expires",
        table_name="inventory_reservations",
    )
    op.drop_index(
        op.f("ix_inventory_reservations_status"),
        table_name="inventory_reservations",
    )
    op.drop_index(
        op.f("ix_inventory_reservations_inventory_id"),
        table_name="inventory_reservations",
    )
    op.drop_index(
        op.f("ix_inventory_reservations_idempotency_key"),
        table_name="inventory_reservations",
    )
    op.drop_index(
        op.f("ix_inventory_reservations_expires_at"),
        table_name="inventory_reservations",
    )
    op.drop_table("inventory_reservations")

    op.drop_index(
        op.f("ix_inventories_product_id"),
        table_name="inventories",
    )
    op.drop_table("inventories")
