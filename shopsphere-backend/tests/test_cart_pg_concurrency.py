"""Real PostgreSQL concurrency integration tests for shopping cart mutations.

SQLite does not implement PostgreSQL ``SELECT ... FOR UPDATE`` or partial unique
index contention identically to PostgreSQL. Run these tests against a dedicated
PostgreSQL test database:

    $env:TEST_POSTGRES_DATABASE_URL = (
        "postgresql+psycopg://shopsphere_user:YOUR_PASS@localhost:5432/shopsphere_test_db"
    )
    pytest -m postgres_integration
"""

import asyncio
import os
import sys
import uuid
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.security import hash_password
from app.db.base import Base
from app.models.cart import Cart, CartStatus
from app.models.cart_item import CartItem
from app.models.category import Category
from app.models.inventory import Inventory
from app.models.product import Product
from app.models.user import User, UserRole
from app.schemas.cart import CartItemAddRequest
from app.services.cart_service import CartService

PG_TEST_URL = os.getenv("TEST_POSTGRES_DATABASE_URL")

pytestmark = [
    pytest.mark.postgres_integration,
    pytest.mark.skipif(
        not PG_TEST_URL,
        reason="Set TEST_POSTGRES_DATABASE_URL to run PostgreSQL concurrency tests.",
    ),
]


async def _seed_user_and_product(
    session: AsyncSession,
    *,
    stock: int = 20,
) -> tuple[uuid.UUID, uuid.UUID]:
    suffix = uuid.uuid4().hex[:8]
    user = User(
        full_name="Cart PG Customer",
        email=f"pg-cart-{suffix}@example.com",
        hashed_password=hash_password("StrongPass!123"),
        role=UserRole.CUSTOMER,
    )
    category = Category(name=f"PG Cart Cat {suffix}", slug=f"pg-cart-cat-{suffix}")
    session.add_all([user, category])
    await session.flush()

    product = Product(
        name=f"PG Cart Product {suffix}",
        slug=f"pg-cart-prod-{suffix}",
        description="Cart concurrency test product",
        short_description="Cart concurrency",
        sku=f"PGCART-{suffix.upper()}",
        category_id=category.id,
        price=Decimal("49.99"),
    )
    session.add(product)
    await session.flush()

    inventory = Inventory(
        product_id=product.id,
        quantity_available=stock,
        quantity_reserved=0,
        reorder_level=2,
    )
    session.add(inventory)
    await session.commit()
    return user.id, product.id


async def test_postgresql_concurrent_same_product_adds_produce_single_item() -> None:
    """Simultaneous adds of the same product sum cleanly without duplicates."""
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

    assert PG_TEST_URL is not None
    engine = create_async_engine(PG_TEST_URL, pool_pre_ping=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    factory = async_sessionmaker(
        bind=engine,
        class_=AsyncSession,
        expire_on_commit=False,
    )
    try:
        async with factory() as setup_session:
            user_id, product_id = await _seed_user_and_product(setup_session, stock=20)

        async def _add_once(qty: int) -> None:
            async with factory() as session:
                user = (
                    await session.execute(select(User).where(User.id == user_id))
                ).scalar_one()
                svc = CartService(session)
                await svc.add_item(
                    user=user,
                    payload=CartItemAddRequest(product_id=product_id, quantity=qty),
                )

        await asyncio.gather(_add_once(2), _add_once(3))

        async with factory() as verify_session:
            carts = (
                (
                    await verify_session.execute(
                        select(Cart).where(
                            Cart.user_id == user_id,
                            Cart.status == CartStatus.ACTIVE,
                        )
                    )
                )
                .scalars()
                .all()
            )
            assert len(carts) == 1

            items = (
                (
                    await verify_session.execute(
                        select(CartItem).where(CartItem.cart_id == carts[0].id)
                    )
                )
                .scalars()
                .all()
            )
            assert len(items) == 1
            assert items[0].quantity == 5
            assert items[0].unit_price == Decimal("49.99")
    finally:
        await engine.dispose()


async def test_postgresql_concurrent_first_get_cart_creates_one_active_cart() -> None:
    """Simultaneous first-time get_cart calls create exactly one ACTIVE cart."""
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

    assert PG_TEST_URL is not None
    engine = create_async_engine(PG_TEST_URL, pool_pre_ping=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    factory = async_sessionmaker(
        bind=engine,
        class_=AsyncSession,
        expire_on_commit=False,
    )
    try:
        async with factory() as setup_session:
            user_id, _ = await _seed_user_and_product(setup_session)

        async def _fetch() -> uuid.UUID:
            async with factory() as session:
                user = (
                    await session.execute(select(User).where(User.id == user_id))
                ).scalar_one()
                cart = await CartService(session).get_cart(user)
                return cart.id

        cart_ids = await asyncio.gather(_fetch(), _fetch())
        assert cart_ids[0] == cart_ids[1]

        async with factory() as verify_session:
            carts = (
                (
                    await verify_session.execute(
                        select(Cart).where(
                            Cart.user_id == user_id,
                            Cart.status == CartStatus.ACTIVE,
                        )
                    )
                )
                .scalars()
                .all()
            )
            assert len(carts) == 1
    finally:
        await engine.dispose()
