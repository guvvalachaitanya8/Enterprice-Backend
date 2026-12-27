"""Tests for Phase 5 shopping cart, pricing snapshots, and advisory validation."""

import uuid
from decimal import Decimal

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.cart import Cart, CartStatus
from app.models.cart_item import CartItem
from app.models.inventory import Inventory
from app.models.inventory_movement import InventoryMovement, MovementType
from app.models.product import Product
from app.models.user import UserRole
from app.services.cart_pricing_service import CartPricingService
from tests.conftest import seed_user

TEST_PASSWORD = "CartPassword!2026"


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
    price: str = "19.99",
    stock: int | None = 10,
    is_active: bool = True,
    image_url: str | None = None,
    currency: str = "INR",
) -> str:
    resp = await client.post(
        "/api/v1/products",
        json={
            "name": f"Item {sku}",
            "description": "Shopping cart test product.",
            "short_description": "Cart test item.",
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

    if image_url is not None:
        img_resp = await client.post(
            f"/api/v1/products/{product_id}/images",
            json={
                "image_url": image_url,
                "alt_text": f"Image for {sku}",
                "is_primary": True,
            },
            headers=admin_headers,
        )
        assert img_resp.status_code == 201

    if stock is not None:
        inv_resp = await client.post(
            f"/api/v1/inventory/{product_id}/initialize",
            json={"quantity_available": stock, "reorder_level": 2},
            headers=admin_headers,
        )
        assert inv_resp.status_code == 201

    return product_id


async def test_all_cart_endpoints_require_authentication(client: AsyncClient) -> None:
    fake_id = uuid.uuid4()
    endpoints = [
        ("GET", "/api/v1/cart", None),
        (
            "POST",
            "/api/v1/cart/items",
            {"product_id": str(fake_id), "quantity": 1},
        ),
        ("PATCH", f"/api/v1/cart/items/{fake_id}", {"quantity": 2}),
        ("DELETE", f"/api/v1/cart/items/{fake_id}", None),
        ("DELETE", "/api/v1/cart", None),
        ("POST", "/api/v1/cart/validate", None),
    ]
    for method, path, body in endpoints:
        resp = await client.request(method, path, json=body)
        assert resp.status_code == 401, f"{method} {path} returned {resp.status_code}"


async def test_auto_create_empty_cart_and_multi_item_retrieval(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    admin_h, _ = await _auth_headers(
        client,
        db_session,
        role=UserRole.ADMIN,
        email="cart-admin-1@example.com",
    )
    cust_h, _ = await _auth_headers(
        client,
        db_session,
        role=UserRole.CUSTOMER,
        email="cart-cust-1@example.com",
    )

    empty_resp = await client.get("/api/v1/cart", headers=cust_h)
    assert empty_resp.status_code == 200
    empty_data = empty_resp.json()
    assert empty_data["status"] == "ACTIVE"
    assert empty_data["total_item_count"] == 0
    assert Decimal(empty_data["subtotal"]) == Decimal("0.00")
    assert empty_data["items"] == []

    # Repeated GET returns the exact same active cart.
    second_resp = await client.get("/api/v1/cart", headers=cust_h)
    assert second_resp.status_code == 200
    assert second_resp.json()["id"] == empty_data["id"]

    cat_id = await _create_category(client, admin_h, name="Cart Electronics")
    prod_a = await _create_product_with_stock(
        client,
        admin_h,
        category_id=cat_id,
        sku="CART-A1",
        price="19.99",
        stock=10,
        image_url="https://cdn.example.com/cart-a1.png",
    )
    prod_b = await _create_product_with_stock(
        client,
        admin_h,
        category_id=cat_id,
        sku="CART-B1",
        price="0.10",
        stock=10,
    )

    add_a = await client.post(
        "/api/v1/cart/items",
        json={"product_id": prod_a, "quantity": 3},
        headers=cust_h,
    )
    assert add_a.status_code == 200

    add_b = await client.post(
        "/api/v1/cart/items",
        json={"product_id": prod_b, "quantity": 2},
        headers=cust_h,
    )
    assert add_b.status_code == 200

    cart_data = add_b.json()
    assert cart_data["id"] == empty_data["id"]
    assert cart_data["currency"] == "INR"
    assert cart_data["total_item_count"] == 5
    # 19.99 * 3 = 59.97; 0.10 * 2 = 0.20; total = 60.17 (exact Decimal math).
    assert Decimal(cart_data["subtotal"]) == Decimal("60.17")

    by_product = {item["product_id"]: item for item in cart_data["items"]}
    assert Decimal(by_product[prod_a]["unit_price"]) == Decimal("19.99")
    assert Decimal(by_product[prod_a]["line_total"]) == Decimal("59.97")
    assert (
        by_product[prod_a]["product"]["primary_image_url"]
        == "https://cdn.example.com/cart-a1.png"
    )
    assert Decimal(by_product[prod_b]["line_total"]) == Decimal("0.20")
    assert by_product[prod_b]["product"]["primary_image_url"] is None


async def test_customer_ownership_isolation(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    admin_h, _ = await _auth_headers(
        client,
        db_session,
        role=UserRole.ADMIN,
        email="cart-admin-own@example.com",
    )
    cust_a_h, _ = await _auth_headers(
        client,
        db_session,
        role=UserRole.CUSTOMER,
        email="cart-cust-a@example.com",
    )
    cust_b_h, _ = await _auth_headers(
        client,
        db_session,
        role=UserRole.CUSTOMER,
        email="cart-cust-b@example.com",
    )

    cat_id = await _create_category(client, admin_h, name="Cart Isolation")
    prod_id = await _create_product_with_stock(
        client,
        admin_h,
        category_id=cat_id,
        sku="CART-OWN-1",
        price="500.00",
        stock=10,
    )

    add_resp = await client.post(
        "/api/v1/cart/items",
        json={"product_id": prod_id, "quantity": 2},
        headers=cust_a_h,
    )
    assert add_resp.status_code == 200
    cart_a_id = add_resp.json()["id"]
    item_a_id = add_resp.json()["items"][0]["id"]

    # Customer B has a separate empty cart.
    cart_b_resp = await client.get("/api/v1/cart", headers=cust_b_h)
    assert cart_b_resp.status_code == 200
    assert cart_b_resp.json()["id"] != cart_a_id
    assert cart_b_resp.json()["items"] == []

    # Customer B cannot update or remove Customer A's item.
    patch_resp = await client.patch(
        f"/api/v1/cart/items/{item_a_id}",
        json={"quantity": 1},
        headers=cust_b_h,
    )
    assert patch_resp.status_code == 404

    del_resp = await client.delete(
        f"/api/v1/cart/items/{item_a_id}",
        headers=cust_b_h,
    )
    assert del_resp.status_code == 404

    # Customer A's item remains untouched.
    check_a = await client.get("/api/v1/cart", headers=cust_a_h)
    assert check_a.json()["total_item_count"] == 2


async def test_add_increment_refresh_snapshot_and_patch_preserves_snapshot(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    admin_h, _ = await _auth_headers(
        client,
        db_session,
        role=UserRole.ADMIN,
        email="cart-admin-snap@example.com",
    )
    cust_h, _ = await _auth_headers(
        client,
        db_session,
        role=UserRole.CUSTOMER,
        email="cart-cust-snap@example.com",
    )

    cat_id = await _create_category(client, admin_h, name="Cart Snapshots")
    prod_id = await _create_product_with_stock(
        client,
        admin_h,
        category_id=cat_id,
        sku="CART-SNAP-1",
        price="100.00",
        stock=10,
    )

    # First add snapshots 100.00.
    first = await client.post(
        "/api/v1/cart/items",
        json={"product_id": prod_id, "quantity": 2},
        headers=cust_h,
    )
    assert first.status_code == 200
    item_id = first.json()["items"][0]["id"]
    assert Decimal(first.json()["items"][0]["unit_price"]) == Decimal("100.00")

    # Admin updates product price to 125.50.
    price_upd = await client.patch(
        f"/api/v1/products/{prod_id}",
        json={"price": "125.50"},
        headers=admin_h,
    )
    assert price_upd.status_code == 200

    # PATCH quantity preserves the original 100.00 snapshot.
    patched = await client.patch(
        f"/api/v1/cart/items/{item_id}",
        json={"quantity": 3},
        headers=cust_h,
    )
    assert patched.status_code == 200
    patched_item = patched.json()["items"][0]
    assert patched_item["quantity"] == 3
    assert Decimal(patched_item["unit_price"]) == Decimal("100.00")
    assert Decimal(patched_item["product"]["current_price"]) == Decimal("125.50")
    assert Decimal(patched.json()["subtotal"]) == Decimal("300.00")

    # Re-adding the same product increments quantity and refreshes snapshot.
    re_add = await client.post(
        "/api/v1/cart/items",
        json={"product_id": prod_id, "quantity": 2},
        headers=cust_h,
    )
    assert re_add.status_code == 200
    assert len(re_add.json()["items"]) == 1
    re_item = re_add.json()["items"][0]
    assert re_item["quantity"] == 5
    assert Decimal(re_item["unit_price"]) == Decimal("125.50")
    assert Decimal(re_add.json()["subtotal"]) == Decimal("627.50")


async def test_reject_invalid_payloads_and_unavailable_products(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    admin_h, _ = await _auth_headers(
        client,
        db_session,
        role=UserRole.ADMIN,
        email="cart-admin-val@example.com",
    )
    cust_h, cust_id = await _auth_headers(
        client,
        db_session,
        role=UserRole.CUSTOMER,
        email="cart-cust-val@example.com",
    )

    cat_id = await _create_category(client, admin_h, name="Cart Invalid Cases")
    inactive_prod = await _create_product_with_stock(
        client,
        admin_h,
        category_id=cat_id,
        sku="CART-INACT-1",
        price="50.00",
        stock=10,
        is_active=False,
    )
    active_prod = await _create_product_with_stock(
        client,
        admin_h,
        category_id=cat_id,
        sku="CART-ACT-1",
        price="50.00",
        stock=5,
    )

    # Reject missing & inactive products.
    assert (
        await client.post(
            "/api/v1/cart/items",
            json={"product_id": str(uuid.uuid4()), "quantity": 1},
            headers=cust_h,
        )
    ).status_code == 404
    assert (
        await client.post(
            "/api/v1/cart/items",
            json={"product_id": inactive_prod, "quantity": 1},
            headers=cust_h,
        )
    ).status_code == 404

    # Reject zero and negative quantities.
    for qty in (0, -3):
        resp = await client.post(
            "/api/v1/cart/items",
            json={"product_id": active_prod, "quantity": qty},
            headers=cust_h,
        )
        assert resp.status_code == 422

    # Reject client-supplied price, unit_price, or user_id.
    for forbidden in (
        {"unit_price": "0.01"},
        {"price": "0.01"},
        {"user_id": str(cust_id)},
    ):
        resp = await client.post(
            "/api/v1/cart/items",
            json={"product_id": active_prod, "quantity": 1, **forbidden},
            headers=cust_h,
        )
        assert resp.status_code == 422

    # Add valid item, then verify PATCH also rejects forbidden fields & bad qty.
    added = await client.post(
        "/api/v1/cart/items",
        json={"product_id": active_prod, "quantity": 1},
        headers=cust_h,
    )
    assert added.status_code == 200
    item_id = added.json()["items"][0]["id"]

    assert (
        await client.patch(
            f"/api/v1/cart/items/{item_id}",
            json={"quantity": 0},
            headers=cust_h,
        )
    ).status_code == 422
    assert (
        await client.patch(
            f"/api/v1/cart/items/{item_id}",
            json={"quantity": 1, "unit_price": "0.01"},
            headers=cust_h,
        )
    ).status_code == 422
    assert (
        await client.patch(
            f"/api/v1/cart/items/{item_id}",
            json={"quantity": 6},
            headers=cust_h,
        )
    ).status_code == 409


async def test_remove_item_and_clear_cart_preserve_cart_row(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    admin_h, _ = await _auth_headers(
        client,
        db_session,
        role=UserRole.ADMIN,
        email="cart-admin-clr@example.com",
    )
    cust_h, _ = await _auth_headers(
        client,
        db_session,
        role=UserRole.CUSTOMER,
        email="cart-cust-clr@example.com",
    )

    cat_id = await _create_category(client, admin_h, name="Cart Clear")
    p1 = await _create_product_with_stock(
        client,
        admin_h,
        category_id=cat_id,
        sku="CART-CLR-1",
        price="10.00",
        stock=10,
    )
    p2 = await _create_product_with_stock(
        client,
        admin_h,
        category_id=cat_id,
        sku="CART-CLR-2",
        price="25.00",
        stock=10,
    )

    await client.post(
        "/api/v1/cart/items",
        json={"product_id": p1, "quantity": 1},
        headers=cust_h,
    )
    added = await client.post(
        "/api/v1/cart/items",
        json={"product_id": p2, "quantity": 2},
        headers=cust_h,
    )
    assert added.status_code == 200
    cart_id = added.json()["id"]
    item_p1_id = next(
        item["id"] for item in added.json()["items"] if item["product_id"] == p1
    )

    removed = await client.delete(
        f"/api/v1/cart/items/{item_p1_id}",
        headers=cust_h,
    )
    assert removed.status_code == 200
    assert removed.json()["total_item_count"] == 2
    assert Decimal(removed.json()["subtotal"]) == Decimal("50.00")

    cleared = await client.delete("/api/v1/cart", headers=cust_h)
    assert cleared.status_code == 200
    assert cleared.json()["id"] == cart_id
    assert cleared.json()["status"] == "ACTIVE"
    assert cleared.json()["items"] == []
    assert Decimal(cleared.json()["subtotal"]) == Decimal("0.00")

    persisted_cart = (
        await db_session.execute(select(Cart).where(Cart.id == uuid.UUID(cart_id)))
    ).scalar_one_or_none()
    assert persisted_cart is not None
    assert persisted_cart.status == CartStatus.ACTIVE


async def test_inventory_checks_never_reserve_stock(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    admin_h, _ = await _auth_headers(
        client,
        db_session,
        role=UserRole.ADMIN,
        email="cart-admin-inv@example.com",
    )
    cust_h, _ = await _auth_headers(
        client,
        db_session,
        role=UserRole.CUSTOMER,
        email="cart-cust-inv@example.com",
    )

    cat_id = await _create_category(client, admin_h, name="Cart Inventory")
    no_inv_prod = await _create_product_with_stock(
        client,
        admin_h,
        category_id=cat_id,
        sku="CART-NOINV-1",
        price="15.00",
        stock=None,
    )
    zero_prod = await _create_product_with_stock(
        client,
        admin_h,
        category_id=cat_id,
        sku="CART-ZERO-1",
        price="15.00",
        stock=0,
    )
    limited_prod = await _create_product_with_stock(
        client,
        admin_h,
        category_id=cat_id,
        sku="CART-LIM-1",
        price="15.00",
        stock=3,
    )

    assert (
        await client.post(
            "/api/v1/cart/items",
            json={"product_id": no_inv_prod, "quantity": 1},
            headers=cust_h,
        )
    ).status_code == 409
    assert (
        await client.post(
            "/api/v1/cart/items",
            json={"product_id": zero_prod, "quantity": 1},
            headers=cust_h,
        )
    ).status_code == 409
    assert (
        await client.post(
            "/api/v1/cart/items",
            json={"product_id": limited_prod, "quantity": 4},
            headers=cust_h,
        )
    ).status_code == 409

    ok_add = await client.post(
        "/api/v1/cart/items",
        json={"product_id": limited_prod, "quantity": 2},
        headers=cust_h,
    )
    assert ok_add.status_code == 200

    # Adding 2 more would total 4 > 3 sellable stock.
    over_add = await client.post(
        "/api/v1/cart/items",
        json={"product_id": limited_prod, "quantity": 2},
        headers=cust_h,
    )
    assert over_add.status_code == 409

    val_resp = await client.post("/api/v1/cart/validate", headers=cust_h)
    assert val_resp.status_code == 200
    assert val_resp.json()["is_valid"] is True
    assert val_resp.json()["is_advisory"] is True

    inv = (
        await db_session.execute(
            select(Inventory).where(Inventory.product_id == uuid.UUID(limited_prod))
        )
    ).scalar_one()
    assert inv.quantity_reserved == 0
    assert inv.sellable_stock == 3

    reserve_moves = (
        (
            await db_session.execute(
                select(InventoryMovement).where(
                    InventoryMovement.inventory_id == inv.id,
                    InventoryMovement.movement_type == MovementType.STOCK_RESERVED,
                )
            )
        )
        .scalars()
        .all()
    )
    assert reserve_moves == []


async def test_validate_cart_detects_empty_price_stock_status_and_currency(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    admin_h, _ = await _auth_headers(
        client,
        db_session,
        role=UserRole.ADMIN,
        email="cart-admin-adv@example.com",
    )
    cust_h, _ = await _auth_headers(
        client,
        db_session,
        role=UserRole.CUSTOMER,
        email="cart-cust-adv@example.com",
    )

    # Empty cart validation.
    empty_val = await client.post("/api/v1/cart/validate", headers=cust_h)
    assert empty_val.status_code == 200
    assert empty_val.json()["is_valid"] is False
    assert empty_val.json()["is_advisory"] is True
    assert "CART_EMPTY" in empty_val.json()["issues"]

    cat_active = await _create_category(client, admin_h, name="Cart Adv Active")
    cat_to_deactivate = await _create_category(client, admin_h, name="Cart Adv Deact")
    prod_a = await _create_product_with_stock(
        client,
        admin_h,
        category_id=cat_active,
        sku="CART-ADV-A",
        price="100.00",
        stock=5,
        currency="INR",
    )
    prod_b = await _create_product_with_stock(
        client,
        admin_h,
        category_id=cat_to_deactivate,
        sku="CART-ADV-B",
        price="20.00",
        stock=5,
        currency="USD",
    )

    await client.post(
        "/api/v1/cart/items",
        json={"product_id": prod_a, "quantity": 3},
        headers=cust_h,
    )
    await client.post(
        "/api/v1/cart/items",
        json={"product_id": prod_b, "quantity": 1},
        headers=cust_h,
    )

    # Price change on prod_a + another user reserves 4 of 5 leaving 1 sellable.
    await client.patch(
        f"/api/v1/products/{prod_a}",
        json={"price": "150.00"},
        headers=admin_h,
    )
    other_h, _ = await _auth_headers(
        client,
        db_session,
        role=UserRole.CUSTOMER,
        email="cart-other-reserver@example.com",
    )
    res_resp = await client.post(
        f"/api/v1/inventory/{prod_a}/reserve",
        json={"quantity": 4, "idempotency_key": f"cart-res-{uuid.uuid4().hex[:8]}"},
        headers=other_h,
    )
    assert res_resp.status_code == 201

    # Deactivate prod_b and its category.
    await client.patch(
        f"/api/v1/products/{prod_b}",
        json={"is_active": False},
        headers=admin_h,
    )
    await client.patch(
        f"/api/v1/categories/{cat_to_deactivate}",
        json={"is_active": False},
        headers=admin_h,
    )

    val = await client.post("/api/v1/cart/validate", headers=cust_h)
    assert val.status_code == 200
    body = val.json()
    assert body["is_valid"] is False
    assert body["is_advisory"] is True
    assert "MIXED_CURRENCIES" in body["issues"]

    by_prod = {item["product_id"]: item for item in body["items"]}
    item_a = by_prod[prod_a]
    assert item_a["is_valid"] is False
    assert item_a["price_changed"] is True
    assert Decimal(item_a["snapshot_unit_price"]) == Decimal("100.00")
    assert Decimal(item_a["current_unit_price"]) == Decimal("150.00")
    assert item_a["sellable_stock"] == 1
    assert "PRICE_CHANGED" in item_a["issues"]
    assert "INSUFFICIENT_STOCK" in item_a["issues"]

    item_b = by_prod[prod_b]
    assert item_b["is_valid"] is False
    assert "PRODUCT_INACTIVE" in item_b["issues"]
    assert "CATEGORY_INACTIVE" in item_b["issues"]

    # Validation must NOT silently mutate the stored snapshot price.
    db_item_a = (
        await db_session.execute(
            select(CartItem).where(CartItem.product_id == uuid.UUID(prod_a))
        )
    ).scalar_one()
    assert db_item_a.unit_price == Decimal("100.00")


def test_pricing_service_uses_exact_decimal_rounding() -> None:
    svc = CartPricingService()
    prod_a = Product(price=Decimal("0.10"), currency="INR")
    prod_b = Product(price=Decimal("0.20"), currency="INR")
    items = [
        CartItem(unit_price=Decimal("0.10"), quantity=1, product=prod_a),
        CartItem(unit_price=Decimal("0.20"), quantity=1, product=prod_b),
    ]
    totals = svc.calculate_totals(items)
    assert totals.subtotal == Decimal("0.30")
    assert totals.total_item_count == 2
    assert totals.currency == "INR"
    assert svc.calculate_line_total(Decimal("19.99"), 3) == Decimal("59.97")
    assert svc.calculate_line_total(Decimal("10.005"), 1) == Decimal("10.01")
