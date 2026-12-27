# Shopping Cart Management (Phase 5)

Phase 5 introduces authenticated, customer-owned shopping carts built on top of the Phase 2 authentication layer, Phase 3 product catalogue, and Phase 4 inventory availability model.

> **Scope note:** Checkout, order creation, payments, taxes, discounts, shipping fees, and background jobs are intentionally deferred to Phase 6+.

---

## 1. Data Model

Migration revision: `190b3d85ce9b` (depends on `c031c699808a`).

### `carts`

| Column | Type | Constraints |
| --- | --- | --- |
| `id` | `UUID` | Primary key |
| `user_id` | `UUID` | Foreign key → `users.id` (`ON DELETE CASCADE`), indexed |
| `status` | `VARCHAR(32)` | `ACTIVE`, `CONVERTED`, `ABANDONED` (`CHECK` constraint, non-native enum) |
| `created_at` | `TIMESTAMPTZ` | Not null, server default |
| `updated_at` | `TIMESTAMPTZ` | Not null, auto-updated |

- **Partial unique index:** `uq_carts_one_active_per_user` on `(user_id) WHERE status = 'ACTIVE'`. Each user can have at most one `ACTIVE` cart while retaining historical `CONVERTED` and `ABANDONED` carts.

### `cart_items`

| Column | Type | Constraints |
| --- | --- | --- |
| `id` | `UUID` | Primary key |
| `cart_id` | `UUID` | Foreign key → `carts.id` (`ON DELETE CASCADE`), indexed |
| `product_id` | `UUID` | Foreign key → `products.id` (`ON DELETE RESTRICT`), indexed |
| `quantity` | `INTEGER` | Not null, `CHECK (quantity > 0)` |
| `unit_price` | `NUMERIC(12, 2)` | Not null, `CHECK (unit_price > 0)` |
| `created_at` | `TIMESTAMPTZ` | Not null, server default |
| `updated_at` | `TIMESTAMPTZ` | Not null, auto-updated |

- **Uniqueness constraint:** `uq_cart_items_cart_product` on `(cart_id, product_id)` prevents duplicate product lines inside the same cart.

---

## 2. Ownership & Security Safeguards

- All six endpoints require a valid access token (`CurrentActiveUserDep`). Unauthenticated calls short-circuit with `401` before hitting the database.
- Cart identity is derived exclusively from the authenticated user; clients cannot pass `user_id`, `unit_price`, or `price` (`extra="forbid"` returns `422`).
- Every item update/delete scopes the lookup to `(item_id, caller_active_cart_id)` so cross-user item access returns `404` without confirming whether another customer's item exists.
- Database operations use parameterized SQLAlchemy 2.x queries and row-level locking (`SELECT ... FOR UPDATE`) on cart mutations with bounded `IntegrityError` retries.

---

## 3. Price Snapshot Policy & Decimal Pricing

All monetary math lives in `CartPricingService` (`app/services/cart_pricing_service.py`) using Python `Decimal` with `ROUND_HALF_UP` to `0.01`—never binary `float`. It computes only `line_total`, `subtotal`, and `total_item_count` (ready to be reused during Phase 6 checkout).

| Action | Behavior on `cart_items.unit_price` |
| --- | --- |
| First `POST /api/v1/cart/items` | Snapshots current database `products.price` |
| Re-add same product (`POST /api/v1/cart/items`) | Increments quantity and refreshes `unit_price` to current `products.price` |
| Update quantity (`PATCH /api/v1/cart/items/{item_id}`) | Preserves existing snapshot so price drift stays visible |
| Validate cart (`POST /api/v1/cart/validate`) | Strictly read-only; flags `PRICE_CHANGED` without mutating the cart |

---

## 4. Inventory Integration (Advisory, No Reservations)

- Adding or updating items reads `inventory.sellable_stock` (`quantity_available - quantity_reserved`) via `InventoryRepository.get_by_product_id`.
- Requests are rejected with `409 Conflict` when inventory is uninitialized or `sellable_stock < requested_quantity`.
- Cart operations **never** increment `quantity_reserved` and **never** write `STOCK_RESERVED` rows into `inventory_movements`. Stock reservations happen only when explicitly requested or during Phase 6 checkout.

---

## 5. API Endpoints

All endpoints are mounted under `/api/v1/cart` and require `Authorization: Bearer <access_token>`.

| Method | Endpoint | Description | Key Status Codes |
| --- | --- | --- | --- |
| `GET` | `/api/v1/cart` | Fetch active cart (auto-created if absent) | `200`, `401` |
| `POST` | `/api/v1/cart/items` | Add item or increment existing quantity | `200`, `401`, `404`, `409`, `422` |
| `PATCH` | `/api/v1/cart/items/{item_id}` | Set exact item quantity (keeps snapshot) | `200`, `401`, `404`, `409`, `422` |
| `DELETE` | `/api/v1/cart/items/{item_id}` | Remove a single item from caller's cart | `200`, `401`, `404` |
| `DELETE` | `/api/v1/cart` | Clear all items (keeps cart row & ID) | `200`, `401` |
| `POST` | `/api/v1/cart/validate` | Advisory pre-checkout validation report | `200`, `401` |

### Example: Add Item

Request (`POST /api/v1/cart/items`):

```json
{
  "product_id": "2c8b2c4e-2d1a-4b15-99e7-4a7f20a6a111",
  "quantity": 2
}
```

Response (`200 OK`):

```json
{
  "id": "b1f2f0d9-8e7b-4f0b-a6a4-1a8f5e0c2222",
  "status": "ACTIVE",
  "currency": "INR",
  "total_item_count": 2,
  "subtotal": "39.98",
  "items": [
    {
      "id": "8e31d8aa-57a1-4b92-8421-01ab8e4c3333",
      "product_id": "2c8b2c4e-2d1a-4b15-99e7-4a7f20a6a111",
      "quantity": 2,
      "unit_price": "19.99",
      "line_total": "39.98",
      "product": {
        "id": "2c8b2c4e-2d1a-4b15-99e7-4a7f20a6a111",
        "name": "Wireless Mouse",
        "slug": "wireless-mouse",
        "sku": "WM-100",
        "currency": "INR",
        "current_price": "19.99",
        "is_active": true,
        "primary_image_url": "https://cdn.example.com/wm-100.png"
      },
      "created_at": "2026-12-27T06:00:00Z",
      "updated_at": "2026-12-27T06:00:00Z"
    }
  ],
  "created_at": "2026-12-27T06:00:00Z",
  "updated_at": "2026-12-27T06:00:00Z"
}
```

### Example: Advisory Validation Report

`POST /api/v1/cart/validate` checks:
- Cart-level issues: `CART_NOT_ACTIVE`, `CART_EMPTY`, `MIXED_CURRENCIES`
- Item-level issues: `PRODUCT_NOT_FOUND`, `PRODUCT_INACTIVE`, `CATEGORY_INACTIVE`, `PRICE_CHANGED`, `INVENTORY_NOT_INITIALIZED`, `INSUFFICIENT_STOCK`

Response (`200 OK`):

```json
{
  "cart_id": "b1f2f0d9-8e7b-4f0b-a6a4-1a8f5e0c2222",
  "cart_status": "ACTIVE",
  "is_valid": false,
  "is_advisory": true,
  "currency": "INR",
  "subtotal": "300.00",
  "total_item_count": 3,
  "issues": [],
  "items": [
    {
      "item_id": "8e31d8aa-57a1-4b92-8421-01ab8e4c3333",
      "product_id": "2c8b2c4e-2d1a-4b15-99e7-4a7f20a6a111",
      "product_name": "Wireless Mouse",
      "is_valid": false,
      "quantity": 3,
      "sellable_stock": 1,
      "snapshot_unit_price": "100.00",
      "current_unit_price": "150.00",
      "price_changed": true,
      "issues": ["PRICE_CHANGED", "INSUFFICIENT_STOCK"]
    }
  ]
}
```

---

## 6. Running Migrations & Concurrency Tests (Windows 11 PowerShell)

```powershell
# Apply Phase 5 migration (and any earlier pending migrations)
alembic upgrade head
alembic current

# Run standard unit and API integration tests
pytest

# Run real PostgreSQL concurrency tests (cart + inventory)
$env:TEST_POSTGRES_DATABASE_URL = "postgresql+psycopg://shopsphere_user:YOUR_PASS@localhost:5432/shopsphere_test_db"
pytest -m postgres_integration
```

---

## 7. Known Limitations

- Cart validation is strictly advisory; stock may change between validation and checkout until Phase 6 wraps checkout inside a locked transaction with reservations.
- Multi-currency carts are flagged with `MIXED_CURRENCIES` rather than performing live currency conversion.
- Abandoned-cart cleanup jobs, guest carts, taxes, shipping, discounts, and order conversion belong to later phases.
