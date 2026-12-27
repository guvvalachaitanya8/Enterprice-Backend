# ShopSphere – Authentication & RBAC Architecture (Phase 2)

## Overview

Phase 2 implements production-minded authentication and Role-Based Access Control (RBAC) inside the existing modular monolith:

- **Password Hashing:** Argon2id via `argon2-cffi` (never plaintext, never deprecated `passlib`).
- **Tokens:** Signed JWT access tokens and rotating refresh tokens via `PyJWT` (allowlisted `HS256`/`HS384`/`HS512` only).
- **Replay Protection:** Refresh-token rotation with row-level locking (`SELECT ... FOR UPDATE` on PostgreSQL) and automatic **token-family revocation** on reuse detection.
- **No Raw Refresh Tokens in DB:** Only `jti`, `token_family_id`, `user_id`, expiry, and revocation metadata are stored in PostgreSQL.
- **RBAC:** Server-enforced roles (`CUSTOMER`, `MANAGER`, `ADMIN`) backed by a database `CHECK` constraint and reusable FastAPI dependencies (`get_current_user`, `get_current_active_user`, `require_roles`).

---

## Layering & Responsibilities

```text
app/api/v1/auth.py, users.py, admin.py   HTTP routes, status codes, Swagger metadata
app/dependencies/auth.py                 HTTPBearer, get_current_user, require_roles
app/services/auth_service.py             Registration, login, rotation, reuse detection, logout
app/services/token_service.py            JWT creation, verification, claim/type checks
app/repositories/user_repository.py      Parameterized async queries for users
app/repositories/token_repository.py     Locked token lookups, revocation, family invalidation
app/core/security.py                     Argon2id hashing, dummy-hash mitigation, email normalization
app/models/user.py, refresh_token.py     SQLAlchemy 2.x ORM models (UUID PKs, TIMESTAMPTZ)
app/schemas/auth.py, user.py             Strict Pydantic v2 schemas (extra="forbid")
```

---

## Security Mechanisms

### Password Hashing (`app/core/security.py`)
- Uses `argon2.PasswordHasher()` (Argon2id).
- On login with an unknown email, runs `verify_dummy_password()` against a random pre-hashed value generated at boot to keep response timing comparable and reduce email-enumeration risk.
- Calls `needs_password_rehash()` during login so hashes seamlessly upgrade if Argon2 parameters are increased later.

### JWT Access & Refresh Tokens (`app/services/token_service.py`)
Every token includes:
- `sub` (user UUID string)
- `type` (`"access"` or `"refresh"`)
- `iat` (UTC issued-at timestamp)
- `exp` (UTC expiration timestamp)
- `jti` (unique UUID hex identifier)

Decoding enforces:
- Signing secret loaded from `JWT_SECRET_KEY` (`SecretStr`, minimum 32 chars).
- Explicit algorithm allowlist from `JWT_ALGORITHM` (default `HS256`).
- All 5 required claims (`sub`, `type`, `iat`, `exp`, `jti`).
- Strict `type` matching so a refresh token cannot be used as an access token or vice versa.

### Refresh-Token Rotation & Reuse Detection
1. On login, a new `token_family_id` (UUID) is created alongside the first refresh token record.
2. On `POST /api/v1/auth/refresh`, the token row is loaded with `SELECT ... FOR UPDATE` inside a database transaction so concurrent refresh requests serialize cleanly on PostgreSQL.
3. If the token is active and unexpired:
   - A new access + refresh token pair is issued in the **same** `token_family_id`.
   - The previous token is marked `revoked_at = now()` and `replaced_by_jti = <new_jti>`.
4. If an **already-rotated** token (`revoked_at IS NOT NULL` and `replaced_by_jti IS NOT NULL`) is presented again:
   - The entire `token_family_id` is revoked atomically (`UPDATE refresh_tokens SET revoked_at = :now WHERE token_family_id = :fid AND revoked_at IS NULL`).
   - The revocation is **committed before** returning HTTP `401`, ensuring stolen/replayed chains are immediately invalidated.

### Logout & Token Revocation
`POST /api/v1/auth/logout` validates the refresh JWT, marks its DB record `revoked_at = now()`, and behaves idempotently if already revoked.

### RBAC (`app/models/user.py` & `app/dependencies/auth.py`)
- Roles: `CUSTOMER`, `MANAGER`, `ADMIN`.
- Stored in `users.role` as `VARCHAR(32)` with `CHECK (role IN ('CUSTOMER', 'MANAGER', 'ADMIN'))` so valid values are enforced by PostgreSQL without locking `ALTER TYPE` migrations later.
- Public registration (`RegisterRequest`) uses `extra="forbid"` and hardcodes `role=UserRole.CUSTOMER` in the service layer. There is no public role-escalation endpoint.
- Protected endpoints verify the user's current record from PostgreSQL on every request, so deactivated accounts are rejected immediately (`403 Forbidden`).

---

## Environment Variables

| Variable | Default | Description |
| --- | --- | --- |
| `JWT_SECRET_KEY` | *(required at runtime)* | Random secret >= 32 chars (generate with `python -c "import secrets; print(secrets.token_urlsafe(48))"`) |
| `JWT_ALGORITHM` | `HS256` | Allowed: `HS256`, `HS384`, `HS512` |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | `15` | Access token lifetime (minutes) |
| `REFRESH_TOKEN_EXPIRE_DAYS` | `7` | Refresh token lifetime (days) |

---

## API Endpoints

| Method | Path | Auth / Roles | Purpose |
| --- | --- | --- | --- |
| `POST` | `/api/v1/auth/register` | Public | Register a new `CUSTOMER` account |
| `POST` | `/api/v1/auth/login` | Public | Authenticate and receive access + refresh tokens |
| `POST` | `/api/v1/auth/refresh` | Refresh token | Rotate refresh token & detect reuse |
| `POST` | `/api/v1/auth/logout` | Refresh token | Revoke refresh token (idempotent) |
| `GET` | `/api/v1/auth/me` | Active authenticated user | Current user profile |
| `GET` | `/api/v1/users/me` | Active authenticated user | Current user profile (users router) |
| `GET` | `/api/v1/admin/dashboard` | `ADMIN` only | Example admin-only RBAC endpoint |
| `GET` | `/api/v1/management/dashboard` | `ADMIN`, `MANAGER` | Example management RBAC endpoint |

### Example Requests & Responses

#### Register (`POST /api/v1/auth/register` → `201 Created`)

```json
{
  "full_name": "Alice Shopper",
  "email": "alice@example.com",
  "password": "StrongPassword!123"
}
```

Response:

```json
{
  "id": "b7c2d2e4-6e8d-4f63-9c1d-5b8d9d2f1a22",
  "full_name": "Alice Shopper",
  "email": "alice@example.com",
  "role": "CUSTOMER",
  "is_active": true,
  "is_verified": false,
  "created_at": "2026-12-27T05:40:00Z",
  "updated_at": "2026-12-27T05:40:00Z"
}
```

#### Login (`POST /api/v1/auth/login` → `200 OK`)

```json
{
  "email": "alice@example.com",
  "password": "StrongPassword!123"
}
```

Response:

```json
{
  "access_token": "<jwt-access-token>",
  "refresh_token": "<jwt-refresh-token>",
  "token_type": "bearer",
  "expires_in": 900
}
```

#### Refresh (`POST /api/v1/auth/refresh` → `200 OK`)

```json
{
  "refresh_token": "<jwt-refresh-token>"
}
```

#### Logout (`POST /api/v1/auth/logout` → `200 OK`)

```json
{
  "refresh_token": "<jwt-refresh-token>"
}
```

Response:

```json
{
  "message": "Successfully logged out."
}
```

#### Protected Request (`GET /api/v1/auth/me` → `200 OK`)

```http
Authorization: Bearer <jwt-access-token>
```

---

## Migrations & Testing

Apply the Phase 2 migration to your configured PostgreSQL database:

```powershell
alembic upgrade head
```

Run the test suite (uses an isolated in-memory SQLite database and ephemeral JWT secrets, never touching PostgreSQL):

```powershell
pytest
```
