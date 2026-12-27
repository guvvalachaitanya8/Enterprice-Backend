# Checkout & Order Management (Phase 6)

Phase 6 implements transactional, idempotent checkout, immutable order snapshots, inventory reservation integration, customer order APIs, administrative order management, and an append-only status audit trail.

> **Scope note:** Razorpay/payment gateway integration, refunds, background jobs, and analytics are intentionally deferred to Phase 7+.

---

## 1. Checkout Workflow

`POST /api/v1/checkout` runs inside a **single database transaction**:

1. Validate the required `Idempotency-Key` header (trimmed printable ASCII, 1–128 chars) and compute a canonical SHA-256 fingerprint of the validated request body.
2. Check `(user_id, idempotency_key)` for an existing order:
   - Matching fingerprint → return the original order (`200 OK`, no duplicate created).
   - Mismatched fingerprint → reject with `409 Conflict`.
3. Fetch and lock (`SELECT ... FOR UPDATE`) the authenticated customer's `ACTIVE` cart. Empty or missing carts fail with `400 Bad Request`.
4. Validate every cart item against current database `products` and `categories`, enforcing single currency and recalculating totals from **current database `products.price`** using `Decimal` (`ROUND_HALF_UP` to `0.01`).
5. Insert the `orders` row (`status=PENDING`, `payment_status=UNPAID`) with frozen `shipping_address`, optional `billing_address`, and `customer_note`.
6. Reserve every item atomically through `ReservationService.reserve_items_in_transaction`, locking affected `inventories` rows in ascending UUID order and associating each hold via `inventory_reservations.order_id`.
7. Insert immutable `order_items` snapshots (`product_name_snapshot`, `sku_snapshot`, `unit_price`, `quantity`, `line_total`).
8. Append the initial `order_status_history` row (`previous_status=None`, `new_status=PENDING`).
9. Mark the cart `CONVERTED` and commit.

If any step fails, the entire transaction rolls back — leaving zero orphaned reservations, no order row, and the cart still `ACTIVE`.

---

## 2. Database Schema Changes

- `orders` — primary order record with `order_number` (unique `ORD-YYYYMMDD-XXXXXXXX`), `status`, `payment_status`, `currency`, `Numeric(12, 2)` financial totals, PostgreSQL `JSONB` address snapshots (`JSON` fallback on SQLite), `idempotency_key` + `idempotency_fingerprint`, unique `(user_id, idempotency_key)`, non-negative `CHECK` constraints, and timestamps (`created_at`, `updated_at`, `confirmed_at`, `cancelled_at`).
- `order_items` — frozen purchase-time snapshot (`product_id` nullable with `ON DELETE SET NULL`, `product_name_snapshot`, `sku_snapshot`, `unit_price`, `quantity`, `line_total`).
- `order_status_history` — append-only audit trail (`previous_status`, `new_status`, `changed_by`, `reason`, `created_at`).
- `inventory_reservations.order_id` — nullable FK to `orders.id` (`ON DELETE SET NULL`, indexed).

---

## 3. Order State Machine & Payment Status

Order fulfillment statuses: `PENDING`, `CONFIRMED`, `PROCESSING`, `SHIPPED`, `DELIVERED`, `CANCELLED`.

| From | Allowed Targets |
| --- | --- |
| `PENDING` | `CONFIRMED`, `CANCELLED` |
| `CONFIRMED` | `PROCESSING`, `CANCELLED` *(only when payment is not `PAID`, `REFUNDED`, or `PARTIALLY_REFUNDED`)* |
| `PROCESSING` | `SHIPPED` |
| `SHIPPED` | `DELIVERED` |
| `DELIVERED` | *(terminal)* |
| `CANCELLED` | *(terminal)* |

Payment statuses (`UNPAID`, `PENDING`, `PAID`, `FAILED`, `REFUNDED`, `PARTIALLY_REFUNDED`) are tracked separately. Checkout always creates orders as `UNPAID`.

---

## 4. Cancellation & Reservation Release

- Customers can cancel only their own eligible orders (`POST /api/v1/orders/{order_id}/cancel`).
- Cancellation locks the `orders` row (`FOR UPDATE`), validates the transition through `OrderStateMachine`, releases any linked `ACTIVE` reservations via `ReservationService.release_order_reservations_in_transaction` (locking `inventories` then `inventory_reservations` in sorted UUID order), writes `order_status_history`, and commits atomically.
- Repeated cancellation returns `409 Conflict` and never releases stock twice.

---

## 5. API Endpoints

All endpoints require `Authorization: Bearer <access_token>`.

| Method | Endpoint | Access | Description |
| --- | --- | --- | --- |
| `POST` | `/api/v1/checkout` | Authenticated | Convert active cart into order (`Idempotency-Key` header required) |
| `GET` | `/api/v1/orders` | Customer | List caller's own orders (paginated, filterable, sortable) |
| `GET` | `/api/v1/orders/{order_id}` | Customer | Fetch caller's own order with items & status history |
| `POST` | `/api/v1/orders/{order_id}/cancel` | Customer | Cancel eligible order and release active reservations |
| `GET` | `/api/v1/admin/orders` | `ADMIN`, `MANAGER` | List all orders (filter by `status`, `user_id`, paginated) |
| `GET` | `/api/v1/admin/orders/{order_id}` | `ADMIN`, `MANAGER` | View full order details and audit trail |
| `PATCH` | `/api/v1/admin/orders/{order_id}/status` | `ADMIN`, `MANAGER` | Apply a permitted status transition (`payment_status` rejected) |

### Example Request (`POST /api/v1/checkout`)

Header: `Idempotency-Key: 9b6f0f2e-5e72-4a2b-8f2a-1d4e6f8a0b12`

```json
{
  "shipping_address": {
    "full_name": "Customer Name",
    "phone": "9876543210",
    "address_line_1": "Example Street",
    "address_line_2": null,
    "city": "Hyderabad",
    "state": "Telangana",
    "postal_code": "500001",
    "country": "India"
  },
  "billing_address": null,
  "customer_note": "Please deliver carefully"
}
```

### Example Response (`201 Created` / `200 OK` on replay)

```json
{
  "id": "e4a9b1b2-3d4c-4e5f-8a9b-0c1d2e3f4a5b",
  "order_number": "ORD-20261227-4F8A9C12",
  "user_id": "2c8b2c4e-2d1a-4b15-99e7-4a7f20a6a111",
  "status": "PENDING",
  "payment_status": "UNPAID",
  "currency": "INR",
  "subtotal": "499.50",
  "discount_amount": "0.00",
  "tax_amount": "0.00",
  "shipping_amount": "0.00",
  "total_amount": "499.50",
  "shipping_address": {
    "full_name": "Customer Name",
    "phone": "9876543210",
    "address_line_1": "Example Street",
    "address_line_2": null,
    "city": "Hyderabad",
    "state": "Telangana",
    "postal_code": "500001",
    "country": "India"
  },
  "billing_address": null,
  "customer_note": "Please deliver carefully",
  "idempotency_key": "9b6f0f2e-5e72-4a2b-8f2a-1d4e6f8a0b12",
  "created_at": "2026-12-27T07:40:00Z",
  "updated_at": "2026-12-27T07:40:00Z",
  "confirmed_at": null,
  "cancelled_at": null,
  "items": [
    {
      "id": "a1b2c3d4-e5f6-4789-8012-3456789abcde",
      "product_id": "7f6e5d4c-3b2a-4198-9765-43210fedcba9",
      "product_name_snapshot": "Wireless Keyboard",
      "sku_snapshot": "WK-100",
      "unit_price": "499.50",
      "quantity": 1,
      "line_total": "499.50",
      "created_at": "2026-12-27T07:40:00Z"
    }
  ],
  "status_history": [
    {
      "id": "11111111-2222-3333-4444-555555555555",
      "previous_status": null,
      "new_status": "PENDING",
      "changed_by": "2c8b2c4e-2d1a-4b15-99e7-4a7f20a6a111",
      "reason": "Order created at checkout.",
      "created_at": "2026-12-27T07:40:00Z"
    }
  ]
}
```

---

## 6. Windows 11 PowerShell Commands

```powershell
# Apply migrations (Phases 2–6)
alembic upgrade head
alembic current

# Run standard unit & API integration tests
pytest

# Run real PostgreSQL concurrency tests
$env:TEST_POSTGRES_DATABASE_URL = "postgresql+psycopg://shopsphere_user:YOUR_PASS@localhost:5432/shopsphere_test_db"
pytest -m postgres_integration
```
