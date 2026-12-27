"""Async Redis connection pool management with safe diagnostics and shutdown."""

import logging
from urllib.parse import urlsplit, urlunsplit

from redis.asyncio import ConnectionPool, Redis
from redis.exceptions import RedisError

from app.core.config import Settings, get_settings

logger = logging.getLogger(__name__)

_redis_pool: ConnectionPool | None = None
_redis_client: Redis | None = None


def redact_redis_url(raw_url: str | None) -> str:
    """Return a Redis URL with credentials stripped for safe logging."""
    if not raw_url:
        return "<unconfigured>"
    parts = urlsplit(raw_url)
    host = parts.hostname or ""
    port = f":{parts.port}" if parts.port is not None else ""
    netloc = (
        f"***@{host}{port}" if parts.username or parts.password else f"{host}{port}"
    )
    return urlunsplit((parts.scheme, netloc, parts.path, "", ""))


def get_redis_client(settings: Settings | None = None) -> Redis | None:
    """Return the shared async Redis client, or None if Redis is unconfigured."""
    global _redis_pool, _redis_client
    cfg = settings or get_settings()
    if not cfg.is_redis_configured or cfg.redis_url is None:
        return None
    if _redis_client is None:
        _redis_pool = ConnectionPool.from_url(
            cfg.redis_url,
            decode_responses=True,
            socket_connect_timeout=cfg.redis_socket_timeout_seconds,
            socket_timeout=cfg.redis_socket_timeout_seconds,
            health_check_interval=30,
        )
        _redis_client = Redis(connection_pool=_redis_pool)
        logger.info(
            "Initialized Redis client pool (%s).", redact_redis_url(cfg.redis_url)
        )
    return _redis_client


def set_redis_client_for_testing(client: Redis | None) -> None:
    """Inject a fake/test Redis client without touching global production pools."""
    global _redis_client
    _redis_client = client


async def ping_redis(client: Redis | None = None) -> bool:
    """Check Redis liveness gracefully without raising on transient outages."""
    target = client if client is not None else get_redis_client()
    if target is None:
        return False
    try:
        return bool(await target.ping())
    except (RedisError, OSError, RuntimeError, TimeoutError) as exc:
        logger.warning("Redis health check failed (%s).", type(exc).__name__)
        return False


async def close_redis() -> None:
    """Cleanly close the shared Redis client and connection pool."""
    global _redis_pool, _redis_client
    client = _redis_client
    pool = _redis_pool
    _redis_client = None
    _redis_pool = None
    if client is not None:
        try:
            await client.aclose()
        except (RedisError, OSError, RuntimeError):
            logger.debug("Ignoring error while closing Redis client.")
    if pool is not None:
        try:
            await pool.disconnect()
        except (RedisError, OSError, RuntimeError):
            logger.debug("Ignoring error while disconnecting Redis pool.")
