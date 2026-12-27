# Phase 8: Redis, Celery & Enterprise Background Processing

ShopSphere Phase 8 adds Redis JSON caching, Celery background workers, Celery Beat scheduled tasks, transactional notifications, and the PostgreSQL-backed transactional outbox pattern.

## Architecture Overview

- **Redis (`app/core/redis.py`, `app/core/cache.py`):** Async connection pool with strict JSON serialization (no `pickle`), predictable key builders, `SCAN`-based invalidation, redacted URL logging, and graceful fallback when Redis is unavailable.
- **Celery (`app/workers/celery_app.py`):** Redis broker/backend, strict JSON serializer, UTC timezone, `task_acks_late=True`, `worker_prefetch_multiplier=1`, soft/hard time limits, bounded retries with exponential backoff, and structured task lifecycle logs.
- **Transactional Outbox (`app/models/outbox_event.py`, `app/repositories/outbox_repository.py`, `app/services/outbox_service.py`):** Domain events are inserted inside the **same PostgreSQL transaction** as checkout, payment capture/failure, refund completion, and order status updates. Workers claim pending batches using `SELECT ... FOR UPDATE SKIP LOCKED`.
- **Notifications (`app/services/notification_service.py`):** Configurable SMTP provider (environment variables only) with HTML and plain-text templates and duplicate-send suppression.
- **Scheduled Tasks (`app/workers/tasks/`):**
  - `dispatch-outbox-events` — drains `outbox_events` every `OUTBOX_POLL_INTERVAL_SECONDS` (default 15s).
  - `cleanup-expired-reservations` — calls `ReservationService.expire_stale_reservations` every `RESERVATION_CLEANUP_INTERVAL_SECONDS` (default 60s).
  - `scan-low-stock-alerts` — scans `inventories` where `sellable_stock <= reorder_level` every `LOW_STOCK_SCAN_INTERVAL_SECONDS` (default 300s) with daily duplicate suppression.
  - `reconcile-pending-payments` — polls Razorpay `GET /v1/payments/{id}` every `PAYMENT_RECONCILE_INTERVAL_SECONDS` (default 300s) without regressing `CAPTURED` payments.
  - `reconcile-pending-refunds` — polls Razorpay `GET /v1/refunds/{id}` every `PAYMENT_RECONCILE_INTERVAL_SECONDS` (default 300s) without re-initiating refunds.

## Cache Keys & Invalidation

Only public catalogue data is cached. Checkout and payment calculations **always** read directly from PostgreSQL.

| Key Pattern | Cached Data | Invalidated On |
|---|---|---|
| `products:detail:{product_id}` | Active product detail (`ProductResponse`) | Product update, status toggle, soft-delete, image mutation |
| `products:slug:{slug}` | Active product detail by slug | Product update (both old and new slugs), status toggle, soft-delete, image mutation |
| `products:list:{query_hash}` | Paginated public product list | Product or category create/update/delete/status/image mutation |
| `products:featured` | Default featured products page | Product or category create/update/delete/status/image mutation |
| `categories:list:{query_hash}` | Paginated active category list | Category create, update, or delete |

When Redis is down or unconfigured:
- `/health` stays `healthy` (`200`).
- `/health/ready` reports `"cache": "disconnected"` (or `"unconfigured"`) while still returning `200` if PostgreSQL is connected.
- Product/category reads log a warning and fall back cleanly to PostgreSQL.

## Local Setup on Windows 11 (PowerShell)

PostgreSQL remains installed locally on Windows 11. Docker Compose runs **Redis**, **Celery worker**, and **Celery Beat**.

### 1. Apply the Phase 8 Migration

```powershell
alembic upgrade head
```

### 2. Configure `.env`

Copy Phase 8 variables from `.env.example` into `.env`:

```env
REDIS_URL=redis://localhost:6379/0
REDIS_CACHE_TTL=300
CELERY_BROKER_URL=redis://localhost:6379/1
CELERY_RESULT_BACKEND=redis://localhost:6379/2
```

For Dockerized Celery worker/Beat connecting to your local Windows PostgreSQL instance, set `DOCKER_DATABASE_URL` in your shell or `.env` (using `host.docker.internal`):

```env
DOCKER_DATABASE_URL=postgresql+psycopg://shopsphere_user:YOUR_PASSWORD@host.docker.internal:5432/shopsphere_db
```

> Note: Ensure PostgreSQL listens on an interface reachable from Docker Desktop (`listen_addresses` in `postgresql.conf`) and allows connections from the Docker subnet in `pg_hba.conf`.

### 3. Start Redis, Celery Worker & Beat

```powershell
docker compose up -d --build
docker compose ps
```

Your locally running FastAPI server connects to Docker Redis automatically on `redis://localhost:6379/0`:

```powershell
uvicorn app.main:app --reload
```

### 4. Running Celery Directly on Windows (Optional)

If you prefer running Celery outside Docker during debugging, use `--pool=solo` on Windows:

```powershell
docker compose up -d redis
celery -A app.workers.celery_app:celery_app worker --pool=solo --loglevel=info
celery -A app.workers.celery_app:celery_app beat --loglevel=info
```

## Operational Checks & Troubleshooting

- **Redis health:** `docker compose exec redis redis-cli ping` (expects `PONG`).
- **Worker logs:** `docker compose logs -f celery_worker`.
- **Beat logs:** `docker compose logs -f celery_beat`.
- **Failed outbox events:** Inspect `outbox_events` where `status = 'FAILED'`; review sanitized `last_error`, fix the downstream issue (e.g., SMTP credentials), and reset `status = 'PENDING', available_at = now()` to replay safely (handlers are idempotent).
- **SMTP unconfigured:** When `SMTP_HOST` is blank, emails are skipped with an informational log instead of crashing workers.
- **Stop containers (keeps Redis volume):** `docker compose down`.
