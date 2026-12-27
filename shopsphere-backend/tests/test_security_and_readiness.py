"""Phase 10 tests: production config safety, security hardening, and observability."""

import json
import logging
import secrets
from decimal import Decimal

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.logging import JsonLogFormatter, redact_text, request_id_ctx
from app.core.metrics import MetricsCollector
from app.core.rate_limit import reset_rate_limiter
from app.main import app, create_app
from app.models.category import Category
from app.models.order import Order, OrderStatus, PaymentStatus
from app.models.order_item import OrderItem
from app.models.payment import Payment, PaymentGateway, PaymentRecordStatus
from app.models.product import Product
from app.models.product_review import ProductReview, ReviewStatus
from app.models.user import User, UserRole
from app.repositories.review_repository import ReviewRepository
from app.services.razorpay_service import RazorpayService
from app.services.webhook_service import WebhookPayloadError, WebhookService
from tests.conftest import seed_user


def _valid_prod_kwargs() -> dict[str, object]:
    return {
        "APP_ENV": "production",
        "DEBUG": False,
        "DATABASE_URL": "postgresql+psycopg://appuser:realpw@db.internal:5432/shopsphere",
        "JWT_SECRET_KEY": secrets.token_urlsafe(48),
        "REDIS_URL": "rediss://cache.internal:6380/0",
        "CELERY_BROKER_URL": "rediss://cache.internal:6380/1",
        "CELERY_RESULT_BACKEND": "rediss://cache.internal:6380/2",
        "CORS_ALLOWED_ORIGINS": "https://shop.example.com",
        "RAZORPAY_BASE_URL": "https://api.razorpay.com/v1",
    }


def test_production_config_accepts_valid_settings() -> None:
    cfg = Settings(**_valid_prod_kwargs())
    assert cfg.app_env == "production"
    assert cfg.debug is False
    assert cfg.docs_enabled is False
    assert cfg.cors_origins_list == ["https://shop.example.com"]


@pytest.mark.parametrize(
    ("override_key", "override_val", "expected_fragment"),
    [
        ("DEBUG", True, "DEBUG must be false"),
        ("DATABASE_URL", None, "DATABASE_URL is required"),
        (
            "DATABASE_URL",
            "postgresql+psycopg://u:CHANGE_ME_PW@db:5432/shopsphere",
            "placeholder",
        ),
        ("JWT_SECRET_KEY", None, "JWT_SECRET_KEY is required"),
        (
            "JWT_SECRET_KEY",
            "CHANGE_ME_GENERATE_A_RANDOM_SECRET_AT_LEAST_32_CHARS",
            "placeholder",
        ),
        ("REDIS_URL", None, "REDIS_URL is required"),
        ("CELERY_BROKER_URL", None, "CELERY_BROKER_URL is required"),
        ("CELERY_RESULT_BACKEND", None, "CELERY_RESULT_BACKEND is required"),
        ("CORS_ALLOWED_ORIGINS", "*", "must not contain '*'"),
        ("RAZORPAY_BASE_URL", "http://insecure.example.com/v1", "https://"),
        ("RAZORPAY_KEY_ID", "rzp_test_CHANGE_ME", "placeholder"),
    ],
)
def test_production_config_rejects_unsafe_settings(
    override_key: str,
    override_val: object,
    expected_fragment: str,
) -> None:
    kwargs = _valid_prod_kwargs()
    kwargs[override_key] = override_val
    with pytest.raises(ValidationError) as exc_info:
        Settings(**kwargs)
    assert expected_fragment.lower() in str(exc_info.value).lower()


async def test_health_live_and_security_headers() -> None:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
        res = await ac.get("/health/live", headers={"X-Request-ID": "req-abc-123"})

    assert res.status_code == 200
    assert res.json()["status"] == "healthy"
    assert res.headers["X-Request-ID"] == "req-abc-123"
    assert res.headers["X-Content-Type-Options"] == "nosniff"
    assert res.headers["X-Frame-Options"] == "DENY"
    assert res.headers["Referrer-Policy"] == "strict-origin-when-cross-origin"
    assert "camera=()" in res.headers["Permissions-Policy"]


async def test_invalid_request_id_is_replaced() -> None:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
        res = await ac.get(
            "/health/live",
            headers={"X-Request-ID": "bad id\r\ninjected"},
        )

    assert res.status_code == 200
    generated = res.headers["X-Request-ID"]
    assert "injected" not in generated
    assert len(generated) == 32


async def test_no_store_cache_header_on_auth_routes() -> None:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
        res = await ac.get("/api/v1/auth/me")

    assert res.status_code == 401
    assert res.headers.get("Cache-Control") == "no-store"
    assert res.headers.get("Pragma") == "no-cache"


async def test_request_body_size_limit_rejects_oversized_payload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = get_settings().model_copy(update={"max_request_body_bytes": 1024})
    monkeypatch.setattr("app.core.middleware.get_settings", lambda: settings)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
        res = await ac.post(
            "/api/v1/webhooks/razorpay",
            content=b"x" * 2048,
            headers={"Content-Type": "application/json"},
        )

    assert res.status_code == 413
    assert "maximum allowed size" in res.json()["detail"].lower()


async def test_auth_rate_limiting_returns_429(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reset_rate_limiter()
    settings = get_settings().model_copy(
        update={
            "rate_limit_enabled": True,
            "auth_rate_limit_per_minute": 2,
            "redis_url": None,
        }
    )
    monkeypatch.setattr("app.core.middleware.get_settings", lambda: settings)

    # Use malformed JSON body so rate limiter triggers before hitting DB.
    r1 = await client.post("/api/v1/auth/login", json={})
    r2 = await client.post("/api/v1/auth/login", json={})
    r3 = await client.post("/api/v1/auth/login", json={})

    assert r1.status_code == 422
    assert r2.status_code == 422
    assert r3.status_code == 429
    assert int(r3.headers["Retry-After"]) >= 1
    reset_rate_limiter()


async def test_unhandled_exception_handler_sanitizes_500() -> None:
    test_app = create_app()

    @test_app.get("/_boom_test")
    async def _boom() -> None:
        raise RuntimeError("postgresql+psycopg://secret:pass@db/main internal crash")

    transport = ASGITransport(app=test_app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
        res = await ac.get("/_boom_test", headers={"X-Request-ID": "trace-99"})

    assert res.status_code == 500
    body = res.json()
    assert body["request_id"] == "trace-99"
    assert "secret" not in res.text
    assert "traceback" not in res.text.lower()


def test_structured_json_logger_redacts_secrets() -> None:
    formatter = JsonLogFormatter()
    token = request_id_ctx.set("req-log-42")
    try:
        record = logging.LogRecord(
            name="shopsphere.test",
            level=logging.WARNING,
            pathname=__file__,
            lineno=1,
            msg=(
                "Auth header Bearer eyJhbGciOiJIUzI1NiJ9.abc.def and "
                "dsn postgresql+psycopg://user:supersecret@db:5432/app"
            ),
            args=(),
            exc_info=None,
        )
        record.event = "security.test"
        record.meta = {
            "password": "MyPassword123!",
            "razorpay_key_secret": "rzp_secret_value",
            "safe_field": "ok",
        }
        rendered = formatter.format(record)
    finally:
        request_id_ctx.reset(token)

    data = json.loads(rendered)
    assert data["request_id"] == "req-log-42"
    assert data["event"] == "security.test"
    assert "eyJhbGciOiJIUzI1NiJ9" not in data["message"]
    assert "supersecret" not in data["message"]
    assert data["meta"]["password"] == "[REDACTED]"
    assert data["meta"]["razorpay_key_secret"] == "[REDACTED]"
    assert data["meta"]["safe_field"] == "ok"
    assert "[REDACTED]" in redact_text("Bearer top.secret.jwt")


def test_metrics_collector_tracks_counts_and_latency() -> None:
    collector = MetricsCollector()
    collector.record_request(status_code=200, duration_ms=10.5)
    collector.record_request(status_code=404, duration_ms=5.0)
    collector.record_request(status_code=500, duration_ms=14.5)
    snap = collector.snapshot()
    assert snap.request_count == 3
    assert snap.error_4xx_count == 1
    assert snap.error_5xx_count == 1
    assert snap.average_latency_ms == 10.0
    assert snap.requests_by_status_class == {"2xx": 1, "4xx": 1, "5xx": 1}


@pytest.mark.parametrize(
    "bad_id",
    [
        "../../admin/secrets",
        "pay_123?override=1",
        "pay_123#frag",
        "pay with space",
        "",
    ],
)
async def test_razorpay_rejects_malicious_gateway_ids(bad_id: str) -> None:
    settings = Settings(
        APP_ENV="testing",
        RAZORPAY_KEY_ID="rzp_test_key",
        RAZORPAY_KEY_SECRET="rzp_test_secret_value",
    )
    svc = RazorpayService(settings=settings)
    with pytest.raises(ValueError, match="Invalid"):
        await svc.fetch_payment(bad_id)
    with pytest.raises(ValueError, match="Invalid"):
        await svc.fetch_refund(bad_id)


async def test_review_search_escapes_sql_like_wildcards(
    db_session: AsyncSession,
) -> None:
    user = await seed_user(
        db_session,
        full_name="Wildcard Tester",
        email="wild@example.com",
        password="StrongPassword!123",
        role=UserRole.CUSTOMER,
    )
    cat = Category(name="WildCat", slug="wildcat")
    db_session.add(cat)
    await db_session.flush()

    prod = Product(
        name="WildProd",
        slug="wildprod",
        description="desc",
        short_description="short",
        sku="SKU-WLD-1",
        category_id=cat.id,
        price=Decimal("20.00"),
    )
    db_session.add(prod)
    await db_session.flush()

    order = Order(
        order_number="ORD-WLD-1",
        user_id=user.id,
        status=OrderStatus.DELIVERED,
        payment_status=PaymentStatus.PAID,
        currency="INR",
        subtotal=Decimal("20.00"),
        total_amount=Decimal("20.00"),
        shipping_address={"full_name": "Wild", "address_line_1": "1 St"},
        idempotency_key="wld-idem",
        idempotency_fingerprint="a" * 64,
    )
    db_session.add(order)
    await db_session.flush()

    item = OrderItem(
        order_id=order.id,
        product_id=prod.id,
        product_name_snapshot="WildProd",
        sku_snapshot="SKU-WLD-1",
        unit_price=Decimal("20.00"),
        quantity=1,
        line_total=Decimal("20.00"),
    )
    db_session.add(item)
    await db_session.flush()

    db_session.add(
        ProductReview(
            product_id=prod.id,
            user_id=user.id,
            order_item_id=item.id,
            rating=5,
            title="Plain review",
            body="Nothing special here.",
            status=ReviewStatus.PUBLISHED,
            verified_purchase=True,
        )
    )
    await db_session.commit()

    repo = ReviewRepository(db_session)
    # Searching literal '%' must NOT match unrelated rows.
    items, total = await repo.list_reviews(search="%")
    assert total == 0
    assert items == []


async def test_webhook_rejects_boolean_amount_value(
    db_session: AsyncSession,
) -> None:
    user = User(
        email="boolwh@example.com",
        hashed_password="hashed",
        full_name="Bool Webhook",
        role=UserRole.CUSTOMER,
        is_active=True,
    )
    db_session.add(user)
    await db_session.flush()

    order = Order(
        order_number="ORD-BOOL-1",
        user_id=user.id,
        status=OrderStatus.CONFIRMED,
        payment_status=PaymentStatus.PAID,
        currency="INR",
        subtotal=Decimal("100.00"),
        total_amount=Decimal("100.00"),
        shipping_address={"full_name": "Bool Webhook", "address_line_1": "1 St"},
        idempotency_key="bool-idem-1",
        idempotency_fingerprint="b" * 64,
    )
    db_session.add(order)
    await db_session.flush()

    payment = Payment(
        order_id=order.id,
        user_id=user.id,
        gateway=PaymentGateway.RAZORPAY,
        gateway_order_id="order_bool_1",
        gateway_payment_id="pay_bool_test",
        amount=Decimal("100.00"),
        currency="INR",
        status=PaymentRecordStatus.CAPTURED,
        idempotency_key="pay-bool-idem-1",
    )
    db_session.add(payment)
    await db_session.commit()

    svc = WebhookService(db_session)
    with pytest.raises(WebhookPayloadError, match="amount"):
        await svc._handle_refund_event(
            "refund.processed",
            {
                "payload": {
                    "refund": {
                        "entity": {
                            "id": "rfnd_bool_1",
                            "payment_id": "pay_bool_test",
                            "amount": True,
                        }
                    }
                }
            },
        )
