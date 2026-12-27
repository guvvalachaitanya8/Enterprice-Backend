"""Database repository for Cart and CartItem persistence and locking."""

import uuid
from decimal import Decimal

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.cart import Cart, CartStatus
from app.models.cart_item import CartItem
from app.models.product import Product


class CartRepository:
    """Encapsulates parameterized async SQLAlchemy queries for carts."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_active_cart_by_user(
        self,
        user_id: uuid.UUID,
        *,
        with_items: bool = False,
    ) -> Cart | None:
        """Fetch a user's ACTIVE cart, optionally eager-loading items and images."""
        stmt = select(Cart).where(
            Cart.user_id == user_id,
            Cart.status == CartStatus.ACTIVE,
        )
        if with_items:
            stmt = stmt.options(
                selectinload(Cart.items)
                .selectinload(CartItem.product)
                .selectinload(Product.images),
                selectinload(Cart.items)
                .selectinload(CartItem.product)
                .selectinload(Product.category),
            )
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_cart_for_update(self, cart_id: uuid.UUID) -> Cart | None:
        """Lock a cart row via SELECT ... FOR UPDATE to serialize mutations."""
        stmt = select(Cart).where(Cart.id == cart_id).with_for_update()
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def create_active_cart(self, user_id: uuid.UUID) -> Cart:
        """Insert a new ACTIVE cart record for ``user_id``."""
        cart = Cart(user_id=user_id, status=CartStatus.ACTIVE)
        self._session.add(cart)
        await self._session.flush()
        return cart

    async def get_item_by_cart_and_product_for_update(
        self,
        cart_id: uuid.UUID,
        product_id: uuid.UUID,
    ) -> CartItem | None:
        """Lock and fetch a cart item matching ``(cart_id, product_id)``."""
        stmt = (
            select(CartItem)
            .where(
                CartItem.cart_id == cart_id,
                CartItem.product_id == product_id,
            )
            .with_for_update()
        )
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_item_by_id_and_cart_for_update(
        self,
        item_id: uuid.UUID,
        cart_id: uuid.UUID,
    ) -> CartItem | None:
        """Lock and fetch an item strictly scoped to the caller's cart."""
        stmt = (
            select(CartItem)
            .where(
                CartItem.id == item_id,
                CartItem.cart_id == cart_id,
            )
            .with_for_update()
        )
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def add_item(
        self,
        *,
        cart_id: uuid.UUID,
        product_id: uuid.UUID,
        quantity: int,
        unit_price: Decimal,
    ) -> CartItem:
        """Insert a new CartItem row."""
        item = CartItem(
            cart_id=cart_id,
            product_id=product_id,
            quantity=quantity,
            unit_price=unit_price,
        )
        self._session.add(item)
        await self._session.flush()
        return item

    async def delete_item(self, item: CartItem) -> None:
        """Delete a single CartItem row."""
        await self._session.delete(item)
        await self._session.flush()

    async def clear_cart_items(self, cart_id: uuid.UUID) -> int:
        """Remove all items belonging to ``cart_id`` while preserving the cart."""
        stmt = delete(CartItem).where(CartItem.cart_id == cart_id)
        result = await self._session.execute(stmt)
        await self._session.flush()
        return int(result.rowcount or 0)
