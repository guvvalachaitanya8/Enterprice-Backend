"""Comprehensive Phase 9 tests: Admin Analytics, Product Reviews & Moderation."""

import fnmatch
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.cache import CacheService, analytics_key, rating_summary_key
from app.core.config import Settings
from app.models.category import Category
from app.models.inventory import Inventory
from app.models.order import Order, OrderStatus, PaymentStatus
from app.models.order_item import OrderItem
from app.models.outbox_event import OutboxEvent
from app.models.payment import Payment, PaymentGateway, PaymentRecordStatus
from app.models.product import Product
from app.models.product_review import ReviewStatus
from app.models.refund import Refund, RefundStatus
from app.models.user import User, UserRole
from app.schemas.analytics import DateRangePreset, SalesGroupBy
from app.schemas.review import ReviewCreateRequest
from app.services.analytics_service import AnalyticsService, resolve_date_range
from app.services.review_service import ReviewService
from app.services.token_service import TokenService
from app.workers.tasks.outbox import build_default_outbox_handlers
from tests.conftest import seed_user

_DUMMY_ADDRESS: dict[str, Any] = {
    "full_name": "Test Buyer",
    "phone": "+919876543210",
    "address_line_1": "42 MG Road",
    "city": "Bengaluru",
    "state": "Karnataka",
    "postal_code": "560001",
    "country": "IN",
}


class FakeAsyncRedis:
    """Minimal async in-memory Redis double supporting CacheService operations."""

    def __init__(self) -> None:
        self.store: dict[str, str] = {}
        self.ttls: dict[str, int | None] = {}

    async def get(self, key: str) -> str | None:
        return self.store.get(key)

    async def set(self, key: str, value: str, ex: int | None = None) -> bool:
        self.store[key] = value
        self.ttls[key] = ex
        return True

    async def delete(self, *keys: str) -> int:
        removed = 0
        for key in keys:
            if key in self.store:
                del self.store[key]
                self.ttls.pop(key, None)
                removed += 1
        return removed

    async def scan_iter(
        self,
        match: str | None = None,
        count: int = 100,
    ) -> AsyncIterator[str]:
        for key in list(self.store.keys()):
            if match is None or fnmatch.fnmatch(key, match):
                yield key


def _auth_header(token_service: TokenService, user: User) -> dict[str, str]:
    issued = token_service.create_access_token(user.id)
    return {"Authorization": f"Bearer {issued.token}"}


async def _seed_category(
    session: AsyncSession,
    *,
    name: str,
    slug: str | None = None,
) -> Category:
    cat = Category(
        name=name,
        slug=slug or name.lower().replace(" ", "-"),
        description=f"{name} category",
    )
    session.add(cat)
    await session.flush()
    return cat


async def _seed_product(
    session: AsyncSession,
    *,
    category: Category,
    name: str,
    sku: str,
    price: Decimal,
    is_active: bool = True,
) -> Product:
    prod = Product(
        name=name,
        slug=f"{name.lower().replace(' ', '-')}-{sku.lower()}",
        description=f"Full description for {name}",
        short_description=f"Short description for {name}",
        sku=sku,
        category_id=category.id,
        price=price,
        is_active=is_active,
    )
    session.add(prod)
    await session.flush()
    return prod


async def _seed_inventory(
    session: AsyncSession,
    *,
    product: Product,
    available: int,
    reserved: int = 0,
    reorder_level: int = 5,
) -> Inventory:
    inv = Inventory(
        product_id=product.id,
        quantity_available=available,
        quantity_reserved=reserved,
        reorder_level=reorder_level,
    )
    session.add(inv)
    await session.flush()
    return inv


async def _seed_order_with_items(
    session: AsyncSession,
    *,
    user: User,
    items: list[tuple[Product, int, Decimal]],
    status: OrderStatus = OrderStatus.DELIVERED,
    payment_status: PaymentStatus = PaymentStatus.PAID,
    created_at: datetime | None = None,
    with_payment: bool = False,
    payment_status_record: PaymentRecordStatus = PaymentRecordStatus.CAPTURED,
    refund_amount: Decimal | None = None,
    refund_status: RefundStatus = RefundStatus.PROCESSED,
) -> tuple[Order, list[OrderItem]]:
    ts = created_at or datetime.now(UTC)
    subtotal = sum((unit_price * qty for _, qty, unit_price in items), Decimal("0.00"))
    order = Order(
        order_number=f"ORD-{uuid.uuid4().hex[:10].upper()}",
        user_id=user.id,
        status=status,
        payment_status=payment_status,
        currency="INR",
        subtotal=subtotal,
        discount_amount=Decimal("0.00"),
        tax_amount=Decimal("0.00"),
        shipping_amount=Decimal("0.00"),
        total_amount=subtotal,
        shipping_address=_DUMMY_ADDRESS,
        idempotency_key=f"idem-{uuid.uuid4().hex}",
        idempotency_fingerprint=uuid.uuid4().hex + uuid.uuid4().hex,
        created_at=ts,
        updated_at=ts,
    )
    session.add(order)
    await session.flush()

    order_items: list[OrderItem] = []
    for product, qty, unit_price in items:
        oi = OrderItem(
            order_id=order.id,
            product_id=product.id,
            product_name_snapshot=product.name,
            sku_snapshot=product.sku,
            unit_price=unit_price,
            quantity=qty,
            line_total=unit_price * qty,
            created_at=ts,
        )
        session.add(oi)
        order_items.append(oi)
    await session.flush()

    if with_payment:
        payment = Payment(
            order_id=order.id,
            user_id=user.id,
            gateway=PaymentGateway.RAZORPAY,
            gateway_order_id=f"order_{uuid.uuid4().hex[:14]}",
            gateway_payment_id=f"pay_{uuid.uuid4().hex[:14]}",
            amount=subtotal,
            currency="INR",
            status=payment_status_record,
            idempotency_key=f"pay-idem-{uuid.uuid4().hex}",
            created_at=ts,
            updated_at=ts,
            paid_at=ts
            if payment_status_record == PaymentRecordStatus.CAPTURED
            else None,
        )
        session.add(payment)
        await session.flush()

        if refund_amount is not None:
            refund = Refund(
                payment_id=payment.id,
                requested_by=user.id,
                gateway_refund_id=f"rfnd_{uuid.uuid4().hex[:14]}",
                amount=refund_amount,
                status=refund_status,
                reason="Customer return",
                idempotency_key=f"ref-idem-{uuid.uuid4().hex}",
                created_at=ts,
                updated_at=ts,
                processed_at=ts if refund_status == RefundStatus.PROCESSED else None,
            )
            session.add(refund)
            await session.flush()

    return order, order_items


# ---------------------------------------------------------------------------
# Analytics tests
# ---------------------------------------------------------------------------


async def test_analytics_rbac_protection(
    client: AsyncClient,
    db_session: AsyncSession,
    token_service: TokenService,
) -> None:
    customer = await seed_user(
        db_session,
        full_name="Alice Customer",
        email="alice.analytics@example.com",
        password="StrongPassword!123",
        role=UserRole.CUSTOMER,
    )
    manager = await seed_user(
        db_session,
        full_name="Mark Manager",
        email="mark.analytics@example.com",
        password="StrongPassword!123",
        role=UserRole.MANAGER,
    )
    admin = await seed_user(
        db_session,
        full_name="Ada Admin",
        email="ada.analytics@example.com",
        password="StrongPassword!123",
        role=UserRole.ADMIN,
    )

    customer_hdr = _auth_header(token_service, customer)
    manager_hdr = _auth_header(token_service, manager)
    admin_hdr = _auth_header(token_service, admin)

    endpoints = [
        "/api/v1/admin/analytics/overview",
        "/api/v1/admin/analytics/sales",
        "/api/v1/admin/analytics/orders",
        "/api/v1/admin/analytics/products/top-selling",
        "/api/v1/admin/analytics/categories",
        "/api/v1/admin/analytics/inventory",
        "/api/v1/admin/analytics/customers",
    ]

    for url in endpoints:
        assert (await client.get(url)).status_code == 401
        assert (await client.get(url, headers=customer_hdr)).status_code == 403
        assert (await client.get(url, headers=manager_hdr)).status_code == 200
        assert (await client.get(url, headers=admin_hdr)).status_code == 200


async def test_analytics_empty_database(
    client: AsyncClient,
    db_session: AsyncSession,
    token_service: TokenService,
) -> None:
    admin = await seed_user(
        db_session,
        full_name="Admin Empty",
        email="admin.empty@example.com",
        password="StrongPassword!123",
        role=UserRole.ADMIN,
    )
    headers = _auth_header(token_service, admin)

    overview = (
        await client.get("/api/v1/admin/analytics/overview", headers=headers)
    ).json()
    assert Decimal(overview["total_revenue"]) == Decimal("0.00")
    assert overview["total_orders"] == 0
    assert Decimal(overview["average_order_value"]) == Decimal("0.00")
    assert Decimal(overview["revenue_growth_percentage"]) == Decimal("0.00")
    assert Decimal(overview["order_growth_percentage"]) == Decimal("0.00")
    assert overview["total_customers"] == 0
    assert overview["total_products"] == 0
    assert Decimal(overview["total_refunds"]) == Decimal("0.00")

    sales = (await client.get("/api/v1/admin/analytics/sales", headers=headers)).json()
    assert sales["series"] == []
    assert sales["current_total_orders"] == 0

    orders = (
        await client.get("/api/v1/admin/analytics/orders", headers=headers)
    ).json()
    assert orders["total_orders"] == 0
    assert Decimal(orders["cancellation_rate_percentage"]) == Decimal("0.00")
    assert orders["orders_by_status"] == []

    top = (
        await client.get(
            "/api/v1/admin/analytics/products/top-selling", headers=headers
        )
    ).json()
    assert top["items"] == []
    assert top["total"] == 0
    assert top["total_pages"] == 0

    cats = (
        await client.get("/api/v1/admin/analytics/categories", headers=headers)
    ).json()
    assert cats["items"] == []

    inv = (
        await client.get("/api/v1/admin/analytics/inventory", headers=headers)
    ).json()
    assert inv["total_skus"] == 0
    assert inv["cost_valuation_available"] is False
    assert "cost-price" in inv["cost_valuation_note"].lower()

    cust = (
        await client.get("/api/v1/admin/analytics/customers", headers=headers)
    ).json()
    assert cust["total_registered_customers"] == 0
    assert cust["repeat_customers"] == 0
    assert cust["top_customers"] == []


async def test_analytics_kpis_growth_decimal_and_breakdowns(
    client: AsyncClient,
    db_session: AsyncSession,
    token_service: TokenService,
) -> None:
    admin = await seed_user(
        db_session,
        full_name="Admin KPI",
        email="admin.kpi@example.com",
        password="StrongPassword!123",
        role=UserRole.ADMIN,
    )
    alice = await seed_user(
        db_session,
        full_name="Alice Buyer",
        email="alice.secret@example.com",
        password="StrongPassword!123",
        role=UserRole.CUSTOMER,
    )
    bob = await seed_user(
        db_session,
        full_name="Bob Buyer",
        email="bob.secret@example.com",
        password="StrongPassword!123",
        role=UserRole.CUSTOMER,
    )

    elec = await _seed_category(db_session, name="Electronics")
    books = await _seed_category(db_session, name="Books")
    phone = await _seed_product(
        db_session,
        category=elec,
        name="Phone X",
        sku="SKU-PHN-1",
        price=Decimal("100.33"),
    )
    novel = await _seed_product(
        db_session,
        category=books,
        name="SciFi Novel",
        sku="SKU-BOK-1",
        price=Decimal("25.50"),
    )
    laptop = await _seed_product(
        db_session,
        category=elec,
        name="Laptop Z",
        sku="SKU-LAP-1",
        price=Decimal("500.00"),
    )

    # Inventory health: out of stock, low stock, approaching threshold, healthy
    await _seed_inventory(
        db_session, product=phone, available=0, reserved=0, reorder_level=5
    )
    await _seed_inventory(
        db_session, product=novel, available=5, reserved=2, reorder_level=4
    )
    await _seed_inventory(
        db_session, product=laptop, available=9, reserved=0, reorder_level=5
    )

    start = datetime(2026, 11, 1, 0, 0, tzinfo=UTC)
    end = datetime(2026, 11, 11, 0, 0, tzinfo=UTC)
    prev_day = datetime(2026, 10, 25, 12, 0, tzinfo=UTC)

    # Previous period: 1 eligible order of 100.00
    await _seed_order_with_items(
        db_session,
        user=bob,
        items=[(phone, 1, Decimal("100.00"))],
        status=OrderStatus.DELIVERED,
        payment_status=PaymentStatus.PAID,
        created_at=prev_day,
        with_payment=True,
    )

    # Current period:
    # 1. Alice delivered + paid: 2 * 100.33 = 200.66 (with 20.00 PROCESSED refund)
    await _seed_order_with_items(
        db_session,
        user=alice,
        items=[(phone, 2, Decimal("100.33"))],
        status=OrderStatus.DELIVERED,
        payment_status=PaymentStatus.PARTIALLY_REFUNDED,
        created_at=datetime(2026, 11, 2, 10, 0, tzinfo=UTC),
        with_payment=True,
        refund_amount=Decimal("20.00"),
        refund_status=RefundStatus.PROCESSED,
    )
    # 2. Alice delivered + paid: 1 * 25.50 = 25.50 (with 5.00 PENDING refund)
    await _seed_order_with_items(
        db_session,
        user=alice,
        items=[(novel, 1, Decimal("25.50"))],
        status=OrderStatus.DELIVERED,
        payment_status=PaymentStatus.PAID,
        created_at=datetime(2026, 11, 3, 14, 0, tzinfo=UTC),
        with_payment=True,
        refund_amount=Decimal("5.00"),
        refund_status=RefundStatus.PENDING,
    )
    # 3. Bob confirmed + paid: 1 * 50.00 = 50.00 (eligible for revenue, NOT delivered)
    await _seed_order_with_items(
        db_session,
        user=bob,
        items=[(novel, 2, Decimal("25.00"))],
        status=OrderStatus.CONFIRMED,
        payment_status=PaymentStatus.PAID,
        created_at=datetime(2026, 11, 10, 23, 59, tzinfo=UTC),
        with_payment=True,
    )
    # 4. Excluded: CANCELLED order
    await _seed_order_with_items(
        db_session,
        user=bob,
        items=[(laptop, 1, Decimal("500.00"))],
        status=OrderStatus.CANCELLED,
        payment_status=PaymentStatus.UNPAID,
        created_at=datetime(2026, 11, 4, 12, 0, tzinfo=UTC),
    )
    # 5. Excluded from revenue: CONFIRMED with FAILED payment
    await _seed_order_with_items(
        db_session,
        user=bob,
        items=[(laptop, 1, Decimal("500.00"))],
        status=OrderStatus.CONFIRMED,
        payment_status=PaymentStatus.FAILED,
        created_at=datetime(2026, 11, 5, 12, 0, tzinfo=UTC),
        with_payment=True,
        payment_status_record=PaymentRecordStatus.FAILED,
    )
    # 6. Excluded from range: exactly at end_at (half-open [start, end))
    await _seed_order_with_items(
        db_session,
        user=alice,
        items=[(phone, 1, Decimal("999.00"))],
        status=OrderStatus.DELIVERED,
        payment_status=PaymentStatus.PAID,
        created_at=end,
    )
    await db_session.commit()

    headers = _auth_header(token_service, admin)
    params = {
        "date_range": "custom",
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
    }

    # Overview KPIs
    overview = (
        await client.get(
            "/api/v1/admin/analytics/overview", params=params, headers=headers
        )
    ).json()
    assert Decimal(overview["total_revenue"]) == Decimal("276.16")
    assert Decimal(overview["previous_period_revenue"]) == Decimal("100.00")
    assert Decimal(overview["revenue_growth_percentage"]) == Decimal("176.16")
    assert overview["total_orders"] == 5
    assert overview["previous_period_orders"] == 1
    assert Decimal(overview["order_growth_percentage"]) == Decimal("400.00")
    assert Decimal(overview["average_order_value"]) == Decimal("92.05")
    assert overview["completed_orders"] == 2
    assert overview["cancelled_orders"] == 1
    assert overview["pending_orders"] == 0
    assert Decimal(overview["total_refunds"]) == Decimal("20.00")
    assert overview["total_customers"] == 2
    assert overview["total_products"] == 3
    assert overview["low_stock_product_count"] == 2

    # Sales trend group_by day/week/month
    sales_day = (
        await client.get(
            "/api/v1/admin/analytics/sales",
            params={**params, "group_by": "day"},
            headers=headers,
        )
    ).json()
    assert [pt["period_start"] for pt in sales_day["series"]] == [
        "2026-11-02",
        "2026-11-03",
        "2026-11-10",
    ]
    assert Decimal(sales_day["current_total_revenue"]) == Decimal("276.16")
    assert sales_day["current_total_orders"] == 3

    sales_week = (
        await client.get(
            "/api/v1/admin/analytics/sales",
            params={**params, "group_by": "week"},
            headers=headers,
        )
    ).json()
    assert len(sales_week["series"]) == 2
    assert Decimal(sales_week["current_total_revenue"]) == Decimal("276.16")

    sales_month = (
        await client.get(
            "/api/v1/admin/analytics/sales",
            params={**params, "group_by": "month"},
            headers=headers,
        )
    ).json()
    assert len(sales_month["series"]) == 1
    assert sales_month["series"][0]["period_start"] == "2026-11-01"

    # Order breakdowns
    ord_resp = (
        await client.get(
            "/api/v1/admin/analytics/orders", params=params, headers=headers
        )
    ).json()
    assert ord_resp["total_orders"] == 5
    assert Decimal(ord_resp["cancellation_rate_percentage"]) == Decimal("20.00")
    status_map = {item["key"]: item["count"] for item in ord_resp["orders_by_status"]}
    assert status_map == {"CANCELLED": 1, "CONFIRMED": 2, "DELIVERED": 2}
    pay_status_map = {
        item["key"]: item["count"] for item in ord_resp["orders_by_payment_status"]
    }
    assert pay_status_map["FAILED"] == 1
    assert pay_status_map["PAID"] == 2
    method_map = {
        item["key"]: item["count"] for item in ord_resp["orders_by_payment_method"]
    }
    assert method_map["RAZORPAY"] == 4
    assert ord_resp["refunds"]["processed_count"] == 1
    assert Decimal(ord_resp["refunds"]["processed_amount"]) == Decimal("20.00")
    assert ord_resp["refunds"]["pending_count"] == 1
    assert Decimal(ord_resp["refunds"]["pending_amount"]) == Decimal("5.00")
    assert ord_resp["refunds"]["failed_count"] == 0

    # Top-selling products + pagination
    top_p1 = (
        await client.get(
            "/api/v1/admin/analytics/products/top-selling",
            params={**params, "page": 1, "page_size": 1},
            headers=headers,
        )
    ).json()
    assert top_p1["total"] == 2
    assert top_p1["total_pages"] == 2
    assert top_p1["items"][0]["sku"] == "SKU-PHN-1"
    assert top_p1["items"][0]["total_units_sold"] == 2
    assert Decimal(top_p1["items"][0]["total_revenue"]) == Decimal("200.66")

    top_p2 = (
        await client.get(
            "/api/v1/admin/analytics/products/top-selling",
            params={**params, "page": 2, "page_size": 1},
            headers=headers,
        )
    ).json()
    assert top_p2["items"][0]["sku"] == "SKU-BOK-1"
    assert top_p2["items"][0]["total_units_sold"] == 3
    assert Decimal(top_p2["items"][0]["total_revenue"]) == Decimal("75.50")

    # Category performance
    cat_resp = (
        await client.get(
            "/api/v1/admin/analytics/categories", params=params, headers=headers
        )
    ).json()
    assert len(cat_resp["items"]) == 2
    assert cat_resp["items"][0]["rank"] == 1
    assert cat_resp["items"][0]["category_name"] == "Electronics"
    assert Decimal(cat_resp["items"][0]["total_revenue"]) == Decimal("200.66")
    assert cat_resp["items"][1]["rank"] == 2
    assert cat_resp["items"][1]["category_name"] == "Books"
    assert Decimal(cat_resp["items"][1]["total_revenue"]) == Decimal("75.50")

    # Inventory health
    inv_resp = (
        await client.get(
            "/api/v1/admin/analytics/inventory",
            params={"approaching_buffer": 5},
            headers=headers,
        )
    ).json()
    assert inv_resp["total_skus"] == 3
    assert inv_resp["total_inventory_quantity"] == 14
    assert inv_resp["total_reserved_quantity"] == 2
    assert inv_resp["total_sellable_quantity"] == 12
    assert inv_resp["out_of_stock_count"] == 1
    assert inv_resp["low_stock_count"] == 2
    assert inv_resp["approaching_threshold_count"] == 1
    assert inv_resp["cost_valuation_available"] is False
    assert [i["sku"] for i in inv_resp["out_of_stock_products"]] == ["SKU-PHN-1"]
    assert [i["sku"] for i in inv_resp["approaching_threshold_products"]] == [
        "SKU-LAP-1"
    ]

    # Customer analytics & privacy check
    cust_raw = await client.get(
        "/api/v1/admin/analytics/customers", params=params, headers=headers
    )
    cust_text = cust_raw.text.lower()
    assert "alice.secret@example.com" not in cust_text
    assert "bob.secret@example.com" not in cust_text
    assert "hashed_password" not in cust_text
    assert "password" not in cust_text
    assert "token" not in cust_text

    cust_resp = cust_raw.json()
    assert cust_resp["total_registered_customers"] == 2
    assert cust_resp["customers_with_completed_orders"] == 1
    assert cust_resp["repeat_customers"] == 1
    assert Decimal(cust_resp["average_orders_per_customer"]) == Decimal("2.00")
    assert len(cust_resp["top_customers"]) == 1
    assert cust_resp["top_customers"][0]["full_name"] == "Alice Buyer"
    assert cust_resp["top_customers"][0]["completed_orders"] == 2
    assert Decimal(cust_resp["top_customers"][0]["total_spent"]) == Decimal("226.16")


async def test_analytics_invalid_custom_range_and_zero_previous_growth(
    client: AsyncClient,
    db_session: AsyncSession,
    token_service: TokenService,
) -> None:
    admin = await seed_user(
        db_session,
        full_name="Admin Range",
        email="admin.range@example.com",
        password="StrongPassword!123",
        role=UserRole.ADMIN,
    )
    buyer = await seed_user(
        db_session,
        full_name="Range Buyer",
        email="range.buyer@example.com",
        password="StrongPassword!123",
        role=UserRole.CUSTOMER,
    )
    cat = await _seed_category(db_session, name="Accessories")
    prod = await _seed_product(
        db_session, category=cat, name="Cable", sku="SKU-CBL-1", price=Decimal("10.00")
    )
    await _seed_order_with_items(
        db_session,
        user=buyer,
        items=[(prod, 1, Decimal("10.00"))],
        status=OrderStatus.DELIVERED,
        payment_status=PaymentStatus.PAID,
        created_at=datetime(2026, 12, 5, 8, 0, tzinfo=UTC),
    )
    await db_session.commit()

    headers = _auth_header(token_service, admin)
    # Missing start/end
    assert (
        await client.get(
            "/api/v1/admin/analytics/overview",
            params={"date_range": "custom"},
            headers=headers,
        )
    ).status_code == 400
    # end_date <= start_date
    assert (
        await client.get(
            "/api/v1/admin/analytics/overview",
            params={
                "date_range": "custom",
                "start_date": "2026-12-10T00:00:00Z",
                "end_date": "2026-12-09T00:00:00Z",
            },
            headers=headers,
        )
    ).status_code == 400

    # Previous period has 0 orders & 0 revenue -> growth is null
    res = (
        await client.get(
            "/api/v1/admin/analytics/overview",
            params={
                "date_range": "custom",
                "start_date": "2026-12-01T00:00:00Z",
                "end_date": "2026-12-10T00:00:00Z",
            },
            headers=headers,
        )
    ).json()
    assert Decimal(res["total_revenue"]) == Decimal("10.00")
    assert Decimal(res["previous_period_revenue"]) == Decimal("0.00")
    assert res["revenue_growth_percentage"] is None
    assert res["order_growth_percentage"] is None

    # Naive datetime is treated as UTC, aware timezone converted to UTC
    resolved = resolve_date_range(
        preset=DateRangePreset.CUSTOM,
        start_date=datetime(2026, 12, 1, 0, 0),
        end_date=datetime.fromisoformat("2026-12-02T05:30:00+05:30"),
    )
    assert resolved.start_at == datetime(2026, 12, 1, 0, 0, tzinfo=UTC)
    assert resolved.end_at == datetime(2026, 12, 2, 0, 0, tzinfo=UTC)
    assert resolved.previous_start_at == datetime(2026, 11, 30, 0, 0, tzinfo=UTC)


async def test_analytics_caching_and_outbox_invalidation(
    db_session: AsyncSession,
    test_settings: Settings,
) -> None:
    fake_redis = FakeAsyncRedis()
    cache = CacheService(client=fake_redis, settings=test_settings)
    service = AnalyticsService(db_session, cache=cache, settings=test_settings)

    buyer = await seed_user(
        db_session,
        full_name="Cache Buyer",
        email="cache.buyer@example.com",
        password="StrongPassword!123",
        role=UserRole.CUSTOMER,
    )
    cat = await _seed_category(db_session, name="Gadgets")
    prod = await _seed_product(
        db_session, category=cat, name="Watch", sku="SKU-WTC-1", price=Decimal("100.00")
    )
    date_range = resolve_date_range(
        preset=DateRangePreset.CUSTOM,
        start_date=datetime(2026, 12, 1, 0, 0, tzinfo=UTC),
        end_date=datetime(2026, 12, 31, 0, 0, tzinfo=UTC),
    )

    first = await service.get_overview(date_range=date_range)
    assert first.total_orders == 0
    key = analytics_key(
        "overview",
        {
            "preset": date_range.preset.value,
            "start_at": date_range.start_at,
            "end_at": date_range.end_at,
        },
    )
    assert key in fake_redis.store
    assert fake_redis.ttls[key] == test_settings.analytics_cache_ttl

    # Insert an order directly without clearing cache -> cached result is served
    await _seed_order_with_items(
        db_session,
        user=buyer,
        items=[(prod, 1, Decimal("100.00"))],
        status=OrderStatus.DELIVERED,
        payment_status=PaymentStatus.PAID,
        created_at=datetime(2026, 12, 10, 0, 0, tzinfo=UTC),
    )
    await db_session.commit()
    cached_second = await service.get_overview(date_range=date_range)
    assert cached_second.total_orders == 0

    # Trigger outbox handler -> invalidates analytics:* keys
    handlers = build_default_outbox_handlers(db_session, cache=cache)
    event = OutboxEvent(
        event_type="order.created",
        aggregate_type="order",
        aggregate_id=str(uuid.uuid4()),
        idempotency_key=f"evt-{uuid.uuid4().hex}",
        payload={"order_number": "ORD-TEST"},
    )
    await handlers["order.created"](event)
    assert key not in fake_redis.store

    fresh = await service.get_overview(date_range=date_range)
    assert fresh.total_orders == 1
    assert fresh.total_revenue == Decimal("100.00")

    # Verify sales caching also uses short TTL
    sales = await service.get_sales_analytics(
        date_range=date_range, group_by=SalesGroupBy.DAY
    )
    assert sales.current_total_orders == 1


# ---------------------------------------------------------------------------
# Product review & moderation tests
# ---------------------------------------------------------------------------


async def test_review_creation_verification_and_validation(
    client: AsyncClient,
    db_session: AsyncSession,
    token_service: TokenService,
) -> None:
    buyer = await seed_user(
        db_session,
        full_name="Reviewer One",
        email="rev1@example.com",
        password="StrongPassword!123",
        role=UserRole.CUSTOMER,
    )
    other = await seed_user(
        db_session,
        full_name="Reviewer Two",
        email="rev2@example.com",
        password="StrongPassword!123",
        role=UserRole.CUSTOMER,
    )
    admin = await seed_user(
        db_session,
        full_name="Review Admin",
        email="rev.admin@example.com",
        password="StrongPassword!123",
        role=UserRole.ADMIN,
    )
    manager = await seed_user(
        db_session,
        full_name="Review Manager",
        email="rev.mgr@example.com",
        password="StrongPassword!123",
        role=UserRole.MANAGER,
    )

    cat = await _seed_category(db_session, name="Audio")
    prod_a = await _seed_product(
        db_session,
        category=cat,
        name="Speaker A",
        sku="SKU-SPK-A",
        price=Decimal("50.00"),
    )
    prod_b = await _seed_product(
        db_session,
        category=cat,
        name="Speaker B",
        sku="SKU-SPK-B",
        price=Decimal("75.00"),
    )
    prod_unpurchased = await _seed_product(
        db_session,
        category=cat,
        name="Speaker C",
        sku="SKU-SPK-C",
        price=Decimal("90.00"),
    )

    # Qualifying delivered order for buyer on prod_a
    _, items_a = await _seed_order_with_items(
        db_session,
        user=buyer,
        items=[(prod_a, 1, Decimal("50.00"))],
        status=OrderStatus.DELIVERED,
        payment_status=PaymentStatus.PAID,
    )
    # Non-qualifying orders for buyer on prod_b
    _, items_pending = await _seed_order_with_items(
        db_session,
        user=buyer,
        items=[(prod_b, 1, Decimal("75.00"))],
        status=OrderStatus.PENDING,
        payment_status=PaymentStatus.UNPAID,
    )
    _, items_cancelled = await _seed_order_with_items(
        db_session,
        user=buyer,
        items=[(prod_b, 1, Decimal("75.00"))],
        status=OrderStatus.CANCELLED,
        payment_status=PaymentStatus.UNPAID,
    )
    _, items_failed = await _seed_order_with_items(
        db_session,
        user=buyer,
        items=[(prod_b, 1, Decimal("75.00"))],
        status=OrderStatus.DELIVERED,
        payment_status=PaymentStatus.FAILED,
    )
    # Other user's delivered order on prod_b
    _, items_other = await _seed_order_with_items(
        db_session,
        user=other,
        items=[(prod_b, 1, Decimal("75.00"))],
        status=OrderStatus.DELIVERED,
        payment_status=PaymentStatus.PAID,
    )
    await db_session.commit()

    buyer_hdr = _auth_header(token_service, buyer)
    other_hdr = _auth_header(token_service, other)
    admin_hdr = _auth_header(token_service, admin)
    mgr_hdr = _auth_header(token_service, manager)

    prod_a_id = str(prod_a.id)
    prod_b_id = str(prod_b.id)
    prod_unpurchased_id = str(prod_unpurchased.id)
    item_a_id = str(items_a[0].id)
    bad_item_ids = [
        str(items_pending[0].id),
        str(items_cancelled[0].id),
        str(items_failed[0].id),
    ]
    item_other_id = str(items_other[0].id)

    # Staff cannot use CUSTOMER-only endpoints
    assert (
        await client.post(
            f"/api/v1/products/{prod_a_id}/reviews",
            json={"rating": 5, "body": "Great sound quality!"},
            headers=admin_hdr,
        )
    ).status_code == 403
    assert (
        await client.post(
            f"/api/v1/products/{prod_a_id}/reviews",
            json={"rating": 5, "body": "Great sound quality!"},
            headers=mgr_hdr,
        )
    ).status_code == 403
    assert (
        await client.get("/api/v1/users/me/reviews", headers=admin_hdr)
    ).status_code == 403

    # Unauthenticated create rejected
    assert (
        await client.post(
            f"/api/v1/products/{prod_a_id}/reviews",
            json={"rating": 5, "body": "Great sound quality!"},
        )
    ).status_code == 401

    # Invalid rating values (0 and 6)
    for bad_rating in (0, 6):
        assert (
            await client.post(
                f"/api/v1/products/{prod_a_id}/reviews",
                json={"rating": bad_rating, "body": "Testing rating bounds."},
                headers=buyer_hdr,
            )
        ).status_code == 422

    # Forbid client-supplied verified_purchase or status
    assert (
        await client.post(
            f"/api/v1/products/{prod_a_id}/reviews",
            json={
                "rating": 5,
                "body": "Trying to spoof fields.",
                "verified_purchase": True,
            },
            headers=buyer_hdr,
        )
    ).status_code == 422
    assert (
        await client.post(
            f"/api/v1/products/{prod_a_id}/reviews",
            json={
                "rating": 5,
                "body": "Trying to spoof status.",
                "status": "PUBLISHED",
            },
            headers=buyer_hdr,
        )
    ).status_code == 422

    # Unpurchased product rejected
    assert (
        await client.post(
            f"/api/v1/products/{prod_unpurchased_id}/reviews",
            json={"rating": 5, "body": "Never bought this item."},
            headers=buyer_hdr,
        )
    ).status_code == 403

    # Pending, cancelled, and failed payment orders rejected
    for bad_item_id in bad_item_ids:
        assert (
            await client.post(
                f"/api/v1/products/{prod_b_id}/reviews",
                json={
                    "rating": 4,
                    "body": "Trying with invalid order state.",
                    "order_item_id": bad_item_id,
                },
                headers=buyer_hdr,
            )
        ).status_code == 403

    # Other user's order_item_id rejected
    assert (
        await client.post(
            f"/api/v1/products/{prod_b_id}/reviews",
            json={
                "rating": 4,
                "body": "Trying someone else order item.",
                "order_item_id": item_other_id,
            },
            headers=buyer_hdr,
        )
    ).status_code == 403

    # Mismatched product vs order_item_id rejected
    assert (
        await client.post(
            f"/api/v1/products/{prod_b_id}/reviews",
            json={
                "rating": 4,
                "body": "Wrong product for this order item.",
                "order_item_id": item_a_id,
            },
            headers=buyer_hdr,
        )
    ).status_code == 400

    # Valid create with explicit order_item_id -> PENDING & verified_purchase=True
    create_res = await client.post(
        f"/api/v1/products/{prod_a_id}/reviews",
        json={
            "rating": 5,
            "title": "Crisp audio",
            "body": "Really clear mids and solid bass.",
            "order_item_id": item_a_id,
        },
        headers=buyer_hdr,
    )
    assert create_res.status_code == 201
    created = create_res.json()
    assert created["status"] == "PENDING"
    assert created["verified_purchase"] is True
    assert created["reviewer_name"] == "Reviewer One"
    assert "email" not in create_res.text.lower()

    # Duplicate review prevented
    dup_res = await client.post(
        f"/api/v1/products/{prod_a_id}/reviews",
        json={"rating": 4, "body": "Trying a second review."},
        headers=buyer_hdr,
    )
    assert dup_res.status_code == 409

    # Auto-match qualifying order_item_id when omitted
    auto_res = await client.post(
        f"/api/v1/products/{prod_b_id}/reviews",
        json={"rating": 4, "body": "Auto verified purchase check."},
        headers=other_hdr,
    )
    assert auto_res.status_code == 201
    assert auto_res.json()["order_item_id"] == item_other_id
    assert auto_res.json()["verified_purchase"] is True


async def test_review_lifecycle_moderation_sorting_and_rating_summary(
    client: AsyncClient,
    db_session: AsyncSession,
    token_service: TokenService,
) -> None:
    u1 = await seed_user(
        db_session,
        full_name="User One",
        email="u1.rev@example.com",
        password="StrongPassword!123",
        role=UserRole.CUSTOMER,
    )
    u2 = await seed_user(
        db_session,
        full_name="User Two",
        email="u2.rev@example.com",
        password="StrongPassword!123",
        role=UserRole.CUSTOMER,
    )
    u3 = await seed_user(
        db_session,
        full_name="User Three",
        email="u3.rev@example.com",
        password="StrongPassword!123",
        role=UserRole.CUSTOMER,
    )
    u4 = await seed_user(
        db_session,
        full_name="User Four",
        email="u4.rev@example.com",
        password="StrongPassword!123",
        role=UserRole.CUSTOMER,
    )
    admin = await seed_user(
        db_session,
        full_name="Mod Admin",
        email="mod.admin@example.com",
        password="StrongPassword!123",
        role=UserRole.ADMIN,
    )
    manager = await seed_user(
        db_session,
        full_name="Mod Manager",
        email="mod.mgr@example.com",
        password="StrongPassword!123",
        role=UserRole.MANAGER,
    )

    cat = await _seed_category(db_session, name="Home")
    prod = await _seed_product(
        db_session,
        category=cat,
        name="Lamp Pro",
        sku="SKU-LMP-1",
        price=Decimal("40.00"),
    )
    for u in (u1, u2, u3, u4):
        await _seed_order_with_items(
            db_session,
            user=u,
            items=[(prod, 1, Decimal("40.00"))],
            status=OrderStatus.DELIVERED,
            payment_status=PaymentStatus.PAID,
        )
    await db_session.commit()

    h1 = _auth_header(token_service, u1)
    h2 = _auth_header(token_service, u2)
    h3 = _auth_header(token_service, u3)
    h4 = _auth_header(token_service, u4)
    ha = _auth_header(token_service, admin)
    hm = _auth_header(token_service, manager)
    prod_id = str(prod.id)

    r1 = (
        await client.post(
            f"/api/v1/products/{prod_id}/reviews",
            json={"rating": 5, "title": "Bright", "body": "Fantastic desk lamp."},
            headers=h1,
        )
    ).json()
    r2 = (
        await client.post(
            f"/api/v1/products/{prod_id}/reviews",
            json={"rating": 3, "title": "Okay", "body": "Decent brightness overall."},
            headers=h2,
        )
    ).json()
    r3 = (
        await client.post(
            f"/api/v1/products/{prod_id}/reviews",
            json={"rating": 1, "title": "Spam", "body": "Rejected spam review text."},
            headers=h3,
        )
    ).json()
    r4 = (
        await client.post(
            f"/api/v1/products/{prod_id}/reviews",
            json={"rating": 2, "title": "Hidden", "body": "Hidden moderation review."},
            headers=h4,
        )
    ).json()

    # Pending reviews are NOT visible publicly and NOT counted in rating summary
    pub_before = (await client.get(f"/api/v1/products/{prod_id}/reviews")).json()
    assert pub_before["total"] == 0
    sum_before = (await client.get(f"/api/v1/products/{prod_id}/rating-summary")).json()
    assert sum_before["total_reviews"] == 0
    assert Decimal(sum_before["average_rating"]) == Decimal("0.00")

    # CUSTOMER cannot access admin moderation APIs
    assert (await client.get("/api/v1/admin/reviews", headers=h1)).status_code == 403
    assert (
        await client.patch(
            f"/api/v1/admin/reviews/{r1['id']}/moderate",
            json={"status": "PUBLISHED"},
            headers=h1,
        )
    ).status_code == 403

    # Moderate: publish r1 & r2, reject r3, hide r4
    assert (
        await client.patch(
            f"/api/v1/admin/reviews/{r1['id']}/moderate",
            json={"status": "PUBLISHED"},
            headers=ha,
        )
    ).json()["status"] == "PUBLISHED"
    assert (
        await client.patch(
            f"/api/v1/admin/reviews/{r2['id']}/moderate",
            json={"status": "PUBLISHED"},
            headers=hm,
        )
    ).json()["status"] == "PUBLISHED"
    assert (
        await client.patch(
            f"/api/v1/admin/reviews/{r3['id']}/moderate",
            json={"status": "REJECTED"},
            headers=ha,
        )
    ).json()["status"] == "REJECTED"
    assert (
        await client.patch(
            f"/api/v1/admin/reviews/{r4['id']}/moderate",
            json={"status": "HIDDEN"},
            headers=hm,
        )
    ).json()["status"] == "HIDDEN"

    # Admin filter/search/detail
    admin_pub = (
        await client.get(
            "/api/v1/admin/reviews",
            params={"status": "PUBLISHED", "search": "desk"},
            headers=ha,
        )
    ).json()
    assert admin_pub["total"] == 1
    assert admin_pub["items"][0]["id"] == r1["id"]

    admin_detail = (
        await client.get(f"/api/v1/admin/reviews/{r3['id']}", headers=hm)
    ).json()
    assert admin_detail["status"] == "REJECTED"

    # Rating summary strictly over PUBLISHED reviews (5 and 3 -> avg 4.00)
    summary = (await client.get(f"/api/v1/products/{prod_id}/rating-summary")).json()
    assert summary["total_reviews"] == 2
    assert Decimal(summary["average_rating"]) == Decimal("4.00")
    dist = summary["distribution"]
    assert dist["five_star_count"] == 1
    assert dist["three_star_count"] == 1
    assert dist["one_star_count"] == 0
    assert dist["two_star_count"] == 0
    assert Decimal(dist["five_star_percentage"]) == Decimal("50.00")
    assert Decimal(dist["three_star_percentage"]) == Decimal("50.00")

    # Public sorting & pagination
    high = (
        await client.get(
            f"/api/v1/products/{prod_id}/reviews",
            params={"sort_by": "highest_rating", "page": 1, "page_size": 1},
        )
    ).json()
    assert high["total"] == 2
    assert high["total_pages"] == 2
    assert high["items"][0]["rating"] == 5

    low = (
        await client.get(
            f"/api/v1/products/{prod_id}/reviews",
            params={"sort_by": "lowest_rating", "page": 1, "page_size": 2},
        )
    ).json()
    assert [i["rating"] for i in low["items"]] == [3, 5]

    oldest = (
        await client.get(
            f"/api/v1/products/{prod_id}/reviews",
            params={"sort_by": "oldest"},
        )
    ).json()
    assert oldest["total"] == 2

    newest = (
        await client.get(
            f"/api/v1/products/{prod_id}/reviews",
            params={"sort_by": "newest"},
        )
    ).json()
    assert newest["total"] == 2

    # Ownership isolation on update & delete
    assert (
        await client.patch(
            f"/api/v1/reviews/{r1['id']}",
            json={"rating": 1},
            headers=h2,
        )
    ).status_code == 403
    assert (
        await client.delete(f"/api/v1/reviews/{r1['id']}", headers=h2)
    ).status_code == 403

    # Editing a PUBLISHED review resets status to PENDING for re-moderation
    upd = await client.patch(
        f"/api/v1/reviews/{r1['id']}",
        json={"rating": 4, "body": "Updated review after a month."},
        headers=h1,
    )
    assert upd.status_code == 200
    assert upd.json()["status"] == "PENDING"
    assert upd.json()["rating"] == 4

    # Customer's own review list includes PENDING reviews
    mine = (await client.get("/api/v1/users/me/reviews", headers=h1)).json()
    assert mine["total"] == 1
    assert mine["items"][0]["status"] == "PENDING"

    # After r1 reset to PENDING, rating summary only reflects r2 (3.00)
    summary_after_edit = (
        await client.get(f"/api/v1/products/{prod_id}/rating-summary")
    ).json()
    assert summary_after_edit["total_reviews"] == 1
    assert Decimal(summary_after_edit["average_rating"]) == Decimal("3.00")

    # Delete own review
    del_res = await client.delete(f"/api/v1/reviews/{r1['id']}", headers=h1)
    assert del_res.status_code == 200
    assert (await client.get("/api/v1/users/me/reviews", headers=h1)).json()[
        "total"
    ] == 0


async def test_rating_summary_cache_invalidation(
    db_session: AsyncSession,
    test_settings: Settings,
) -> None:
    fake_redis = FakeAsyncRedis()
    cache = CacheService(client=fake_redis, settings=test_settings)
    service = ReviewService(db_session, cache=cache)

    buyer = await seed_user(
        db_session,
        full_name="Cache Reviewer",
        email="cache.rev@example.com",
        password="StrongPassword!123",
        role=UserRole.CUSTOMER,
    )
    cat = await _seed_category(db_session, name="CacheCat")
    prod = await _seed_product(
        db_session,
        category=cat,
        name="CacheItem",
        sku="SKU-CCH-1",
        price=Decimal("15.00"),
    )
    await _seed_order_with_items(
        db_session,
        user=buyer,
        items=[(prod, 1, Decimal("15.00"))],
        status=OrderStatus.DELIVERED,
        payment_status=PaymentStatus.PAID,
    )
    await db_session.commit()

    # Warm cache
    s0 = await service.get_rating_summary(product_id=prod.id)
    assert s0.total_reviews == 0
    key = rating_summary_key(prod.id)
    assert key in fake_redis.store

    # Create review -> invalidates cache key
    review = await service.create_review(
        product_id=prod.id,
        user=buyer,
        payload=ReviewCreateRequest(rating=5, body="Cached summary test body."),
    )
    assert key not in fake_redis.store
    assert review.status == ReviewStatus.PENDING
