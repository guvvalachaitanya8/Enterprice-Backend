"""Database repository for Inventory and InventoryMovement operations."""

import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.inventory import Inventory
from app.models.inventory_movement import InventoryMovement, MovementType


class InventoryRepository:
    """Encapsulates parameterized async SQLAlchemy queries for inventory."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_by_id(self, inventory_id: uuid.UUID) -> Inventory | None:
        """Fetch an inventory record by primary key."""
        result = await self._session.execute(
            select(Inventory).where(Inventory.id == inventory_id)
        )
        return result.scalar_one_or_none()

    async def get_by_id_for_update(self, inventory_id: uuid.UUID) -> Inventory | None:
        """Lock and fetch an inventory record by primary key."""
        stmt = select(Inventory).where(Inventory.id == inventory_id).with_for_update()
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_product_id(self, product_id: uuid.UUID) -> Inventory | None:
        """Fetch an inventory record by product ID."""
        result = await self._session.execute(
            select(Inventory).where(Inventory.product_id == product_id)
        )
        return result.scalar_one_or_none()

    async def get_by_product_id_for_update(
        self,
        product_id: uuid.UUID,
    ) -> Inventory | None:
        """Lock and fetch an inventory record by product ID.

        On PostgreSQL, ``SELECT ... FOR UPDATE`` serializes concurrent stock
        reservations and adjustments targeting the same product.
        """
        stmt = (
            select(Inventory)
            .where(Inventory.product_id == product_id)
            .with_for_update()
        )
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def create(
        self,
        *,
        product_id: uuid.UUID,
        quantity_available: int,
        reorder_level: int,
    ) -> Inventory:
        """Create a new inventory record for a product."""
        inventory = Inventory(
            product_id=product_id,
            quantity_available=quantity_available,
            quantity_reserved=0,
            reorder_level=reorder_level,
        )
        self._session.add(inventory)
        await self._session.flush()
        await self._session.refresh(inventory)
        return inventory

    async def record_movement(
        self,
        *,
        inventory_id: uuid.UUID,
        movement_type: MovementType,
        quantity: int,
        reason: str,
        created_by: uuid.UUID,
        reference_id: uuid.UUID | None = None,
    ) -> InventoryMovement:
        """Append an auditable inventory movement inside the active transaction."""
        movement = InventoryMovement(
            inventory_id=inventory_id,
            movement_type=movement_type,
            quantity=quantity,
            reference_id=reference_id,
            reason=reason,
            created_by=created_by,
        )
        self._session.add(movement)
        await self._session.flush()
        return movement

    async def list_low_stock(
        self,
        *,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[Inventory], int]:
        """Return inventory records where sellable stock <= reorder level."""
        sellable_expr = Inventory.quantity_available - Inventory.quantity_reserved
        condition = sellable_expr <= Inventory.reorder_level

        count_stmt = select(func.count(Inventory.id)).where(condition)
        total = int((await self._session.execute(count_stmt)).scalar_one())

        offset = (page - 1) * page_size
        items_stmt = (
            select(Inventory)
            .where(condition)
            .order_by(sellable_expr.asc(), Inventory.id.asc())
            .offset(offset)
            .limit(page_size)
        )
        items = list((await self._session.execute(items_stmt)).scalars().all())
        return items, total
