"""Structured JSON logging with request correlation IDs and secret redaction."""

import contextvars
import json
import logging
import re
from datetime import UTC, datetime
from typing import Any

# Context variable holding the active HTTP request correlation ID.
request_id_ctx: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "request_id",
    default=None,
)

_SENSITIVE_KEY_PARTS = (
    "password",
    "secret",
    "token",
    "authorization",
    "cookie",
    "api_key",
    "razorpay_key",
    "database_url",
)

_BEARER_PATTERN = re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]+")
_DSN_PASSWORD_PATTERN = re.compile(r"(://[^:\s/]+:)[^@\s/]+(@)")


def redact_text(value: str) -> str:
    """Scrub Bearer tokens and embedded URL credentials from log strings."""
    cleaned = _BEARER_PATTERN.sub(r"\1[REDACTED]", value)
    return _DSN_PASSWORD_PATTERN.sub(r"\1[REDACTED]\2", cleaned)


def redact_mapping(data: dict[str, Any]) -> dict[str, Any]:
    """Recursively mask values whose keys look sensitive."""
    sanitized: dict[str, Any] = {}
    for key, val in data.items():
        lower_key = key.lower()
        if any(part in lower_key for part in _SENSITIVE_KEY_PARTS):
            sanitized[key] = "[REDACTED]"
        elif isinstance(val, dict):
            sanitized[key] = redact_mapping(val)
        elif isinstance(val, str):
            sanitized[key] = redact_text(val)
        else:
            sanitized[key] = val
    return sanitized


class JsonLogFormatter(logging.Formatter):
    """Emit single-line JSON log records suitable for cloud log aggregators."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "module": record.module,
            "request_id": request_id_ctx.get(),
            "event": getattr(record, "event", None) or "log",
            "message": redact_text(record.getMessage()),
        }
        extra_meta = getattr(record, "meta", None)
        if isinstance(extra_meta, dict):
            payload["meta"] = redact_mapping(extra_meta)
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, separators=(",", ":"), default=str)


def configure_logging(*, log_level: str = "INFO", json_format: bool = True) -> None:
    """Configure root application logging consistently across API and workers."""
    numeric_level = getattr(logging, log_level.upper(), logging.INFO)
    handler = logging.StreamHandler()
    if json_format:
        handler.setFormatter(JsonLogFormatter())
    else:
        handler.setFormatter(
            logging.Formatter("%(asctime)s | %(levelname)-8s | %(name)s | %(message)s")
        )

    root = logging.getLogger()
    root.setLevel(numeric_level)
    root.handlers.clear()
    root.addHandler(handler)
