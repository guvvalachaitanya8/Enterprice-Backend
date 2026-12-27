"""Fixed-window rate limiter using Redis with a bounded in-memory fallback."""

import logging
import threading
import time
from dataclasses import dataclass

from redis.exceptions import RedisError

from app.core.config import Settings, get_settings
from app.core.redis import get_redis_client

logger = logging.getLogger(__name__)

_MAX_MEMORY_KEYS = 10_000


@dataclass(frozen=True, slots=True)
class RateLimitResult:
    """Outcome of a single rate-limit check."""

    allowed: bool
    limit: int
    remaining: int
    retry_after_seconds: int


class _InMemoryFixedWindowLimiter:
    """Bounded in-memory limiter used when Redis is unconfigured or unavailable."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._buckets: dict[str, tuple[int, float]] = {}

    def check(self, key: str, *, limit: int, window_seconds: int) -> RateLimitResult:
        now = time.monotonic()
        with self._lock:
            if len(self._buckets) >= _MAX_MEMORY_KEYS:
                expired = [k for k, (_, exp) in self._buckets.items() if exp <= now]
                for k in expired:
                    self._buckets.pop(k, None)
                if len(self._buckets) >= _MAX_MEMORY_KEYS:
                    # Drop the oldest entry to keep memory strictly bounded.
                    oldest_key = next(iter(self._buckets))
                    self._buckets.pop(oldest_key, None)

            count, expires_at = self._buckets.get(key, (0, 0.0))
            if expires_at <= now:
                count = 0
                expires_at = now + window_seconds

            count += 1
            self._buckets[key] = (count, expires_at)
            retry_after = max(1, int(expires_at - now + 0.999))
            allowed = count <= limit
            remaining = max(0, limit - count)
            return RateLimitResult(
                allowed=allowed,
                limit=limit,
                remaining=remaining,
                retry_after_seconds=retry_after,
            )

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()


_memory_limiter = _InMemoryFixedWindowLimiter()


def reset_rate_limiter() -> None:
    """Clear in-memory rate-limit counters (intended for isolated test runs)."""
    _memory_limiter.reset()


async def check_rate_limit(
    *,
    bucket: str,
    identifier: str,
    limit: int,
    window_seconds: int = 60,
    settings: Settings | None = None,
) -> RateLimitResult:
    """Check and increment a fixed-window counter in Redis or memory fallback."""
    cfg = settings or get_settings()
    key = f"ratelimit:{bucket}:{identifier}"

    client = get_redis_client(cfg) if cfg.is_redis_configured else None
    if client is not None:
        try:
            count = int(await client.incr(key))
            if count == 1:
                await client.expire(key, window_seconds)
            ttl = int(await client.ttl(key))
            retry_after = ttl if ttl > 0 else window_seconds
            return RateLimitResult(
                allowed=count <= limit,
                limit=limit,
                remaining=max(0, limit - count),
                retry_after_seconds=retry_after,
            )
        except (RedisError, OSError, RuntimeError, TimeoutError) as exc:
            logger.warning(
                "Redis rate limiter unavailable (%s); falling back to memory.",
                type(exc).__name__,
                extra={"event": "ratelimit.redis_fallback"},
            )

    return _memory_limiter.check(key, limit=limit, window_seconds=window_seconds)
