# ShopSphere – Product & Category Catalogue (Phase 3)

## Overview

Phase 3 adds enterprise catalogue management inside the existing ShopSphere modular monolith:

- **Hierarchical Categories:** Self-referencing `categories` tree with slug generation, duplicate protection, cycle detection, and safe deletion rules.
- **Products:** Exact `Decimal` / PostgreSQL `NUMERIC(12, 2)` monetary pricing (default `INR`), strict `CHECK` constraints, unique normalized SKUs & slugs, and soft deletion (`is_active = false`).
- **Product Images:** External `http`/`https` image URLs with deterministic ordering (`display_order`) and a database-enforced partial unique index allowing at most one primary image per product.
- **Search, Filtering, Sorting & Pagination:** Fully parameterized SQLAlchemy queries with escaped `LIKE` wildcards, allowlisted sort columns, stable ID tie-breaking, and strict `page_size <= 100`.

> **Scope note:** Inventory stock quantities belong to Phase 4 and are intentionally excluded from `products`.

---

## Data Model

### `categories`
- `id` (`UUID` PK)
- `name` (`VARCHAR(120)`, unique via `uq_categories_name`)
- `slug` (`VARCHAR(140)`, unique indexed)
- `description` (`TEXT`, nullable)
- `parent_id` (`UUID` nullable FK → `categories.id`, `ON DELETE RESTRICT`)
- `is_active` (`BOOLEAN`, default `true`, indexed)
- `created_at`, `updated_at` (`TIMESTAMPTZ`)
- Check constraint: `parent_id IS NULL OR parent_id <> id`

### `products`
- `id` (`UUID` PK)
- `name` (`VARCHAR(200)`, indexed)
- `slug` (`VARCHAR(220)`, unique indexed)
- `description` (`TEXT`), `short_description` (`VARCHAR(500)`)
- `sku` (`VARCHAR(64)`, unique indexed, normalized uppercase)
- `category_id` (`UUID` FK → `categories.id`, `ON DELETE RESTRICT`)
- `price` (`NUMERIC(12, 2)`, `CHECK (price > 0)`)
- `compare_at_price` (`NUMERIC(12, 2)`, nullable, `CHECK (compare_at_price IS NULL OR compare_at_price >= price)`)
- `currency` (`VARCHAR(3)`, default `INR`)
- `brand` (`VARCHAR(120)`, nullable, indexed)
- `is_active` (`BOOLEAN`, default `true`, indexed)
- `is_featured` (`BOOLEAN`, default `false`, indexed)
- `created_at`, `updated_at` (`TIMESTAMPTZ`)
- Composite indexes: `(category_id, is_active)`, `(is_featured, is_active)`

### `product_images`
- `id` (`UUID` PK)
- `product_id` (`UUID` FK → `products.id`, `ON DELETE CASCADE`)
- `image_url` (`VARCHAR(2048)`, validated `http`/`https` URL only)
- `alt_text` (`VARCHAR(255)`, nullable)
- `display_order` (`INTEGER`, default `0`, `CHECK (display_order >= 0)`)
- `is_primary` (`BOOLEAN`, default `false`)
- `created_at` (`TIMESTAMPTZ`)
- Partial unique index: `uq_product_images_one_primary_per_product` on `(product_id)` `WHERE is_primary IS TRUE`

---

## API Endpoints & Permissions

### Categories
| Method | Endpoint | Permission |
| --- | --- | --- |
| `POST` | `/api/v1/categories` | `ADMIN`, `MANAGER` |
| `GET` | `/api/v1/categories` | Public |
| `GET` | `/api/v1/categories/{category_id}` | Public |
| `PATCH` | `/api/v1/categories/{category_id}` | `ADMIN`, `MANAGER` |
| `DELETE` | `/api/v1/categories/{category_id}` | `ADMIN` (fails with `409` if children/products exist) |

### Products
| Method | Endpoint | Permission |
| --- | --- | --- |
| `POST` | `/api/v1/products` | `ADMIN`, `MANAGER` |
| `GET` | `/api/v1/products` | Public (active products only) |
| `GET` | `/api/v1/products/slug/{slug}` | Public (active products only) |
| `GET` | `/api/v1/products/{product_id}` | Public (active products only) |
| `PATCH` | `/api/v1/products/{product_id}` | `ADMIN`, `MANAGER` |
| `PATCH` | `/api/v1/products/{product_id}/status` | `ADMIN`, `MANAGER` |
| `DELETE` | `/api/v1/products/{product_id}` | `ADMIN` (soft-deletes via `is_active = false`) |

### Product Images
| Method | Endpoint | Permission |
| --- | --- | --- |
| `POST` | `/api/v1/products/{product_id}/images` | `ADMIN`, `MANAGER` |
| `GET` | `/api/v1/products/{product_id}/images` | Public |
| `PATCH` | `/api/v1/products/{product_id}/images/{image_id}` | `ADMIN`, `MANAGER` |
| `DELETE` | `/api/v1/products/{product_id}/images/{image_id}` | `ADMIN`, `MANAGER` |

---

## Search, Filtering, Sorting & Pagination

Query parameters for `GET /api/v1/products`:

| Parameter | Type | Default | Description |
| --- | --- | --- | --- |
| `search` | `str` | `None` | Case-insensitive literal search across `name`, `short_description`, and `description` |
| `category_id` | `UUID` | `None` | Exact category filter |
| `brand` | `str` | `None` | Case-insensitive brand filter |
| `min_price` | `Decimal` | `None` | Minimum price (`>= 0`, must be `<= max_price`) |
| `max_price` | `Decimal` | `None` | Maximum price (`>= 0`) |
| `is_featured` | `bool` | `None` | Filter featured items |
| `sort_by` | `price \| name \| created_at` | `created_at` | Allowlisted sort column |
| `sort_order` | `asc \| desc` | `desc` | Sort direction (always tie-broken by `id`) |
| `page` | `int` | `1` | 1-based page number |
| `page_size` | `int` | `20` | Items per page (`1..100`) |

### Example Request & Response

`POST /api/v1/products` (`201 Created`):

```json
{
  "name": "Wireless Studio Headphones",
  "short_description": "Noise-canceling over-ear headphones.",
  "description": "High-resolution wireless audio with 40-hour battery life.",
  "sku": "AUDIO-WH-100",
  "category_id": "3c1b2990-6f7a-4b4e-83f4-5ad5f2c0b10a",
  "price": "4999.00",
  "compare_at_price": "5999.00",
  "currency": "INR",
  "brand": "SoundCore",
  "is_featured": true
}
```

`GET /api/v1/products?search=headphones&sort_by=price&sort_order=asc&page=1&page_size=20`:

```json
{
  "items": [
    {
      "id": "e4d12c70-2a4c-4821-8b5a-1c35d3b2b7d0",
      "name": "Wireless Studio Headphones",
      "slug": "wireless-studio-headphones",
      "description": "High-resolution wireless audio with 40-hour battery life.",
      "short_description": "Noise-canceling over-ear headphones.",
      "sku": "AUDIO-WH-100",
      "category_id": "3c1b2990-6f7a-4b4e-83f4-5ad5f2c0b10a",
      "price": "4999.00",
      "compare_at_price": "5999.00",
      "currency": "INR",
      "brand": "SoundCore",
      "is_active": true,
      "is_featured": true,
      "images": [],
      "created_at": "2026-12-27T05:45:00Z",
      "updated_at": "2026-12-27T05:45:00Z"
    }
  ],
  "total": 1,
  "page": 1,
  "page_size": 20,
  "total_pages": 1
}
```
