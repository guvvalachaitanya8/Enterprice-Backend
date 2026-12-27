"""Real PostgreSQL concurrency integration tests for transactional checkout.

SQLite does not implement PostgreSQL ``SELECT ... FOR UPDATE`` locking identically
to PostgreSQL. Run these tests against a dedicated PostgreSQL test database:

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
from app.models.inventory_reservation import (
    InventoryReservation,
    ReservationStatus,
)
from app.models.order import Order
from app.models.product import Product
from app.models.user import User, UserRole
from app.schemas.address import AddressSnapshot
from app.schemas.checkout import CheckoutRequest
from app.services.checkout_service import CheckoutConflictError, CheckoutService

PG_TEST_URL = os.getenv("TEST_POSTGRES_DATABASE_URL")

pytestmark = [
    pytest.mark.postgres_integration,
    pytest.mark.skipif(
        not PG_TEST_URL,
        reason="Set TEST_POSTGRES_DATABASE_URL to run PostgreSQL concurrency tests.",
    ),
]

_ADDR = AddressSnapshot(
    full_name="PG Buyer",
    phone="9876543210",
    address_line_1="100 PG Avenue",
    city="Hyderabad",
    state="Telangana",
    postal_code="500001",
    country="India",
)


async def _seed_user_with_cart(
    session: AsyncSession,
    *,
    product_id: uuid.UUID,
    unit_price: Decimal,
    quantity: int,
) -> uuid.UUID:
    suffix = uuid.uuid4().hex[:8]
    user = User(
        full_name="PG Checkout User",
        email=f"pg-co-{suffix}@example.com",
        hashed_password=hash_password("StrongPass!123"),
        role=UserRole.CUSTOMER,
    )
    session.add(user)
    await session.flush()

    cart = Cart(user_id=user.id, status=CartStatus.ACTIVE)
    session.add(cart)
    await session.flush()

    session.add(
        CartItem(
            cart_id=cart.id,
            product_id=product_id,
            quantity=quantity,
            unit_price=unit_price,
        )
    )
    await session.flush()
    return user.id


async def test_postgresql_concurrent_duplicate_checkout_creates_one_order() -> None:
    """Simultaneous identical checkout calls return one order with no duplicates."""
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
        async with factory() as setup:
            suffix = uuid.uuid4().hex[:8]
            cat = Category(name=f"PG CO Cat {suffix}", slug=f"pg-co-cat-{suffix}")
            setup.add(cat)
            await setup.flush()
            prod = Product(
                name=f"PG CO Prod {suffix}",
                slug=f"pg-co-prod-{suffix}",
                description="PG checkout test",
                short_description="PG checkout",
                sku=f"PGCO-{suffix.upper()}",
                category_id=cat.id,
                price=Decimal("250.00"),
            )
            setup.add(prod)
            await setup.flush()
            setup.add(
                Inventory(
                    product_id=prod.id,
                    quantity_available=5,
                    quantity_reserved=0,
                    reorder_level=1,
                )
            )
            user_id = await _seed_user_with_cart(
                setup,
                product_id=prod.id,
                unit_price=Decimal("250.00"),
                quantity=2,
            )
            await setup.commit()

        payload = CheckoutRequest(shipping_address=_ADDR, customer_note="Concurrent")
        idem_key = f"pg-dup-{uuid.uuid4().hex[:8]}"

        async def _run_checkout() -> str:
            async with factory() as session:
                user = (
                    await session.execute(select(User).where(User.id == user_id))
                ).scalar_one()
                order, _ = await CheckoutService(session).checkout(
                    user=user,
                    payload=payload,
                    idempotency_key=idem_key,
                )
                return str(order.id)

        order_ids = await asyncio.gather(_run_checkout(), _run_checkout())
        assert order_ids[0] == order_ids[1]

        async with factory() as verify:
            orders = (
                (await verify.execute(select(Order).where(Order.user_id == user_id)))
                .scalars()
                .all()
            )
            assert len(orders) == 1
            assert orders[0].total_amount == Decimal("500.00")

            reservations = (
                (
                    await verify.execute(
                        select(InventoryReservation).where(
                            InventoryReservation.order_id == orders[0].id
                        )
                    )
                )
                .scalars()
                .all()
            )
            assert len(reservations) == 1
            assert reservations[0].quantity == 2
            assert reservations[0].status == ReservationStatus.ACTIVE
    finally:
        await engine.dispose()


async def test_postgresql_concurrent_competing_checkouts_prevent_overselling() -> None:
    """Two users checking out 2 units with 3 in stock: one wins, one rolls back."""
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
        async with factory() as setup:
            suffix = uuid.uuid4().hex[:8]
            cat = Category(name=f"PG Race Cat {suffix}", slug=f"pg-race-cat-{suffix}")
            setup.add(cat)
            await setup.flush()
            prod = Product(
                name=f"PG Race Prod {suffix}",
                slug=f"pg-race-prod-{suffix}",
                description="PG race test",
                short_description="PG race",
                sku=f"PGRACE-{suffix.upper()}",
                category_id=cat.id,
                price=Decimal("100.00"),
            )
            setup.add(prod)
            await setup.flush()
            inv = Inventory(
                product_id=prod.id,
                quantity_available=3,
                quantity_reserved=0,
                reorder_level=1,
            )
            setup.add(inv)
            user_a = await _seed_user_with_cart(
                setup,
                product_id=prod.id,
                unit_price=Decimal("100.00"),
                quantity=2,
            )
            user_b = await _seed_user_with_cart(
                setup,
                product_id=prod.id,
                unit_price=Decimal("100.00"),
                quantity=2,
            )
            await setup.commit()

        payload = CheckoutRequest(shipping_address=_ADDR)

        async def _attempt(uid: uuid.UUID, key: str) -> str:
            async with factory() as session:
                user = (
                    await session.execute(select(User).where(User.id == uid))
                ).scalar_one()
                try:
                    await CheckoutService(session).checkout(
                        user=user,
                        payload=payload,
                        idempotency_key=key,
                    )
                    return "ok"
                except CheckoutConflictError:
                    return "conflict"

        outcomes = await asyncio.gather(
            _attempt(user_a, f"race-a-{uuid.uuid4().hex[:8]}"),
            _attempt(user_b, f"race-b-{uuid.uuid4().hex[:8]}"),
        )
        assert sorted(outcomes) == ["conflict", "ok"]

        async with factory() as verify:
            inv_row = (
                await verify.execute(select(Inventory).where(Inventory.id == inv.id))
            ).scalar_one()
            assert inv_row.quantity_reserved == 2
            assert inv_row.sellable_stock == 1

            orders = (
                (
                    await verify.execute(
                        select(Order).where(Order.user_id.in_([user_a, user_b]))
                    )
                )
                .scalars()
                .all()
            )
            assert len(orders) == 1
            assert orders[0].total_amount == Decimal("200.00")

            loser_id = user_b if orders[0].user_id == user_a else user_a
            loser_cart = (
                await verify.execute(select(Cart).where(Cart.user_id == loser_id))
            ).scalar_one()
            assert loser_cart.status == CartStatus.ACTIVE
    finally:
        await engine.dispose()
