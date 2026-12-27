"""Safe JSON-only Redis cache service with predictable keys and graceful fallback."""

import hashlib
import json
import logging
import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.config import Settings, get_settings
from app.core.redis import get_redis_client

logger = logging.getLogger(__name__)


def _json_default(value: Any) -> Any:
    """Encode domain scalar types safely into JSON (never uses pickle)."""
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable.")


def build_query_hash(params: dict[str, Any]) -> str:
    """Return a stable SHA-256 prefix hash for canonicalized query parameters."""
    canonical = json.dumps(
        params,
        sort_keys=True,
        separators=(",", ":"),
        default=_json_default,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:24]


def product_detail_key(product_id: uuid.UUID | str) -> str:
    return f"products:detail:{product_id}"


def product_slug_key(slug: str) -> str:
    return f"products:slug:{slug.strip().lower()}"


def product_list_key(params: dict[str, Any]) -> str:
    return f"products:list:{build_query_hash(params)}"


def category_list_key(params: dict[str, Any]) -> str:
    return f"categories:list:{build_query_hash(params)}"


def analytics_key(endpoint: str, params: dict[str, Any]) -> str:
    return f"analytics:{endpoint}:{build_query_hash(params)}"


def rating_summary_key(product_id: uuid.UUID | str) -> str:
    return f"products:rating:{product_id}"


FEATURED_PRODUCTS_KEY = "products:featured"


class CacheService:
    """Graceful JSON cache wrapper over async Redis.

    Cache outages never crash API endpoints — failures are logged cleanly and
    callers fall back to authoritative PostgreSQL reads.
    """

    def __init__(
        self,
        client: Redis | None = None,
        settings: Settings | None = None,
        *,
        use_global_client: bool = True,
    ) -> None:
        self._explicit_client = client
        self._use_global_client = use_global_client
        self._settings = settings or get_settings()

    @property
    def default_ttl(self) -> int:
        return self._settings.redis_cache_ttl

    def _client(self) -> Redis | None:
        if self._explicit_client is not None:
            return self._explicit_client
        if not self._use_global_client:
            return None
        return get_redis_client(self._settings)

    async def get_json(self, key: str) -> Any | None:
        """Fetch and JSON-decode a cached value, returning None on miss or error."""
        client = self._client()
        if client is None:
            return None
        try:
            raw = await client.get(key)
        except (RedisError, OSError, RuntimeError, TimeoutError) as exc:
            logger.warning("Cache GET failed for key=%s (%s).", key, type(exc).__name__)
            return None
        if raw is None:
            return None
        try:
            return json.loads(raw)
        except (ValueError, TypeError) as exc:
            logger.warning(
                "Cache JSON decode failed for key=%s (%s); deleting corrupt entry.",
                key,
                type(exc).__name__,
            )
            await self.delete(key)
            return None

    async def set_json(
        self,
        key: str,
        value: Any,
        *,
        ttl_seconds: int | None = None,
    ) -> bool:
        """JSON-serialize and store ``value`` with a positive TTL."""
        client = self._client()
        if client is None:
            return False
        ttl = ttl_seconds if ttl_seconds is not None else self._settings.redis_cache_ttl
        if ttl <= 0:
            return False
        try:
            payload = json.dumps(
                value,
                separators=(",", ":"),
                default=_json_default,
            )
            await client.set(key, payload, ex=ttl)
            return True
        except (RedisError, OSError, RuntimeError, TimeoutError, TypeError) as exc:
            logger.warning("Cache SET failed for key=%s (%s).", key, type(exc).__name__)
            return False

    async def delete(self, *keys: str) -> int:
        """Delete one or more explicit cache keys."""
        if not keys:
            return 0
        client = self._client()
        if client is None:
            return 0
        try:
            return int(await client.delete(*keys))
        except (RedisError, OSError, RuntimeError, TimeoutError) as exc:
            logger.warning("Cache DELETE failed (%s).", type(exc).__name__)
            return 0

    async def delete_pattern(self, pattern: str) -> int:
        """Remove keys matching ``pattern`` incrementally using SCAN (never KEYS)."""
        client = self._client()
        if client is None:
            return 0
        deleted = 0
        try:
            batch: list[str] = []
            async for key in client.scan_iter(match=pattern, count=100):
                batch.append(key)
                if len(batch) >= 100:
                    deleted += int(await client.delete(*batch))
                    batch.clear()
            if batch:
                deleted += int(await client.delete(*batch))
        except (RedisError, OSError, RuntimeError, TimeoutError) as exc:
            logger.warning(
                "Cache invalidation failed for pattern=%s (%s).",
                pattern,
                type(exc).__name__,
            )
        return deleted

    async def invalidate_product_cache(
        self,
        *,
        product_id: uuid.UUID | str | None = None,
        slugs: tuple[str, ...] = (),
    ) -> None:
        """Invalidate product detail, slug, listing, and featured caches."""
        explicit_keys: list[str] = [FEATURED_PRODUCTS_KEY]
        if product_id is not None:
            explicit_keys.append(product_detail_key(product_id))
        for slug in slugs:
            if slug:
                explicit_keys.append(product_slug_key(slug))
        await self.delete(*explicit_keys)
        await self.delete_pattern("products:list:*")

    async def invalidate_category_cache(self) -> None:
        """Invalidate category listings and product list/featured caches."""
        await self.delete_pattern("categories:list:*")
        await self.delete_pattern("products:list:*")
        await self.delete(FEATURED_PRODUCTS_KEY)

    async def invalidate_analytics_cache(self) -> None:
        """Invalidate cached admin analytics aggregates."""
        await self.delete_pattern("analytics:*")

    async def invalidate_rating_summary_cache(
        self,
        product_id: uuid.UUID | str,
    ) -> None:
        """Invalidate cached public rating summary for a product."""
        await self.delete(rating_summary_key(product_id))
