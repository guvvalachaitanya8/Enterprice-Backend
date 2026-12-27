"""Application configuration powered by Pydantic Settings."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Resolve .env relative to the project root (shopsphere-backend/) so commands
# work consistently regardless of the caller's working directory.
BASE_DIR = Path(__file__).resolve().parents[2]
ENV_FILE_PATH = BASE_DIR / ".env"

SUPPORTED_DB_SCHEMES = (
    "postgresql+psycopg://",
    "postgresql+psycopg_async://",
)

SUPPORTED_JWT_ALGORITHMS = ("HS256", "HS384", "HS512")


class Settings(BaseSettings):
    """Strongly typed application settings loaded from environment / .env."""

    model_config = SettingsConfigDict(
        env_file=ENV_FILE_PATH,
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # Application metadata
    app_name: str = Field(default="ShopSphere API", alias="APP_NAME")
    app_version: str = Field(default="0.1.0", alias="APP_VERSION")
    app_env: Literal["development", "staging", "production", "testing"] = Field(
        default="development",
        alias="APP_ENV",
    )
    debug: bool = Field(default=False, alias="DEBUG")
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = Field(
        default="INFO",
        alias="LOG_LEVEL",
    )
    api_v1_prefix: str = Field(default="/api/v1", alias="API_V1_PREFIX")
    enable_api_docs: bool | None = Field(default=None, alias="ENABLE_API_DOCS")

    # Security, CORS, request size & rate limiting
    cors_allowed_origins: str = Field(default="", alias="CORS_ALLOWED_ORIGINS")
    max_request_body_bytes: int = Field(
        default=1_048_576,
        ge=1024,
        le=10_485_760,
        alias="MAX_REQUEST_BODY_BYTES",
    )
    rate_limit_enabled: bool = Field(default=True, alias="RATE_LIMIT_ENABLED")
    auth_rate_limit_per_minute: int = Field(
        default=20,
        ge=1,
        le=1000,
        alias="AUTH_RATE_LIMIT_PER_MINUTE",
    )
    public_rate_limit_per_minute: int = Field(
        default=120,
        ge=1,
        le=10000,
        alias="PUBLIC_RATE_LIMIT_PER_MINUTE",
    )
    hsts_max_age_seconds: int = Field(
        default=31_536_000,
        ge=300,
        alias="HSTS_MAX_AGE_SECONDS",
    )

    # Database configuration (never hardcode credentials)
    database_url: str | None = Field(default=None, alias="DATABASE_URL")

    # SQLAlchemy connection pool tuning
    db_pool_size: int = Field(default=5, ge=1, alias="DB_POOL_SIZE")
    db_max_overflow: int = Field(default=10, ge=0, alias="DB_MAX_OVERFLOW")
    db_pool_timeout: int = Field(default=30, ge=1, alias="DB_POOL_TIMEOUT")
    db_pool_recycle: int = Field(default=1800, ge=60, alias="DB_POOL_RECYCLE")
    db_echo: bool = Field(default=False, alias="DB_ECHO")

    # JWT authentication settings (never hardcode production secrets)
    jwt_secret_key: SecretStr | None = Field(default=None, alias="JWT_SECRET_KEY")
    jwt_algorithm: str = Field(default="HS256", alias="JWT_ALGORITHM")
    access_token_expire_minutes: int = Field(
        default=15,
        ge=1,
        le=1440,
        alias="ACCESS_TOKEN_EXPIRE_MINUTES",
    )
    refresh_token_expire_days: int = Field(
        default=7,
        ge=1,
        le=90,
        alias="REFRESH_TOKEN_EXPIRE_DAYS",
    )

    # Inventory reservation settings
    reservation_ttl_minutes: int = Field(
        default=15,
        ge=1,
        le=1440,
        alias="RESERVATION_TTL_MINUTES",
    )

    # Razorpay payment gateway settings (never hardcode real secrets)
    razorpay_key_id: str | None = Field(default=None, alias="RAZORPAY_KEY_ID")
    razorpay_key_secret: SecretStr | None = Field(
        default=None,
        alias="RAZORPAY_KEY_SECRET",
    )
    razorpay_webhook_secret: SecretStr | None = Field(
        default=None,
        alias="RAZORPAY_WEBHOOK_SECRET",
    )
    razorpay_base_url: str = Field(
        default="https://api.razorpay.com/v1",
        alias="RAZORPAY_BASE_URL",
    )
    razorpay_timeout_seconds: float = Field(
        default=15.0,
        gt=0,
        le=60,
        alias="RAZORPAY_TIMEOUT_SECONDS",
    )

    # Redis & caching configuration (never hardcode credentials)
    redis_url: str | None = Field(default=None, alias="REDIS_URL")
    redis_cache_ttl: int = Field(default=300, ge=1, le=86400, alias="REDIS_CACHE_TTL")
    analytics_cache_ttl: int = Field(
        default=60,
        ge=1,
        le=3600,
        alias="ANALYTICS_CACHE_TTL",
    )
    redis_socket_timeout_seconds: float = Field(
        default=2.0,
        gt=0,
        le=30,
        alias="REDIS_SOCKET_TIMEOUT_SECONDS",
    )

    # Celery broker & result backend (never hardcode credentials)
    celery_broker_url: str | None = Field(default=None, alias="CELERY_BROKER_URL")
    celery_result_backend: str | None = Field(
        default=None,
        alias="CELERY_RESULT_BACKEND",
    )
    celery_task_soft_time_limit: int = Field(
        default=60,
        ge=5,
        le=3600,
        alias="CELERY_TASK_SOFT_TIME_LIMIT",
    )
    celery_task_time_limit: int = Field(
        default=120,
        ge=10,
        le=7200,
        alias="CELERY_TASK_TIME_LIMIT",
    )

    # SMTP notification settings (env vars only, never hardcode credentials)
    smtp_host: str | None = Field(default=None, alias="SMTP_HOST")
    smtp_port: int = Field(default=587, ge=1, le=65535, alias="SMTP_PORT")
    smtp_username: str | None = Field(default=None, alias="SMTP_USERNAME")
    smtp_password: SecretStr | None = Field(default=None, alias="SMTP_PASSWORD")
    smtp_from_email: str = Field(
        default="no-reply@shopsphere.local",
        alias="SMTP_FROM_EMAIL",
    )
    smtp_use_tls: bool = Field(default=True, alias="SMTP_USE_TLS")
    smtp_timeout_seconds: float = Field(
        default=10.0,
        gt=0,
        le=60,
        alias="SMTP_TIMEOUT_SECONDS",
    )
    low_stock_alert_email: str | None = Field(
        default=None,
        alias="LOW_STOCK_ALERT_EMAIL",
    )

    # Outbox & scheduled background processing intervals
    outbox_batch_size: int = Field(default=50, ge=1, le=500, alias="OUTBOX_BATCH_SIZE")
    outbox_max_attempts: int = Field(
        default=5,
        ge=1,
        le=20,
        alias="OUTBOX_MAX_ATTEMPTS",
    )
    outbox_poll_interval_seconds: int = Field(
        default=15,
        ge=5,
        le=3600,
        alias="OUTBOX_POLL_INTERVAL_SECONDS",
    )
    reservation_cleanup_interval_seconds: int = Field(
        default=60,
        ge=10,
        le=3600,
        alias="RESERVATION_CLEANUP_INTERVAL_SECONDS",
    )
    low_stock_scan_interval_seconds: int = Field(
        default=300,
        ge=30,
        le=86400,
        alias="LOW_STOCK_SCAN_INTERVAL_SECONDS",
    )
    payment_reconcile_interval_seconds: int = Field(
        default=300,
        ge=30,
        le=86400,
        alias="PAYMENT_RECONCILE_INTERVAL_SECONDS",
    )

    @field_validator("api_v1_prefix")
    @classmethod
    def validate_api_prefix(cls, value: str) -> str:
        """Ensure API prefixes start with '/' and have no trailing slash."""
        cleaned = value.strip()
        if not cleaned.startswith("/"):
            raise ValueError("API_V1_PREFIX must start with '/'.")
        return cleaned.rstrip("/") or "/"

    @field_validator("database_url")
    @classmethod
    def validate_database_url(cls, value: str | None) -> str | None:
        """Normalize empty strings to None and enforce async Psycopg 3 scheme."""
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        if not cleaned.startswith(SUPPORTED_DB_SCHEMES):
            supported = ", ".join(SUPPORTED_DB_SCHEMES)
            raise ValueError(
                f"DATABASE_URL must use an async Psycopg 3 scheme ({supported})."
            )
        return cleaned

    @field_validator("redis_url", "celery_broker_url", "celery_result_backend")
    @classmethod
    def validate_redis_scheme_url(cls, value: str | None) -> str | None:
        """Normalize blank values to None and allow only redis:// or rediss://."""
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        if not cleaned.startswith(("redis://", "rediss://")):
            raise ValueError("Redis/Celery URL must start with redis:// or rediss://.")
        return cleaned

    @field_validator("jwt_secret_key")
    @classmethod
    def validate_jwt_secret_key(cls, value: SecretStr | None) -> SecretStr | None:
        """Normalize blank values to None and enforce minimum key length."""
        if value is None:
            return None
        raw = value.get_secret_value().strip()
        if not raw:
            return None
        if len(raw) < 32:
            raise ValueError("JWT_SECRET_KEY must be at least 32 characters long.")
        return SecretStr(raw)

    @field_validator("jwt_algorithm")
    @classmethod
    def validate_jwt_algorithm(cls, value: str) -> str:
        """Allow only vetted HMAC signing algorithms to prevent alg confusion."""
        normalized = value.strip().upper()
        if normalized not in SUPPORTED_JWT_ALGORITHMS:
            supported = ", ".join(SUPPORTED_JWT_ALGORITHMS)
            raise ValueError(f"JWT_ALGORITHM must be one of: {supported}.")
        return normalized

    @field_validator(
        "razorpay_key_id",
        "smtp_host",
        "smtp_username",
        "low_stock_alert_email",
    )
    @classmethod
    def normalize_optional_str(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @field_validator(
        "razorpay_key_secret",
        "razorpay_webhook_secret",
        "smtp_password",
    )
    @classmethod
    def normalize_secret_str(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None:
            return None
        raw = value.get_secret_value().strip()
        return SecretStr(raw) if raw else None

    @field_validator("log_level", mode="before")
    @classmethod
    def normalize_log_level(cls, value: str) -> str:
        return value.strip().upper() if isinstance(value, str) else value

    @field_validator("razorpay_base_url")
    @classmethod
    def validate_razorpay_base_url(cls, value: str) -> str:
        cleaned = value.strip().rstrip("/")
        if not cleaned.startswith(("https://", "http://")):
            raise ValueError("RAZORPAY_BASE_URL must start with https:// or http://.")
        return cleaned

    @model_validator(mode="after")
    def validate_production_safety(self) -> "Settings":
        """Fail fast when required production settings are missing or unsafe."""
        if self.app_env != "production":
            return self

        errors: list[str] = []
        if self.debug:
            errors.append("DEBUG must be false when APP_ENV=production.")
        if not self.database_url:
            errors.append("DATABASE_URL is required in production.")
        elif "CHANGE_ME" in self.database_url:
            errors.append("DATABASE_URL must not contain placeholder values.")
        if self.jwt_secret_key is None:
            errors.append("JWT_SECRET_KEY is required in production.")
        elif "CHANGE_ME" in self.jwt_secret_key.get_secret_value():
            errors.append("JWT_SECRET_KEY must not contain placeholder values.")
        if not self.redis_url:
            errors.append("REDIS_URL is required in production.")
        if not self.celery_broker_url:
            errors.append("CELERY_BROKER_URL is required in production.")
        if not self.celery_result_backend:
            errors.append("CELERY_RESULT_BACKEND is required in production.")
        if not self.razorpay_base_url.startswith("https://"):
            errors.append("RAZORPAY_BASE_URL must use https:// in production.")
        for label, secret in (
            ("RAZORPAY_KEY_SECRET", self.razorpay_key_secret),
            ("RAZORPAY_WEBHOOK_SECRET", self.razorpay_webhook_secret),
            ("SMTP_PASSWORD", self.smtp_password),
        ):
            if secret is not None and "CHANGE_ME" in secret.get_secret_value():
                errors.append(f"{label} must not contain placeholder values.")
        if self.razorpay_key_id and "CHANGE_ME" in self.razorpay_key_id:
            errors.append("RAZORPAY_KEY_ID must not contain placeholder values.")
        if "*" in self.cors_origins_list:
            errors.append("CORS_ALLOWED_ORIGINS must not contain '*' in production.")
        if errors:
            raise ValueError("Unsafe production configuration: " + " ".join(errors))
        return self

    @property
    def cors_origins_list(self) -> list[str]:
        """Parse comma-separated CORS_ALLOWED_ORIGINS into a clean list."""
        return [
            origin.strip().rstrip("/")
            for origin in self.cors_allowed_origins.split(",")
            if origin.strip()
        ]

    @property
    def docs_enabled(self) -> bool:
        """Disable Swagger/ReDoc automatically in production unless opted in."""
        if self.enable_api_docs is not None:
            return self.enable_api_docs
        return self.app_env != "production"

    @property
    def is_database_configured(self) -> bool:
        """Return True when a PostgreSQL connection string is present."""
        return self.database_url is not None

    @property
    def is_jwt_configured(self) -> bool:
        """Return True when a JWT signing secret is configured."""
        return self.jwt_secret_key is not None

    @property
    def is_razorpay_configured(self) -> bool:
        """Return True when both Razorpay API key ID and secret are configured."""
        return self.razorpay_key_id is not None and self.razorpay_key_secret is not None

    @property
    def is_razorpay_webhook_configured(self) -> bool:
        """Return True when the Razorpay webhook signing secret is configured."""
        return self.razorpay_webhook_secret is not None

    @property
    def is_redis_configured(self) -> bool:
        """Return True when a Redis cache URL is configured."""
        return self.redis_url is not None

    @property
    def is_smtp_configured(self) -> bool:
        """Return True when an SMTP host is configured."""
        return self.smtp_host is not None


@lru_cache
def get_settings() -> Settings:
    """Return a cached Settings instance to avoid re-reading .env per request."""
    return Settings()
