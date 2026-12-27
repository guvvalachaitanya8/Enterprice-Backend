# ShopSphere Backend — Architecture Overview (Phase 1)

## Architectural Style: Modular Monolith

ShopSphere starts as a **Modular Monolith**: a single deployable FastAPI service whose internals are strictly separated into clear layers and (starting in Phase 2) self-contained business domain modules.

This gives you:
- **Simple local development and deployment** (one process, one database, one migration stream).
- **Strong boundaries** so domains such as `users`, `roles`, `products`, and `inventory` can evolve cleanly without turning into spaghetti code.
- **Future extraction path**: if a single domain ever requires independent scaling, its clear repository/service/schema boundaries make splitting it out dramatically easier than refactoring a tightly coupled app.

## Directory Responsibilities

```text
shopsphere-backend/
├── app/
│   ├── main.py              # FastAPI app factory, lifespan hooks, router wiring
│   ├── api/                 # HTTP layer (routing, status codes, response models)
│   │   ├── health.py        # Root (/), liveness (/health), readiness (/health/ready)
│   │   └── v1/              # Versioned API router aggregation (/api/v1/...)
│   ├── core/                # Cross-cutting infrastructure
│   │   └── config.py        # Cached Pydantic Settings loaded from env / .env
│   ├── db/                  # Database infrastructure
│   │   ├── base.py          # DeclarativeBase + deterministic constraint naming
│   │   └── session.py       # Lazy async engine, sessionmaker, get_db, disposal
│   ├── models/              # SQLAlchemy ORM table definitions (Phase 2+)
│   ├── schemas/             # Pydantic request/response DTOs (Phase 2+)
│   ├── services/            # Business rules & transaction orchestration (Phase 2+)
│   ├── repositories/        # Data-access queries encapsulating SQLAlchemy (Phase 2+)
│   └── dependencies/        # Shared FastAPI Depends() providers (Phase 2+)
├── migrations/              # Alembic async migration environment & versions
├── scripts/                 # Developer/operations helper SQL scripts
├── tests/                   # Automated pytest + HTTPX test suite
└── docs/                    # Architecture and design documentation
```

## Request Lifecycle (Phase 2+ Target Flow)

```text
HTTP Request
   │
   ▼
app/api/v1/*          Validates input via Pydantic schemas, injects dependencies
   │
   ▼
app/services/*        Enforces business rules and coordinates transactions
   │
   ▼
app/repositories/*    Executes async SQLAlchemy 2.x queries via AsyncSession
   │
   ▼
PostgreSQL (Psycopg 3 async driver + SQLAlchemy connection pool)
```

In Phase 1, only the **infrastructure spine** is implemented (`main.py`, `core/config.py`, `db/base.py`, `db/session.py`, `api/health.py`, and Alembic), so no fake business modules or premature abstractions exist.

## Key Engineering Decisions

### 1. Application Factory (`create_app()`) & Lifespan Management
`app/main.py` constructs the FastAPI instance inside `create_app()` and attaches an async `lifespan` context manager. Startup logs non-sensitive environment metadata; shutdown explicitly calls `await dispose_engine()` to close pooled TCP sockets cleanly.

### 2. Cached Settings via Pydantic Settings (`app/core/config.py`)
Configuration is read once from environment variables and `.env` (resolved relative to the project root) and cached with `@lru_cache`. Credentials are never hardcoded, and `DATABASE_URL` is validated to enforce an async Psycopg 3 scheme (`postgresql+psycopg://` or `postgresql+psycopg_async://`).

### 3. Lazy Async Engine & Connection Pooling (`app/db/session.py`)
The SQLAlchemy `AsyncEngine` is created lazily inside `get_engine()` rather than at module import time:
- **`/health`** and isolated unit tests run even when PostgreSQL is stopped or `.env` is absent.
- **`pool_pre_ping=True`** tests pooled connections before handing them out, preventing stale-connection errors after DB restarts or idle timeouts.
- **`pool_size`**, **`max_overflow`**, **`pool_timeout`**, and **`pool_recycle`** bound concurrency and refresh aging connections cleanly.
- **`expire_on_commit=False`** prevents accidental lazy-load errors on ORM objects returned after commit in async SQLAlchemy.

### 4. Liveness vs. Readiness Probes (`app/api/health.py`)
- **`GET /health` (liveness):** checks only that the Python/FastAPI process responds.
- **`GET /health/ready` (readiness):** runs `SELECT 1` against PostgreSQL. On failure, it returns HTTP `503` with a sanitized JSON body and logs only the exception class name—never connection strings or credentials.

### 5. Deterministic Metadata Naming (`app/db/base.py`)
`Base.metadata` defines explicit naming conventions for primary keys (`pk`), foreign keys (`fk`), unique constraints (`uq`), check constraints (`ck`), and indexes (`ix`). PostgreSQL constraint names stay predictable across environments, making Alembic downgrades and manual troubleshooting reliable.

### 6. Async Alembic (`migrations/env.py`)
Alembic reads `DATABASE_URL` directly from `get_settings()` (never duplicating credentials in `alembic.ini`), escapes `%` characters for `ConfigParser` safety (important for URL-encoded passwords), uses `pool.NullPool` for short-lived migration runs, and sets `WindowsSelectorEventLoopPolicy` on Windows because Psycopg 3 async cannot run on `ProactorEventLoop`.

### 7. Least-Privilege Database Account
`scripts/create_db.sql` creates `shopsphere_user` with `NOSUPERUSER NOCREATEDB NOCREATEROLE`, granting only the privileges needed on `shopsphere_db` and its `public` schema (including PostgreSQL 15+ explicit `GRANT CREATE ON SCHEMA public`).
