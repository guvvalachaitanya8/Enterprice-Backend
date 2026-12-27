# ShopSphere – Inventory & Stock Reservation System (Phase 4)

## Overview

Phase 4 adds concurrency-safe inventory tracking, temporary stock reservations, idempotency protection, expiration handling, and an append-only movement audit trail.

### Stock Definitions

- **`quantity_available`**: Total physical stock currently in the inventory system.
- **`quantity_reserved`**: Units temporarily allocated to `ACTIVE` reservations.
- **`sellable_stock`**: `quantity_available - quantity_reserved` (never allowed to become negative).

---

## Data Model

### `inventories`
- `id` (`UUID` PK), `product_id` (unique FK → `products.id`, `ON DELETE RESTRICT`)
- `quantity_available` (`INT >= 0`, default `0`)
- `quantity_reserved` (`INT >= 0`, default `0`, `<= quantity_available`)
- `reorder_level` (`INT >= 0`, default `5`)
- `created_at`, `updated_at` (`TIMESTAMPTZ`)

### `inventory_reservations`
- `id` (`UUID` PK), `inventory_id` (FK → `inventories.id`), `user_id` (FK → `users.id`)
- `quantity` (`INT > 0`)
- `status`: `ACTIVE`, `CONFIRMED`, `RELEASED`, `EXPIRED` (DB `CHECK` constraint)
- `idempotency_key` (unique indexed `VARCHAR(128)`)
- `expires_at` (`TIMESTAMPTZ`), `created_at`, `updated_at`
- Composite indexes: `(status, expires_at)`, `(user_id, created_at)`

### `inventory_movements`
- `id` (`UUID` PK), `inventory_id` (FK → `inventories.id`)
- `movement_type`: `STOCK_ADDED`, `STOCK_REMOVED`, `STOCK_RESERVED`, `RESERVATION_RELEASED`, `STOCK_SOLD`, `STOCK_ADJUSTED`
- `quantity` (`INT <> 0`; positive magnitude for add/remove/reserve/release/sold, signed delta for `STOCK_ADJUSTED`)
- `reference_id` (nullable `UUID`, links to reservation or future order)
- `reason` (`VARCHAR(500)`), `created_by` (FK → `users.id`), `created_at` (`TIMESTAMPTZ`)

---

## Reservation Lifecycle

```text
ACTIVE ──▶ CONFIRMED   (deducts quantity_available & quantity_reserved; logs STOCK_SOLD)
ACTIVE ──▶ RELEASED    (deducts quantity_reserved; logs RESERVATION_RELEASED)
ACTIVE ──▶ EXPIRED     (deducts quantity_reserved; logs RESERVATION_RELEASED)
```

No transitions are allowed out of `CONFIRMED`, `RELEASED`, or `EXPIRED`.

---

## Concurrency & Deadlock Strategy

- **Row-Level Locking:** Every stock mutation locks the parent `inventories` row via PostgreSQL `SELECT ... FOR UPDATE`, serializing competing reservations and adjustments for the same product.
- **Canonical Lock Order:** All operations acquire locks in strict order (`inventories` sorted by UUID → `inventory_reservations`), preventing lock-order deadlocks.
- **Safe Multi-Worker Expiration:** `ReservationService.expire_stale_reservations()` claims overdue holds using `FOR UPDATE SKIP LOCKED` so concurrent cleanup workers never release the same reservation twice.
- **Atomic Audit Trail:** Stock changes and `inventory_movements` inserts share one transaction—if validation or commit fails, no misleading movement row is persisted.
- **Idempotency:** Unique `idempotency_key` prevents duplicate reservations on retries; mismatched user/product/quantity replays return `409 Conflict`.

---

## API Endpoints

| Method | Endpoint | Permission |
| --- | --- | --- |
| `POST` | `/api/v1/inventory/{product_id}/initialize` | `ADMIN`, `MANAGER` |
| `GET` | `/api/v1/inventory/{product_id}` | `ADMIN`, `MANAGER` |
| `POST` | `/api/v1/inventory/{product_id}/adjust` | `ADMIN`, `MANAGER` |
| `POST` | `/api/v1/inventory/{product_id}/reserve` | Authenticated active user |
| `POST` | `/api/v1/inventory/reservations/{reservation_id}/confirm` | Owner, `ADMIN`, `MANAGER` |
| `POST` | `/api/v1/inventory/reservations/{reservation_id}/release` | Owner, `ADMIN`, `MANAGER` |
| `GET` | `/api/v1/inventory/reservations/me` | Authenticated active user |
| `GET` | `/api/v1/inventory/low-stock` | `ADMIN`, `MANAGER` |

### Example Requests & Responses

**Initialize (`POST /api/v1/inventory/{product_id}/initialize` → `201 Created`):**

```json
{
  "quantity_available": 10,
  "reorder_level": 5,
  "reason": "Opening warehouse stock"
}
```

**Adjust (`POST /api/v1/inventory/{product_id}/adjust` → `200 OK`):**

```json
{
  "action": "ADD",
  "quantity": 5,
  "reason": "Supplier replenishment"
}
```

**Reserve (`POST /api/v1/inventory/{product_id}/reserve` → `201 Created`):**

```json
{
  "quantity": 2,
  "idempotency_key": "checkout-req-8f2d1c90"
}
```

---

## Running PostgreSQL Concurrency Tests

SQLite cannot faithfully test PostgreSQL `SELECT ... FOR UPDATE` row-level locking. Run the dedicated PostgreSQL integration suite against a test database:

```powershell
$env:TEST_POSTGRES_DATABASE_URL = "postgresql+psycopg://shopsphere_user:YOUR_PASSWORD@localhost:5432/shopsphere_test_db"
pytest -m postgres_integration
```
