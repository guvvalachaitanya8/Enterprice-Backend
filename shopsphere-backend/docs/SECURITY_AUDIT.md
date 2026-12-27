# ShopSphere Security Audit (Phase 10)

This document records the Phase 10 security audit of the ShopSphere backend modular monolith across all implemented modules, the concrete fixes applied, verified existing controls, and remaining risks or follow-up checks.

> **Honesty note:** No backend can be guaranteed "100% secure." This audit documents actual findings from inspecting the repository, fixes verified in code/tests, and remaining operational steps that require live PostgreSQL, Redis, Docker, and cloud infrastructure verification.

---

## Audit Scope

All modules implemented in Phases 1–9 were reviewed:

1. Authentication (`app/api/auth.py`, `app/services/auth_service.py`, `app/core/security.py`, `app/core/tokens.py`)
2. Authorization & RBAC (`app/dependencies/auth.py`, `app/models/user.py`)
3. User management (`app/api/users.py`, `app/services/user_service.py`, `app/repositories/user_repository.py`)
4. Products & categories (`app/api/products.py`, `app/api/categories.py`, `app/models/product_image.py`, `app/repositories/product_repository.py`)
5. Inventory & reservations (`app/api/inventory.py`, `app/services/inventory_service.py`, `app/repositories/inventory_repository.py`)
6. Shopping cart (`app/api/cart.py`, `app/services/cart_service.py`)
7. Checkout (`app/api/checkout.py`, `app/services/checkout_service.py`)
8. Orders (`app/api/orders.py`, `app/services/order_service.py`)
9. Payments (`app/api/payments.py`, `app/services/payment_service.py`, `app/services/razorpay_service.py`)
10. Razorpay webhooks (`app/api/webhooks.py`, `app/services/webhook_service.py`)
11. Refunds (`app/services/payment_service.py`, `app/services/webhook_service.py`)
12. Redis (`app/core/redis.py`, `app/core/cache.py`, `app/core/rate_limit.py`)
13. Celery & Beat (`app/workers/celery_app.py`, `app/workers/tasks.py`, `app/services/outbox_service.py`)
14. Analytics (`app/api/analytics.py`, `app/services/analytics_service.py`, `app/repositories/analytics_repository.py`)
15. Product reviews (`app/api/reviews.py`, `app/services/review_service.py`, `app/repositories/review_repository.py`)
16. Configuration & environment (`app/core/config.py`, `.env.example`, `app/main.py`, `app/api/health.py`)
17. Containers & CI (`Dockerfile`, `Dockerfile.worker`, `docker-compose.yml`, `.dockerignore`, `.github/workflows/ci.yml`)

---

## Findings & Fixes Implemented

### 1. Celery Worker Container Ran as `root`
- **Vulnerability:** Missing non-root user and single-stage build in worker image.
- **Severity:** High
- **Affected module:** `Dockerfile.worker`
- **Root cause:** The initial Phase 8 worker Dockerfile did not define a non-root user or dedicated writable schedule directory for Celery Beat.
- **Fix implemented:** Upgraded `Dockerfile.worker` to a multi-stage `python:3.12-slim` build, created non-root user/group `shopsphere` (UID/GID `10001`), created writable `/var/lib/shopsphere` owned by `shopsphere` for Celery Beat schedule state, and added `no-new-privileges:true` in `docker-compose.yml`. Added the same non-root multi-stage hardening to `Dockerfile`.
- **Test used:** Manual inspection of `Dockerfile`, `Dockerfile.worker`, and `docker-compose.yml` (Docker build execution pending in CI / Windows 11 Docker Desktop).

### 2. Missing Fail-Fast Production Configuration Validation
- **Vulnerability:** Application could start in `APP_ENV=production` with `DEBUG=true`, missing `DATABASE_URL`/`JWT_SECRET_KEY`/`REDIS_URL`/`CELERY_*`, `CHANGE_ME` placeholders, wildcard CORS (`*`), or non-HTTPS `RAZORPAY_BASE_URL`.
- **Severity:** High
- **Affected module:** `app/core/config.py`
- **Root cause:** Individual field validators checked formats when provided, but no cross-field validator enforced production invariants.
- **Fix implemented:** Added `validate_production_safety()` (`@model_validator(mode="after")`) rejecting unsafe production configurations at startup. Added `docs_enabled` property disabling Swagger/ReDoc automatically in production unless explicitly opted in via `ENABLE_API_DOCS=true`.
- **Test used:** `tests/test_security_and_readiness.py` (`test_production_config_rejects_unsafe_defaults`, `test_production_config_accepts_valid_values`, `test_docs_disabled_by_default_in_production`).

### 3. Missing Baseline API Security Controls & Sanitized Error Handling
- **Vulnerability:** No CORS allowlist enforcement, no HTTP security headers, no request payload size cap, no rate limiting on auth/webhook/public endpoints, no correlation `X-Request-ID`, no structured JSON log redaction, and no sanitized global exception handler.
- **Severity:** High / Medium
- **Affected module:** `app/main.py`, new `app/core/middleware.py`, `app/core/rate_limit.py`, `app/core/logging.py`, `app/core/metrics.py`
- **Root cause:** Earlier phases focused on domain logic and deferred edge hardening to Phase 10.
- **Fix implemented:**
  - `CORSMiddleware` wired only with explicit `CORS_ALLOWED_ORIGINS` allowlist (no wildcard in production).
  - `SecurityHeadersMiddleware` adds `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy`, `Permissions-Policy`, production `Strict-Transport-Security`, and `Cache-Control: no-store` / `Pragma: no-cache` on `/api/v1/auth` and `/api/v1/payments`.
  - `RequestSizeLimitMiddleware` rejects oversized `Content-Length` or streamed request bodies with `413` (default cap: `1 MiB`).
  - `RateLimitMiddleware` enforces fixed-window limits on auth POSTs (`AUTH_RATE_LIMIT_PER_MINUTE`), Razorpay webhook POSTs (`max(public * 3, 60)`), and public product/category GETs (`PUBLIC_RATE_LIMIT_PER_MINUTE`), returning `429` with `Retry-After`.
  - `RequestContextMiddleware` validates/sanitizes `X-Request-ID`, records request metrics, and emits structured JSON access logs with secret/token/email redaction.
  - Global unhandled `Exception` handler returns a sanitized `500` JSON body with `request_id` (no stack trace or internal details leaked).
- **Test used:** `tests/test_security_and_readiness.py` (security headers, `X-Request-ID` sanitization, `no-store`, `413` payload cap, `429` auth rate limiting, sanitized `500` handler, JSON log redaction, metrics collector).

### 4. Unvalidated Gateway Resource IDs in Razorpay URL Interpolation
- **Vulnerability:** `gateway_payment_id` and `gateway_refund_id` were interpolated directly into outbound Razorpay request paths without strict character/length validation.
- **Severity:** Medium
- **Affected module:** `app/services/razorpay_service.py`
- **Root cause:** Missing allowlist check before building URL paths (`/payments/{id}`, `/refunds/{id}`, `/payments/{id}/refund`).
- **Fix implemented:** Added `_validate_gateway_id()` enforcing `^[A-Za-z0-9_-]{1,64}$` before constructing Razorpay API paths in `fetch_payment`, `fetch_refund`, and `create_refund`.
- **Test used:** `tests/test_security_and_readiness.py` (`test_razorpay_rejects_malicious_gateway_ids`).

### 5. Boolean Values Accepted as Integer Webhook Amounts
- **Vulnerability:** Python `bool` is a subclass of `int`, so `isinstance(gw_amount, int)` accepted `True`/`False` as `1`/`0` paise in webhook payload validation.
- **Severity:** Low / Medium
- **Affected module:** `app/services/webhook_service.py`
- **Root cause:** Type guard checked `isinstance(gw_amount, int)` without excluding `bool`.
- **Fix implemented:** Added `not isinstance(gw_amount, bool)` to payment and refund webhook amount checks.
- **Test used:** `tests/test_security_and_readiness.py` (`test_webhook_rejects_boolean_amount`).

### 6. Unescaped SQL `ILIKE` Wildcards in Review Search
- **Vulnerability:** User-supplied `%`, `_`, or `\` characters in product review search terms acted as wildcard characters in `ILIKE` queries.
- **Severity:** Low
- **Affected module:** `app/repositories/review_repository.py`
- **Root cause:** Search term was wrapped in `%...%` without escaping `LIKE` metacharacters or specifying `escape="\\"`.
- **Fix implemented:** Escaped `\`, `%`, and `_` in the search query and passed `escape="\\"` to `.ilike(...)`.
- **Test used:** `tests/test_security_and_readiness.py` (`test_review_search_escapes_like_wildcards`).

### 7. Missing Structured Security Event Logging in Auth Workflows
- **Vulnerability:** Registration, login success/failure, refresh token reuse detection, and logout did not emit structured security audit events.
- **Severity:** Low / Medium
- **Affected module:** `app/services/auth_service.py`
- **Root cause:** Only exception/warning paths were logged in minimal form.
- **Fix implemented:** Added structured event logs (`auth.register.succeeded`, `auth.login.succeeded`, `auth.login.failed`, `auth.refresh.reuse_detected`, `auth.logout.succeeded`) containing non-sensitive metadata only (no passwords, password hashes, JWTs, refresh tokens, or email addresses).
- **Test used:** Static review + `tests/test_auth.py` regression suite + `test_json_log_formatter_redacts_secrets`.

### 8. Missing Explicit `/health/live` Liveness Probe
- **Vulnerability:** Orchestrators and load balancers commonly separate `/health/live` from `/health/ready`; only `/health` and `/health/ready` existed.
- **Severity:** Low
- **Affected module:** `app/api/health.py`
- **Root cause:** Phase 1 exposed `/health` as the liveness route.
- **Fix implemented:** Bound `GET /health/live` to the same DB-free liveness handler alongside `GET /health`, and updated `Dockerfile` and `docker-compose.yml` health checks to probe `/health/live`.
- **Test used:** `tests/test_security_and_readiness.py` (`test_health_live_endpoint`).

---

## Verified Existing Controls (No Change Needed)

- **Password hashing:** Argon2id via `argon2-cffi`, plus dummy hash verification on unknown users to reduce timing side channels.
- **JWT validation:** `PyJWT` with explicit symmetric algorithm allowlist (`HS256`/`HS384`/`HS512`), minimum 32-char secret enforcement, expiration validation, and refresh token rotation with `SELECT ... FOR UPDATE` and family-wide replay revocation.
- **Mass assignment & validation:** Pydantic v2 schemas with `extra="forbid"` on auth and review inputs; server-side role assignment (customers cannot self-assign `ADMIN`/`MANAGER`).
- **SQL injection:** SQLAlchemy 2.x parameterized queries throughout repositories (no raw string concatenation of user inputs).
- **URL validation:** `ProductImage` model validates image URL schemes.
- **Payment & webhook integrity:** Server-side `Decimal` paise conversion, constant-time HMAC-SHA256 verification (`hmac.compare_digest`) over raw request bytes, durable webhook deduplication and retries, and strict order/payment state machines.
- **Concurrency:** `SELECT ... FOR UPDATE` and `SKIP LOCKED` used for inventory reservations, checkout, reservation expiry cleanup, and transactional outbox polling.
- **Serialization & templates:** Redis cache and Celery use JSON-only serialization (no `pickle`). Email notifications apply `html.escape`.
- **Analytics & reviews privacy:** Admin analytics responses expose aggregate metrics without passwords, hashes, tokens, or raw customer email lists.
- **Secrets hygiene:** `.env.example` contains placeholders only; `.dockerignore` excludes `.env`, `.git`, tests, and local caches.

---

## Remaining Risks & Operational Follow-Ups

| Risk / Item | Severity | Mitigation / Next Step |
| --- | --- | --- |
| In-memory rate-limit fallback is per-process when Redis is down | Medium | Monitor Redis health via `/health/ready`; in multi-instance production deployments, keep Redis highly available and optionally enforce gateway/WAF rate limiting. |
| `httpx.AsyncClient` created per Razorpay request | Low | Acceptable at moderate volume; consider a shared client lifecycle pool if payment QPS grows significantly. |
| No MFA or persistent account lockout counter yet | Medium | Rate limiting protects auth POSTs per IP; consider adding account-level lockout and MFA before handling high-value admin operations publicly. |
| `X-Forwarded-For` trust assumption | Medium | Configure reverse proxy/load balancer to strip/overwrite client-supplied `X-Forwarded-For` and restrict direct origin access. |
| Content Security Policy (CSP) header | Low | API returns JSON only (docs disabled in production). Add strict CSP at the reverse proxy or frontend layer when a web UI is added. |
| Live PostgreSQL, Redis, Docker, and SMTP verification pending | Info | This Linux container lacks Docker, PostgreSQL, Redis, and SMTP. Execute the full verification commands in GitHub Actions CI and on Windows 11 before production rollout. |
| Dependency CVE scanning | Medium | Add `pip-audit` / Dependabot / container image scanning (e.g., Trivy) in CI for ongoing vulnerability tracking. |
