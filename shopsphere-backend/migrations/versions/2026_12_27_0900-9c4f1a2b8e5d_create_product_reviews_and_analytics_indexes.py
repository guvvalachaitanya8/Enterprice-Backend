"""create product_reviews table and analytics supporting indexes

Revision ID: 9c4f1a2b8e5d
Revises: 7b2e4c9a1d3f
Create Date: 2026-12-27 09:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "9c4f1a2b8e5d"
down_revision: str | None = "7b2e4c9a1d3f"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create product_reviews table, constraints, and analytics indexes."""
    op.create_table(
        "product_reviews",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("product_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("user_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("order_item_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("rating", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(length=160), nullable=True),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "PENDING",
                "PUBLISHED",
                "REJECTED",
                "HIDDEN",
                name="review_status_enum",
                native_enum=False,
                create_constraint=True,
                length=32,
            ),
            server_default=sa.text("'PENDING'"),
            nullable=False,
        ),
        sa.Column(
            "verified_purchase",
            sa.Boolean(),
            server_default=sa.text("false"),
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
            "rating >= 1 AND rating <= 5",
            name=op.f("ck_product_reviews_valid_rating_range"),
        ),
        sa.ForeignKeyConstraint(
            ["order_item_id"],
            ["order_items.id"],
            name=op.f("fk_product_reviews_order_item_id_order_items"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["product_id"],
            ["products.id"],
            name=op.f("fk_product_reviews_product_id_products"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_product_reviews_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_product_reviews")),
        sa.UniqueConstraint(
            "user_id",
            "product_id",
            name="uq_product_reviews_user_product",
        ),
    )
    op.create_index(
        op.f("ix_product_reviews_order_item_id"),
        "product_reviews",
        ["order_item_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_product_reviews_product_id"),
        "product_reviews",
        ["product_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_product_reviews_status"),
        "product_reviews",
        ["status"],
        unique=False,
    )
    op.create_index(
        op.f("ix_product_reviews_user_id"),
        "product_reviews",
        ["user_id"],
        unique=False,
    )
    op.create_index(
        "ix_product_reviews_product_status_created",
        "product_reviews",
        ["product_id", "status", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_product_reviews_product_status_rating",
        "product_reviews",
        ["product_id", "status", "rating"],
        unique=False,
    )
    op.create_index(
        "ix_product_reviews_user_created",
        "product_reviews",
        ["user_id", "created_at"],
        unique=False,
    )

    # Analytics-supporting composite indexes on existing tables.
    op.create_index("ix_orders_created_at", "orders", ["created_at"], unique=False)
    op.create_index(
        "ix_orders_payment_status_created",
        "orders",
        ["payment_status", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_refunds_status_created",
        "refunds",
        ["status", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_users_role_created",
        "users",
        ["role", "created_at"],
        unique=False,
    )


def downgrade() -> None:
    """Drop analytics indexes and product_reviews table."""
    op.drop_index("ix_users_role_created", table_name="users")
    op.drop_index("ix_refunds_status_created", table_name="refunds")
    op.drop_index("ix_orders_payment_status_created", table_name="orders")
    op.drop_index("ix_orders_created_at", table_name="orders")

    op.drop_index("ix_product_reviews_user_created", table_name="product_reviews")
    op.drop_index(
        "ix_product_reviews_product_status_rating",
        table_name="product_reviews",
    )
    op.drop_index(
        "ix_product_reviews_product_status_created",
        table_name="product_reviews",
    )
    op.drop_index(op.f("ix_product_reviews_user_id"), table_name="product_reviews")
    op.drop_index(op.f("ix_product_reviews_status"), table_name="product_reviews")
    op.drop_index(op.f("ix_product_reviews_product_id"), table_name="product_reviews")
    op.drop_index(
        op.f("ix_product_reviews_order_item_id"),
        table_name="product_reviews",
    )
    op.drop_table("product_reviews")
