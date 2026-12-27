"""Inventory ORM model tracking physical and reserved stock per product."""

import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.types import Uuid

from app.db.base import Base

if TYPE_CHECKING:
    from app.models.inventory_movement import InventoryMovement
    from app.models.inventory_reservation import InventoryReservation
    from app.models.product import Product


def _utcnow() -> datetime:
    """Return the current timezone-aware UTC timestamp."""
    return datetime.now(UTC)


class Inventory(Base):
    """Per-product inventory record enforcing non-negative sellable stock.

    Definitions:
    - ``quantity_available``: total physical stock in the warehouse.
    - ``quantity_reserved``: units allocated to active reservations.
    - ``sellable_stock``: ``quantity_available - quantity_reserved``.
    """

    __tablename__ = "inventories"
    __table_args__ = (
        CheckConstraint(
            "quantity_available >= 0",
            name="non_negative_available",
        ),
        CheckConstraint(
            "quantity_reserved >= 0",
            name="non_negative_reserved",
        ),
        CheckConstraint(
            "reorder_level >= 0",
            name="non_negative_reorder_level",
        ),
        CheckConstraint(
            "quantity_reserved <= quantity_available",
            name="reserved_lte_available",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    product_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("products.id", ondelete="RESTRICT"),
        nullable=False,
        unique=True,
        index=True,
    )
    quantity_available: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    quantity_reserved: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    reorder_level: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=5,
        server_default=text("5"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        onupdate=_utcnow,
        server_default=func.now(),
    )

    product: Mapped["Product"] = relationship()
    reservations: Mapped[list["InventoryReservation"]] = relationship(
        back_populates="inventory",
    )
    movements: Mapped[list["InventoryMovement"]] = relationship(
        back_populates="inventory",
    )

    @property
    def sellable_stock(self) -> int:
        """Units available to reserve or sell without overselling."""
        return self.quantity_available - self.quantity_reserved
