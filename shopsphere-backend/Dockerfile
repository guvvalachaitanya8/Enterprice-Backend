# syntax=docker/dockerfile:1

# ---- Stage 1: Build dependencies into wheels ----
FROM python:3.12-slim AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /build

COPY pyproject.toml README.md ./
COPY app ./app

RUN pip install --no-cache-dir --upgrade pip \
    && pip wheel --no-cache-dir --wheel-dir /wheels .

# ---- Stage 2: Minimal non-root runtime image ----
FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/home/shopsphere/.local/bin:$PATH"

RUN groupadd --gid 10001 shopsphere \
    && useradd --uid 10001 --gid 10001 --create-home --shell /usr/sbin/nologin shopsphere

WORKDIR /app

COPY --from=builder /wheels /wheels
RUN pip install --no-cache-dir --no-index --find-links=/wheels shopsphere-backend \
    && rm -rf /wheels

# Copy runtime application files only (never copy .env or test fixtures).
COPY --chown=shopsphere:shopsphere alembic.ini ./
COPY --chown=shopsphere:shopsphere migrations ./migrations
COPY --chown=shopsphere:shopsphere app ./app

USER shopsphere

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health/live', timeout=3)" || exit 1

# Note: Run Alembic migrations via the separate 'migrate' job/service, NOT per API worker.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
