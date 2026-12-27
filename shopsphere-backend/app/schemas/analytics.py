"""Pydantic v2 schemas for Admin Analytics Dashboard endpoints."""

import enum
import uuid
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, Field


class DateRangePreset(enum.StrEnum):
    """Supported UTC date range presets for admin analytics."""

    TODAY = "today"
    LAST_7_DAYS = "last_7_days"
    LAST_30_DAYS = "last_30_days"
    LAST_90_DAYS = "last_90_days"
    THIS_MONTH = "this_month"
    PREVIOUS_MONTH = "previous_month"
    CUSTOM = "custom"


class SalesGroupBy(enum.StrEnum):
    """Time bucket granularity for sales trend analytics."""

    DAY = "day"
    WEEK = "week"
    MONTH = "month"


class DateRangeInfo(BaseModel):
    """Resolved UTC boundaries for the current and comparison periods."""

    preset: DateRangePreset
    timezone: str = "UTC"
    start_at: datetime
    end_at: datetime
    previous_start_at: datetime
    previous_end_at: datetime


class OverviewAnalyticsResponse(BaseModel):
    """KPI summary and period-over-period growth metrics."""

    date_range: DateRangeInfo
    eligible_revenue_statuses: list[str]
    total_revenue: Decimal
    previous_period_revenue: Decimal
    revenue_growth_percentage: Decimal | None = Field(
        default=None,
        description="Null when previous revenue is 0 and current revenue > 0.",
    )
    total_orders: int
    previous_period_orders: int
    order_growth_percentage: Decimal | None = Field(
        default=None,
        description="Null when previous orders is 0 and current orders > 0.",
    )
    total_customers: int
    total_products: int
    average_order_value: Decimal
    pending_orders: int
    completed_orders: int
    cancelled_orders: int
    total_refunds: Decimal
    low_stock_product_count: int


class SalesPeriodPoint(BaseModel):
    """Single aggregated time bucket (day, week, or month)."""

    period_start: str
    revenue: Decimal
    orders: int
    average_order_value: Decimal


class SalesAnalyticsResponse(BaseModel):
    """Time-series revenue and order trends with previous-period comparison."""

    date_range: DateRangeInfo
    group_by: SalesGroupBy
    eligible_revenue_statuses: list[str]
    current_total_revenue: Decimal
    current_total_orders: int
    current_average_order_value: Decimal
    previous_total_revenue: Decimal
    previous_total_orders: int
    revenue_growth_percentage: Decimal | None = None
    order_growth_percentage: Decimal | None = None
    series: list[SalesPeriodPoint]


class StatusCountBreakdown(BaseModel):
    """Count and monetary total grouped by an enum status or method."""

    key: str
    count: int
    total_amount: Decimal


class RefundStatistics(BaseModel):
    """Aggregate refund metrics across processed, pending, and failed states."""

    processed_count: int
    processed_amount: Decimal
    pending_count: int
    pending_amount: Decimal
    failed_count: int


class OrderAnalyticsResponse(BaseModel):
    """Breakdowns by order status, payment status, gateway, and cancellations."""

    date_range: DateRangeInfo
    total_orders: int
    average_order_value: Decimal
    cancellation_rate_percentage: Decimal
    orders_by_status: list[StatusCountBreakdown]
    orders_by_payment_status: list[StatusCountBreakdown]
    orders_by_payment_method: list[StatusCountBreakdown]
    refunds: RefundStatistics


class TopSellingProductItem(BaseModel):
    """Aggregated sales metrics sourced from immutable order_items snapshots."""

    product_id: uuid.UUID | None
    product_name: str
    sku: str
    total_units_sold: int
    total_revenue: Decimal
    order_count: int


class TopSellingProductsResponse(BaseModel):
    """Paginated best-selling products report."""

    date_range: DateRangeInfo
    eligible_revenue_statuses: list[str]
    items: list[TopSellingProductItem]
    total: int
    page: int
    page_size: int
    total_pages: int


class CategoryPerformanceItem(BaseModel):
    """Aggregated category sales metrics with deterministic revenue ranking."""

    rank: int
    category_id: uuid.UUID
    category_name: str
    products_sold: int
    total_revenue: Decimal
    order_count: int


class CategoryPerformanceResponse(BaseModel):
    """Ranked category sales performance report."""

    date_range: DateRangeInfo
    eligible_revenue_statuses: list[str]
    items: list[CategoryPerformanceItem]


class InventoryAlertItem(BaseModel):
    """Inventory row summary for low, approaching, or out-of-stock alerts."""

    inventory_id: uuid.UUID
    product_id: uuid.UUID
    product_name: str
    sku: str
    quantity_available: int
    quantity_reserved: int
    sellable_stock: int
    reorder_level: int


class InventoryAnalyticsResponse(BaseModel):
    """Real-time inventory stock health report.

    Cost-based inventory valuation is omitted because the product model stores
    selling price only (not cost price).
    """

    total_skus: int
    total_inventory_quantity: int
    total_reserved_quantity: int
    total_sellable_quantity: int
    low_stock_count: int
    out_of_stock_count: int
    approaching_threshold_count: int
    cost_valuation_available: bool = False
    cost_valuation_note: str = (
        "Inventory cost valuation is omitted because cost-price data is not stored."
    )
    low_stock_products: list[InventoryAlertItem]
    out_of_stock_products: list[InventoryAlertItem]
    approaching_threshold_products: list[InventoryAlertItem]


class TopCustomerItem(BaseModel):
    """Non-sensitive summary of top customers by completed purchase value."""

    user_id: uuid.UUID
    full_name: str
    completed_orders: int
    total_spent: Decimal
    last_order_at: datetime | None


class CustomerAnalyticsResponse(BaseModel):
    """Customer acquisition, retention, and purchase value metrics."""

    date_range: DateRangeInfo
    total_registered_customers: int
    new_customers_in_range: int
    customers_with_completed_orders: int
    repeat_customers: int
    average_orders_per_customer: Decimal
    top_customers: list[TopCustomerItem]
