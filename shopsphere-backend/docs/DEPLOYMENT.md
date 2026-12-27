# ShopSphere Production Deployment Guide

This guide describes a cloud-agnostic production deployment architecture for the ShopSphere modular monolith (FastAPI API, PostgreSQL, Redis, Celery worker, and Celery Beat).

---

## 1. Recommended Topology

- **Edge / Reverse Proxy (TLS termination):** Nginx, Caddy, Cloudflare, AWS ALB, or GCP Load Balancer handling HTTPS/TLS, HTTP→HTTPS redirects, request timeouts, and overwriting `X-Forwarded-For`.
- **API tier (stateless, horizontally scalable):** 2+ instances of `Dockerfile` running Uvicorn (or Gunicorn with Uvicorn workers) behind the load balancer.
- **Database tier:** Managed PostgreSQL 16+ with automated daily backups, point-in-time recovery (PITR), encrypted storage, TLS connections, and private networking.
- **Cache & Broker tier:** Managed Redis 7+ with authentication, TLS (`rediss://`), persistence enabled for Celery broker DB, and private networking.
- **Background worker tier:** Separate `Dockerfile.worker` deployment running `celery worker` (scale horizontally based on queue depth).
- **Scheduler tier:** **Exactly one** instance of `Dockerfile.worker` running `celery beat` (do not run multiple Beat replicas against the same schedule without a distributed scheduler).
- **Migration job:** One-shot pre-deploy task running `alembic upgrade head` **before** starting new API/worker versions.

---

## 2. Environment Preparation

1. Set `APP_ENV=production` and `DEBUG=false`.
2. Populate all required environment variables from a secret manager (see [`ENVIRONMENT_VARIABLES.md`](ENVIRONMENT_VARIABLES.md)). Never bake `.env` files into container images.
3. Generate a unique `JWT_SECRET_KEY` (at least 32 random bytes, e.g., `python -c "import secrets; print(secrets.token_urlsafe(48))"`).
4. Set `CORS_ALLOWED_ORIGINS` to your exact frontend origins (comma-separated, HTTPS). Do **not** use `*`.
5. Keep `ENABLE_API_DOCS` unset (defaults to `false` in production) so `/docs` and `/redoc` are not publicly exposed.
6. Confirm `RAZORPAY_BASE_URL` uses `https://` and load live gateway credentials from your secret manager only when ready for live billing.

ShopSphere validates these rules at startup via `Settings.validate_production_safety()` and fails fast if unsafe defaults are present.

---

## 3. Managed PostgreSQL Readiness

### Connection Pooling
Tune pool settings relative to PostgreSQL `max_connections` and total process count:

```text
total_max_connections ≈ (api_replicas * workers_per_replica + celery_workers) * (DB_POOL_SIZE + DB_MAX_OVERFLOW)
```

Keep `total_max_connections` comfortably below PostgreSQL `max_connections` (or deploy PgBouncer in transaction mode if scaling to many replicas). Default settings (`DB_POOL_SIZE=5`, `DB_MAX_OVERFLOW=10`, `DB_POOL_TIMEOUT=30`, `DB_POOL_RECYCLE=1800`) work well for small deployments.

### Backups & Restore
Enable automated snapshots in your managed PostgreSQL provider and test restores regularly. For manual logical backups/restores:

```bash
# Backup (custom compressed format)
pg_dump --format=custom --no-owner --no-acl "$PG_URI" -f shopsphere_backup_$(date +%Y%m%d).dump

# Restore into a target database
pg_restore --clean --if-exists --no-owner --no-acl -d "$TARGET_PG_URI" shopsphere_backup_YYYYMMDD.dump
```

Windows 11 PowerShell equivalent:

```powershell
$stamp = Get-Date -Format "yyyyMMdd_HHmm"
pg_dump --format=custom --no-owner --no-acl -h localhost -p 5432 -U shopsphere_user -d shopsphere_db -f "shopsphere_$stamp.dump"
pg_restore --clean --if-exists --no-owner --no-acl -h localhost -p 5432 -U shopsphere_user -d shopsphere_db "shopsphere_$stamp.dump"
```

### Schema Migrations
Run migrations as a dedicated one-shot step before rolling out new application containers:

```bash
alembic upgrade head
alembic current
```

In Docker Compose:

```powershell
docker compose --profile migrate run --rm migrate
```

Prefer backward-compatible (expand/contract) migrations so running API instances stay healthy during rolling updates.

---

## 4. Managed Redis Readiness

- Use dedicated logical DBs (or separate instances/prefixes) for caching (`REDIS_URL`), Celery broker (`CELERY_BROKER_URL`), and Celery result backend (`CELERY_RESULT_BACKEND`).
- Enforce authentication and TLS (`rediss://`) in production.
- Configure eviction policy `noeviction` for the Celery broker instance so queued tasks are not silently dropped under memory pressure.

---

## 5. Health Checks & Graceful Shutdown

| Endpoint | Purpose | Success | Failure |
| --- | --- | --- | --- |
| `GET /health/live` (and `GET /health`) | Container/process liveness probe (no DB/Redis call) | `200 OK` | Process unreachable |
| `GET /health/ready` | Traffic readiness probe (checks PostgreSQL; reports Redis non-fatally) | `200 OK` | `503 Service Unavailable` if DB down |

- Configure your orchestrator's **liveness** probe on `/health/live` and **readiness** probe on `/health/ready`.
- Uvicorn handles `SIGTERM`/`SIGINT` cleanly; allow a termination grace period (e.g., 30s) so in-flight HTTP requests and Celery tasks finish cleanly.
- Run Celery workers with soft/hard time limits (`CELERY_TASK_SOFT_TIME_LIMIT=60`, `CELERY_TASK_TIME_LIMIT=120`) already wired in config.

---

## 6. HTTPS, Domain & DNS

1. Point your API domain (e.g., `api.example.com`) via `A`/`AAAA` or `CNAME` to the load balancer.
2. Terminate TLS 1.2+ at the edge using automated certificates (e.g., Let's Encrypt / ACM / Managed Certs).
3. Redirect HTTP (`80`) to HTTPS (`443`).
4. Ensure your proxy strips incoming untrusted `X-Forwarded-For` headers and sets the true client IP so rate limiting works accurately.
5. Configure Razorpay webhook delivery URL to `https://api.example.com/api/v1/webhooks/razorpay`.

---

## 7. Logging, Metrics & Monitoring

- **Structured JSON logs:** All logs emit single-line JSON with timestamp, level, logger, message, `request_id`, event name, and redacted metadata. Passwords, tokens, Authorization headers, cookies, API keys, and secrets are automatically redacted.
- **Ship logs to a central sink:** Forward container `stdout`/`stderr` to CloudWatch, Cloud Logging, Loki, Datadog, or ELK.
- **In-process metrics:** `app/core/metrics.py` (`metrics_collector`) tracks total requests, 4xx/5xx counts, latency totals/average, and status-class buckets. Expose or export these via OpenTelemetry / Prometheus middleware when deploying full observability dashboards.
- **Key alerts to configure:**
  - Elevated 5xx rate or p95 latency on API endpoints
  - `/health/ready` failures or Redis disconnects
  - High PostgreSQL connection utilization or replication lag
  - Growing Celery queue backlog or repeated outbox retry failures
  - `security.rate_limit_exceeded` and `auth.refresh.reuse_detected` spikes

---

## 8. Rollback Strategy

1. **Application rollback:** Re-deploy the previous immutable container image tag for `api`, `celery_worker`, and `celery_beat`.
2. **Database rollback:** Prefer forward-fix migrations in production. Only run `alembic downgrade -1` when you have verified the downgrade is non-destructive and have a fresh backup.
3. **Emergency recovery:** If data corruption occurred, pause API/worker writes, restore the latest verified PostgreSQL snapshot into a new database, validate integrity, and cut traffic over.
4. **Post-rollback check:** Confirm `GET /health/ready` returns `200`, inspect JSON logs for errors, verify Razorpay webhook deliveries resume cleanly, and check Celery Beat resumes periodic scans.
