# ShopSphere Docker & Compose Guide

ShopSphere provides hardened multi-stage container images and a Docker Compose setup designed to **preserve your existing Windows 11 local PostgreSQL workflow** while also offering an optional full-stack containerized PostgreSQL profile.

> **Verification note:** `docker` and `docker-compose` were not installed in the automated build container used for Phase 10, so syntax/image builds are configured in `.github/workflows/ci.yml` and should also be executed locally with Docker Desktop on Windows 11.

---

## Container Images

| File | Purpose | Security Hardening |
| --- | --- | --- |
| `Dockerfile` | FastAPI API (`uvicorn`) + migration CLI | Multi-stage `python:3.12-slim` wheel build, non-root `shopsphere` user (`UID/GID 10001`), no `.env`/tests copied, `HEALTHCHECK` on `/health/live` |
| `Dockerfile.worker` | Celery worker & Celery Beat | Multi-stage `python:3.12-slim` wheel build, non-root `shopsphere` user (`10001`), writable `/var/lib/shopsphere` for Beat schedule file |
| `.dockerignore` | Excludes `.env`, `.git`, caches, tests, docs | Prevents accidental secret leaks and keeps build context small |

---

## Compose Services & Profiles

| Service | Profile | Port Binding | Description |
| --- | --- | --- | --- |
| `redis` | *(default)* | `127.0.0.1:6379:6379` | Redis 7 Alpine with AOF persistence, optional `--requirepass`, health check |
| `api` | *(default)* | `127.0.0.1:8000:8000` | FastAPI API container with `/health/live` health check |
| `celery_worker` | *(default)* | none | Celery worker (`--concurrency=2`) |
| `celery_beat` | *(default)* | none | Single Celery Beat scheduler writing to `/var/lib/shopsphere/celerybeat-schedule` |
| `migrate` | `migrate` | none | One-shot `alembic upgrade head` job (never runs migrations per API worker) |
| `postgres` | `full` | `127.0.0.1:5432:5432` | Optional PostgreSQL 16 Alpine with persistent `postgres_data` volume |

All services set `security_opt: ["no-new-privileges:true"]` and bind published ports to `127.0.0.1` (localhost only).

---

## Windows 11 PowerShell Workflows

Run all commands from `shopsphere-backend`.

### Option A: Keep Local Windows PostgreSQL (Default)

1. Ensure `.env` exists with valid values (`DATABASE_URL`, `JWT_SECRET_KEY`, etc.).
2. When running API/worker **inside Docker** against PostgreSQL on your Windows host, set:
   ```env
   DOCKER_DATABASE_URL=postgresql+psycopg://shopsphere_user:YOUR_PASSWORD@host.docker.internal:5432/shopsphere_db
   ```
3. Run migrations once via the dedicated service, then start the stack:
   ```powershell
   docker compose config -q
   docker compose build
   docker compose --profile migrate run --rm migrate
   docker compose up -d
   docker compose ps
   ```

### Option B: Run Full Stack Including PostgreSQL in Docker

1. Set `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, and:
   ```env
   DOCKER_DATABASE_URL=postgresql+psycopg://shopsphere_user:YOUR_PASSWORD@postgres:5432/shopsphere_db
   ```
2. Start PostgreSQL first, apply migrations, then start the remaining services:
   ```powershell
   docker compose --profile full up -d postgres redis
   docker compose --profile migrate run --rm migrate
   docker compose --profile full up -d
   ```

### Option C: Local Python API + Docker Redis Only

Keep running `uvicorn` locally while running Redis in Docker:

```powershell
docker compose up -d redis
```

### Redis Password Note

If you set `REDIS_PASSWORD` in `.env`, also set the matching authenticated URLs for Docker containers:

```env
DOCKER_REDIS_URL=redis://:YOUR_REDIS_PASSWORD@redis:6379/0
DOCKER_CELERY_BROKER_URL=redis://:YOUR_REDIS_PASSWORD@redis:6379/1
DOCKER_CELERY_RESULT_BACKEND=redis://:YOUR_REDIS_PASSWORD@redis:6379/2
```

### Logs, Health Checks & Shutdown

```powershell
docker compose logs -f api celery_worker celery_beat
Invoke-RestMethod http://127.0.0.1:8000/health/live
Invoke-RestMethod http://127.0.0.1:8000/health/ready

# Stop containers (preserves named volumes)
docker compose down

# Stop full profile containers (preserves volumes)
docker compose --profile full down
```
