"""Tests for Phase 4 inventory management, reservations, lifecycle, and audit trail."""

import uuid
from datetime import UTC, datetime, timedelta

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.inventory_movement import InventoryMovement, MovementType
from app.models.inventory_reservation import (
    InventoryReservation,
    ReservationStatus,
)
from app.models.user import UserRole
from app.services.reservation_service import ReservationService
from tests.conftest import seed_user

TEST_PASSWORD = "InventoryPassword!2026"


async def _auth_headers(
    client: AsyncClient,
    session: AsyncSession,
    *,
    role: UserRole,
    email: str,
) -> tuple[dict[str, str], uuid.UUID]:
    user = await seed_user(
        session,
        full_name=f"{role.value} User",
        email=email,
        password=TEST_PASSWORD,
        role=role,
    )
    user_id = user.id
    resp = await client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": TEST_PASSWORD},
    )
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}, user_id


async def _setup_product(
    client: AsyncClient,
    admin_headers: dict[str, str],
    *,
    sku: str = "INV-PROD-001",
) -> str:
    cat = await client.post(
        "/api/v1/categories",
        json={"name": f"Cat-{sku}"},
        headers=admin_headers,
    )
    assert cat.status_code == 201
    prod = await client.post(
        "/api/v1/products",
        json={
            "name": f"Product {sku}",
            "description": "Inventory test product.",
            "short_description": "Test product.",
            "sku": sku,
            "category_id": cat.json()["id"],
            "price": "1999.00",
        },
        headers=admin_headers,
    )
    assert prod.status_code == 201
    return prod.json()["id"]


async def test_inventory_initialize_adjust_and_audit_trail(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    admin_h, _ = await _auth_headers(
        client,
        db_session,
        role=UserRole.ADMIN,
        email="inv-admin@example.com",
    )
    manager_h, _ = await _auth_headers(
        client,
        db_session,
        role=UserRole.MANAGER,
        email="inv-mgr@example.com",
    )
    customer_h, _ = await _auth_headers(
        client,
        db_session,
        role=UserRole.CUSTOMER,
        email="inv-cust@example.com",
    )

    product_id = await _setup_product(client, admin_h)

    # Customer cannot initialize or read inventory.
    assert (
        await client.post(
            f"/api/v1/inventory/{product_id}/initialize",
            json={"quantity_available": 10},
            headers=customer_h,
        )
    ).status_code == 403
    assert (
        await client.get(f"/api/v1/inventory/{product_id}", headers=customer_h)
    ).status_code == 403

    # Initialize succeeds.
    init_resp = await client.post(
        f"/api/v1/inventory/{product_id}/initialize",
        json={
            "quantity_available": 10,
            "reorder_level": 5,
            "reason": "Opening warehouse balance",
        },
        headers=admin_h,
    )
    assert init_resp.status_code == 201
    inv = init_resp.json()
    assert inv["quantity_available"] == 10
    assert inv["quantity_reserved"] == 0
    assert inv["sellable_stock"] == 10

    # Duplicate initialization rejected.
    dup = await client.post(
        f"/api/v1/inventory/{product_id}/initialize",
        json={"quantity_available": 5},
        headers=admin_h,
    )
    assert dup.status_code == 409

    # Add stock as MANAGER.
    added = await client.post(
        f"/api/v1/inventory/{product_id}/adjust",
        json={"action": "ADD", "quantity": 5, "reason": "Supplier delivery"},
        headers=manager_h,
    )
    assert added.status_code == 200
    assert added.json()["quantity_available"] == 15

    # Remove stock.
    removed = await client.post(
        f"/api/v1/inventory/{product_id}/adjust",
        json={"action": "REMOVE", "quantity": 3, "reason": "Damaged units"},
        headers=manager_h,
    )
    assert removed.status_code == 200
    assert removed.json()["quantity_available"] == 12

    # Reject negative stock result.
    negative = await client.post(
        f"/api/v1/inventory/{product_id}/adjust",
        json={"action": "REMOVE", "quantity": 50, "reason": "Too large removal"},
        headers=admin_h,
    )
    assert negative.status_code == 400

    # Require reason on adjustment.
    no_reason = await client.post(
        f"/api/v1/inventory/{product_id}/adjust",
        json={"action": "ADD", "quantity": 2, "reason": "  "},
        headers=admin_h,
    )
    assert no_reason.status_code == 422

    # Customer cannot adjust inventory.
    cust_adj = await client.post(
        f"/api/v1/inventory/{product_id}/adjust",
        json={"action": "ADD", "quantity": 1, "reason": "Unauthorized"},
        headers=customer_h,
    )
    assert cust_adj.status_code == 403

    # SET correction records signed STOCK_ADJUSTED movement.
    set_resp = await client.post(
        f"/api/v1/inventory/{product_id}/adjust",
        json={"action": "SET", "quantity": 10, "reason": "Cycle count correction"},
        headers=admin_h,
    )
    assert set_resp.status_code == 200
    assert set_resp.json()["quantity_available"] == 10

    movements = (
        (
            await db_session.execute(
                select(InventoryMovement).order_by(InventoryMovement.created_at.asc())
            )
        )
        .scalars()
        .all()
    )
    assert [m.movement_type for m in movements] == [
        MovementType.STOCK_ADDED,
        MovementType.STOCK_ADDED,
        MovementType.STOCK_REMOVED,
        MovementType.STOCK_ADJUSTED,
    ]
    assert movements[-1].quantity == -2


async def test_reservation_lifecycle_idempotency_and_reserved_stock_protection(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    admin_h, _ = await _auth_headers(
        client,
        db_session,
        role=UserRole.ADMIN,
        email="res-admin@example.com",
    )
    cust_a_h, _ = await _auth_headers(
        client,
        db_session,
        role=UserRole.CUSTOMER,
        email="res-a@example.com",
    )
    cust_b_h, _ = await _auth_headers(
        client,
        db_session,
        role=UserRole.CUSTOMER,
        email="res-b@example.com",
    )

    product_id = await _setup_product(client, admin_h, sku="RES-001")
    await client.post(
        f"/api/v1/inventory/{product_id}/initialize",
        json={"quantity_available": 10, "reorder_level": 4},
        headers=admin_h,
    )

    # Zero or negative quantity rejected.
    assert (
        await client.post(
            f"/api/v1/inventory/{product_id}/reserve",
            json={"quantity": 0, "idempotency_key": "idem-zero"},
            headers=cust_a_h,
        )
    ).status_code == 422

    # Reserve 7 units for Customer A.
    r1 = await client.post(
        f"/api/v1/inventory/{product_id}/reserve",
        json={"quantity": 7, "idempotency_key": "idem-cust-a-1"},
        headers=cust_a_h,
    )
    assert r1.status_code == 201
    res_a = r1.json()
    assert res_a["status"] == "ACTIVE"

    # Duplicate idempotency key returns identical reservation without extra deduction.
    r1_replay = await client.post(
        f"/api/v1/inventory/{product_id}/reserve",
        json={"quantity": 7, "idempotency_key": "idem-cust-a-1"},
        headers=cust_a_h,
    )
    assert r1_replay.status_code == 201
    assert r1_replay.json()["id"] == res_a["id"]

    # Another customer cannot reuse Customer A's idempotency key.
    cross_idem = await client.post(
        f"/api/v1/inventory/{product_id}/reserve",
        json={"quantity": 7, "idempotency_key": "idem-cust-a-1"},
        headers=cust_b_h,
    )
    assert cross_idem.status_code == 409

    # Low-stock check: sellable_stock = 10 - 7 = 3 <= reorder_level (4).
    low_stock = await client.get("/api/v1/inventory/low-stock", headers=admin_h)
    assert low_stock.status_code == 200
    assert low_stock.json()["total"] == 1
    assert low_stock.json()["items"][0]["sellable_stock"] == 3

    # Cannot remove physical stock below reserved quantity (7).
    remove_reserved = await client.post(
        f"/api/v1/inventory/{product_id}/adjust",
        json={"action": "REMOVE", "quantity": 5, "reason": "Try removing reserved"},
        headers=admin_h,
    )
    assert remove_reserved.status_code == 409

    # Customer B requesting 4 fails (only 3 sellable).
    insufficient = await client.post(
        f"/api/v1/inventory/{product_id}/reserve",
        json={"quantity": 4, "idempotency_key": "idem-cust-b-fail"},
        headers=cust_b_h,
    )
    assert insufficient.status_code == 409

    # Customer B cannot confirm or release Customer A's reservation.
    assert (
        await client.post(
            f"/api/v1/inventory/reservations/{res_a['id']}/confirm",
            headers=cust_b_h,
        )
    ).status_code == 403
    assert (
        await client.post(
            f"/api/v1/inventory/reservations/{res_a['id']}/release",
            headers=cust_b_h,
        )
    ).status_code == 403

    # Customer A sees their reservation under /reservations/me.
    my_res = await client.get("/api/v1/inventory/reservations/me", headers=cust_a_h)
    assert my_res.status_code == 200
    assert my_res.json()["total"] == 1

    # Confirm reservation -> deducts available (10->3) and reserved (7->0).
    confirmed = await client.post(
        f"/api/v1/inventory/reservations/{res_a['id']}/confirm",
        headers=cust_a_h,
    )
    assert confirmed.status_code == 200
    assert confirmed.json()["status"] == "CONFIRMED"

    # Repeated confirm or release rejected.
    assert (
        await client.post(
            f"/api/v1/inventory/reservations/{res_a['id']}/confirm",
            headers=cust_a_h,
        )
    ).status_code == 409
    assert (
        await client.post(
            f"/api/v1/inventory/reservations/{res_a['id']}/release",
            headers=cust_a_h,
        )
    ).status_code == 409

    inv_after = await client.get(f"/api/v1/inventory/{product_id}", headers=admin_h)
    assert inv_after.json()["quantity_available"] == 3
    assert inv_after.json()["quantity_reserved"] == 0
    assert inv_after.json()["sellable_stock"] == 3

    # Reserve 2 and manually release -> reserved returns to 0, repeated release 409.
    r2 = await client.post(
        f"/api/v1/inventory/{product_id}/reserve",
        json={"quantity": 2, "idempotency_key": "idem-cust-b-ok"},
        headers=cust_b_h,
    )
    assert r2.status_code == 201
    rel = await client.post(
        f"/api/v1/inventory/reservations/{r2.json()['id']}/release",
        headers=cust_b_h,
    )
    assert rel.status_code == 200
    assert rel.json()["status"] == "RELEASED"
    assert (
        await client.post(
            f"/api/v1/inventory/reservations/{r2.json()['id']}/release",
            headers=cust_b_h,
        )
    ).status_code == 409


async def test_expired_reservation_cannot_confirm_and_cleanup_service_releases(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    admin_h, admin_id = await _auth_headers(
        client,
        db_session,
        role=UserRole.ADMIN,
        email="exp-admin@example.com",
    )
    cust_h, _ = await _auth_headers(
        client,
        db_session,
        role=UserRole.CUSTOMER,
        email="exp-cust@example.com",
    )

    product_id = await _setup_product(client, admin_h, sku="EXP-001")
    await client.post(
        f"/api/v1/inventory/{product_id}/initialize",
        json={"quantity_available": 10},
        headers=admin_h,
    )

    # Create two reservations and manually backdate their expiry in test DB.
    r_confirm = await client.post(
        f"/api/v1/inventory/{product_id}/reserve",
        json={"quantity": 3, "idempotency_key": "idem-exp-confirm"},
        headers=cust_h,
    )
    r_sweep = await client.post(
        f"/api/v1/inventory/{product_id}/reserve",
        json={"quantity": 4, "idempotency_key": "idem-exp-sweep"},
        headers=cust_h,
    )
    assert r_confirm.status_code == 201
    assert r_sweep.status_code == 201

    past = datetime.now(UTC) - timedelta(minutes=5)
    for res_id in (uuid.UUID(r_confirm.json()["id"]), uuid.UUID(r_sweep.json()["id"])):
        rec = (
            await db_session.execute(
                select(InventoryReservation).where(InventoryReservation.id == res_id)
            )
        ).scalar_one()
        rec.expires_at = past
    await db_session.commit()

    # Confirming an expired reservation returns 409 and marks it EXPIRED.
    confirm_expired = await client.post(
        f"/api/v1/inventory/reservations/{r_confirm.json()['id']}/confirm",
        headers=cust_h,
    )
    assert confirm_expired.status_code == 409

    # Cleanup service expires remaining overdue reservation exactly once.
    service = ReservationService(db_session)
    expired_count_first = await service.expire_stale_reservations(
        actor_user_id=admin_id
    )
    expired_count_second = await service.expire_stale_reservations(
        actor_user_id=admin_id
    )
    assert expired_count_first == 1
    assert expired_count_second == 0

    inv_after = await client.get(f"/api/v1/inventory/{product_id}", headers=admin_h)
    assert inv_after.json()["quantity_available"] == 10
    assert inv_after.json()["quantity_reserved"] == 0
    assert inv_after.json()["sellable_stock"] == 10

    statuses = {
        row.status
        for row in (await db_session.execute(select(InventoryReservation)))
        .scalars()
        .all()
    }
    assert statuses == {ReservationStatus.EXPIRED}
