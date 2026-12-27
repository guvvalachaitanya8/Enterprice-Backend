"""Business logic for inventory initialization, adjustments, and low-stock queries."""

import math
import uuid

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.inventory import Inventory
from app.models.inventory_movement import MovementType
from app.repositories.inventory_repository import InventoryRepository
from app.repositories.product_repository import ProductRepository
from app.schemas.inventory import (
    InventoryAdjustRequest,
    InventoryInitializeRequest,
    InventoryResponse,
    LowStockListResponse,
    StockAdjustmentAction,
)


class InventoryError(Exception):
    """Base error for inventory domain operations."""


class InventoryNotFoundError(InventoryError):
    """Raised when a product's inventory record does not exist."""


class InventoryConflictError(InventoryError):
    """Raised on duplicate initialization or reserved-stock conflicts."""


class InventoryValidationError(InventoryError):
    """Raised on invalid adjustment quantities or missing products."""


class InventoryService:
    """Manages physical stock, audit trail movements, and low-stock reporting."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self._repo = InventoryRepository(session)
        self._product_repo = ProductRepository(session)

    async def initialize_inventory(
        self,
        *,
        product_id: uuid.UUID,
        payload: InventoryInitializeRequest,
        actor_user_id: uuid.UUID,
    ) -> Inventory:
        """Create the single inventory record for an existing product."""
        product = await self._product_repo.get_by_id(product_id, only_active=False)
        if product is None:
            raise InventoryValidationError("Referenced product does not exist.")

        if await self._repo.get_by_product_id(product_id) is not None:
            raise InventoryConflictError(
                "Inventory is already initialized for this product."
            )

        try:
            inventory = await self._repo.create(
                product_id=product_id,
                quantity_available=payload.quantity_available,
                reorder_level=payload.reorder_level,
            )
            if payload.quantity_available > 0:
                await self._repo.record_movement(
                    inventory_id=inventory.id,
                    movement_type=MovementType.STOCK_ADDED,
                    quantity=payload.quantity_available,
                    reason=payload.reason,
                    created_by=actor_user_id,
                )
            await self._session.commit()
            await self._session.refresh(inventory)
        except IntegrityError as exc:
            await self._session.rollback()
            raise InventoryConflictError(
                "Inventory is already initialized for this product."
            ) from exc

        return inventory

    async def get_inventory(self, product_id: uuid.UUID) -> Inventory:
        """Fetch the current inventory state for a product."""
        inventory = await self._repo.get_by_product_id(product_id)
        if inventory is None:
            raise InventoryNotFoundError("Inventory record was not found.")
        return inventory

    async def adjust_inventory(
        self,
        *,
        product_id: uuid.UUID,
        payload: InventoryAdjustRequest,
        actor_user_id: uuid.UUID,
    ) -> Inventory:
        """Atomically add, remove, or correct physical stock with audit logging."""
        inventory = await self._repo.get_by_product_id_for_update(product_id)
        if inventory is None:
            raise InventoryNotFoundError("Inventory record was not found.")

        current = inventory.quantity_available
        movement_type: MovementType
        movement_quantity: int

        if payload.action == StockAdjustmentAction.ADD:
            if payload.quantity <= 0:
                raise InventoryValidationError("Added quantity must be positive.")
            new_available = current + payload.quantity
            movement_type = MovementType.STOCK_ADDED
            movement_quantity = payload.quantity
        elif payload.action == StockAdjustmentAction.REMOVE:
            if payload.quantity <= 0:
                raise InventoryValidationError("Removed quantity must be positive.")
            new_available = current - payload.quantity
            movement_type = MovementType.STOCK_REMOVED
            movement_quantity = payload.quantity
        else:
            delta = payload.quantity - current
            if delta == 0:
                raise InventoryValidationError(
                    "Target quantity matches current stock; no adjustment needed."
                )
            new_available = payload.quantity
            movement_type = MovementType.STOCK_ADJUSTED
            movement_quantity = delta

        if new_available < 0:
            raise InventoryValidationError(
                "Adjustment would result in negative physical stock."
            )

        if new_available < inventory.quantity_reserved:
            raise InventoryConflictError(
                "Cannot reduce physical stock below currently reserved quantity."
            )

        inventory.quantity_available = new_available
        await self._repo.record_movement(
            inventory_id=inventory.id,
            movement_type=movement_type,
            quantity=movement_quantity,
            reason=payload.reason,
            created_by=actor_user_id,
        )

        try:
            await self._session.commit()
            await self._session.refresh(inventory)
        except IntegrityError as exc:
            await self._session.rollback()
            raise InventoryConflictError(
                "Inventory adjustment violated stock constraints."
            ) from exc

        return inventory

    async def list_low_stock(
        self,
        *,
        page: int = 1,
        page_size: int = 20,
    ) -> LowStockListResponse:
        """Return paginated inventory items at or below their reorder level."""
        items, total = await self._repo.list_low_stock(page=page, page_size=page_size)
        total_pages = math.ceil(total / page_size) if total > 0 else 0
        return LowStockListResponse(
            items=[InventoryResponse.model_validate(item) for item in items],
            total=total,
            page=page,
            page_size=page_size,
            total_pages=total_pages,
        )
