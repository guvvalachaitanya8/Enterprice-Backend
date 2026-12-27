# ShopSphere Environment Variables Reference

All configuration is loaded via Pydantic Settings (`app/core/config.py`) from environment variables and (for local development) `shopsphere-backend/.env`. Copy `.env.example` to `.env` for local runs. Never commit real secrets.

---

## Application & Logging

| Variable | Type | Default | Required in Prod | Notes |
| --- | --- | --- | --- | --- |
| `APP_NAME` | `str` | `ShopSphere API` | No | Service name shown in metadata and logs |
| `APP_VERSION` | `str` | `0.1.0` | No | Application version string |
| `APP_ENV` | `development` \| `staging` \| `production` \| `testing` | `development` | Yes (`production`) | Enables fail-fast production safety checks |
| `DEBUG` | `bool` | `false` | Must be `false` | Rejected in `production` if `true` |
| `LOG_LEVEL` | `DEBUG` \| `INFO` \| `WARNING` \| `ERROR` \| `CRITICAL` | `INFO` | No | JSON log level |
| `API_V1_PREFIX` | `str` | `/api/v1` | No | Must start with `/` |
| `ENABLE_API_DOCS` | `bool \| None` | `None` | No | Defaults to `false` in `production`, `true` otherwise |

## Security, CORS, Request Limits & Rate Limiting

| Variable | Type | Default | Required in Prod | Notes |
| --- | --- | --- | --- | --- |
| `CORS_ALLOWED_ORIGINS` | comma-separated `str` | `""` | Recommended | Exact allowed origins; `*` is rejected in `production` |
| `MAX_REQUEST_BODY_BYTES` | `int` | `1048576` (1 MiB) | No | Allowed range: `1024`–`10485760` |
| `RATE_LIMIT_ENABLED` | `bool` | `true` | Recommended (`true`) | Fixed-window limiter using Redis with bounded memory fallback |
| `AUTH_RATE_LIMIT_PER_MINUTE` | `int` | `20` | No | Per-IP limit for auth POST routes (`1`–`1000`) |
| `PUBLIC_RATE_LIMIT_PER_MINUTE` | `int` | `120` | No | Per-IP limit for public product/category GET routes (`1`–`10000`) |
| `HSTS_MAX_AGE_SECONDS` | `int` | `31536000` | No | Applied in `production` responses (`>= 300`) |

## Database (PostgreSQL / SQLAlchemy Async + Psycopg 3)

| Variable | Type | Default | Required in Prod | Notes |
| --- | --- | --- | --- | --- |
| `DATABASE_URL` | `str` | `None` | Yes | Must use `postgresql+psycopg://` or `postgresql+psycopg_async://`; must not contain `CHANGE_ME` |
| `DB_POOL_SIZE` | `int` | `5` | No | SQLAlchemy pool size per process (`>= 1`) |
| `DB_MAX_OVERFLOW` | `int` | `10` | No | Burst connections beyond pool size (`>= 0`) |
| `DB_POOL_TIMEOUT` | `int` | `30` | No | Seconds to wait for a pooled connection |
| `DB_POOL_RECYCLE` | `int` | `1800` | No | Recycle idle/long-lived connections (`>= 60`s) |
| `DB_ECHO` | `bool` | `false` | No (`false`) | Keep `false` in production to avoid verbose SQL logs |

## Authentication & JWT

| Variable | Type | Default | Required in Prod | Notes |
| --- | --- | --- | --- | --- |
| `JWT_SECRET_KEY` | `SecretStr` | `None` | Yes | Minimum 32 chars; must not contain `CHANGE_ME` |
| `JWT_ALGORITHM` | `str` | `HS256` | No | Allowed: `HS256`, `HS384`, `HS512` |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | `int` | `15` | No | Range: `1`–`1440` |
| `REFRESH_TOKEN_EXPIRE_DAYS` | `int` | `7` | No | Range: `1`–`90` |

## Inventory & Reservations

| Variable | Type | Default | Required in Prod | Notes |
| --- | --- | --- | --- | --- |
| `RESERVATION_TTL_MINUTES` | `int` | `15` | No | Range: `1`–`1440` |

## Razorpay Payments

| Variable | Type | Default | Required in Prod | Notes |
| --- | --- | --- | --- | --- |
| `RAZORPAY_KEY_ID` | `str` | `None` | When payments enabled | Must not contain `CHANGE_ME` |
| `RAZORPAY_KEY_SECRET` | `SecretStr` | `None` | When payments enabled | Secret; must not contain `CHANGE_ME` |
| `RAZORPAY_WEBHOOK_SECRET` | `SecretStr` | `None` | When webhooks enabled | HMAC-SHA256 webhook verification secret |
| `RAZORPAY_BASE_URL` | `str` | `https://api.razorpay.com/v1` | Yes | Must use `https://` in `production` |
| `RAZORPAY_TIMEOUT_SECONDS` | `float` | `15.0` | No | Outbound HTTP timeout (`0`–`60`s) |

## Redis & Caching

| Variable | Type | Default | Required in Prod | Notes |
| --- | --- | --- | --- | --- |
| `REDIS_URL` | `str` | `None` | Yes | Must start with `redis://` or `rediss://` |
| `REDIS_CACHE_TTL` | `int` | `300` | No | General cache TTL in seconds (`1`–`86400`) |
| `ANALYTICS_CACHE_TTL` | `int` | `60` | No | Admin analytics cache TTL (`1`–`3600`) |
| `REDIS_SOCKET_TIMEOUT_SECONDS` | `float` | `2.0` | No | Fail-fast socket timeout (`0`–`30`s) |

## Celery & Background Processing

| Variable | Type | Default | Required in Prod | Notes |
| --- | --- | --- | --- | --- |
| `CELERY_BROKER_URL` | `str` | `None` | Yes | Must start with `redis://` or `rediss://` |
| `CELERY_RESULT_BACKEND` | `str` | `None` | Yes | Must start with `redis://` or `rediss://` |
| `CELERY_TASK_SOFT_TIME_LIMIT` | `int` | `60` | No | Soft timeout in seconds (`5`–`3600`) |
| `CELERY_TASK_TIME_LIMIT` | `int` | `120` | No | Hard kill timeout in seconds (`10`–`7200`) |

## SMTP Notifications

| Variable | Type | Default | Required in Prod | Notes |
| --- | --- | --- | --- | --- |
| `SMTP_HOST` | `str` | `None` | When email enabled | SMTP server hostname |
| `SMTP_PORT` | `int` | `587` | No | SMTP port (`1`–`65535`) |
| `SMTP_USERNAME` | `str` | `None` | Optional | SMTP auth username |
| `SMTP_PASSWORD` | `SecretStr` | `None` | Optional | Must not contain `CHANGE_ME` |
| `SMTP_FROM_EMAIL` | `str` | `no-reply@shopsphere.local` | Recommended | Sender address |
| `SMTP_USE_TLS` | `bool` | `true` | Recommended (`true`) | Enables STARTTLS |
| `SMTP_TIMEOUT_SECONDS` | `float` | `10.0` | No | Socket timeout (`0`–`60`s) |
| `LOW_STOCK_ALERT_EMAIL` | `str` | `None` | Optional | Recipient for low-stock alert emails |

## Outbox & Celery Beat Intervals

| Variable | Type | Default | Required in Prod | Notes |
| --- | --- | --- | --- | --- |
| `OUTBOX_BATCH_SIZE` | `int` | `50` | No | Outbox rows claimed per poll (`1`–`500`) |
| `OUTBOX_MAX_ATTEMPTS` | `int` | `5` | No | Max delivery retries (`1`–`20`) |
| `OUTBOX_POLL_INTERVAL_SECONDS` | `int` | `15` | No | Range: `5`–`3600` |
| `RESERVATION_CLEANUP_INTERVAL_SECONDS` | `int` | `60` | No | Range: `10`–`3600` |
| `LOW_STOCK_SCAN_INTERVAL_SECONDS` | `int` | `300` | No | Range: `30`–`86400` |
| `PAYMENT_RECONCILE_INTERVAL_SECONDS` | `int` | `300` | No | Range: `30`–`86400` |

## Docker Compose Only (Optional Overrides)

| Variable | Default | Notes |
| --- | --- | --- |
| `POSTGRES_DB` | `shopsphere_db` | Used only with `--profile full` |
| `POSTGRES_USER` | `shopsphere_user` | Used only with `--profile full` |
| `POSTGRES_PASSWORD` | *(required in `full`)* | Must be set in `.env` when using `--profile full` |
| `REDIS_PASSWORD` | `""` | Enables `--requirepass` on the `redis` container; if set, also update `DOCKER_REDIS_URL` / `DOCKER_CELERY_*` with `:password@redis:6379/...` |
| `DOCKER_DATABASE_URL` | falls back to `DATABASE_URL` | Override DB URL inside containers (e.g., `host.docker.internal` for Windows PG or `postgres:5432` for `--profile full`) |
| `DOCKER_REDIS_URL` | `redis://redis:6379/0` | Override container Redis cache URL |
| `DOCKER_CELERY_BROKER_URL` | `redis://redis:6379/1` | Override container Celery broker URL |
| `DOCKER_CELERY_RESULT_BACKEND` | `redis://redis:6379/2` | Override container Celery result backend URL |
