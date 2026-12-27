"""Tests for Phase 6 checkout, idempotency, order lifecycle, and RBAC."""

import uuid
from decimal import Decimal

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.cart import Cart, CartStatus
from app.models.inventory import Inventory
from app.models.inventory_movement import InventoryMovement, MovementType
from app.models.inventory_reservation import (
    InventoryReservation,
    ReservationStatus,
)
from app.models.order import Order, OrderStatus, PaymentStatus
from app.models.order_status_history import OrderStatusHistory
from app.models.user import UserRole
from app.services.order_state_machine import (
    InvalidOrderTransitionError,
    OrderStateMachine,
)
from tests.conftest import seed_user

TEST_PASSWORD = "CheckoutPassword!2026"

INDIA_ADDRESS = {
    "full_name": "Customer Name",
    "phone": "9876543210",
    "address_line_1": "Example Street 12",
    "address_line_2": None,
    "city": "Hyderabad",
    "state": "Telangana",
    "postal_code": "500001",
    "country": "India",
}

ALT_INTL_ADDRESS = {
    "full_name": "Global Buyer",
    "phone": "+44 20 7946 0958",
    "address_line_1": "10 Downing Street",
    "address_line_2": "Flat B",
    "city": "London",
    "state": "Greater London",
    "postal_code": "SW1A 1AA",
    "country": "United Kingdom",
}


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


async def _create_category(
    client: AsyncClient,
    admin_headers: dict[str, str],
    *,
    name: str,
) -> str:
    resp = await client.post(
        "/api/v1/categories",
        json={"name": name},
        headers=admin_headers,
    )
    assert resp.status_code == 201
    return resp.json()["id"]


async def _create_product_with_stock(
    client: AsyncClient,
    admin_headers: dict[str, str],
    *,
    category_id: str,
    sku: str,
    name: str | None = None,
    price: str = "19.99",
    stock: int | None = 10,
    is_active: bool = True,
    currency: str = "INR",
) -> str:
    resp = await client.post(
        "/api/v1/products",
        json={
            "name": name or f"Product {sku}",
            "description": "Order test product.",
            "short_description": "Order test item.",
            "sku": sku,
            "category_id": category_id,
            "price": price,
            "currency": currency,
            "is_active": is_active,
        },
        headers=admin_headers,
    )
    assert resp.status_code == 201
    product_id = resp.json()["id"]

    if stock is not None:
        inv_resp = await client.post(
            f"/api/v1/inventory/{product_id}/initialize",
            json={"quantity_available": stock, "reorder_level": 2},
            headers=admin_headers,
        )
        assert inv_resp.status_code == 201
    return product_id


def _checkout_payload(
    *,
    shipping: dict | None = None,
    billing: dict | None = None,
    note: str | None = "Please deliver carefully",
) -> dict:
    return {
        "shipping_address": shipping or INDIA_ADDRESS,
        "billing_address": billing,
        "customer_note": note,
    }


async def test_checkout_success_snapshots_totals_and_cart_conversion(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    admin_h, _ = await _auth_headers(
        client, db_session, role=UserRole.ADMIN, email="co-admin-1@example.com"
    )
    cust_h, _ = await _auth_headers(
        client, db_session, role=UserRole.CUSTOMER, email="co-cust-1@example.com"
    )

    cat_id = await _create_category(client, admin_h, name="Checkout Electronics")
    prod_a = await _create_product_with_stock(
        client,
        admin_h,
        category_id=cat_id,
        sku="CO-A1",
        name="Original Keyboard",
        price="199.99",
        stock=10,
    )
    prod_b = await _create_product_with_stock(
        client,
        admin_h,
        category_id=cat_id,
        sku="CO-B1",
        name="Original Mouse",
        price="49.50",
        stock=5,
    )

    cart_a = await client.post(
        "/api/v1/cart/items",
        json={"product_id": prod_a, "quantity": 2},
        headers=cust_h,
    )
    assert cart_a.status_code == 200
    cart_id = cart_a.json()["id"]

    await client.post(
        "/api/v1/cart/items",
        json={"product_id": prod_b, "quantity": 1},
        headers=cust_h,
    )

    # Price changes before checkout: checkout must use CURRENT DB price (225.00).
    await client.patch(
        f"/api/v1/products/{prod_a}",
        json={"price": "225.00"},
        headers=admin_h,
    )

    resp = await client.post(
        "/api/v1/checkout",
        json=_checkout_payload(billing=ALT_INTL_ADDRESS),
        headers={**cust_h, "Idempotency-Key": "co-key-success-1"},
    )
    assert resp.status_code == 201
    order = resp.json()
    assert order["order_number"].startswith("ORD-")
    assert order["status"] == "PENDING"
    assert order["payment_status"] == "UNPAID"
    assert order["currency"] == "INR"
    # 2 * 225.00 + 1 * 49.50 = 499.50
    assert Decimal(order["subtotal"]) == Decimal("499.50")
    assert Decimal(order["discount_amount"]) == Decimal("0.00")
    assert Decimal(order["tax_amount"]) == Decimal("0.00")
    assert Decimal(order["shipping_amount"]) == Decimal("0.00")
    assert Decimal(order["total_amount"]) == Decimal("499.50")
    assert order["shipping_address"]["postal_code"] == "500001"
    assert order["billing_address"]["country"] == "United Kingdom"
    assert order["customer_note"] == "Please deliver carefully"
    assert len(order["items"]) == 2
    assert len(order["status_history"]) == 1
    assert order["status_history"][0]["previous_status"] is None
    assert order["status_history"][0]["new_status"] == "PENDING"

    # Cart is converted; fetching cart gives a fresh empty ACTIVE cart.
    old_cart = (
        await db_session.execute(select(Cart).where(Cart.id == uuid.UUID(cart_id)))
    ).scalar_one()
    assert old_cart.status == CartStatus.CONVERTED

    fresh_cart = await client.get("/api/v1/cart", headers=cust_h)
    assert fresh_cart.status_code == 200
    assert fresh_cart.json()["id"] != cart_id
    assert fresh_cart.json()["items"] == []

    # Both inventory items reserved and linked to the order.
    order_uuid = uuid.UUID(order["id"])
    reservations = (
        (
            await db_session.execute(
                select(InventoryReservation).where(
                    InventoryReservation.order_id == order_uuid
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(reservations) == 2
    assert all(r.status == ReservationStatus.ACTIVE for r in reservations)

    inv_a = (
        await db_session.execute(
            select(Inventory).where(Inventory.product_id == uuid.UUID(prod_a))
        )
    ).scalar_one()
    inv_b = (
        await db_session.execute(
            select(Inventory).where(Inventory.product_id == uuid.UUID(prod_b))
        )
    ).scalar_one()
    assert inv_a.quantity_reserved == 2
    assert inv_b.quantity_reserved == 1

    # Later catalogue rename/reprice does NOT mutate historical order item snapshots.
    await client.patch(
        f"/api/v1/products/{prod_a}",
        json={"name": "Renamed Keyboard V2", "price": "999.00"},
        headers=admin_h,
    )
    fetched = await client.get(f"/api/v1/orders/{order['id']}", headers=cust_h)
    assert fetched.status_code == 200
    by_sku = {i["sku_snapshot"]: i for i in fetched.json()["items"]}
    assert by_sku["CO-A1"]["product_name_snapshot"] == "Original Keyboard"
    assert Decimal(by_sku["CO-A1"]["unit_price"]) == Decimal("225.00")
    assert Decimal(fetched.json()["total_amount"]) == Decimal("499.50")


async def test_checkout_rejections_and_no_partial_reservation(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    admin_h, _ = await _auth_headers(
        client, db_session, role=UserRole.ADMIN, email="co-admin-fail@example.com"
    )
    cust_h, _ = await _auth_headers(
        client, db_session, role=UserRole.CUSTOMER, email="co-cust-fail@example.com"
    )

    # Missing Idempotency-Key header.
    assert (
        await client.post(
            "/api/v1/checkout",
            json=_checkout_payload(),
            headers=cust_h,
        )
    ).status_code == 400

    # Empty cart rejection.
    assert (
        await client.post(
            "/api/v1/checkout",
            json=_checkout_payload(),
            headers={**cust_h, "Idempotency-Key": "co-empty-1"},
        )
    ).status_code == 400

    cat_id = await _create_category(client, admin_h, name="Checkout Rollback")
    prod_ok = await _create_product_with_stock(
        client, admin_h, category_id=cat_id, sku="CO-OK", price="100.00", stock=10
    )
    prod_short = await _create_product_with_stock(
        client, admin_h, category_id=cat_id, sku="CO-SHORT", price="50.00", stock=2
    )

    await client.post(
        "/api/v1/cart/items",
        json={"product_id": prod_ok, "quantity": 3},
        headers=cust_h,
    )
    await client.post(
        "/api/v1/cart/items",
        json={"product_id": prod_short, "quantity": 2},
        headers=cust_h,
    )

    # Reduce prod_short stock to 1 so second item fails reservation.
    adj_resp = await client.post(
        f"/api/v1/inventory/{prod_short}/adjust",
        json={"action": "REMOVE", "quantity": 1, "reason": "Damaged unit"},
        headers=admin_h,
    )
    assert adj_resp.status_code == 200

    fail_resp = await client.post(
        "/api/v1/checkout",
        json=_checkout_payload(),
        headers={**cust_h, "Idempotency-Key": "co-fail-partial-1"},
    )
    assert fail_resp.status_code == 409

    # Complete rollback: NO order, NO partial reservation on prod_ok, cart stays ACTIVE.
    orders = (await db_session.execute(select(Order))).scalars().all()
    assert orders == []
    reservations = (
        (await db_session.execute(select(InventoryReservation))).scalars().all()
    )
    assert reservations == []
    inv_ok = (
        await db_session.execute(
            select(Inventory).where(Inventory.product_id == uuid.UUID(prod_ok))
        )
    ).scalar_one()
    assert inv_ok.quantity_reserved == 0

    cart_check = await client.get("/api/v1/cart", headers=cust_h)
    assert cart_check.json()["status"] == "ACTIVE"
    assert cart_check.json()["total_item_count"] == 5

    # Deactivate prod_short -> checkout fails with 409 and zero reservations.
    await client.patch(
        f"/api/v1/products/{prod_short}",
        json={"is_active": False},
        headers=admin_h,
    )
    inactive_resp = await client.post(
        "/api/v1/checkout",
        json=_checkout_payload(),
        headers={**cust_h, "Idempotency-Key": "co-fail-inactive-1"},
    )
    assert inactive_resp.status_code == 409
    assert (await db_session.execute(select(Order))).scalars().all() == []


async def test_checkout_idempotency_replay_and_mismatch(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    admin_h, _ = await _auth_headers(
        client, db_session, role=UserRole.ADMIN, email="co-admin-idem@example.com"
    )
    cust_h, _ = await _auth_headers(
        client, db_session, role=UserRole.CUSTOMER, email="co-cust-idem@example.com"
    )

    cat_id = await _create_category(client, admin_h, name="Checkout Idempotency")
    prod_id = await _create_product_with_stock(
        client, admin_h, category_id=cat_id, sku="CO-IDEM-1", price="300.00", stock=5
    )

    await client.post(
        "/api/v1/cart/items",
        json={"product_id": prod_id, "quantity": 1},
        headers=cust_h,
    )

    first = await client.post(
        "/api/v1/checkout",
        json=_checkout_payload(note="First attempt"),
        headers={**cust_h, "Idempotency-Key": "same-key-001"},
    )
    assert first.status_code == 201

    # Identical retry returns 200 with the exact same order and no duplicate.
    replay = await client.post(
        "/api/v1/checkout",
        json=_checkout_payload(note="First attempt"),
        headers={**cust_h, "Idempotency-Key": "same-key-001"},
    )
    assert replay.status_code == 200
    assert replay.json()["id"] == first.json()["id"]
    assert replay.json()["order_number"] == first.json()["order_number"]

    # Same key with different payload -> 409 Conflict.
    mismatch = await client.post(
        "/api/v1/checkout",
        json=_checkout_payload(note="Different note"),
        headers={**cust_h, "Idempotency-Key": "same-key-001"},
    )
    assert mismatch.status_code == 409

    orders = (await db_session.execute(select(Order))).scalars().all()
    assert len(orders) == 1


async def test_customer_order_isolation_pagination_and_cancel_idempotency(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    admin_h, _ = await _auth_headers(
        client, db_session, role=UserRole.ADMIN, email="co-admin-ord@example.com"
    )
    cust_a_h, _ = await _auth_headers(
        client, db_session, role=UserRole.CUSTOMER, email="co-cust-a@example.com"
    )
    cust_b_h, _ = await _auth_headers(
        client, db_session, role=UserRole.CUSTOMER, email="co-cust-b@example.com"
    )

    cat_id = await _create_category(client, admin_h, name="Orders Lifecycle")
    prod_id = await _create_product_with_stock(
        client, admin_h, category_id=cat_id, sku="CO-ORD-1", price="150.00", stock=10
    )

    order_ids = []
    for idx in range(2):
        await client.post(
            "/api/v1/cart/items",
            json={"product_id": prod_id, "quantity": 2},
            headers=cust_a_h,
        )
        r = await client.post(
            "/api/v1/checkout",
            json=_checkout_payload(),
            headers={**cust_a_h, "Idempotency-Key": f"cust-a-ord-{idx}"},
        )
        assert r.status_code == 201
        order_ids.append(r.json()["id"])

    # Pagination returns 1 per page.
    page1 = await client.get(
        "/api/v1/orders?page=1&page_size=1&sort_by=created_at&sort_dir=desc",
        headers=cust_a_h,
    )
    assert page1.status_code == 200
    assert page1.json()["total"] == 2
    assert page1.json()["total_pages"] == 2
    assert len(page1.json()["items"]) == 1

    # Customer B cannot see or cancel Customer A's orders.
    assert (
        await client.get(f"/api/v1/orders/{order_ids[0]}", headers=cust_b_h)
    ).status_code == 404
    assert (
        await client.post(f"/api/v1/orders/{order_ids[0]}/cancel", headers=cust_b_h)
    ).status_code == 404
    list_b = await client.get("/api/v1/orders", headers=cust_b_h)
    assert list_b.json()["total"] == 0

    # Cancel releases the 2 reserved units (leaving 2 reserved from order_ids[1]).
    cancel_resp = await client.post(
        f"/api/v1/orders/{order_ids[0]}/cancel",
        json={"reason": "Changed my mind"},
        headers=cust_a_h,
    )
    assert cancel_resp.status_code == 200
    assert cancel_resp.json()["status"] == "CANCELLED"
    assert cancel_resp.json()["cancelled_at"] is not None

    inv = (
        await db_session.execute(
            select(Inventory).where(Inventory.product_id == uuid.UUID(prod_id))
        )
    ).scalar_one()
    assert inv.quantity_reserved == 2

    # Repeated cancellation is rejected (409) and never double-releases stock.
    repeat_cancel = await client.post(
        f"/api/v1/orders/{order_ids[0]}/cancel",
        headers=cust_a_h,
    )
    assert repeat_cancel.status_code == 409

    await db_session.refresh(inv)
    assert inv.quantity_reserved == 2

    releases = (
        (
            await db_session.execute(
                select(InventoryMovement).where(
                    InventoryMovement.inventory_id == inv.id,
                    InventoryMovement.movement_type
                    == MovementType.RESERVATION_RELEASED,
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(releases) == 1


async def test_admin_order_transitions_rbac_and_history(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    admin_h, admin_id = await _auth_headers(
        client, db_session, role=UserRole.ADMIN, email="co-admin-rbac@example.com"
    )
    manager_h, manager_id = await _auth_headers(
        client, db_session, role=UserRole.MANAGER, email="co-mgr-rbac@example.com"
    )
    cust_h, _ = await _auth_headers(
        client, db_session, role=UserRole.CUSTOMER, email="co-cust-rbac@example.com"
    )

    cat_id = await _create_category(client, admin_h, name="Admin Orders")
    prod_id = await _create_product_with_stock(
        client, admin_h, category_id=cat_id, sku="CO-ADM-1", price="99.00", stock=5
    )
    await client.post(
        "/api/v1/cart/items",
        json={"product_id": prod_id, "quantity": 1},
        headers=cust_h,
    )
    created = await client.post(
        "/api/v1/checkout",
        json=_checkout_payload(),
        headers={**cust_h, "Idempotency-Key": "co-adm-key-1"},
    )
    order_id = created.json()["id"]

    # Customer cannot access admin order endpoints.
    assert (await client.get("/api/v1/admin/orders", headers=cust_h)).status_code == 403
    assert (
        await client.patch(
            f"/api/v1/admin/orders/{order_id}/status",
            json={"status": "CONFIRMED"},
            headers=cust_h,
        )
    ).status_code == 403

    # Manager cannot sneak payment_status into status update payload.
    assert (
        await client.patch(
            f"/api/v1/admin/orders/{order_id}/status",
            json={"status": "CONFIRMED", "payment_status": "PAID"},
            headers=manager_h,
        )
    ).status_code == 422

    # Invalid jump PENDING -> SHIPPED rejected.
    assert (
        await client.patch(
            f"/api/v1/admin/orders/{order_id}/status",
            json={"status": "SHIPPED"},
            headers=manager_h,
        )
    ).status_code == 409

    # Valid workflow: PENDING -> CONFIRMED -> PROCESSING -> SHIPPED -> DELIVERED.
    confirm = await client.patch(
        f"/api/v1/admin/orders/{order_id}/status",
        json={"status": "CONFIRMED", "reason": "Verified order"},
        headers=manager_h,
    )
    assert confirm.status_code == 200
    assert confirm.json()["confirmed_at"] is not None
    assert confirm.json()["payment_status"] == "UNPAID"

    for next_status in ("PROCESSING", "SHIPPED", "DELIVERED"):
        upd = await client.patch(
            f"/api/v1/admin/orders/{order_id}/status",
            json={"status": next_status, "reason": f"Moved to {next_status}"},
            headers=admin_h,
        )
        assert upd.status_code == 200
        assert upd.json()["status"] == next_status

    # Terminal state DELIVERED cannot transition further.
    assert (
        await client.patch(
            f"/api/v1/admin/orders/{order_id}/status",
            json={"status": "CANCELLED"},
            headers=admin_h,
        )
    ).status_code == 409

    history = (
        (
            await db_session.execute(
                select(OrderStatusHistory)
                .where(OrderStatusHistory.order_id == uuid.UUID(order_id))
                .order_by(OrderStatusHistory.created_at.asc())
            )
        )
        .scalars()
        .all()
    )
    assert [h.new_status for h in history] == [
        OrderStatus.PENDING,
        OrderStatus.CONFIRMED,
        OrderStatus.PROCESSING,
        OrderStatus.SHIPPED,
        OrderStatus.DELIVERED,
    ]
    assert history[1].changed_by == manager_id
    assert history[2].changed_by == admin_id


async def test_address_validation_rejects_invalid_and_extra_fields(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    cust_h, _ = await _auth_headers(
        client, db_session, role=UserRole.CUSTOMER, email="co-cust-addr@example.com"
    )

    bad_pin = {**INDIA_ADDRESS, "postal_code": "123"}
    assert (
        await client.post(
            "/api/v1/checkout",
            json=_checkout_payload(shipping=bad_pin),
            headers={**cust_h, "Idempotency-Key": "addr-bad-1"},
        )
    ).status_code == 422

    bad_phone = {**INDIA_ADDRESS, "phone": "12345"}
    assert (
        await client.post(
            "/api/v1/checkout",
            json=_checkout_payload(shipping=bad_phone),
            headers={**cust_h, "Idempotency-Key": "addr-bad-2"},
        )
    ).status_code == 422

    extra_card = {**INDIA_ADDRESS, "card_number": "4111111111111111"}
    assert (
        await client.post(
            "/api/v1/checkout",
            json=_checkout_payload(shipping=extra_card),
            headers={**cust_h, "Idempotency-Key": "addr-bad-3"},
        )
    ).status_code == 422


def test_state_machine_blocks_cancelling_paid_confirmed_order() -> None:
    assert (
        OrderStateMachine.can_cancel(OrderStatus.PENDING, PaymentStatus.UNPAID) is True
    )
    assert (
        OrderStateMachine.can_cancel(OrderStatus.CONFIRMED, PaymentStatus.UNPAID)
        is True
    )
    assert (
        OrderStateMachine.can_cancel(OrderStatus.CONFIRMED, PaymentStatus.PAID) is False
    )
    try:
        OrderStateMachine.validate_transition(
            current=OrderStatus.CONFIRMED,
            target=OrderStatus.CANCELLED,
            payment_status=PaymentStatus.PAID,
        )
    except InvalidOrderTransitionError:
        return
    raise AssertionError("Expected InvalidOrderTransitionError for PAID order")
