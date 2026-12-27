# ShopSphere – Phase 9: Admin Analytics & Product Reviews

This document describes the **Admin Analytics Dashboard APIs** and the **Product Reviews & Moderation** subsystem introduced in Phase 9. Both modules follow ShopSphere's Modular Monolith architecture (`api` → `services` → `repositories` → `models`) and preserve all Phase 1–8 authentication, RBAC, catalogue, inventory, cart, checkout/order, payment, Redis, and Celery contracts.

---

## 1. Access Control (RBAC Matrix)

| Endpoint | Public | `CUSTOMER` | `MANAGER` | `ADMIN` |
| --- | :---: | :---: | :---: | :---: |
| `GET /api/v1/admin/analytics/*` (all 7 endpoints) | `401` | `403` | `200` | `200` |
| `GET /api/v1/products/{product_id}/reviews` | `200` | `200` | `200` | `200` |
| `GET /api/v1/products/{product_id}/rating-summary` | `200` | `200` | `200` | `200` |
| `POST /api/v1/products/{product_id}/reviews` | `401` | `201` | `403` | `403` |
| `GET /api/v1/users/me/reviews` | `401` | `200` | `403` | `403` |
| `PATCH /api/v1/reviews/{review_id}` | `401` | `200` (own) | `403` | `403` |
| `DELETE /api/v1/reviews/{review_id}` | `401` | `200` (own) | `403` | `403` |
| `GET /api/v1/admin/reviews` | `401` | `403` | `200` | `200` |
| `GET /api/v1/admin/reviews/{review_id}` | `401` | `403` | `200` | `200` |
| `PATCH /api/v1/admin/reviews/{review_id}/moderate` | `401` | `403` | `200` | `200` |

---

## 2. Admin Analytics Dashboard APIs

All analytics endpoints are mounted under `/api/v1/admin/analytics` and computed via **parameterized SQL aggregations** (never loading full tables into Python). Monetary calculations use `Decimal` rounded to 2 decimal places (`ROUND_HALF_UP`).

### UTC Date Ranges & Comparison Periods

Reporting endpoints accept:
- `date_range` (default: `last_30_days`):
  - `today`
  - `last_7_days`
  - `last_30_days`
  - `last_90_days`
  - `this_month`
  - `previous_month`
  - `custom`
- `start_date` and `end_date` (ISO-8601 timestamps; required when `date_range=custom`). Naive timestamps are interpreted as UTC; timezone-aware timestamps are converted to UTC. Intervals use half-open bounds `[start_at, end_at)`.
- Invalid custom requests (missing dates or `end_date <= start_date`) return **`400 Bad Request`**.

Each response returns the resolved `date_range` including `previous_start_at` and `previous_end_at` for period-over-period comparison. When the previous period metric is `0`:
- If current is `0`, growth percentage is `"0.00"`.
- If current is `> 0`, growth percentage is `null` (avoiding division-by-zero or misleading percentages).

### Eligible Revenue Statuses

Revenue, sales trends, top-selling products, and category performance aggregate orders where:
- `status IN ('CONFIRMED', 'PROCESSING', 'SHIPPED', 'DELIVERED')`
- `payment_status != 'FAILED'`

Completed-order counts and customer purchase/retention metrics strictly use `status == 'DELIVERED'` (and `payment_status != 'FAILED'`).

### Endpoints

#### 2.1 `GET /api/v1/admin/analytics/overview`
Returns high-level KPIs and period-over-period growth:
- `total_revenue`, `previous_period_revenue`, `revenue_growth_percentage`
- `total_orders`, `previous_period_orders`, `order_growth_percentage`
- `average_order_value` (over eligible orders)
- `pending_orders`, `completed_orders`, `cancelled_orders`
- `total_refunds` (sum of `PROCESSED` refunds in range)
- `total_customers` (`role == CUSTOMER`), `total_products` (`is_active == true`), `low_stock_product_count`

#### 2.2 `GET /api/v1/admin/analytics/sales`
Additional query param: `group_by` (`day` | `week` | `month`, default `day`).
Uses PostgreSQL `date_trunc` in production (and SQLite `strftime` in in-memory tests). Returns `series[]` points with `period_start`, `revenue`, `orders`, and `average_order_value`, plus current vs. previous period totals and growth percentages.

#### 2.3 `GET /api/v1/admin/analytics/orders`
Returns `total_orders`, `average_order_value`, `cancellation_rate_percentage`, breakdowns for `orders_by_status`, `orders_by_payment_status`, and `orders_by_payment_method` (grouped by `payments.gateway`), and `refunds` (`processed_count`, `processed_amount`, `pending_count`, `pending_amount`, `failed_count`).

#### 2.4 `GET /api/v1/admin/analytics/products/top-selling`
Additional query params: `page` (default `1`, `>=1`), `page_size` (default `10`, `1..100`).
Derived from immutable `order_items` snapshots (`product_name_snapshot`, `sku_snapshot`, `quantity`, `line_total`) so historical reports remain accurate after catalogue edits or product deletions.

#### 2.5 `GET /api/v1/admin/analytics/categories`
Aggregates `products_sold`, `total_revenue`, and `order_count` joined via `order_items → products → categories`, ordered by revenue descending with deterministic `rank` (`1..N`).

#### 2.6 `GET /api/v1/admin/analytics/inventory`
Query params: `approaching_buffer` (default `5`, `1..100`), `limit` (default `50`, `1..200`).
Returns real-time totals (`total_skus`, `total_inventory_quantity`, `total_reserved_quantity`, `total_sellable_quantity`), counts, and product alert lists for:
- **Out of stock:** `sellable_stock <= 0`
- **Low stock:** `sellable_stock <= reorder_level`
- **Approaching threshold:** `reorder_level < sellable_stock <= reorder_level + approaching_buffer`

> **Cost Valuation Note:** `cost_valuation_available` is always `false` with an explanatory `cost_valuation_note`. ShopSphere's `Product` model stores selling price only (no cost price column), so cost-based inventory valuation is intentionally omitted rather than fabricated from selling prices.

#### 2.7 `GET /api/v1/admin/analytics/customers`
Additional query param: `top_limit` (default `10`, `1..100`).
Returns `total_registered_customers`, `new_customers_in_range`, `customers_with_completed_orders`, `repeat_customers` (`> 1` delivered non-failed order in range), `average_orders_per_customer`, and `top_customers` (`user_id`, `full_name`, `completed_orders`, `total_spent`, `last_order_at`).

**Privacy guarantee:** Passwords, password hashes, tokens, and customer email addresses are never included in analytics responses.

---

## 3. Product Reviews & Moderation

### Database Schema (`product_reviews`)
- `id` (UUID PK)
- `product_id` (FK `products.id` `ON DELETE CASCADE`)
- `user_id` (FK `users.id` `ON DELETE CASCADE`)
- `order_item_id` (nullable FK `order_items.id` `ON DELETE SET NULL`)
- `rating` (Integer, `CHECK (rating >= 1 AND rating <= 5)`)
- `title` (nullable `VARCHAR(160)`)
- `body` (`TEXT`)
- `status` (`PENDING`, `PUBLISHED`, `REJECTED`, `HIDDEN`; default `PENDING`)
- `verified_purchase` (`BOOLEAN`, server-derived only)
- `created_at`, `updated_at` (timezone-aware UTC)
- **Uniqueness policy:** `UNIQUE (user_id, product_id)` — **one review per customer per product**.
- **Indexes:** `(product_id, status, created_at)`, `(product_id, status, rating)`, `(user_id, created_at)`.

### Verified Purchase & Moderation Rules
- All request payloads use `extra="forbid"`, so clients cannot inject `verified_purchase` or `status`.
- Creating a review requires a qualifying order owned by the caller with `Order.status == 'DELIVERED'` and `Order.payment_status NOT IN ('FAILED', 'UNPAID')`.
  - If `order_item_id` is provided, the service validates ownership (`403`), matching `product_id` (`400`), delivered status (`403`), and payment status (`403`).
  - If `order_item_id` is omitted, the service automatically searches for a qualifying delivered order item (`403` if none exists).
- New reviews always start in `PENDING` state with `verified_purchase=true`.
- Duplicate submissions return **`409 Conflict`**.
- Editing a `PUBLISHED` review resets its status to **`PENDING`** for re-moderation.
- Public review lists and rating summaries include **`PUBLISHED`** reviews only.
- Rating summaries calculate `average_rating` and 1–5 star counts/percentages in a single SQL aggregate query and cache the result in Redis (`products:rating:{product_id}`).

### Review Endpoints

| Method | Path | Description |
| --- | --- | --- |
| `POST` | `/api/v1/products/{product_id}/reviews` | Submit a verified review (`CUSTOMER`, starts `PENDING`) |
| `GET` | `/api/v1/products/{product_id}/reviews` | List `PUBLISHED` reviews (`sort_by`: `newest`, `oldest`, `highest_rating`, `lowest_rating`; paginated) |
| `GET` | `/api/v1/products/{product_id}/rating-summary` | Average rating and 1–5 star distribution over `PUBLISHED` reviews |
| `GET` | `/api/v1/users/me/reviews` | List the current customer's reviews across all statuses |
| `PATCH` | `/api/v1/reviews/{review_id}` | Update own review (`rating`, `title`, `body`); resets `PUBLISHED` → `PENDING` |
| `DELETE` | `/api/v1/reviews/{review_id}` | Delete own review |
| `GET` | `/api/v1/admin/reviews` | Moderation list (`status`, `product_id`, `rating`, `search`, `sort_by`, paginated) |
| `GET` | `/api/v1/admin/reviews/{review_id}` | Retrieve any review regardless of moderation state |
| `PATCH` | `/api/v1/admin/reviews/{review_id}/moderate` | Transition status to `PENDING`, `PUBLISHED`, `REJECTED`, or `HIDDEN` |

### Sample Payloads

Create review (`POST /api/v1/products/{product_id}/reviews`):
```json
{
  "rating": 5,
  "title": "Solid build quality",
  "body": "Works reliably after a week of daily use.",
  "order_item_id": "11111111-2222-3333-4444-555555555555"
}
```

Moderate review (`PATCH /api/v1/admin/reviews/{review_id}/moderate`):
```json
{
  "status": "PUBLISHED"
}
```

---

## 4. Performance, Indexes & Caching

- **Analytics-supporting indexes** added in migration `9c4f1a2b8e5d`:
  - `ix_orders_created_at` on `orders(created_at)`
  - `ix_orders_payment_status_created` on `orders(payment_status, created_at)`
  - `ix_refunds_status_created` on `refunds(status, created_at)`
  - `ix_users_role_created` on `users(role, created_at)`
- **Redis JSON caching** (with graceful fallback to PostgreSQL if Redis is unavailable):
  - Admin analytics responses cached under `analytics:{endpoint}:{query_hash}` with short TTL `ANALYTICS_CACHE_TTL` (default `60` seconds, valid range `1..3600`).
  - Product rating summaries cached under `products:rating:{product_id}` using `REDIS_CACHE_TTL`.
- **Automatic invalidation:**
  - Review creation, edit, deletion, and moderation invalidate `products:rating:{product_id}`.
  - Transactional outbox handlers (`order.created`, `order.confirmed`, `order.shipped`, `order.delivered`, `order.cancelled`, `payment.captured`, `payment.failed`, `refund.processed`) call `invalidate_analytics_cache()` using incremental `SCAN` (never `KEYS`).
