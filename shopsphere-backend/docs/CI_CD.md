# ShopSphere CI/CD Guide

ShopSphere uses GitHub Actions (`.github/workflows/ci.yml`) to validate code quality, migrations, automated tests, coverage, Compose syntax, and Docker image builds on every pull request and push to `main`.

---

## Workflow Structure

### Job 1: `quality-and-tests`
Runs on `ubuntu-latest` with ephemeral service containers:
- **PostgreSQL 16 Alpine** (`shopsphere_test`) with `pg_isready` health check
- **Redis 7 Alpine** with `redis-cli ping` health check

Steps:
1. Checkout repository and set up Python `3.12` with pip caching.
2. Install package and dev dependencies (`pip install -e ".[dev]"`).
3. Generate an ephemeral `JWT_SECRET_KEY` (never hardcoded).
4. Run **Ruff lint** (`ruff check .`).
5. Run **Ruff format check** (`ruff format --check .`).
6. Verify **Alembic migrations** against live PostgreSQL:
   - `alembic upgrade head`
   - `alembic current`
   - `alembic downgrade -1`
   - `alembic upgrade head`
7. Run **Pytest with coverage** (`pytest --cov=app --cov-report=term-missing --cov-report=xml:coverage.xml --cov-fail-under=70`).
8. Upload `coverage.xml` artifact (retained 14 days).

### Job 2: `docker-build-check`
Depends on `quality-and-tests` passing. **Does not deploy automatically.**
1. Validates Compose configuration syntax (`docker compose config -q` and `--profile full config -q`) using `.env.example` copied temporarily and deleted immediately.
2. Builds `shopsphere-api:ci` from `Dockerfile`.
3. Builds `shopsphere-worker:ci` from `Dockerfile.worker`.

---

## Secrets & Permissions

- Workflow permissions are restricted to `contents: read` (least privilege).
- Optional repository secret: `CI_POSTGRES_PASSWORD` (falls back to an ephemeral non-production CI-only password for the disposable test container).
- Never store production secrets (`JWT_SECRET_KEY`, `DATABASE_URL`, Razorpay live keys, SMTP credentials) in `.github/workflows/ci.yml`. When adding a future CD job, use GitHub **Environments** with required reviewers and environment-scoped secrets.

---

## Concurrency & Branch Protection

- Concurrent runs on the same branch/PR are canceled automatically (`cancel-in-progress: true`).
- Recommended GitHub branch protection rules on `main`:
  - Require pull requests before merging
  - Require status checks to pass: `Lint, Format, Migrations & Tests` and `Build Docker Images (No Deploy)`
  - Dismiss stale reviews when new commits are pushed

---

## Running the Same Checks Locally (Windows 11 PowerShell)

```powershell
ruff check .
ruff format --check .
pytest --cov=app --cov-report=term-missing
alembic upgrade head
docker compose config -q
```
