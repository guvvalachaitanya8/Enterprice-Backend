"""Phase 8 tests: Redis cache, Celery config, notifications, tasks, and outbox."""

import fnmatch
import json
import os
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

import pytest
from httpx import ASGITransport, AsyncClient
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.cache import (
    FEATURED_PRODUCTS_KEY,
    CacheService,
    product_detail_key,
    product_slug_key,
)
from app.core.config import Settings, get_settings
from app.core.redis import redact_redis_url, set_redis_client_for_testing
from app.core.security import hash_password
from app.main import app
from app.models.category import Category
from app.models.inventory import Inventory
from app.models.inventory_reservation import InventoryReservation, ReservationStatus
from app.models.order import Order, OrderStatus, PaymentStatus
from app.models.outbox_event import OutboxEvent, OutboxStatus
from app.models.payment import Payment, PaymentGateway, PaymentRecordStatus
from app.models.product import Product
from app.models.refund import Refund, RefundStatus
from app.models.user import User, UserRole
from app.repositories.outbox_repository import OutboxRepository
from app.schemas.cart import CartItemAddRequest
from app.schemas.category import CategoryCreateRequest, CategoryUpdateRequest
from app.schemas.checkout import CheckoutRequest
from app.schemas.product import ProductCreateRequest, ProductUpdateRequest
from app.services.cart_service import CartService
from app.services.category_service import CategoryService
from app.services.checkout_service import CheckoutConflictError, CheckoutService
from app.services.inventory_alert_service import InventoryAlertService
from app.services.notification_service import (
    NotificationService,
    TransientNotificationError,
)
from app.services.outbox_service import OutboxService, compute_backoff_delay_seconds
from app.services.payment_reconciliation_service import PaymentReconciliationService
from app.services.product_service import ProductService
from app.services.razorpay_service import RazorpayGatewayError
from app.services.reservation_service import ReservationService
from app.workers.celery_app import celery_app, sanitize_task_error
from app.workers.tasks.reports import generate_report_placeholder


class FakeRedis:
    """Minimal async Redis fake supporting GET, SET (with TTL/NX), DELETE, SCAN."""

    def __init__(self) -> None:
        self.store: dict[str, str] = {}
        self.ttls: dict[str, int] = {}
        self.ping_ok = True

    async def ping(self) -> bool:
        if not self.ping_ok:
            raise RedisConnectionError("Redis unavailable")
        return True

    async def get(self, key: str) -> str | None:
        return self.store.get(key)

    async def set(
        self,
        key: str,
        value: str,
        ex: int | None = None,
        nx: bool = False,
    ) -> bool:
        if nx and key in self.store:
            return False
        self.store[key] = value
        if ex is not None:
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

    async def scan_iter(self, match: str = "*", count: int = 100):
        for key in list(self.store.keys()):
            if fnmatch.fnmatch(key, match):
                yield key


class FailingRedis(FakeRedis):
    """Redis fake simulating a complete outage on every command."""

    async def ping(self) -> bool:
        raise RedisConnectionError("Simulated Redis outage")

    async def get(self, key: str) -> str | None:
        raise RedisConnectionError("Simulated Redis outage")

    async def set(
        self,
        key: str,
        value: str,
        ex: int | None = None,
        nx: bool = False,
    ) -> bool:
        raise RedisConnectionError("Simulated Redis outage")

    async def delete(self, *keys: str) -> int:
        raise RedisConnectionError("Simulated Redis outage")

    async def scan_iter(self, match: str = "*", count: int = 100):
        raise RedisConnectionError("Simulated Redis outage")
        yield  # pragma: no cover


class RecordingEmailProvider:
    """In-memory EmailProvider double for notification tests."""

    def __init__(self, *, fail_times: int = 0) -> None:
        self.sent: list[dict[str, str]] = []
        self.fail_times = fail_times
        self.attempts = 0

    async def send(
        self,
        *,
        to_email: str,
        subject: str,
        text_body: str,
        html_body: str,
    ) -> None:
        self.attempts += 1
        if self.attempts <= self.fail_times:
            raise TransientNotificationError("Simulated SMTP timeout")
        self.sent.append(
            {
                "to_email": to_email,
                "subject": subject,
                "text_body": text_body,
                "html_body": html_body,
            }
        )


class StubRazorpay:
    """Stub Razorpay client returning controllable payment/refund lookups."""

    def __init__(
        self,
        *,
        payment_response: dict | Exception | None = None,
        refund_response: dict | Exception | None = None,
    ) -> None:
        self.payment_response = payment_response
        self.refund_response = refund_response

    async def fetch_payment(self, gateway_payment_id: str) -> dict:
        if isinstance(self.payment_response, Exception):
            raise self.payment_response
        return self.payment_response or {
            "id": gateway_payment_id,
            "status": "captured",
        }

    async def fetch_refund(self, gateway_refund_id: str) -> dict:
        if isinstance(self.refund_response, Exception):
            raise self.refund_response
        return self.refund_response or {
            "id": gateway_refund_id,
            "status": "processed",
        }


async def _seed_user(
    session,
    *,
    email: str,
    role: UserRole = UserRole.CUSTOMER,
) -> User:
    user = User(
        full_name="Test User",
        email=email,
        hashed_password=hash_password("StrongPass123!"),
        role=role,
        is_active=True,
    )
    session.add(user)
    await session.flush()
    return user


async def _seed_category(session, *, name: str = "Electronics") -> Category:
    category = Category(
        name=name,
        slug=name.lower().replace(" ", "-"),
        is_active=True,
    )
    session.add(category)
    await session.flush()
    return category


async def _seed_product_and_inventory(
    session,
    *,
    category: Category,
    sku: str = "SKU-100",
    price: Decimal = Decimal("499.00"),
    quantity_available: int = 10,
    reorder_level: int = 5,
    is_featured: bool = True,
) -> tuple[Product, Inventory]:
    product = Product(
        name=f"Product {sku}",
        slug=sku.lower(),
        description="High quality item",
        short_description="Short desc",
        sku=sku,
        category_id=category.id,
        price=price,
        currency="INR",
        is_active=True,
        is_featured=is_featured,
    )
    session.add(product)
    await session.flush()
    inventory = Inventory(
        product_id=product.id,
        quantity_available=quantity_available,
        quantity_reserved=0,
        reorder_level=reorder_level,
    )
    session.add(inventory)
    await session.flush()
    return product, inventory


def _sample_checkout_payload() -> CheckoutRequest:
    return CheckoutRequest.model_validate(
        {
            "shipping_address": {
                "full_name": "Jane Doe",
                "phone": "+919876543210",
                "address_line_1": "123 Market Street",
                "city": "Bengaluru",
                "state": "Karnataka",
                "postal_code": "560001",
                "country": "IN",
            }
        }
    )


async def test_redis_url_redaction_and_json_cache_roundtrip() -> None:
    assert (
        redact_redis_url("rediss://user:supersecret@cache.internal:6380/0")
        == "rediss://***@cache.internal:6380/0"
    )
    assert redact_redis_url(None) == "<unconfigured>"

    fake = FakeRedis()
    cache = CacheService(client=fake)
    assert await cache.get_json("missing") is None

    stored = await cache.set_json(
        "products:detail:1",
        {"price": Decimal("99.50"), "id": uuid.UUID(int=1)},
        ttl_seconds=120,
    )
    assert stored is True
    assert fake.ttls["products:detail:1"] == 120

    raw = fake.store["products:detail:1"]
    assert json.loads(raw)["price"] == "99.50"
    assert (await cache.get_json("products:detail:1"))["price"] == "99.50"

    await cache.set_json("products:list:abc", {"items": []})
    await cache.set_json("products:list:def", {"items": []})
    await cache.set_json(FEATURED_PRODUCTS_KEY, {"items": []})
    await cache.invalidate_product_cache(
        product_id="1",
        slugs=("demo-slug",),
    )
    assert "products:detail:1" not in fake.store
    assert "products:list:abc" not in fake.store
    assert "products:list:def" not in fake.store
    assert FEATURED_PRODUCTS_KEY not in fake.store


async def test_cache_graceful_fallback_when_redis_unavailable() -> None:
    failing = FailingRedis()
    cache = CacheService(client=failing)
    assert await cache.get_json("any") is None
    assert await cache.set_json("any", {"x": 1}) is False
    assert await cache.delete("any") == 0
    assert await cache.delete_pattern("products:*") == 0


async def test_product_and_category_caching_and_checkout_ignores_stale_cache(
    db_session: AsyncSession,
) -> None:
    fake = FakeRedis()
    cache = CacheService(client=fake)
    session = db_session
    if True:
        user = await _seed_user(session, email="buyer@shopsphere.test")
        cat_service = CategoryService(session, cache=cache)
        category = await cat_service.create_category(
            CategoryCreateRequest(name="Audio", description="Audio gear")
        )
        cat_list = await cat_service.list_categories()
        assert cat_list.total == 1
        assert any(k.startswith("categories:list:") for k in fake.store)

        prod_service = ProductService(session, cache=cache)
        product = await prod_service.create_product(
            ProductCreateRequest(
                name="Studio Headphones",
                slug="studio-headphones",
                description="Closed-back studio headphones",
                short_description="Studio monitoring headphones",
                sku="AUD-001",
                category_id=category.id,
                price=Decimal("1000.00"),
                is_featured=True,
            )
        )
        inventory = Inventory(
            product_id=product.id,
            quantity_available=5,
            quantity_reserved=0,
            reorder_level=2,
        )
        session.add(inventory)
        await session.commit()

        # Populate detail, slug, featured caches.
        detail_1 = await prod_service.get_public_product_response_by_id(product.id)
        slug_1 = await prod_service.get_public_product_response_by_slug(
            "studio-headphones"
        )
        featured_1 = await prod_service.list_products(is_featured=True)
        assert detail_1.price == Decimal("1000.00")
        assert slug_1.id == product.id
        assert featured_1.total == 1
        assert product_detail_key(product.id) in fake.store
        assert product_slug_key("studio-headphones") in fake.store
        assert FEATURED_PRODUCTS_KEY in fake.store

        # Mutating category invalidates category & product list caches.
        await cat_service.update_category(
            category.id,
            CategoryUpdateRequest(description="Updated audio gear"),
        )
        assert not any(k.startswith("categories:list:") for k in fake.store)
        assert FEATURED_PRODUCTS_KEY not in fake.store

        # Inject a deliberately stale cached price; checkout MUST use DB price.
        await cache.set_json(
            product_detail_key(product.id),
            {**detail_1.model_dump(mode="json"), "price": "1.00"},
        )
        await prod_service.update_product(
            product.id,
            ProductUpdateRequest(price=Decimal("1250.00")),
        )
        assert product_detail_key(product.id) not in fake.store

        # Even if stale price is placed back into Redis right before checkout:
        await cache.set_json(
            product_detail_key(product.id),
            {**detail_1.model_dump(mode="json"), "price": "1.00"},
        )
        cart_service = CartService(session)
        await cart_service.add_item(
            user=user,
            payload=CartItemAddRequest(product_id=product.id, quantity=1),
        )
        checkout_service = CheckoutService(session)
        order, replayed = await checkout_service.checkout(
            user=user,
            payload=_sample_checkout_payload(),
            idempotency_key="checkout-cache-test-1",
        )
        assert replayed is False
        assert order.total_amount == Decimal("1250.00")


async def test_celery_configuration_and_task_registration() -> None:
    celery_app.loader.import_default_modules()
    assert celery_app.conf.task_serializer == "json"
    assert celery_app.conf.result_serializer == "json"
    assert list(celery_app.conf.accept_content) == ["json"]
    assert celery_app.conf.enable_utc is True
    assert celery_app.conf.task_acks_late is True
    assert celery_app.conf.worker_prefetch_multiplier == 1

    expected_tasks = {
        "app.workers.tasks.notifications.send_order_confirmation",
        "app.workers.tasks.notifications.send_payment_status_notification",
        "app.workers.tasks.notifications.send_refund_notification",
        "app.workers.tasks.notifications.send_shipping_update_notification",
        "app.workers.tasks.notifications.send_low_stock_alert_notification",
        "app.workers.tasks.inventory.cleanup_expired_reservations",
        "app.workers.tasks.inventory.scan_low_stock_inventory",
        "app.workers.tasks.payments.reconcile_pending_payments",
        "app.workers.tasks.payments.reconcile_pending_refunds",
        "app.workers.tasks.outbox.dispatch_pending_outbox_events",
        "app.workers.tasks.reports.generate_report_placeholder",
    }
    assert expected_tasks.issubset(set(celery_app.tasks.keys()))
    assert "cleanup-expired-reservations" in celery_app.conf.beat_schedule
    assert "dispatch-outbox-events" in celery_app.conf.beat_schedule
    assert "scan-low-stock-alerts" in celery_app.conf.beat_schedule
    assert "reconcile-pending-payments" in celery_app.conf.beat_schedule
    assert "reconcile-pending-refunds" in celery_app.conf.beat_schedule
    assert generate_report_placeholder.run("daily")["status"] == "deferred"
    assert sanitize_task_error(ValueError("boom")).startswith("ValueError:")


async def test_notifications_templates_dedup_and_transient_retry() -> None:
    dedup: set[str] = set()
    provider = RecordingEmailProvider(fail_times=1)
    service = NotificationService(provider=provider, dedup_store=dedup)

    # First attempt fails transiently and releases dedup key so retry succeeds.
    with pytest.raises(TransientNotificationError):
        await service.send_order_confirmation(
            to_email="customer@example.com",
            order_id="ord-1",
            order_number="ORD-20261227-AAAA",
            total_amount="599.00",
            currency="INR",
        )

    sent_first = await service.send_order_confirmation(
        to_email="customer@example.com",
        order_id="ord-1",
        order_number="ORD-20261227-AAAA",
        total_amount="599.00",
        currency="INR",
    )
    sent_duplicate = await service.send_order_confirmation(
        to_email="customer@example.com",
        order_id="ord-1",
        order_number="ORD-20261227-AAAA",
        total_amount="599.00",
        currency="INR",
    )
    assert sent_first is True
    assert sent_duplicate is False
    assert len(provider.sent) == 1
    assert "ORD-20261227-AAAA" in provider.sent[0]["html_body"]
    assert "ORD-20261227-AAAA" in provider.sent[0]["text_body"]

    # Verify remaining notification helpers dispatch cleanly.
    assert (
        await service.send_payment_success(
            to_email="c@example.com",
            payment_id="p1",
            order_number="ORD-1",
            amount="100.00",
            currency="INR",
        )
        is True
    )
    assert (
        await service.send_payment_failure(
            to_email="c@example.com",
            payment_id="p2",
            order_number="ORD-2",
            reason="BAD_REQUEST",
        )
        is True
    )
    assert (
        await service.send_refund_completed(
            to_email="c@example.com",
            refund_id="r1",
            order_number="ORD-1",
            amount="50.00",
            currency="INR",
        )
        is True
    )
    assert (
        await service.send_shipping_update(
            to_email="c@example.com",
            order_id="ord-1",
            order_number="ORD-1",
            status_label="SHIPPED",
        )
        is True
    )
    assert (
        await service.send_low_stock_alert(
            to_email="ops@example.com",
            inventory_id="inv-1",
            product_id="prod-1",
            sellable_stock=2,
            reorder_level=5,
            sku="SKU-1",
        )
        is True
    )


async def test_inventory_expiry_cleanup_and_low_stock_dedup(
    db_session: AsyncSession,
) -> None:
    session = db_session
    if True:
        user = await _seed_user(session, email="inv@shopsphere.test")
        category = await _seed_category(session, name="Gadgets")
        _, inventory = await _seed_product_and_inventory(
            session,
            category=category,
            sku="GAD-01",
            quantity_available=5,
            reorder_level=3,
        )
        inventory.quantity_reserved = 3
        expired_res = InventoryReservation(
            inventory_id=inventory.id,
            user_id=user.id,
            quantity=3,
            status=ReservationStatus.ACTIVE,
            idempotency_key="exp-key-1",
            expires_at=datetime.now(UTC) - timedelta(minutes=5),
        )
        session.add(expired_res)
        await session.commit()

        res_service = ReservationService(session)
        assert await res_service.expire_stale_reservations() == 1
        # Running again is idempotent and releases nothing twice.
        assert await res_service.expire_stale_reservations() == 0

        await session.refresh(inventory)
        assert inventory.quantity_reserved == 0

        # Force low sellable stock and scan twice on the same day.
        inventory.quantity_available = 2
        await session.commit()

        alert_service = InventoryAlertService(session)
        now = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)
        first_scan = await alert_service.scan_low_stock(now=now)
        second_scan = await alert_service.scan_low_stock(now=now)
        assert first_scan == {
            "scanned": 1,
            "alerts_created": 1,
            "duplicates_skipped": 0,
        }
        assert second_scan == {
            "scanned": 1,
            "alerts_created": 0,
            "duplicates_skipped": 1,
        }


async def test_payment_and_refund_reconciliation_and_no_regression(
    db_session: AsyncSession,
) -> None:
    session = db_session
    if True:
        user = await _seed_user(session, email="pay@shopsphere.test")
        order = Order(
            order_number="ORD-REC-001",
            user_id=user.id,
            status=OrderStatus.PENDING,
            payment_status=PaymentStatus.PENDING,
            currency="INR",
            subtotal=Decimal("200.00"),
            discount_amount=Decimal("0.00"),
            tax_amount=Decimal("0.00"),
            shipping_amount=Decimal("0.00"),
            total_amount=Decimal("200.00"),
            shipping_address={"city": "Mumbai"},
            idempotency_key="ord-rec-1",
            idempotency_fingerprint="fp-rec-1",
        )
        session.add(order)
        await session.flush()

        payment = Payment(
            order_id=order.id,
            user_id=user.id,
            gateway=PaymentGateway.RAZORPAY,
            gateway_order_id="order_gw_rec_1",
            gateway_payment_id="pay_gw_rec_1",
            amount=Decimal("200.00"),
            currency="INR",
            status=PaymentRecordStatus.AUTHORIZED,
            idempotency_key="pay-rec-1",
        )
        session.add(payment)
        await session.commit()

        # Transient gateway error is counted safely without corrupting state.
        err_service = PaymentReconciliationService(
            session,
            razorpay=StubRazorpay(payment_response=RazorpayGatewayError("503")),
        )
        err_stats = await err_service.reconcile_pending_payments()
        assert err_stats["checked"] == 1
        assert err_stats["errors"] == 1

        # Successful reconciliation marks payment CAPTURED.
        ok_service = PaymentReconciliationService(
            session,
            razorpay=StubRazorpay(payment_response={"status": "captured"}),
        )
        ok_stats = await ok_service.reconcile_pending_payments()
        assert ok_stats["captured"] == 1
        await session.refresh(payment)
        assert payment.status == PaymentRecordStatus.CAPTURED

        # Pending refund transitions cleanly to PROCESSED.
        refund = Refund(
            payment_id=payment.id,
            requested_by=user.id,
            gateway_refund_id="rfnd_gw_1",
            amount=Decimal("200.00"),
            status=RefundStatus.PENDING,
            reason="Customer requested",
            idempotency_key="rfnd-rec-1",
        )
        session.add(refund)
        await session.commit()

        rfnd_stats = await ok_service.reconcile_pending_refunds()
        assert rfnd_stats["processed"] == 1
        await session.refresh(refund)
        await session.refresh(payment)
        assert refund.status == RefundStatus.PROCESSED
        assert payment.status == PaymentRecordStatus.REFUNDED

        # Subsequent failure response must never regress CAPTURED/REFUNDED payments.
        fail_service = PaymentReconciliationService(
            session,
            razorpay=StubRazorpay(payment_response={"status": "failed"}),
        )
        assert (await fail_service.reconcile_pending_payments())["checked"] == 0


async def test_transactional_outbox_commit_rollback_retry_and_claim(
    db_session: AsyncSession,
) -> None:
    session = db_session
    if True:
        user = await _seed_user(session, email="outbox@shopsphere.test")
        category = await _seed_category(session, name="Books")
        product, _ = await _seed_product_and_inventory(
            session,
            category=category,
            sku="BK-01",
            quantity_available=1,
        )
        product_id = product.id
        cart_service = CartService(session)
        await cart_service.add_item(
            user=user,
            payload=CartItemAddRequest(product_id=product_id, quantity=1),
        )
        await session.commit()

        # Simulate out-of-stock failure at checkout -> NO outbox event persisted.
        inv = (
            await session.execute(
                select(Inventory).where(Inventory.product_id == product_id)
            )
        ).scalar_one()
        inv.quantity_available = 0
        await session.commit()

        checkout_service = CheckoutService(session)
        with pytest.raises(CheckoutConflictError):
            await checkout_service.checkout(
                user=user,
                payload=_sample_checkout_payload(),
                idempotency_key="outbox-rollback-1",
            )
        events_after_fail = (await session.execute(select(OutboxEvent))).scalars().all()
        assert events_after_fail == []

        # Restore stock -> checkout commits BOTH order and outbox event atomically.
        inv = (
            await session.execute(
                select(Inventory).where(Inventory.product_id == product_id)
            )
        ).scalar_one()
        inv.quantity_available = 2
        await session.commit()
        await session.refresh(user)

        order, _ = await checkout_service.checkout(
            user=user,
            payload=_sample_checkout_payload(),
            idempotency_key="outbox-commit-1",
        )
        events = (await session.execute(select(OutboxEvent))).scalars().all()
        assert len(events) == 1
        assert events[0].event_type == "order.created"
        assert events[0].aggregate_id == str(order.id)
        assert events[0].status == OutboxStatus.PENDING

        # Test retry backoff + eventual permanent FAILED after max_attempts.
        outbox_service = OutboxService(session)
        assert compute_backoff_delay_seconds(1) == 30
        assert compute_backoff_delay_seconds(2) == 60

        calls = 0

        async def flaky_handler(_event: OutboxEvent) -> None:
            nonlocal calls
            calls += 1
            raise RuntimeError("Downstream down")

        t0 = datetime.now(UTC)
        r1 = await outbox_service.process_pending_events(
            handlers={"order.created": flaky_handler},
            max_attempts=2,
            now=t0,
        )
        assert r1["retried"] == 1
        await session.refresh(events[0])
        assert events[0].status == OutboxStatus.PENDING
        assert events[0].attempts == 1
        assert events[0].last_error is not None

        # Not due yet -> skipped cleanly.
        r_early = await outbox_service.process_pending_events(
            handlers={"order.created": flaky_handler},
            max_attempts=2,
            now=t0 + timedelta(seconds=5),
        )
        assert r_early["claimed"] == 0

        # Due after backoff -> hits max_attempts and transitions to FAILED.
        r2 = await outbox_service.process_pending_events(
            handlers={"order.created": flaky_handler},
            max_attempts=2,
            now=t0 + timedelta(seconds=60),
        )
        assert r2["failed"] == 1
        await session.refresh(events[0])
        assert events[0].status == OutboxStatus.FAILED
        assert calls == 2

        # Duplicate recording with the same idempotency_key returns existing row.
        dup = await outbox_service.record_event_in_transaction(
            event_type="order.created",
            aggregate_type="order",
            aggregate_id=str(order.id),
            idempotency_key=f"order.created:{order.id}",
            payload={},
        )
        assert dup.id == events[0].id

        # Second event verifies happy-path claiming skips PROCESSING rows.
        repo = OutboxRepository(session)
        ev2 = await repo.create_event(
            event_type="order.shipped",
            aggregate_type="order",
            aggregate_id=str(order.id),
            payload={"order_id": str(order.id)},
        )
        await session.commit()
        claimed = await repo.claim_pending_batch(now=datetime.now(UTC))
        assert [e.id for e in claimed] == [ev2.id]
        # Claiming again while PROCESSING returns nothing.
        assert await repo.claim_pending_batch(now=datetime.now(UTC)) == []
        await session.rollback()


async def test_health_ready_reports_disconnected_cache_without_503() -> None:
    set_redis_client_for_testing(FailingRedis())
    try:
        settings = Settings(
            _env_file=None,
            APP_ENV="testing",
            REDIS_URL="redis://localhost:6379/0",
        )
        app.dependency_overrides[get_settings] = lambda: settings
        with patch("app.api.health.check_database_connection", return_value=None):
            transport = ASGITransport(app=app)
            async with AsyncClient(
                transport=transport,
                base_url="http://testserver",
            ) as client:
                liveness = await client.get("/health")
                ready = await client.get("/health/ready")
        assert liveness.status_code == 200
        assert ready.status_code == 200
        assert ready.json() == {
            "status": "ready",
            "database": "connected",
            "cache": "disconnected",
        }
    finally:
        app.dependency_overrides.clear()
        set_redis_client_for_testing(None)


@pytest.mark.redis_integration
async def test_live_redis_roundtrip() -> None:
    redis_url = os.getenv("TEST_REDIS_URL")
    if not redis_url:
        pytest.skip("TEST_REDIS_URL is not configured.")
    from redis.asyncio import Redis

    client = Redis.from_url(redis_url, decode_responses=True)
    try:
        cache = CacheService(client=client)
        key = f"shopsphere:test:{uuid.uuid4()}"
        assert await cache.set_json(key, {"ok": True}, ttl_seconds=30) is True
        assert await cache.get_json(key) == {"ok": True}
        assert await cache.delete(key) == 1
    finally:
        await client.aclose()
