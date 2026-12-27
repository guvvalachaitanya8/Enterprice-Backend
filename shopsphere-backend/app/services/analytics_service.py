"""Admin analytics service with UTC date resolution, Decimal math, and caching."""

import math
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.cache import CacheService, analytics_key
from app.core.config import Settings, get_settings
from app.repositories.analytics_repository import (
    ELIGIBLE_SALES_STATUS_NAMES,
    AnalyticsRepository,
)
from app.schemas.analytics import (
    CategoryPerformanceItem,
    CategoryPerformanceResponse,
    CustomerAnalyticsResponse,
    DateRangeInfo,
    DateRangePreset,
    InventoryAlertItem,
    InventoryAnalyticsResponse,
    OrderAnalyticsResponse,
    OverviewAnalyticsResponse,
    RefundStatistics,
    SalesAnalyticsResponse,
    SalesGroupBy,
    SalesPeriodPoint,
    StatusCountBreakdown,
    TopCustomerItem,
    TopSellingProductItem,
    TopSellingProductsResponse,
)

_TWO_PLACES = Decimal("0.01")


class AnalyticsValidationError(Exception):
    """Raised when date range filters are incomplete or invalid."""


def _q2(value: Decimal) -> Decimal:
    return value.quantize(_TWO_PLACES, rounding=ROUND_HALF_UP)


def _growth_pct(current: Decimal | int, previous: Decimal | int) -> Decimal | None:
    cur = Decimal(current)
    prev = Decimal(previous)
    if prev == 0:
        return Decimal("0.00") if cur == 0 else None
    return _q2(((cur - prev) * Decimal("100")) / prev)


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _start_of_month(dt: datetime) -> datetime:
    return datetime(dt.year, dt.month, 1, tzinfo=UTC)


def _previous_month_start(dt: datetime) -> datetime:
    first = _start_of_month(dt)
    return _start_of_month(first - timedelta(days=1))


def resolve_date_range(
    *,
    preset: DateRangePreset = DateRangePreset.LAST_30_DAYS,
    start_date: datetime | None = None,
    end_date: datetime | None = None,
    now: datetime | None = None,
) -> DateRangeInfo:
    """Resolve preset or custom dates into ``[start_at, end_at)`` UTC ranges."""
    ref = _ensure_utc(now) if now is not None else datetime.now(UTC)
    today_start = datetime(ref.year, ref.month, ref.day, tzinfo=UTC)

    if preset == DateRangePreset.CUSTOM:
        if start_date is None or end_date is None:
            raise AnalyticsValidationError(
                "start_date and end_date are required when date_range='custom'."
            )
        start_at = _ensure_utc(start_date)
        end_at = _ensure_utc(end_date)
        if end_at <= start_at:
            raise AnalyticsValidationError("end_date must be later than start_date.")
        duration = end_at - start_at
        return DateRangeInfo(
            preset=preset,
            start_at=start_at,
            end_at=end_at,
            previous_start_at=start_at - duration,
            previous_end_at=start_at,
        )

    if preset == DateRangePreset.TODAY:
        start_at = today_start
        end_at = today_start + timedelta(days=1)
        prev_start = start_at - timedelta(days=1)
        prev_end = start_at
    elif preset == DateRangePreset.LAST_7_DAYS:
        end_at = today_start + timedelta(days=1)
        start_at = end_at - timedelta(days=7)
        prev_start = start_at - timedelta(days=7)
        prev_end = start_at
    elif preset == DateRangePreset.LAST_30_DAYS:
        end_at = today_start + timedelta(days=1)
        start_at = end_at - timedelta(days=30)
        prev_start = start_at - timedelta(days=30)
        prev_end = start_at
    elif preset == DateRangePreset.LAST_90_DAYS:
        end_at = today_start + timedelta(days=1)
        start_at = end_at - timedelta(days=90)
        prev_start = start_at - timedelta(days=90)
        prev_end = start_at
    elif preset == DateRangePreset.THIS_MONTH:
        start_at = _start_of_month(ref)
        end_at = today_start + timedelta(days=1)
        prev_start = _previous_month_start(ref)
        prev_end = start_at
    else:  # PREVIOUS_MONTH
        end_at = _start_of_month(ref)
        start_at = _previous_month_start(ref)
        prev_end = start_at
        prev_start = _previous_month_start(start_at)

    return DateRangeInfo(
        preset=preset,
        start_at=start_at,
        end_at=end_at,
        previous_start_at=prev_start,
        previous_end_at=prev_end,
    )


class AnalyticsService:
    """Builds business analytics reports using SQL aggregations and short Redis TTLs."""

    def __init__(
        self,
        session: AsyncSession,
        *,
        cache: CacheService | None = None,
        settings: Settings | None = None,
    ) -> None:
        self._session = session
        self._settings = settings or get_settings()
        self._repo = AnalyticsRepository(session)
        self._cache = cache or CacheService(settings=self._settings)

    @property
    def _ttl(self) -> int:
        return self._settings.analytics_cache_ttl

    async def get_overview(
        self,
        *,
        date_range: DateRangeInfo,
    ) -> OverviewAnalyticsResponse:
        cache_key = analytics_key(
            "overview",
            {
                "preset": date_range.preset.value,
                "start_at": date_range.start_at,
                "end_at": date_range.end_at,
            },
        )
        cached = await self._cache.get_json(cache_key)
        if isinstance(cached, dict):
            return OverviewAnalyticsResponse.model_validate(cached)

        cur = await self._repo.get_period_sales_summary(
            start_at=date_range.start_at,
            end_at=date_range.end_at,
        )
        prev = await self._repo.get_period_sales_summary(
            start_at=date_range.previous_start_at,
            end_at=date_range.previous_end_at,
        )
        refunds = await self._repo.get_total_processed_refunds(
            start_at=date_range.start_at,
            end_at=date_range.end_at,
        )
        globals_info = await self._repo.get_global_entity_counts()

        total_rev = _q2(cur["total_revenue"])
        prev_rev = _q2(prev["total_revenue"])
        eligible_count = cur["eligible_orders"]
        aov = (
            _q2(total_rev / Decimal(eligible_count))
            if eligible_count > 0
            else _q2(Decimal("0"))
        )

        response = OverviewAnalyticsResponse(
            date_range=date_range,
            eligible_revenue_statuses=ELIGIBLE_SALES_STATUS_NAMES,
            total_revenue=total_rev,
            previous_period_revenue=prev_rev,
            revenue_growth_percentage=_growth_pct(total_rev, prev_rev),
            total_orders=cur["total_orders"],
            previous_period_orders=prev["total_orders"],
            order_growth_percentage=_growth_pct(
                cur["total_orders"], prev["total_orders"]
            ),
            total_customers=globals_info["total_customers"],
            total_products=globals_info["total_products"],
            average_order_value=aov,
            pending_orders=cur["pending_orders"],
            completed_orders=cur["completed_orders"],
            cancelled_orders=cur["cancelled_orders"],
            total_refunds=_q2(refunds),
            low_stock_product_count=globals_info["low_stock_product_count"],
        )
        await self._cache.set_json(
            cache_key, response.model_dump(mode="json"), ttl_seconds=self._ttl
        )
        return response

    async def get_sales_analytics(
        self,
        *,
        date_range: DateRangeInfo,
        group_by: SalesGroupBy = SalesGroupBy.DAY,
    ) -> SalesAnalyticsResponse:
        cache_key = analytics_key(
            "sales",
            {
                "preset": date_range.preset.value,
                "start_at": date_range.start_at,
                "end_at": date_range.end_at,
                "group_by": group_by.value,
            },
        )
        cached = await self._cache.get_json(cache_key)
        if isinstance(cached, dict):
            return SalesAnalyticsResponse.model_validate(cached)

        rows = await self._repo.get_sales_time_series(
            start_at=date_range.start_at,
            end_at=date_range.end_at,
            group_by=group_by,
        )
        prev = await self._repo.get_period_sales_summary(
            start_at=date_range.previous_start_at,
            end_at=date_range.previous_end_at,
        )

        series: list[SalesPeriodPoint] = []
        total_rev = Decimal("0.00")
        total_orders = 0
        for row in rows:
            rev = _q2(row["revenue"])
            cnt = row["orders"]
            total_rev += rev
            total_orders += cnt
            series.append(
                SalesPeriodPoint(
                    period_start=row["period_start"],
                    revenue=rev,
                    orders=cnt,
                    average_order_value=(
                        _q2(rev / Decimal(cnt)) if cnt > 0 else Decimal("0.00")
                    ),
                )
            )

        total_rev = _q2(total_rev)
        prev_rev = _q2(prev["total_revenue"])
        prev_orders = prev["eligible_orders"]
        cur_aov = (
            _q2(total_rev / Decimal(total_orders))
            if total_orders > 0
            else Decimal("0.00")
        )

        response = SalesAnalyticsResponse(
            date_range=date_range,
            group_by=group_by,
            eligible_revenue_statuses=ELIGIBLE_SALES_STATUS_NAMES,
            current_total_revenue=total_rev,
            current_total_orders=total_orders,
            current_average_order_value=cur_aov,
            previous_total_revenue=prev_rev,
            previous_total_orders=prev_orders,
            revenue_growth_percentage=_growth_pct(total_rev, prev_rev),
            order_growth_percentage=_growth_pct(total_orders, prev_orders),
            series=series,
        )
        await self._cache.set_json(
            cache_key, response.model_dump(mode="json"), ttl_seconds=self._ttl
        )
        return response

    async def get_order_analytics(
        self,
        *,
        date_range: DateRangeInfo,
    ) -> OrderAnalyticsResponse:
        cache_key = analytics_key(
            "orders",
            {
                "preset": date_range.preset.value,
                "start_at": date_range.start_at,
                "end_at": date_range.end_at,
            },
        )
        cached = await self._cache.get_json(cache_key)
        if isinstance(cached, dict):
            return OrderAnalyticsResponse.model_validate(cached)

        summary = await self._repo.get_period_sales_summary(
            start_at=date_range.start_at,
            end_at=date_range.end_at,
        )
        by_status = await self._repo.get_orders_by_status(
            start_at=date_range.start_at, end_at=date_range.end_at
        )
        by_payment = await self._repo.get_orders_by_payment_status(
            start_at=date_range.start_at, end_at=date_range.end_at
        )
        by_method = await self._repo.get_orders_by_payment_method(
            start_at=date_range.start_at, end_at=date_range.end_at
        )
        refund_stats = await self._repo.get_refund_statistics(
            start_at=date_range.start_at, end_at=date_range.end_at
        )

        total_orders = summary["total_orders"]
        eligible_orders = summary["eligible_orders"]
        aov = (
            _q2(_q2(summary["total_revenue"]) / Decimal(eligible_orders))
            if eligible_orders > 0
            else Decimal("0.00")
        )
        cancel_rate = (
            _q2((Decimal(summary["cancelled_orders"]) * Decimal("100")) / total_orders)
            if total_orders > 0
            else Decimal("0.00")
        )

        response = OrderAnalyticsResponse(
            date_range=date_range,
            total_orders=total_orders,
            average_order_value=aov,
            cancellation_rate_percentage=cancel_rate,
            orders_by_status=[
                StatusCountBreakdown(
                    key=r["key"],
                    count=r["count"],
                    total_amount=_q2(r["total_amount"]),
                )
                for r in by_status
            ],
            orders_by_payment_status=[
                StatusCountBreakdown(
                    key=r["key"],
                    count=r["count"],
                    total_amount=_q2(r["total_amount"]),
                )
                for r in by_payment
            ],
            orders_by_payment_method=[
                StatusCountBreakdown(
                    key=r["key"],
                    count=r["count"],
                    total_amount=_q2(r["total_amount"]),
                )
                for r in by_method
            ],
            refunds=RefundStatistics(
                processed_count=refund_stats["processed_count"],
                processed_amount=_q2(refund_stats["processed_amount"]),
                pending_count=refund_stats["pending_count"],
                pending_amount=_q2(refund_stats["pending_amount"]),
                failed_count=refund_stats["failed_count"],
            ),
        )
        await self._cache.set_json(
            cache_key, response.model_dump(mode="json"), ttl_seconds=self._ttl
        )
        return response

    async def get_top_selling_products(
        self,
        *,
        date_range: DateRangeInfo,
        page: int = 1,
        page_size: int = 10,
    ) -> TopSellingProductsResponse:
        cache_key = analytics_key(
            "top_products",
            {
                "preset": date_range.preset.value,
                "start_at": date_range.start_at,
                "end_at": date_range.end_at,
                "page": page,
                "page_size": page_size,
            },
        )
        cached = await self._cache.get_json(cache_key)
        if isinstance(cached, dict):
            return TopSellingProductsResponse.model_validate(cached)

        rows, total = await self._repo.get_top_selling_products(
            start_at=date_range.start_at,
            end_at=date_range.end_at,
            page=page,
            page_size=page_size,
        )
        total_pages = math.ceil(total / page_size) if total > 0 else 0
        response = TopSellingProductsResponse(
            date_range=date_range,
            eligible_revenue_statuses=ELIGIBLE_SALES_STATUS_NAMES,
            items=[
                TopSellingProductItem(
                    product_id=r["product_id"],
                    product_name=r["product_name"],
                    sku=r["sku"],
                    total_units_sold=r["total_units_sold"],
                    total_revenue=_q2(r["total_revenue"]),
                    order_count=r["order_count"],
                )
                for r in rows
            ],
            total=total,
            page=page,
            page_size=page_size,
            total_pages=total_pages,
        )
        await self._cache.set_json(
            cache_key, response.model_dump(mode="json"), ttl_seconds=self._ttl
        )
        return response

    async def get_category_performance(
        self,
        *,
        date_range: DateRangeInfo,
    ) -> CategoryPerformanceResponse:
        cache_key = analytics_key(
            "categories",
            {
                "preset": date_range.preset.value,
                "start_at": date_range.start_at,
                "end_at": date_range.end_at,
            },
        )
        cached = await self._cache.get_json(cache_key)
        if isinstance(cached, dict):
            return CategoryPerformanceResponse.model_validate(cached)

        rows = await self._repo.get_category_performance(
            start_at=date_range.start_at,
            end_at=date_range.end_at,
        )
        response = CategoryPerformanceResponse(
            date_range=date_range,
            eligible_revenue_statuses=ELIGIBLE_SALES_STATUS_NAMES,
            items=[
                CategoryPerformanceItem(
                    rank=r["rank"],
                    category_id=r["category_id"],
                    category_name=r["category_name"],
                    products_sold=r["products_sold"],
                    total_revenue=_q2(r["total_revenue"]),
                    order_count=r["order_count"],
                )
                for r in rows
            ],
        )
        await self._cache.set_json(
            cache_key, response.model_dump(mode="json"), ttl_seconds=self._ttl
        )
        return response

    async def get_inventory_analytics(
        self,
        *,
        approaching_buffer: int = 5,
        limit: int = 50,
    ) -> InventoryAnalyticsResponse:
        cache_key = analytics_key(
            "inventory",
            {"approaching_buffer": approaching_buffer, "limit": limit},
        )
        cached = await self._cache.get_json(cache_key)
        if isinstance(cached, dict):
            return InventoryAnalyticsResponse.model_validate(cached)

        data = await self._repo.get_inventory_health(
            approaching_buffer=approaching_buffer,
            limit=limit,
        )
        response = InventoryAnalyticsResponse(
            total_skus=data["total_skus"],
            total_inventory_quantity=data["total_inventory_quantity"],
            total_reserved_quantity=data["total_reserved_quantity"],
            total_sellable_quantity=data["total_sellable_quantity"],
            low_stock_count=data["low_stock_count"],
            out_of_stock_count=data["out_of_stock_count"],
            approaching_threshold_count=data["approaching_threshold_count"],
            low_stock_products=[
                InventoryAlertItem(**item) for item in data["low_stock_products"]
            ],
            out_of_stock_products=[
                InventoryAlertItem(**item) for item in data["out_of_stock_products"]
            ],
            approaching_threshold_products=[
                InventoryAlertItem(**item)
                for item in data["approaching_threshold_products"]
            ],
        )
        await self._cache.set_json(
            cache_key, response.model_dump(mode="json"), ttl_seconds=self._ttl
        )
        return response

    async def get_customer_analytics(
        self,
        *,
        date_range: DateRangeInfo,
        top_limit: int = 10,
    ) -> CustomerAnalyticsResponse:
        cache_key = analytics_key(
            "customers",
            {
                "preset": date_range.preset.value,
                "start_at": date_range.start_at,
                "end_at": date_range.end_at,
                "top_limit": top_limit,
            },
        )
        cached = await self._cache.get_json(cache_key)
        if isinstance(cached, dict):
            return CustomerAnalyticsResponse.model_validate(cached)

        data = await self._repo.get_customer_metrics(
            start_at=date_range.start_at,
            end_at=date_range.end_at,
            top_limit=top_limit,
        )
        buyers = data["customers_with_completed_orders"]
        avg_orders = (
            _q2(Decimal(data["total_completed_orders"]) / Decimal(buyers))
            if buyers > 0
            else Decimal("0.00")
        )
        response = CustomerAnalyticsResponse(
            date_range=date_range,
            total_registered_customers=data["total_registered_customers"],
            new_customers_in_range=data["new_customers_in_range"],
            customers_with_completed_orders=buyers,
            repeat_customers=data["repeat_customers"],
            average_orders_per_customer=avg_orders,
            top_customers=[
                TopCustomerItem(
                    user_id=c["user_id"],
                    full_name=c["full_name"],
                    completed_orders=c["completed_orders"],
                    total_spent=_q2(c["total_spent"]),
                    last_order_at=c["last_order_at"],
                )
                for c in data["top_customers"]
            ],
        )
        await self._cache.set_json(
            cache_key, response.model_dump(mode="json"), ttl_seconds=self._ttl
        )
        return response
