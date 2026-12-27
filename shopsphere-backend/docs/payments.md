# Razorpay Payment Integration (Phase 7)

Phase 7 integrates **Razorpay** into ShopSphere using an async HTTP gateway client (`httpx`), constant-time HMAC-SHA256 verification, durable webhook deduplication, partial/full refunds, and atomic inventory/order synchronization.

> **Scope note:** Redis, Celery, analytics, and deployment automation are deferred to Phase 8+.

---

## 1. Architecture

| Layer | File | Responsibility |
| --- | --- | --- |
| Gateway client | `app/services/razorpay_service.py` | Async REST calls to Razorpay, `Decimal`-safe INR↔paise conversion, constant-time HMAC-SHA256 checks |
| State machine | `app/services/payment_state_machine.py` | Enforces valid payment status transitions and prevents regressing paid orders |
| Payment service | `app/services/payment_service.py` | Order creation (`Idempotency-Key`), shared transactional capture/failure handlers, history |
| Verification | `app/services/payment_verification_service.py` | Verifies checkout callback signature + authoritative Razorpay payment amount/currency/status |
| Webhooks | `app/services/webhook_service.py` | Verifies exact raw bytes, deduplicates by event ID / payload hash, retries `FAILED` events |
| Refunds | `app/services/refund_service.py` | `ADMIN`/`MANAGER` partial & full refunds with balance protection and idempotency |
| Repository | `app/repositories/payment_repository.py` | Parameterized async queries for `payments`, `refunds`, and `webhook_events` |
| API routes | `payments.py`, `webhooks.py`, `admin_payments.py` | Thin HTTP handlers delegating business logic to services |

---

## 2. Database Schema Changes

Migration revision: `f4c55848b10d` (revises `5101cd298bae`).

- `payments` — transaction reconciliation metadata (`gateway`, unique `gateway_order_id`, unique nullable `gateway_payment_id`, `Numeric(12, 2)` `amount > 0`, `currency`, `status`, unique `(user_id, idempotency_key)`, `failure_code`, `failure_description`, `paid_at`). Never stores card numbers, CVV, UPI PINs, or secrets.
- `refunds` — partial/full refund audit records (`payment_id`, `requested_by`, unique nullable `gateway_refund_id`, `Numeric(12, 2)` `amount > 0`, `status`, `reason`, unique `(payment_id, idempotency_key)`, `processed_at`).
- `webhook_events` — durable deduplication log (`gateway_event_id` unique nullable, `event_type`, `payload_hash`, partial unique index on `payload_hash WHERE gateway_event_id IS NULL`, `processing_status`, `received_at`, `processed_at`, `failure_reason`).

---

## 3. Environment Configuration (Test Mode)

Add these values to your local `.env` (never commit `.env`):

```env
RAZORPAY_KEY_ID=rzp_test_YOUR_TEST_KEY_ID
RAZORPAY_KEY_SECRET=YOUR_TEST_KEY_SECRET
RAZORPAY_WEBHOOK_SECRET=YOUR_TEST_WEBHOOK_SECRET
RAZORPAY_BASE_URL=https://api.razorpay.com/v1
RAZORPAY_TIMEOUT_SECONDS=15
```

Only `RAZORPAY_KEY_ID` is returned to frontend checkout clients. `RAZORPAY_KEY_SECRET` and `RAZORPAY_WEBHOOK_SECRET` stay strictly server-side and are never logged or returned in API responses.

---

## 4. Payment State Machine

| From | Allowed Targets |
| --- | --- |
| `CREATED` | `PENDING`, `AUTHORIZED`, `CAPTURED`, `FAILED` |
| `PENDING` | `AUTHORIZED`, `CAPTURED`, `FAILED` |
| `AUTHORIZED` | `CAPTURED`, `FAILED` |
| `CAPTURED` | `PARTIALLY_REFUNDED`, `REFUNDED` *(cannot regress to `FAILED`)* |
| `FAILED` | `AUTHORIZED`, `CAPTURED` *(out-of-order authoritative reconciliation only)* |
| `PARTIALLY_REFUNDED` | `PARTIALLY_REFUNDED`, `REFUNDED` |
| `REFUNDED` | *(terminal)* |

---

## 5. Inventory & Order Policy

- **Checkout (Phase 6):** Order starts `PENDING` / `UNPAID`; stock is **reserved**, not deducted from `quantity_available`.
- **Payment captured (verification or `payment.captured` webhook):**
  - If holds are active and unexpired: deducts `quantity_available` & `quantity_reserved`, marks holds `CONFIRMED` (`STOCK_SOLD`), transitions order to `CONFIRMED` / `PAID`.
  - Duplicate capture callbacks are idempotent no-ops (stock is never deducted twice).
  - **Late payment recovery policy:** If holds already expired/released or the order was cancelled, inventory is **never** forced negative. Payment stays `CAPTURED`, order `payment_status` becomes `PAID`, expired holds are released safely, and an `order_status_history` audit entry flags manual fulfillment review or refund via `POST /api/v1/payments/{payment_id}/refund`.
- **Payment failed (`payment.failed` webhook):** Never overwrites a `CAPTURED` payment. If the order is still `PENDING` and has no other active payment attempt, linked active reservations are released cleanly.

---

## 6. Supported Webhook Events

`POST /api/v1/webhooks/razorpay` verifies `X-Razorpay-Signature` over the **exact raw request bytes** before parsing JSON:

- `payment.authorized`
- `payment.captured`
- `payment.failed`
- `refund.created`
- `refund.processed`
- `refund.failed`

Duplicate deliveries (`PROCESSED` or `IGNORED`) return `200 OK` with `"duplicate": true`. Events that previously hit transient failures (`FAILED`) are eligible for retry when Razorpay redelivers them.

---

## 7. API Endpoints

| Method | Endpoint | Access | Description |
| --- | --- | --- | --- |
| `POST` | `/api/v1/payments/create-order` | Authenticated | Create Razorpay order from DB total (`Idempotency-Key` required) |
| `POST` | `/api/v1/payments/verify` | Authenticated | Verify HMAC signature + fetch authoritative payment from Razorpay |
| `POST` | `/api/v1/webhooks/razorpay` | Razorpay HMAC | Raw-body verified webhook ingestion |
| `GET` | `/api/v1/payments/me` | Customer | List caller's payment records |
| `GET` | `/api/v1/payments/{payment_id}` | Owner / Staff | Fetch payment details and refund records |
| `GET` | `/api/v1/admin/payments` | `ADMIN`, `MANAGER` | List all payment records with filters |
| `POST` | `/api/v1/payments/{payment_id}/refund` | `ADMIN`, `MANAGER` | Create partial or full refund (`Idempotency-Key` required) |

### Example: Create Payment Order

Header: `Idempotency-Key: pay-ord-1001`

```json
{
  "order_id": "e4a9b1b2-3d4c-4e5f-8a9b-0c1d2e3f4a5b"
}
```

### Example: Verify Payment Callback

```json
{
  "razorpay_order_id": "order_P9xAbC12345678",
  "razorpay_payment_id": "pay_P9xDeF87654321",
  "razorpay_signature": "<hmac_sha256_hex_digest>"
}
```

### Example: Partial Refund (`ADMIN` / `MANAGER`)

Header: `Idempotency-Key: rfnd-ord-1001-a`

```json
{
  "amount": "250.00",
  "reason": "Partial item return approved"
}
```

---

## 8. Local Webhook Testing & Windows 11 PowerShell Commands

```powershell
# Apply migrations (Phases 2–7)
alembic upgrade head
alembic current

# Forward Razorpay test webhooks locally via ngrok or cloudflared
ngrok http 8000
# Configure https://<your-tunnel>/api/v1/webhooks/razorpay in Razorpay Dashboard (Test Mode)
# Set matching RAZORPAY_WEBHOOK_SECRET in .env
```

### Production Considerations
- Use live Razorpay credentials strictly through secret management (never `.env` files in source control).
- Enforce HTTPS termination before accepting webhook deliveries and configure alerting on `webhook_events.processing_status = 'FAILED'` and late-payment `order_status_history` entries.
- Always reconcile uncertain gateway timeouts via `GET /v1/payments/{id}` before retrying refunds or cancelling orders.
