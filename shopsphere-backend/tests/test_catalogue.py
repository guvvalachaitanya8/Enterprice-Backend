"""Comprehensive tests for Phase 3 categories, products, images, and search."""

import uuid
from decimal import Decimal

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.user import UserRole
from tests.conftest import seed_user

TEST_PASSWORD = "CatalogPassword!2026"


async def _auth_headers(
    client: AsyncClient,
    session: AsyncSession,
    *,
    role: UserRole,
    email: str,
) -> dict[str, str]:
    await seed_user(
        session,
        full_name=f"{role.value} User",
        email=email,
        password=TEST_PASSWORD,
        role=role,
    )
    resp = await client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": TEST_PASSWORD},
    )
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


async def _create_category(
    client: AsyncClient,
    headers: dict[str, str],
    *,
    name: str,
    slug: str | None = None,
    parent_id: str | None = None,
) -> dict:
    payload: dict = {"name": name}
    if slug is not None:
        payload["slug"] = slug
    if parent_id is not None:
        payload["parent_id"] = parent_id
    resp = await client.post("/api/v1/categories", json=payload, headers=headers)
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _create_product(
    client: AsyncClient,
    headers: dict[str, str],
    *,
    category_id: str,
    name: str = "Wireless Headphones",
    sku: str = "AUDIO-WH-001",
    price: str = "4999.00",
    compare_at_price: str | None = "5999.00",
    brand: str | None = "SoundCore",
    description: str = "Studio-grade wireless over-ear headphones.",
    short_description: str = "Wireless noise-canceling headphones.",
    is_featured: bool = False,
) -> dict:
    payload: dict = {
        "name": name,
        "description": description,
        "short_description": short_description,
        "sku": sku,
        "category_id": category_id,
        "price": price,
        "brand": brand,
        "is_featured": is_featured,
    }
    if compare_at_price is not None:
        payload["compare_at_price"] = compare_at_price
    resp = await client.post("/api/v1/products", json=payload, headers=headers)
    assert resp.status_code == 201, resp.text
    return resp.json()


# ---------------------------------------------------------------------------
# Category tests
# ---------------------------------------------------------------------------


async def test_category_rbac_and_public_read(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    admin_h = await _auth_headers(
        client,
        db_session,
        role=UserRole.ADMIN,
        email="cat-admin@example.com",
    )
    manager_h = await _auth_headers(
        client,
        db_session,
        role=UserRole.MANAGER,
        email="cat-mgr@example.com",
    )
    customer_h = await _auth_headers(
        client,
        db_session,
        role=UserRole.CUSTOMER,
        email="cat-cust@example.com",
    )

    # Unauthenticated and CUSTOMER writes rejected.
    unauth = await client.post("/api/v1/categories", json={"name": "Books"})
    cust = await client.post(
        "/api/v1/categories",
        json={"name": "Books"},
        headers=customer_h,
    )
    assert unauth.status_code == 401
    assert cust.status_code == 403

    # ADMIN and MANAGER can create categories.
    parent = await _create_category(client, admin_h, name="Electronics")
    assert parent["slug"] == "electronics"
    child = await _create_category(
        client,
        manager_h,
        name="Audio Gear",
        parent_id=parent["id"],
    )
    assert child["slug"] == "audio-gear"
    assert child["parent_id"] == parent["id"]

    # Public reads work without authentication.
    all_resp = await client.get("/api/v1/categories")
    assert all_resp.status_code == 200
    assert all_resp.json()["total"] == 2

    root_resp = await client.get("/api/v1/categories", params={"root_only": True})
    assert root_resp.status_code == 200
    assert [c["id"] for c in root_resp.json()["items"]] == [parent["id"]]

    children_resp = await client.get(
        "/api/v1/categories",
        params={"parent_id": parent["id"]},
    )
    assert children_resp.status_code == 200
    assert [c["id"] for c in children_resp.json()["items"]] == [child["id"]]

    detail_resp = await client.get(f"/api/v1/categories/{parent['id']}")
    assert detail_resp.status_code == 200
    assert detail_resp.json()["name"] == "Electronics"


async def test_category_update_duplicate_slug_and_cycle_prevention(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    admin_h = await _auth_headers(
        client,
        db_session,
        role=UserRole.ADMIN,
        email="cat-cycle@example.com",
    )

    cat_a = await _create_category(client, admin_h, name="Cat A", slug="cat-a")
    cat_b = await _create_category(
        client,
        admin_h,
        name="Cat B",
        slug="cat-b",
        parent_id=cat_a["id"],
    )
    cat_c = await _create_category(
        client,
        admin_h,
        name="Cat C",
        slug="cat-c",
        parent_id=cat_b["id"],
    )

    # Duplicate slug rejected.
    dup = await client.post(
        "/api/v1/categories",
        json={"name": "Another", "slug": "cat-a"},
        headers=admin_h,
    )
    assert dup.status_code == 409

    # Self-parent rejected.
    self_parent = await client.patch(
        f"/api/v1/categories/{cat_a['id']}",
        json={"parent_id": cat_a["id"]},
        headers=admin_h,
    )
    assert self_parent.status_code == 400

    # Indirect cycle A -> B -> C -> A rejected.
    cycle = await client.patch(
        f"/api/v1/categories/{cat_a['id']}",
        json={"parent_id": cat_c["id"]},
        headers=admin_h,
    )
    assert cycle.status_code == 400

    # Valid update succeeds.
    updated = await client.patch(
        f"/api/v1/categories/{cat_c['id']}",
        json={"description": "Leaf category"},
        headers=admin_h,
    )
    assert updated.status_code == 200
    assert updated.json()["description"] == "Leaf category"

    # Missing category returns 404.
    missing = await client.get(f"/api/v1/categories/{uuid.uuid4()}")
    assert missing.status_code == 404


async def test_category_safe_deletion_rules(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    admin_h = await _auth_headers(
        client,
        db_session,
        role=UserRole.ADMIN,
        email="cat-del-admin@example.com",
    )
    manager_h = await _auth_headers(
        client,
        db_session,
        role=UserRole.MANAGER,
        email="cat-del-mgr@example.com",
    )

    parent = await _create_category(client, admin_h, name="Parent")
    child = await _create_category(
        client,
        admin_h,
        name="Child",
        parent_id=parent["id"],
    )
    await _create_product(
        client,
        admin_h,
        category_id=child["id"],
        sku="SAFE-DEL-001",
    )

    # MANAGER cannot delete categories.
    mgr_del = await client.delete(
        f"/api/v1/categories/{child['id']}",
        headers=manager_h,
    )
    assert mgr_del.status_code == 403

    # Cannot delete parent with child category.
    parent_del = await client.delete(
        f"/api/v1/categories/{parent['id']}",
        headers=admin_h,
    )
    assert parent_del.status_code == 409

    # Cannot delete child with product.
    child_del = await client.delete(
        f"/api/v1/categories/{child['id']}",
        headers=admin_h,
    )
    assert child_del.status_code == 409

    # Empty category can be deleted by ADMIN.
    empty = await _create_category(client, admin_h, name="Empty Category")
    empty_del = await client.delete(
        f"/api/v1/categories/{empty['id']}",
        headers=admin_h,
    )
    assert empty_del.status_code == 200


# ---------------------------------------------------------------------------
# Product tests
# ---------------------------------------------------------------------------


async def test_product_crud_rbac_and_validation(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    admin_h = await _auth_headers(
        client,
        db_session,
        role=UserRole.ADMIN,
        email="prod-admin@example.com",
    )
    manager_h = await _auth_headers(
        client,
        db_session,
        role=UserRole.MANAGER,
        email="prod-mgr@example.com",
    )
    customer_h = await _auth_headers(
        client,
        db_session,
        role=UserRole.CUSTOMER,
        email="prod-cust@example.com",
    )

    cat = await _create_category(client, admin_h, name="Electronics")

    # CUSTOMER and unauthenticated writes blocked.
    base_payload = {
        "name": "Smart Watch",
        "description": "AMOLED fitness watch.",
        "short_description": "Fitness smartwatch.",
        "sku": "WATCH-001",
        "category_id": cat["id"],
        "price": "7999.50",
    }
    assert (await client.post("/api/v1/products", json=base_payload)).status_code == 401
    assert (
        await client.post("/api/v1/products", json=base_payload, headers=customer_h)
    ).status_code == 403

    # ADMIN creates product; MANAGER creates another product.
    p1 = await _create_product(
        client,
        admin_h,
        category_id=cat["id"],
        name="Smart Watch",
        sku="watch-001",
        price="7999.50",
        compare_at_price="9999.00",
    )
    assert p1["sku"] == "WATCH-001"
    assert p1["currency"] == "INR"
    assert Decimal(p1["price"]) == Decimal("7999.50")
    assert "stock_quantity" not in p1

    p2 = await _create_product(
        client,
        manager_h,
        category_id=cat["id"],
        name="USB-C Hub",
        sku="HUB-001",
        price="1499.00",
        compare_at_price=None,
    )

    # Duplicate SKU rejected.
    dup_sku = await client.post(
        "/api/v1/products",
        json={**base_payload, "name": "Other Watch"},
        headers=admin_h,
    )
    assert dup_sku.status_code == 409

    # Negative price rejected.
    neg_price = await client.post(
        "/api/v1/products",
        json={**base_payload, "sku": "NEG-1", "price": "-10.00"},
        headers=admin_h,
    )
    assert neg_price.status_code == 422

    # compare_at_price lower than price rejected.
    bad_compare = await client.post(
        "/api/v1/products",
        json={
            **base_payload,
            "sku": "CMP-1",
            "price": "1000.00",
            "compare_at_price": "900.00",
        },
        headers=admin_h,
    )
    assert bad_compare.status_code == 422

    # Invalid category rejected.
    bad_cat = await client.post(
        "/api/v1/products",
        json={**base_payload, "sku": "CAT-BAD", "category_id": str(uuid.uuid4())},
        headers=admin_h,
    )
    assert bad_cat.status_code == 400

    # Public retrieval by ID and slug.
    by_id = await client.get(f"/api/v1/products/{p1['id']}")
    by_slug = await client.get(f"/api/v1/products/slug/{p1['slug']}")
    assert by_id.status_code == 200
    assert by_slug.status_code == 200
    assert by_id.json()["id"] == by_slug.json()["id"]

    # Update rejects price raised above existing compare_at_price.
    invalid_patch = await client.patch(
        f"/api/v1/products/{p1['id']}",
        json={"price": "12000.00"},
        headers=manager_h,
    )
    assert invalid_patch.status_code == 400

    # Valid partial update.
    patched = await client.patch(
        f"/api/v1/products/{p2['id']}",
        json={"price": "1299.00", "is_featured": True},
        headers=manager_h,
    )
    assert patched.status_code == 200
    assert Decimal(patched.json()["price"]) == Decimal("1299.00")
    assert patched.json()["is_featured"] is True

    # MANAGER cannot call ADMIN-only DELETE endpoint.
    assert (
        await client.delete(f"/api/v1/products/{p2['id']}", headers=manager_h)
    ).status_code == 403

    # Deactivate via status endpoint hides product from public reads.
    deact = await client.patch(
        f"/api/v1/products/{p2['id']}/status",
        json={"is_active": False},
        headers=manager_h,
    )
    assert deact.status_code == 200
    assert deact.json()["is_active"] is False
    assert (await client.get(f"/api/v1/products/{p2['id']}")).status_code == 404

    # Soft-delete via ADMIN DELETE sets is_active = False.
    deleted = await client.delete(f"/api/v1/products/{p1['id']}", headers=admin_h)
    assert deleted.status_code == 200
    assert deleted.json()["is_active"] is False
    assert (await client.get(f"/api/v1/products/{p1['id']}")).status_code == 404
    assert (await client.get(f"/api/v1/products/{uuid.uuid4()}")).status_code == 404


# ---------------------------------------------------------------------------
# Search, filter, sort, pagination tests
# ---------------------------------------------------------------------------


async def test_product_search_filter_sort_and_pagination(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    admin_h = await _auth_headers(
        client,
        db_session,
        role=UserRole.ADMIN,
        email="search-admin@example.com",
    )

    electronics = await _create_category(client, admin_h, name="Electronics")
    apparel = await _create_category(client, admin_h, name="Apparel")

    await _create_product(
        client,
        admin_h,
        category_id=electronics["id"],
        name="Alpha Laptop",
        sku="ELEC-1",
        price="55000.00",
        compare_at_price="60000.00",
        brand="Acme",
        description="Lightweight ultrabook with 100% sRGB display.",
        is_featured=True,
    )
    await _create_product(
        client,
        admin_h,
        category_id=electronics["id"],
        name="Beta Mouse",
        sku="ELEC-2",
        price="999.00",
        compare_at_price=None,
        brand="Acme",
        description="Ergonomic wireless mouse.",
        is_featured=False,
    )
    await _create_product(
        client,
        admin_h,
        category_id=apparel["id"],
        name="Gamma Jacket",
        sku="APP-1",
        price="3499.00",
        compare_at_price="4999.00",
        brand="NorthTrail",
        description="Waterproof winter jacket.",
        is_featured=True,
    )

    # Case-insensitive name search and escaped literal '%' description search.
    name_search = await client.get("/api/v1/products", params={"search": "laptop"})
    assert name_search.status_code == 200
    assert name_search.json()["total"] == 1
    assert name_search.json()["items"][0]["sku"] == "ELEC-1"

    pct_search = await client.get("/api/v1/products", params={"search": "100%"})
    assert pct_search.status_code == 200
    assert pct_search.json()["total"] == 1

    # Category, brand, price range, featured filters.
    cat_filter = await client.get(
        "/api/v1/products",
        params={"category_id": apparel["id"]},
    )
    assert cat_filter.json()["total"] == 1
    assert cat_filter.json()["items"][0]["sku"] == "APP-1"

    brand_filter = await client.get("/api/v1/products", params={"brand": "acme"})
    assert brand_filter.json()["total"] == 2

    price_filter = await client.get(
        "/api/v1/products",
        params={"min_price": "1000", "max_price": "10000"},
    )
    assert price_filter.json()["total"] == 1
    assert price_filter.json()["items"][0]["sku"] == "APP-1"

    bad_range = await client.get(
        "/api/v1/products",
        params={"min_price": "5000", "max_price": "1000"},
    )
    assert bad_range.status_code == 422

    featured = await client.get("/api/v1/products", params={"is_featured": True})
    assert featured.json()["total"] == 2

    # Sorting by price and name in asc/desc order.
    price_asc = await client.get(
        "/api/v1/products",
        params={"sort_by": "price", "sort_order": "asc"},
    )
    assert [i["sku"] for i in price_asc.json()["items"]] == [
        "ELEC-2",
        "APP-1",
        "ELEC-1",
    ]

    price_desc = await client.get(
        "/api/v1/products",
        params={"sort_by": "price", "sort_order": "desc"},
    )
    assert [i["sku"] for i in price_desc.json()["items"]] == [
        "ELEC-1",
        "APP-1",
        "ELEC-2",
    ]

    name_asc = await client.get(
        "/api/v1/products",
        params={"sort_by": "name", "sort_order": "asc"},
    )
    assert [i["name"] for i in name_asc.json()["items"]] == [
        "Alpha Laptop",
        "Beta Mouse",
        "Gamma Jacket",
    ]

    # Pagination metadata and maximum page_size enforcement.
    page_1 = await client.get(
        "/api/v1/products",
        params={"page": 1, "page_size": 2, "sort_by": "name", "sort_order": "asc"},
    )
    assert page_1.status_code == 200
    data = page_1.json()
    assert data["total"] == 3
    assert data["page"] == 1
    assert data["page_size"] == 2
    assert data["total_pages"] == 2
    assert len(data["items"]) == 2

    too_large = await client.get("/api/v1/products", params={"page_size": 101})
    assert too_large.status_code == 422


# ---------------------------------------------------------------------------
# Product image tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_url",
    [
        "javascript:alert(1)",
        "data:image/png;base64,abc",
        "ftp://example.com/image.png",
        "https://example.com/has space.png",
        "/relative/path.png",
    ],
)
async def test_product_image_rejects_invalid_urls(
    client: AsyncClient,
    db_session: AsyncSession,
    bad_url: str,
) -> None:
    admin_h = await _auth_headers(
        client,
        db_session,
        role=UserRole.ADMIN,
        email=f"img-bad-{uuid.uuid4().hex[:6]}@example.com",
    )
    cat = await _create_category(client, admin_h, name="Cameras")
    prod = await _create_product(client, admin_h, category_id=cat["id"], sku="CAM-1")

    resp = await client.post(
        f"/api/v1/products/{prod['id']}/images",
        json={"image_url": bad_url},
        headers=admin_h,
    )
    assert resp.status_code == 422


async def test_product_images_ordering_and_primary_switching(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    admin_h = await _auth_headers(
        client,
        db_session,
        role=UserRole.ADMIN,
        email="img-admin@example.com",
    )
    cat = await _create_category(client, admin_h, name="Footwear")
    prod = await _create_product(
        client,
        admin_h,
        category_id=cat["id"],
        name="Running Shoes",
        sku="SHOE-001",
    )

    img_second = await client.post(
        f"/api/v1/products/{prod['id']}/images",
        json={
            "image_url": "https://cdn.example.com/shoes-side.jpg",
            "alt_text": "Side view",
            "display_order": 2,
            "is_primary": False,
        },
        headers=admin_h,
    )
    assert img_second.status_code == 201

    img_first = await client.post(
        f"/api/v1/products/{prod['id']}/images",
        json={
            "image_url": "https://cdn.example.com/shoes-front.jpg",
            "alt_text": "Front view",
            "display_order": 1,
            "is_primary": True,
        },
        headers=admin_h,
    )
    assert img_first.status_code == 201
    assert img_first.json()["is_primary"] is True

    # Promote img_second to primary -> img_first must be atomically demoted.
    promoted = await client.patch(
        f"/api/v1/products/{prod['id']}/images/{img_second.json()['id']}",
        json={"is_primary": True, "display_order": 0},
        headers=admin_h,
    )
    assert promoted.status_code == 200
    assert promoted.json()["is_primary"] is True

    listed = await client.get(f"/api/v1/products/{prod['id']}/images")
    assert listed.status_code == 200
    images = listed.json()
    assert len(images) == 2
    assert images[0]["id"] == img_second.json()["id"]
    assert images[0]["is_primary"] is True
    assert images[1]["id"] == img_first.json()["id"]
    assert images[1]["is_primary"] is False

    # Product detail includes ordered images.
    detail = await client.get(f"/api/v1/products/{prod['id']}")
    assert detail.status_code == 200
    assert [img["id"] for img in detail.json()["images"]] == [
        img_second.json()["id"],
        img_first.json()["id"],
    ]

    # Delete image works cleanly.
    deleted = await client.delete(
        f"/api/v1/products/{prod['id']}/images/{img_first.json()['id']}",
        headers=admin_h,
    )
    assert deleted.status_code == 200
    after = await client.get(f"/api/v1/products/{prod['id']}/images")
    assert len(after.json()) == 1
