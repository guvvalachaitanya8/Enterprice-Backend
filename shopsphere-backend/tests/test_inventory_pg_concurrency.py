"""Real PostgreSQL concurrency integration tests for row-level stock locking.

SQLite does not implement PostgreSQL ``SELECT ... FOR UPDATE`` semantics.
Run these tests against a dedicated PostgreSQL test database:

    $env:TEST_POSTGRES_DATABASE_URL = (
        "postgresql+psycopg://shopsphere_user:YOUR_PASS@localhost:5432/shopsphere_test_db"
    )
    pytest -m postgres_integration
"""

import asyncio
import os
import sys
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.security import hash_password
from app.db.base import Base
from app.models.category import Category
from app.models.inventory import Inventory
from app.models.inventory_movement import InventoryMovement, MovementType
from app.models.inventory_reservation import (
    InventoryReservation,
    ReservationStatus,
)
from app.models.product import Product
from app.models.user import User, UserRole
from app.schemas.reservation import ReserveStockRequest
from app.services.reservation_service import (
    InsufficientStockError,
    ReservationService,
)

PG_TEST_URL = os.getenv("TEST_POSTGRES_DATABASE_URL")

pytestmark = [
    pytest.mark.postgres_integration,
    pytest.mark.skipif(
        not PG_TEST_URL,
        reason="Set TEST_POSTGRES_DATABASE_URL to run PostgreSQL concurrency tests.",
    ),
]


async def _seed_scenario(
    session: AsyncSession,
    *,
    available: int = 10,
    already_reserved: int = 7,
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    suffix = uuid.uuid4().hex[:8]
    user_a = User(
        full_name="Customer A",
        email=f"pg-a-{suffix}@example.com",
        hashed_password=hash_password("StrongPass!123"),
        role=UserRole.CUSTOMER,
    )
    user_b = User(
        full_name="Customer B",
        email=f"pg-b-{suffix}@example.com",
        hashed_password=hash_password("StrongPass!123"),
        role=UserRole.CUSTOMER,
    )
    category = Category(name=f"PG Cat {suffix}", slug=f"pg-cat-{suffix}")
    session.add_all([user_a, user_b, category])
    await session.flush()

    product = Product(
        name=f"PG Product {suffix}",
        slug=f"pg-prod-{suffix}",
        description="Concurrency test product",
        short_description="Concurrency test",
        sku=f"PG-{suffix.upper()}",
        category_id=category.id,
        price="1000.00",
    )
    session.add(product)
    await session.flush()

    inventory = Inventory(
        product_id=product.id,
        quantity_available=available,
        quantity_reserved=already_reserved,
        reorder_level=2,
    )
    session.add(inventory)
    await session.commit()
    return product.id, user_a.id, user_b.id


async def test_postgresql_concurrent_reservations_prevent_overselling() -> None:
    """Simultaneous 2-unit holds when 3 remain: exactly one succeeds."""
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
            product_id, user_a_id, user_b_id = await _seed_scenario(
                setup_session,
                available=10,
                already_reserved=7,
            )

        async def _attempt(user_id: uuid.UUID, key: str) -> str:
            async with factory() as session:
                user = (
                    await session.execute(select(User).where(User.id == user_id))
                ).scalar_one()
                svc = ReservationService(session)
                try:
                    await svc.reserve_stock(
                        product_id=product_id,
                        payload=ReserveStockRequest(quantity=2, idempotency_key=key),
                        user=user,
                    )
                    return "ok"
                except InsufficientStockError:
                    await session.rollback()
                    return "insufficient"

        results = await asyncio.gather(
            _attempt(user_a_id, f"pg-idem-a-{uuid.uuid4().hex[:8]}"),
            _attempt(user_b_id, f"pg-idem-b-{uuid.uuid4().hex[:8]}"),
        )
        assert sorted(results) == ["insufficient", "ok"]

        async with factory() as verify_session:
            inv = (
                await verify_session.execute(
                    select(Inventory).where(Inventory.product_id == product_id)
                )
            ).scalar_one()
            assert inv.quantity_available == 10
            assert inv.quantity_reserved == 9
            assert inv.sellable_stock == 1

            reservations = (
                (
                    await verify_session.execute(
                        select(InventoryReservation).where(
                            InventoryReservation.inventory_id == inv.id
                        )
                    )
                )
                .scalars()
                .all()
            )
            assert len(reservations) == 1
            assert reservations[0].status == ReservationStatus.ACTIVE

            movements = (
                (
                    await verify_session.execute(
                        select(InventoryMovement).where(
                            InventoryMovement.inventory_id == inv.id,
                            InventoryMovement.movement_type
                            == MovementType.STOCK_RESERVED,
                        )
                    )
                )
                .scalars()
                .all()
            )
            assert len(movements) == 1
    finally:
        await engine.dispose()


async def test_postgresql_concurrent_expiration_workers_do_not_double_release() -> None:
    """Two simultaneous cleanup workers release an expired hold exactly once."""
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
            product_id, user_a_id, _ = await _seed_scenario(
                setup_session,
                available=5,
                already_reserved=0,
            )
            inv = (
                await setup_session.execute(
                    select(Inventory).where(Inventory.product_id == product_id)
                )
            ).scalar_one()
            inv.quantity_reserved = 3
            res = InventoryReservation(
                inventory_id=inv.id,
                user_id=user_a_id,
                quantity=3,
                status=ReservationStatus.ACTIVE,
                idempotency_key=f"pg-exp-{uuid.uuid4().hex[:8]}",
                expires_at=datetime.now(UTC) - timedelta(minutes=10),
            )
            setup_session.add(res)
            await setup_session.commit()

        async def _worker() -> int:
            async with factory() as session:
                return await ReservationService(session).expire_stale_reservations()

        counts = await asyncio.gather(_worker(), _worker())
        assert sum(counts) == 1

        async with factory() as verify_session:
            inv = (
                await verify_session.execute(
                    select(Inventory).where(Inventory.product_id == product_id)
                )
            ).scalar_one()
            assert inv.quantity_reserved == 0
    finally:
        await engine.dispose()
