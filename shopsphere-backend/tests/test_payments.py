"""Comprehensive tests for Phase 7 Razorpay payments, webhooks, and refunds.

All gateway calls are mocked via dependency override; zero real-money calls occur.
"""

import hashlib
import hmac
import json
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from unittest.mock import patch

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.payments import get_razorpay_service
from app.core.config import Settings
from app.main import app
from app.models.inventory import Inventory
from app.models.inventory_movement import InventoryMovement, MovementType
from app.models.inventory_reservation import (
    InventoryReservation,
    ReservationStatus,
)
from app.models.order import Order, OrderStatus, PaymentStatus
from app.models.order_status_history import OrderStatusHistory
from app.models.payment import Payment, PaymentRecordStatus
from app.models.refund import RefundStatus
from app.models.user import UserRole
from app.models.webhook_event import WebhookEvent, WebhookProcessingStatus
from app.services.razorpay_service import (
    RazorpayService,
    from_minor_units,
    to_minor_units,
)
from tests.conftest import seed_user

TEST_PASSWORD = "PaymentPassword!2026"
FAKE_KEY_ID = "rzp_test_shop123456"
FAKE_KEY_SECRET = "fake_test_key_secret_for_hmac_verification_only"
FAKE_WEBHOOK_SECRET = "fake_test_webhook_secret_for_hmac_verification"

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


class FakeRazorpayService(RazorpayService):
    """In-memory Razorpay stub using real HMAC-SHA256 verification."""

    def __init__(self) -> None:
        settings = Settings(
            RAZORPAY_KEY_ID=FAKE_KEY_ID,
            RAZORPAY_KEY_SECRET=FAKE_KEY_SECRET,
            RAZORPAY_WEBHOOK_SECRET=FAKE_WEBHOOK_SECRET,
        )
        super().__init__(settings=settings)
        self.create_order_calls = 0
        self.refund_calls = 0
        self.next_refund_status = "processed"
        self.payments_by_id: dict[str, dict[str, Any]] = {}

    async def create_order(
        self,
        *,
        amount_paise: int,
        currency: str,
        receipt: str,
        notes: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        self.create_order_calls += 1
        return {
            "id": f"order_{uuid.uuid4().hex[:14]}",
            "amount": amount_paise,
            "currency": currency,
            "receipt": receipt,
            "status": "created",
        }

    async def fetch_payment(self, gateway_payment_id: str) -> dict[str, Any]:
        return self.payments_by_id[gateway_payment_id]

    async def create_refund(
        self,
        *,
        gateway_payment_id: str,
        amount_paise: int,
        notes: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        self.refund_calls += 1
        return {
            "id": f"rfnd_{uuid.uuid4().hex[:14]}",
            "payment_id": gateway_payment_id,
            "amount": amount_paise,
            "status": self.next_refund_status,
        }


def _sign_payment(order_id: str, payment_id: str) -> str:
    msg = f"{order_id}|{payment_id}".encode()
    return hmac.new(FAKE_KEY_SECRET.encode(), msg, hashlib.sha256).hexdigest()


def _sign_webhook(raw_body: bytes) -> str:
    return hmac.new(
        FAKE_WEBHOOK_SECRET.encode(),
        raw_body,
        hashlib.sha256,
    ).hexdigest()


@pytest.fixture
def fake_rzp() -> FakeRazorpayService:
    svc = FakeRazorpayService()
    app.dependency_overrides[get_razorpay_service] = lambda: svc
    try:
        yield svc
    finally:
        app.dependency_overrides.pop(get_razorpay_service, None)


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


async def _create_order(
    client: AsyncClient,
    admin_h: dict[str, str],
    cust_h: dict[str, str],
    *,
    sku: str,
    price: str = "499.50",
    stock: int = 10,
    quantity: int = 1,
) -> tuple[dict[str, Any], str]:
    cat = await client.post(
        "/api/v1/categories",
        json={"name": f"PayCat-{sku}"},
        headers=admin_h,
    )
    assert cat.status_code == 201
    prod = await client.post(
        "/api/v1/products",
        json={
            "name": f"Product {sku}",
            "description": "Payment test item.",
            "short_description": "Test item.",
            "sku": sku,
            "category_id": cat.json()["id"],
            "price": price,
        },
        headers=admin_h,
    )
    assert prod.status_code == 201
    product_id = prod.json()["id"]
    inv = await client.post(
        f"/api/v1/inventory/{product_id}/initialize",
        json={"quantity_available": stock, "reorder_level": 1},
        headers=admin_h,
    )
    assert inv.status_code == 201
    cart = await client.post(
        "/api/v1/cart/items",
        json={"product_id": product_id, "quantity": quantity},
        headers=cust_h,
    )
    assert cart.status_code == 200
    order = await client.post(
        "/api/v1/checkout",
        json={"shipping_address": INDIA_ADDRESS},
        headers={**cust_h, "Idempotency-Key": f"chk-{sku}-{uuid.uuid4().hex[:6]}"},
    )
    assert order.status_code == 201
    return order.json(), product_id


def test_decimal_paise_conversion() -> None:
    assert to_minor_units(Decimal("499.50")) == 49950
    assert to_minor_units(Decimal("0.10")) == 10
    assert to_minor_units(Decimal("19.995")) == 2000
    assert from_minor_units(49950) == Decimal("499.50")


async def test_create_payment_order_rules_and_idempotency(
    client: AsyncClient,
    db_session: AsyncSession,
    fake_rzp: FakeRazorpayService,
) -> None:
    admin_h, _ = await _auth_headers(
        client, db_session, role=UserRole.ADMIN, email="pay-adm-1@example.com"
    )
    cust_a_h, _ = await _auth_headers(
        client, db_session, role=UserRole.CUSTOMER, email="pay-a-1@example.com"
    )
    cust_b_h, _ = await _auth_headers(
        client, db_session, role=UserRole.CUSTOMER, email="pay-b-1@example.com"
    )

    order_a, _ = await _create_order(
        client, admin_h, cust_a_h, sku="PAY-CR-1", price="499.50"
    )
    order_cancelled, _ = await _create_order(
        client, admin_h, cust_a_h, sku="PAY-CR-2", price="100.00"
    )
    await client.post(
        f"/api/v1/orders/{order_cancelled['id']}/cancel", headers=cust_a_h
    )

    # Reject client-supplied amount.
    assert (
        await client.post(
            "/api/v1/payments/create-order",
            json={"order_id": order_a["id"], "amount": "1.00"},
            headers={**cust_a_h, "Idempotency-Key": "pay-bad-amt"},
        )
    ).status_code == 422

    # Reject another customer's order.
    assert (
        await client.post(
            "/api/v1/payments/create-order",
            json={"order_id": order_a["id"]},
            headers={**cust_b_h, "Idempotency-Key": "pay-other-1"},
        )
    ).status_code == 404

    # Reject cancelled order.
    assert (
        await client.post(
            "/api/v1/payments/create-order",
            json={"order_id": order_cancelled["id"]},
            headers={**cust_a_h, "Idempotency-Key": "pay-canc-1"},
        )
    ).status_code == 409

    # Create valid payment order using DB amount (499.50 -> 49950 paise).
    resp = await client.post(
        "/api/v1/payments/create-order",
        json={"order_id": order_a["id"]},
        headers={**cust_a_h, "Idempotency-Key": "pay-key-1"},
    )
    assert resp.status_code == 201
    data = resp.json()
    assert data["razorpay_key_id"] == FAKE_KEY_ID
    assert FAKE_KEY_SECRET not in resp.text
    assert FAKE_WEBHOOK_SECRET not in resp.text
    assert Decimal(data["amount"]) == Decimal("499.50")
    assert data["amount_paise"] == 49950
    assert data["status"] == "CREATED"
    assert fake_rzp.create_order_calls == 1

    # Duplicate idempotency key returns 200 without calling gateway again.
    replay = await client.post(
        "/api/v1/payments/create-order",
        json={"order_id": order_a["id"]},
        headers={**cust_a_h, "Idempotency-Key": "pay-key-1"},
    )
    assert replay.status_code == 200
    assert replay.json()["gateway_order_id"] == data["gateway_order_id"]
    assert fake_rzp.create_order_calls == 1

    # Reusing key for a different order -> 409 Conflict.
    order_b, _ = await _create_order(client, admin_h, cust_a_h, sku="PAY-CR-3")
    assert (
        await client.post(
            "/api/v1/payments/create-order",
            json={"order_id": order_b["id"]},
            headers={**cust_a_h, "Idempotency-Key": "pay-key-1"},
        )
    ).status_code == 409


async def test_verify_signature_confirms_order_and_stock_once(
    client: AsyncClient,
    db_session: AsyncSession,
    fake_rzp: FakeRazorpayService,
) -> None:
    admin_h, _ = await _auth_headers(
        client, db_session, role=UserRole.ADMIN, email="pay-adm-ver@example.com"
    )
    cust_h, _ = await _auth_headers(
        client, db_session, role=UserRole.CUSTOMER, email="pay-cust-ver@example.com"
    )

    order, product_id = await _create_order(
        client, admin_h, cust_h, sku="PAY-VER-1", price="250.00", stock=5, quantity=2
    )
    created = await client.post(
        "/api/v1/payments/create-order",
        json={"order_id": order["id"]},
        headers={**cust_h, "Idempotency-Key": "pay-ver-key-1"},
    )
    gw_order_id = created.json()["gateway_order_id"]
    gw_pay_id = "pay_VerifySuccess01"
    valid_sig = _sign_payment(gw_order_id, gw_pay_id)

    # Invalid signature rejected.
    assert (
        await client.post(
            "/api/v1/payments/verify",
            json={
                "razorpay_order_id": gw_order_id,
                "razorpay_payment_id": gw_pay_id,
                "razorpay_signature": "0" * 64,
            },
            headers=cust_h,
        )
    ).status_code == 400

    # Amount mismatch rejected.
    fake_rzp.payments_by_id[gw_pay_id] = {
        "id": gw_pay_id,
        "order_id": gw_order_id,
        "amount": 100,
        "currency": "INR",
        "status": "captured",
    }
    assert (
        await client.post(
            "/api/v1/payments/verify",
            json={
                "razorpay_order_id": gw_order_id,
                "razorpay_payment_id": gw_pay_id,
                "razorpay_signature": valid_sig,
            },
            headers=cust_h,
        )
    ).status_code == 400

    # Currency mismatch rejected.
    fake_rzp.payments_by_id[gw_pay_id] = {
        "id": gw_pay_id,
        "order_id": gw_order_id,
        "amount": 50000,
        "currency": "USD",
        "status": "captured",
    }
    assert (
        await client.post(
            "/api/v1/payments/verify",
            json={
                "razorpay_order_id": gw_order_id,
                "razorpay_payment_id": gw_pay_id,
                "razorpay_signature": valid_sig,
            },
            headers=cust_h,
        )
    ).status_code == 400

    # Valid authoritative payment confirms payment, order, and deducts stock ONCE.
    fake_rzp.payments_by_id[gw_pay_id] = {
        "id": gw_pay_id,
        "order_id": gw_order_id,
        "amount": 50000,
        "currency": "INR",
        "status": "captured",
    }
    ok = await client.post(
        "/api/v1/payments/verify",
        json={
            "razorpay_order_id": gw_order_id,
            "razorpay_payment_id": gw_pay_id,
            "razorpay_signature": valid_sig,
        },
        headers=cust_h,
    )
    assert ok.status_code == 200
    assert ok.json()["status"] == "CAPTURED"

    # Duplicate verification is idempotent and does not deduct stock twice.
    dup = await client.post(
        "/api/v1/payments/verify",
        json={
            "razorpay_order_id": gw_order_id,
            "razorpay_payment_id": gw_pay_id,
            "razorpay_signature": valid_sig,
        },
        headers=cust_h,
    )
    assert dup.status_code == 200

    # Mismatched gateway payment ID rejected.
    wrong_pay = "pay_DifferentId999"
    assert (
        await client.post(
            "/api/v1/payments/verify",
            json={
                "razorpay_order_id": gw_order_id,
                "razorpay_payment_id": wrong_pay,
                "razorpay_signature": _sign_payment(gw_order_id, wrong_pay),
            },
            headers=cust_h,
        )
    ).status_code == 409

    # Reject initiating another payment on already-paid order.
    assert (
        await client.post(
            "/api/v1/payments/create-order",
            json={"order_id": order["id"]},
            headers={**cust_h, "Idempotency-Key": "pay-after-paid"},
        )
    ).status_code == 409

    ord_row = (
        await db_session.execute(
            select(Order).where(Order.id == uuid.UUID(order["id"]))
        )
    ).scalar_one()
    assert ord_row.status == OrderStatus.CONFIRMED
    assert ord_row.payment_status == PaymentStatus.PAID

    inv = (
        await db_session.execute(
            select(Inventory).where(Inventory.product_id == uuid.UUID(product_id))
        )
    ).scalar_one()
    assert inv.quantity_available == 3
    assert inv.quantity_reserved == 0

    sold = (
        (
            await db_session.execute(
                select(InventoryMovement).where(
                    InventoryMovement.inventory_id == inv.id,
                    InventoryMovement.movement_type == MovementType.STOCK_SOLD,
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(sold) == 1


async def test_webhooks_dedup_out_of_order_failure_and_retry(
    client: AsyncClient,
    db_session: AsyncSession,
    fake_rzp: FakeRazorpayService,
) -> None:
    admin_h, _ = await _auth_headers(
        client, db_session, role=UserRole.ADMIN, email="wh-adm@example.com"
    )
    cust_h, _ = await _auth_headers(
        client, db_session, role=UserRole.CUSTOMER, email="wh-cust@example.com"
    )

    order, _product_id = await _create_order(
        client, admin_h, cust_h, sku="WH-1", price="300.00", stock=5, quantity=1
    )
    created = await client.post(
        "/api/v1/payments/create-order",
        json={"order_id": order["id"]},
        headers={**cust_h, "Idempotency-Key": "wh-key-1"},
    )
    gw_order_id = created.json()["gateway_order_id"]

    # Invalid signature rejected.
    bad_body = b'{"event":"payment.captured"}'
    assert (
        await client.post(
            "/api/v1/webhooks/razorpay",
            content=bad_body,
            headers={"X-Razorpay-Signature": "deadbeef" * 8},
        )
    ).status_code == 400

    # Malformed JSON with valid signature rejected.
    malformed = b"{not-json"
    assert (
        await client.post(
            "/api/v1/webhooks/razorpay",
            content=malformed,
            headers={"X-Razorpay-Signature": _sign_webhook(malformed)},
        )
    ).status_code == 400

    # Simulated DB failure marks event FAILED; subsequent retry succeeds.
    cap_payload = json.dumps(
        {
            "event": "payment.captured",
            "payload": {
                "payment": {
                    "entity": {
                        "id": "pay_WebhookCap01",
                        "order_id": gw_order_id,
                        "amount": 30000,
                        "currency": "INR",
                    }
                }
            },
        },
        separators=(",", ":"),
    ).encode()
    cap_sig = _sign_webhook(cap_payload)
    with (
        patch(
            "app.services.webhook_service.WebhookService._dispatch_event",
            side_effect=RuntimeError("transient db error"),
        ),
        pytest.raises(RuntimeError),
    ):
        await client.post(
            "/api/v1/webhooks/razorpay",
            content=cap_payload,
            headers={
                "X-Razorpay-Signature": cap_sig,
                "X-Razorpay-Event-Id": "evt_retry_1",
            },
        )

    failed_evt = (
        await db_session.execute(
            select(WebhookEvent).where(WebhookEvent.gateway_event_id == "evt_retry_1")
        )
    ).scalar_one()
    assert failed_evt.processing_status == WebhookProcessingStatus.FAILED

    # Retry succeeds and confirms order/stock.
    retry_resp = await client.post(
        "/api/v1/webhooks/razorpay",
        content=cap_payload,
        headers={
            "X-Razorpay-Signature": cap_sig,
            "X-Razorpay-Event-Id": "evt_retry_1",
        },
    )
    assert retry_resp.status_code == 200
    assert retry_resp.json()["status"] == "processed"

    # Duplicate event is safely ignored.
    dup_resp = await client.post(
        "/api/v1/webhooks/razorpay",
        content=cap_payload,
        headers={
            "X-Razorpay-Signature": cap_sig,
            "X-Razorpay-Event-Id": "evt_retry_1",
        },
    )
    assert dup_resp.status_code == 200
    assert dup_resp.json()["duplicate"] is True

    # Out-of-order payment.failed after CAPTURED must NOT overwrite CAPTURED.
    fail_payload = json.dumps(
        {
            "event": "payment.failed",
            "payload": {
                "payment": {
                    "entity": {
                        "id": "pay_WebhookCap01",
                        "order_id": gw_order_id,
                        "error_code": "BAD_REQUEST",
                        "error_description": "Delayed failure",
                    }
                }
            },
        }
    ).encode()
    await client.post(
        "/api/v1/webhooks/razorpay",
        content=fail_payload,
        headers={
            "X-Razorpay-Signature": _sign_webhook(fail_payload),
            "X-Razorpay-Event-Id": "evt_late_fail",
        },
    )
    pay_row = (
        await db_session.execute(
            select(Payment).where(Payment.gateway_order_id == gw_order_id)
        )
    ).scalar_one()
    assert pay_row.status == PaymentRecordStatus.CAPTURED

    # Second order: confirmed payment.failed releases active reservations.
    order2, prod2 = await _create_order(
        client, admin_h, cust_h, sku="WH-FAIL-1", price="150.00", stock=5, quantity=2
    )
    cr2 = await client.post(
        "/api/v1/payments/create-order",
        json={"order_id": order2["id"]},
        headers={**cust_h, "Idempotency-Key": "wh-key-2"},
    )
    fail2 = json.dumps(
        {
            "event": "payment.failed",
            "payload": {
                "payment": {
                    "entity": {
                        "id": "pay_FailedOnly02",
                        "order_id": cr2.json()["gateway_order_id"],
                        "error_code": "BANK_DECLINED",
                        "error_description": "Insufficient funds",
                    }
                }
            },
        }
    ).encode()
    r2 = await client.post(
        "/api/v1/webhooks/razorpay",
        content=fail2,
        headers={
            "X-Razorpay-Signature": _sign_webhook(fail2),
            "X-Razorpay-Event-Id": "evt_fail_2",
        },
    )
    assert r2.status_code == 200
    inv2 = (
        await db_session.execute(
            select(Inventory).where(Inventory.product_id == uuid.UUID(prod2))
        )
    ).scalar_one()
    assert inv2.quantity_reserved == 0


async def test_refunds_partial_full_pending_failed_and_rbac(
    client: AsyncClient,
    db_session: AsyncSession,
    fake_rzp: FakeRazorpayService,
) -> None:
    admin_h, _ = await _auth_headers(
        client, db_session, role=UserRole.ADMIN, email="rf-adm@example.com"
    )
    cust_h, _ = await _auth_headers(
        client, db_session, role=UserRole.CUSTOMER, email="rf-cust@example.com"
    )

    order, _ = await _create_order(
        client, admin_h, cust_h, sku="RF-1", price="100.00", stock=5
    )
    cr = await client.post(
        "/api/v1/payments/create-order",
        json={"order_id": order["id"]},
        headers={**cust_h, "Idempotency-Key": "rf-pay-key-1"},
    )
    pay_id = cr.json()["payment_id"]
    gw_order_id = cr.json()["gateway_order_id"]

    # Reject refund on uncaptured payment.
    assert (
        await client.post(
            f"/api/v1/payments/{pay_id}/refund",
            json={"amount": "20.00", "reason": "Before capture"},
            headers={**admin_h, "Idempotency-Key": "rf-uncap"},
        )
    ).status_code == 409

    # Capture payment.
    gw_pay_id = "pay_Refundable01"
    fake_rzp.payments_by_id[gw_pay_id] = {
        "id": gw_pay_id,
        "order_id": gw_order_id,
        "amount": 10000,
        "currency": "INR",
        "status": "captured",
    }
    await client.post(
        "/api/v1/payments/verify",
        json={
            "razorpay_order_id": gw_order_id,
            "razorpay_payment_id": gw_pay_id,
            "razorpay_signature": _sign_payment(gw_order_id, gw_pay_id),
        },
        headers=cust_h,
    )

    # Customer cannot self-refund or access admin payments list.
    assert (
        await client.post(
            f"/api/v1/payments/{pay_id}/refund",
            json={"reason": "Customer self refund"},
            headers={**cust_h, "Idempotency-Key": "rf-cust-deny"},
        )
    ).status_code == 403
    assert (
        await client.get("/api/v1/admin/payments", headers=cust_h)
    ).status_code == 403

    # Reject excessive refund.
    assert (
        await client.post(
            f"/api/v1/payments/{pay_id}/refund",
            json={"amount": "150.00", "reason": "Too much"},
            headers={**admin_h, "Idempotency-Key": "rf-excess"},
        )
    ).status_code == 409

    # Partial processed refund (40.00).
    fake_rzp.next_refund_status = "processed"
    p1 = await client.post(
        f"/api/v1/payments/{pay_id}/refund",
        json={"amount": "40.00", "reason": "Partial refund"},
        headers={**admin_h, "Idempotency-Key": "rf-part-1"},
    )
    assert p1.status_code == 201
    assert p1.json()["status"] == "PROCESSED"

    # Duplicate idempotency key returns 200 without extra gateway call.
    calls_before = fake_rzp.refund_calls
    dup_r = await client.post(
        f"/api/v1/payments/{pay_id}/refund",
        json={"amount": "40.00", "reason": "Partial refund"},
        headers={**admin_h, "Idempotency-Key": "rf-part-1"},
    )
    assert dup_r.status_code == 200
    assert fake_rzp.refund_calls == calls_before

    # Failed refund does not reduce refundable balance.
    fake_rzp.next_refund_status = "failed"
    f1 = await client.post(
        f"/api/v1/payments/{pay_id}/refund",
        json={"amount": "10.00", "reason": "Transient refund fail"},
        headers={**admin_h, "Idempotency-Key": "rf-fail-1"},
    )
    assert f1.status_code == 201
    assert f1.json()["status"] == "FAILED"

    # Pending refund (remaining 60.00) keeps payment PARTIALLY_REFUNDED until webhook.
    fake_rzp.next_refund_status = "pending"
    pend = await client.post(
        f"/api/v1/payments/{pay_id}/refund",
        json={"reason": "Remaining balance"},
        headers={**admin_h, "Idempotency-Key": "rf-pend-2"},
    )
    assert pend.status_code == 201
    assert pend.json()["status"] == "PENDING"
    assert Decimal(pend.json()["amount"]) == Decimal("60.00")

    pay_mid = await client.get(f"/api/v1/payments/{pay_id}", headers=cust_h)
    assert pay_mid.json()["status"] == "PARTIALLY_REFUNDED"

    # Authoritative refund.processed webhook completes full REFUNDED status.
    rf_wh = json.dumps(
        {
            "event": "refund.processed",
            "payload": {
                "refund": {
                    "entity": {
                        "id": pend.json()["gateway_refund_id"],
                        "payment_id": gw_pay_id,
                        "amount": 6000,
                    }
                }
            },
        }
    ).encode()
    wh_res = await client.post(
        "/api/v1/webhooks/razorpay",
        content=rf_wh,
        headers={
            "X-Razorpay-Signature": _sign_webhook(rf_wh),
            "X-Razorpay-Event-Id": "evt_rf_proc_1",
        },
    )
    assert wh_res.status_code == 200

    pay_end = await client.get(f"/api/v1/payments/{pay_id}", headers=admin_h)
    assert pay_end.json()["status"] == "REFUNDED"
    assert RefundStatus.PROCESSED.value in [
        r["status"] for r in pay_end.json()["refunds"]
    ]
    ord_end = await client.get(f"/api/v1/admin/orders/{order['id']}", headers=admin_h)
    assert ord_end.json()["payment_status"] == "REFUNDED"

    # Admin list & customer /me list.
    assert (await client.get("/api/v1/payments/me", headers=cust_h)).json()[
        "total"
    ] == 1
    assert (await client.get("/api/v1/admin/payments", headers=admin_h)).json()[
        "total"
    ] == 1


async def test_late_payment_after_reservation_expiry_flags_manual_recovery(
    client: AsyncClient,
    db_session: AsyncSession,
    fake_rzp: FakeRazorpayService,
) -> None:
    admin_h, _ = await _auth_headers(
        client, db_session, role=UserRole.ADMIN, email="late-adm@example.com"
    )
    cust_h, _ = await _auth_headers(
        client, db_session, role=UserRole.CUSTOMER, email="late-cust@example.com"
    )

    order, product_id = await _create_order(
        client, admin_h, cust_h, sku="LATE-1", price="200.00", stock=5, quantity=2
    )
    cr = await client.post(
        "/api/v1/payments/create-order",
        json={"order_id": order["id"]},
        headers={**cust_h, "Idempotency-Key": "late-key-1"},
    )
    gw_order_id = cr.json()["gateway_order_id"]

    # Force reservation expiry before payment capture arrives.
    res = (
        await db_session.execute(
            select(InventoryReservation).where(
                InventoryReservation.order_id == uuid.UUID(order["id"])
            )
        )
    ).scalar_one()
    res.expires_at = datetime.now(UTC) - timedelta(minutes=5)
    await db_session.commit()

    gw_pay_id = "pay_LateCapture01"
    fake_rzp.payments_by_id[gw_pay_id] = {
        "id": gw_pay_id,
        "order_id": gw_order_id,
        "amount": 40000,
        "currency": "INR",
        "status": "captured",
    }
    resp = await client.post(
        "/api/v1/payments/verify",
        json={
            "razorpay_order_id": gw_order_id,
            "razorpay_payment_id": gw_pay_id,
            "razorpay_signature": _sign_payment(gw_order_id, gw_pay_id),
        },
        headers=cust_h,
    )
    assert resp.status_code == 200
    assert resp.json()["status"] == "CAPTURED"

    inv = (
        await db_session.execute(
            select(Inventory).where(Inventory.product_id == uuid.UUID(product_id))
        )
    ).scalar_one()
    # Physical stock untouched (never negative), expired hold released.
    assert inv.quantity_available == 5
    assert inv.quantity_reserved == 0

    await db_session.refresh(res)
    assert res.status == ReservationStatus.EXPIRED

    ord_row = (
        await db_session.execute(
            select(Order).where(Order.id == uuid.UUID(order["id"]))
        )
    ).scalar_one()
    assert ord_row.payment_status == PaymentStatus.PAID

    hist = (
        (
            await db_session.execute(
                select(OrderStatusHistory).where(
                    OrderStatusHistory.order_id == uuid.UUID(order["id"])
                )
            )
        )
        .scalars()
        .all()
    )
    assert any("Late payment captured" in (h.reason or "") for h in hist)
