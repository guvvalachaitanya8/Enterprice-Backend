# ShopSphere – Enterprise E-commerce Backend (Phases 1–8)

ShopSphere is an enterprise e-commerce backend built as a **Modular Monolith** with FastAPI, SQLAlchemy 2.x (async), Psycopg 3, PostgreSQL, Redis, Celery, and Alembic.

Implemented phases:
- **Phase 1:** Modular monolith layout, cached Pydantic Settings, async PostgreSQL engine with pooling & `pool_pre_ping`, health checks (`/`, `/health`, `/health/ready`), async Alembic setup, Pytest + Ruff
- **Phase 2:** Production-ready authentication (Argon2id hashing, PyJWT access/refresh tokens, refresh-token rotation with replay-reuse detection, idempotent logout) and database-backed RBAC (`CUSTOMER`, `MANAGER`, `ADMIN`)
- **Phase 3:** Enterprise catalogue management (hierarchical categories, Decimal/Numeric products, single-primary product images, search/filtering/sorting/pagination)
- **Phase 4:** Concurrency-safe inventory & stock reservation system (`SELECT ... FOR UPDATE`, idempotency keys, expiration cleanup with `SKIP LOCKED`, append-only `inventory_movements` audit trail)
- **Phase 5:** Authenticated shopping cart management (one active cart per user via partial unique index, Decimal price snapshots, ownership isolation, advisory pre-checkout validation without reserving stock)
- **Phase 6:** Transactional, idempotent checkout and order management (JSONB address snapshots, immutable order item snapshots, atomic multi-item reservations, dedicated order state machine, customer & admin APIs, append-only status history)
- **Phase 7:** Razorpay payment integration (async HTTP gateway client, `Decimal` paise conversion, constant-time HMAC signature & raw-body webhook verification, durable event deduplication & retries, partial/full refunds, late-payment recovery)
- **Phase 8:** Redis JSON caching (with graceful fallback), Celery workers & Beat schedules, SMTP transactional notifications, inventory expiry/low-stock tasks, read-only payment/refund reconciliation, transactional outbox (`FOR UPDATE SKIP LOCKED`), and Docker Compose for Redis/worker/Beat

See [`docs/authentication.md`](docs/authentication.md), [`docs/catalogue.md`](docs/catalogue.md), [`docs/inventory.md`](docs/inventory.md), [`docs/shopping-cart.md`](docs/shopping-cart.md), [`docs/checkout-and-orders.md`](docs/checkout-and-orders.md), [`docs/payments.md`](docs/payments.md), and [`docs/background-processing.md`](docs/background-processing.md) for full technical docs.

> **Scope note:** Analytics, reviews, full deployment automation, and frontend code are deferred to Phase 9+.

---

## Technology Stack

| Layer | Technology |
| --- | --- |
| Language | Python 3.12+ |
| Web Framework | FastAPI |
| ASGI Server | Uvicorn (`uvicorn[standard]`) |
| Database | PostgreSQL (local installation) |
| ORM | SQLAlchemy 2.x (`sqlalchemy[asyncio]`) |
| Async Driver | Psycopg 3 (`psycopg[binary]`) |
| Migrations | Alembic |
| Cache & Broker | Redis (`redis-py` async, JSON serialization only) |
| Background Tasks | Celery + Celery Beat |
| Configuration | Pydantic Settings + `python-dotenv` |
| Security & Auth | `argon2-cffi` (Argon2id), `PyJWT`, `email-validator` |
| Testing | Pytest + `pytest-asyncio` + HTTPX + `aiosqlite` |
| Code Quality | Ruff |

---

## Architecture Overview

ShopSphere uses a **Modular Monolith** layout separating HTTP routing, configuration, database infrastructure, and future domain layers (`models`, `schemas`, `services`, `repositories`, `dependencies`). See [`docs/architecture.md`](docs/architecture.md) for the full design rationale and request lifecycle.

---

## Prerequisites (Windows 11)

- **Python 3.12+** installed and available on `PATH` (`python --version`)
- **PostgreSQL 15+** installed locally and running on `localhost:5432`
- **PowerShell** (Windows Terminal / VS Code integrated terminal)

---

## Windows 11 Setup Instructions (PowerShell)

All commands below assume your terminal is inside the `shopsphere-backend` directory.

### 1. Create a Virtual Environment

```powershell
py -3.12 -m venv .venv
```

*(If `py` is unavailable, run `python -m venv .venv`.)*

### 2. Activate the Virtual Environment

```powershell
.\.venv\Scripts\Activate.ps1
```

If PowerShell blocks script execution, allow locally created scripts for the current user once:

```powershell
Set-ExecutionPolicy -Scope CurrentUser -ExecutionPolicy RemoteSigned
```

### 3. Upgrade `pip` and Install Dependencies

```powershell
python -m pip install --upgrade pip
pip install -e ".[dev]"
```

### 4. Create the PostgreSQL Database and Application User

Do **not** run the application as the `postgres` superuser. Instead, create a dedicated least-privilege role (`shopsphere_user`) and database (`shopsphere_db`).

Open `scripts/create_db.sql`, replace `CHANGE_ME_STRONG_PASSWORD` with a strong password of your choice, and run it using `psql`:

```powershell
psql -U postgres -h localhost -p 5432 -f scripts/create_db.sql
```

*(Enter your own PostgreSQL administrator password when prompted by `psql`.)*

Alternatively, connect with `psql -U postgres -h localhost -p 5432` and run these SQL statements manually:

```sql
CREATE ROLE shopsphere_user
    WITH LOGIN
    PASSWORD 'CHANGE_ME_STRONG_PASSWORD'
    NOSUPERUSER
    NOCREATEDB
    NOCREATEROLE;

CREATE DATABASE shopsphere_db
    OWNER shopsphere_user
    ENCODING 'UTF8';

\connect shopsphere_db

GRANT USAGE, CREATE ON SCHEMA public TO shopsphere_user;
ALTER DEFAULT PRIVILEGES IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO shopsphere_user;
ALTER DEFAULT PRIVILEGES IN SCHEMA public
    GRANT USAGE, SELECT, UPDATE ON SEQUENCES TO shopsphere_user;
```

### 5. Configure Environment Variables

Copy `.env.example` to `.env`:

```powershell
Copy-Item .env.example .env
```

Edit `.env` and set both your PostgreSQL password and a strong random `JWT_SECRET_KEY` (at least 32 characters):

```powershell
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

```env
DATABASE_URL=postgresql+psycopg://shopsphere_user:YOUR_PASSWORD@localhost:5432/shopsphere_db
JWT_SECRET_KEY=YOUR_GENERATED_SECRET_HERE
JWT_ALGORITHM=HS256
ACCESS_TOKEN_EXPIRE_MINUTES=15
REFRESH_TOKEN_EXPIRE_DAYS=7
```

> **Tip:** If your password contains URL-reserved characters (such as `@`, `:`, `/`, `#`, or `%`), URL-encode them (for example, `@` becomes `%40`).

### 6. Apply Alembic Migrations

Apply all pending database migrations (Phases 2–8) to your PostgreSQL database:

```powershell
alembic upgrade head
alembic current
```

---

## Running the Application

Start the development server with Uvicorn:

```powershell
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

> **Windows 11 + Psycopg 3 Async Note:** Psycopg 3 async requires a selector-based event loop and cannot run on Windows' default `ProactorEventLoop`. `migrations/env.py` configures `WindowsSelectorEventLoopPolicy` automatically. If `uvicorn` reports a `ProactorEventLoop` error on `/health/ready`, run:
> ```powershell
> uvicorn app.main:app --reload --host 127.0.0.1 --port 8000 --loop asyncio
> ```
> Or launch via a small helper calling `asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())` before `uvicorn.run(...)`.

### Health & Documentation Endpoints

| Endpoint | URL | Description |
| --- | --- | --- |
| Root | `http://127.0.0.1:8000/` | Service metadata and doc links |
| Liveness | `http://127.0.0.1:8000/health` | Confirms API process is up (no DB required) |
| Readiness | `http://127.0.0.1:8000/health/ready` | Executes `SELECT 1` against PostgreSQL (`200` / `503`) |
| Swagger UI | `http://127.0.0.1:8000/docs` | Interactive OpenAPI documentation |
| ReDoc | `http://127.0.0.1:8000/redoc` | Alternative API reference documentation |
| OpenAPI JSON | `http://127.0.0.1:8000/openapi.json` | Machine-readable OpenAPI schema |

Quick check in PowerShell:

```powershell
Invoke-RestMethod http://127.0.0.1:8000/health
Invoke-RestMethod http://127.0.0.1:8000/health/ready
```

---

## Running Tests & Code Quality

### Run Pytest

```powershell
pytest
```

Basic health and readiness unit tests isolate the database call, so they run cleanly even without PostgreSQL running.

### Run Ruff (Lint & Format Check)

```powershell
ruff check .
ruff format --check .
```

To auto-format files:

```powershell
ruff format .
```
