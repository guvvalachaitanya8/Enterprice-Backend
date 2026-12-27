# ShopSphere – Enterprise E-commerce Backend (Phases 1–10)

ShopSphere is an enterprise e-commerce backend built as a **Modular Monolith** with FastAPI, SQLAlchemy 2.x (async), Psycopg 3, PostgreSQL, Redis, Celery, and Alembic.

Implemented phases:
- **Phase 1:** Modular monolith layout, cached Pydantic Settings, async PostgreSQL engine with pooling & `pool_pre_ping`, health checks, async Alembic setup, Pytest + Ruff
- **Phase 2:** Production-ready authentication (Argon2id hashing, PyJWT access/refresh tokens, refresh-token rotation with replay-reuse detection, idempotent logout) and database-backed RBAC (`CUSTOMER`, `MANAGER`, `ADMIN`)
- **Phase 3:** Enterprise catalogue management (hierarchical categories, Decimal/Numeric products, single-primary product images, search/filtering/sorting/pagination)
- **Phase 4:** Concurrency-safe inventory & stock reservation system (`SELECT ... FOR UPDATE`, idempotency keys, expiration cleanup with `SKIP LOCKED`, append-only `inventory_movements` audit trail)
- **Phase 5:** Authenticated shopping cart management (one active cart per user via partial unique index, Decimal price snapshots, ownership isolation, advisory pre-checkout validation without reserving stock)
- **Phase 6:** Transactional, idempotent checkout and order management (JSONB address snapshots, immutable order item snapshots, atomic multi-item reservations, dedicated order state machine, customer & admin APIs, append-only status history)
- **Phase 7:** Razorpay payment integration (async HTTP gateway client, `Decimal` paise conversion, constant-time HMAC signature & raw-body webhook verification, durable event deduplication & retries, partial/full refunds, late-payment recovery)
- **Phase 8:** Redis JSON caching (with graceful fallback), Celery workers & Beat schedules, SMTP transactional notifications, inventory expiry/low-stock tasks, read-only payment/refund reconciliation, and transactional outbox (`FOR UPDATE SKIP LOCKED`)
- **Phase 9:** Admin Analytics dashboard APIs (SQL aggregations, UTC presets/custom ranges, period comparisons, short-TTL Redis caching with outbox invalidation, privacy-safe customer metrics) and verified Product Reviews with moderation workflow and cached rating summaries
- **Phase 10:** Security audit & targeted hardening, fail-fast production config validation, security headers, CORS allowlist, request size caps, Redis-backed rate limiting, `X-Request-ID`, structured JSON logging with secret redaction, lightweight metrics, `/health/live` probe, non-root multi-stage Docker images, Compose profiles, GitHub Actions CI, and production deployment docs

---

## Architecture Overview

```mermaid
flowchart LR
    Client[Client / Storefront / Admin] -->|HTTPS| Proxy[Reverse Proxy / TLS]
    Proxy --> API[FastAPI API<br/>Middleware: RequestID, Headers,<br/>Size Limit, Rate Limit, CORS]
    API --> PG[(PostgreSQL 16+<br/>SQLAlchemy Async + Psycopg 3)]
    API --> Redis[(Redis 7+<br/>Cache, Rate Limit, Broker)]
    API -->|HTTPS + HMAC| Razorpay[Razorpay Gateway & Webhooks]
    Redis --> Worker[Celery Worker<br/>Outbox, Emails, Reconcile]
    Beat[Celery Beat<br/>Single Scheduler] --> Redis
    Worker --> PG
    Worker -->|SMTP TLS| SMTP[SMTP Server]
    Worker -->|Read-only Reconcile| Razorpay
```

### Documentation Index
- [`docs/architecture.md`](docs/architecture.md) – Modular monolith architecture & request lifecycle
- [`docs/authentication.md`](docs/authentication.md) – Auth, JWT rotation, RBAC
- [`docs/catalogue.md`](docs/catalogue.md) – Categories, products, images
- [`docs/inventory.md`](docs/inventory.md) – Stock & reservations
- [`docs/shopping-cart.md`](docs/shopping-cart.md) – Cart management
- [`docs/checkout-and-orders.md`](docs/checkout-and-orders.md) – Checkout & order state machine
- [`docs/payments.md`](docs/payments.md) – Razorpay payments, webhooks, refunds
- [`docs/background-processing.md`](docs/background-processing.md) – Redis, Celery, Beat, transactional outbox
- [`docs/analytics-and-reviews.md`](docs/analytics-and-reviews.md) – Admin analytics & product reviews
- [`docs/SECURITY_AUDIT.md`](docs/SECURITY_AUDIT.md) – Phase 10 security audit, fixes & remaining risks
- [`docs/ENVIRONMENT_VARIABLES.md`](docs/ENVIRONMENT_VARIABLES.md) – Complete environment variable reference
- [`docs/DOCKER.md`](docs/DOCKER.md) – Multi-stage non-root Docker images & Compose profiles
- [`docs/CI_CD.md`](docs/CI_CD.md) – GitHub Actions CI pipeline & branch protection
- [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md) – Cloud-agnostic production deployment & rollback guide

---

## Technology Stack

| Layer | Technology |
| --- | --- |
| Language | Python 3.12+ |
| Web Framework | FastAPI |
| ASGI Server | Uvicorn (`uvicorn[standard]`) |
| Database | PostgreSQL 15+ (local Windows or Docker/managed) |
| ORM | SQLAlchemy 2.x (`sqlalchemy[asyncio]`) |
| Async Driver | Psycopg 3 (`psycopg[binary]`) |
| Migrations | Alembic |
| Cache & Broker | Redis (`redis-py` async, JSON serialization only) |
| Background Tasks | Celery + Celery Beat |
| Configuration | Pydantic Settings + `python-dotenv` |
| Security & Auth | `argon2-cffi` (Argon2id), `PyJWT`, `email-validator` |
| Testing | Pytest + `pytest-asyncio` + `pytest-cov` + HTTPX + `aiosqlite` |
| Code Quality | Ruff |
| Containers & CI | Docker, Docker Compose, GitHub Actions |

---

## Prerequisites (Windows 11)

- **Python 3.12+** on `PATH` (`python --version`)
- **PostgreSQL 15+** installed locally on `localhost:5432` (or Docker Desktop for `--profile full`)
- **Docker Desktop** (optional, for Redis, containerized API/worker/Beat, or full stack)
- **PowerShell** (Windows Terminal / VS Code integrated terminal)

---

## Windows 11 Setup Instructions (PowerShell)

All commands below assume your terminal is inside `shopsphere-backend`.

### 1. Create & Activate Virtual Environment

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
```

If PowerShell blocks script execution once:

```powershell
Set-ExecutionPolicy -Scope CurrentUser -ExecutionPolicy RemoteSigned
```

### 2. Install Dependencies

```powershell
python -m pip install --upgrade pip
pip install -e ".[dev]"
```

### 3. Create PostgreSQL Database & Least-Privilege User

Edit `scripts/create_db.sql` to replace `CHANGE_ME_STRONG_PASSWORD`, then run:

```powershell
psql -U postgres -h localhost -p 5432 -f scripts/create_db.sql
```

### 4. Configure Environment Variables

```powershell
Copy-Item .env.example .env
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Update `.env` with your PostgreSQL password, generated `JWT_SECRET_KEY` (32+ chars), Redis URLs, and optional Razorpay/SMTP settings. URL-encode special characters in DB passwords (e.g. `@` -> `%40`). See [`docs/ENVIRONMENT_VARIABLES.md`](docs/ENVIRONMENT_VARIABLES.md).

### 5. Database Migrations, Backup & Restore

```powershell
# Apply all migrations (through head: 9c4f1a2b8e5d)
alembic upgrade head
alembic current

# Backup PostgreSQL database (custom compressed format)
$stamp = Get-Date -Format "yyyyMMdd_HHmm"
pg_dump --format=custom --no-owner --no-acl -h localhost -p 5432 -U shopsphere_user -d shopsphere_db -f "shopsphere_$stamp.dump"

# Restore PostgreSQL database
pg_restore --clean --if-exists --no-owner --no-acl -h localhost -p 5432 -U shopsphere_user -d shopsphere_db "shopsphere_$stamp.dump"
```

---

## Running the Application

### Local Uvicorn (Windows 11)

```powershell
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

> **Windows 11 + Psycopg 3 Async Note:** Psycopg 3 async requires a selector event loop rather than Windows' default `ProactorEventLoop`. `migrations/env.py` configures `WindowsSelectorEventLoopPolicy` automatically. If `uvicorn` reports a `ProactorEventLoop` error on `/health/ready`, run:
> ```powershell
> uvicorn app.main:app --reload --host 127.0.0.1 --port 8000 --loop asyncio
> ```

### Docker Compose (Redis / Full Stack)

```powershell
# Redis only (use local Windows PostgreSQL + local Uvicorn)
docker compose up -d redis

# Containerized API + Worker + Beat + Redis (using local Windows PostgreSQL)
docker compose --profile migrate run --rm migrate
docker compose up -d

# Full stack including containerized PostgreSQL
docker compose --profile full up -d postgres redis
docker compose --profile migrate run --rm migrate
docker compose --profile full up -d
```

See [`docs/DOCKER.md`](docs/DOCKER.md) for `DOCKER_DATABASE_URL`, `REDIS_PASSWORD`, logs, and shutdown commands.

---

## Health & Documentation Endpoints

| Endpoint | URL | Description |
| --- | --- | --- |
| Root | `http://127.0.0.1:8000/` | Service metadata and doc links |
| Liveness | `http://127.0.0.1:8000/health` | Confirms API process is up (no DB required) |
| Liveness Probe | `http://127.0.0.1:8000/health/live` | Dedicated orchestrator liveness probe (no DB required) |
| Readiness Probe | `http://127.0.0.1:8000/health/ready` | Checks PostgreSQL (`200`/`503`) and reports non-fatal Redis status |
| Swagger UI | `http://127.0.0.1:8000/docs` | Interactive OpenAPI docs (disabled automatically in `production`) |
| ReDoc | `http://127.0.0.1:8000/redoc` | Alternative OpenAPI docs (disabled automatically in `production`) |
| OpenAPI JSON | `http://127.0.0.1:8000/openapi.json` | Machine-readable OpenAPI schema |

Quick check in PowerShell:

```powershell
Invoke-RestMethod http://127.0.0.1:8000/health/live
Invoke-RestMethod http://127.0.0.1:8000/health/ready
```

---

## Running Tests & Code Quality

```powershell
# Lint & format check
ruff check .
ruff format --check .

# Auto-format
ruff format .

# Run tests
pytest

# Run tests with coverage report
pytest --cov=app --cov-report=term-missing
```

