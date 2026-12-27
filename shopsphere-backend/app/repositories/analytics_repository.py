"""SQL aggregation repository for Admin Analytics Dashboard metrics."""

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.category import Category
from app.models.inventory import Inventory
from app.models.order import Order, OrderStatus, PaymentStatus
from app.models.order_item import OrderItem
from app.models.payment import Payment
from app.models.product import Product
from app.models.refund import Refund, RefundStatus
from app.models.user import User, UserRole
from app.schemas.analytics import SalesGroupBy

# Eligible statuses contributing to revenue and sales analytics.
ELIGIBLE_SALES_STATUSES: tuple[OrderStatus, ...] = (
    OrderStatus.CONFIRMED,
    OrderStatus.PROCESSING,
    OrderStatus.SHIPPED,
    OrderStatus.DELIVERED,
)
ELIGIBLE_SALES_STATUS_NAMES: list[str] = [s.value for s in ELIGIBLE_SALES_STATUSES]


def _period_bucket_expr(session: AsyncSession, column: Any, group_by: SalesGroupBy):
    """Return a dialect-aware UTC period bucket SQL expression.

    Uses PostgreSQL ``date_trunc`` in production and SQLite ``strftime`` during
    in-memory automated tests so aggregation always runs inside SQL.
    """
    dialect_name = session.get_bind().dialect.name
    if dialect_name == "postgresql":
        unit = group_by.value  # 'day', 'week', or 'month'
        return func.to_char(func.date_trunc(unit, column), "YYYY-MM-DD")
    if group_by == SalesGroupBy.MONTH:
        return func.strftime("%Y-%m-01", column)
    if group_by == SalesGroupBy.WEEK:
        return func.strftime("%Y-W%W", column)
    return func.strftime("%Y-%m-%d", column)


class AnalyticsRepository:
    """Executes parameterized SQL aggregation queries without loading full tables."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_period_sales_summary(
        self,
        *,
        start_at: datetime,
        end_at: datetime,
    ) -> dict[str, Any]:
        """Aggregate revenue, order counts, and status buckets in a single query."""
        eligible_cond = (Order.status.in_(ELIGIBLE_SALES_STATUSES)) & (
            Order.payment_status != PaymentStatus.FAILED
        )
        stmt = select(
            func.count(Order.id).label("total_orders"),
            func.coalesce(
                func.sum(case((eligible_cond, Order.total_amount), else_=0)),
                Decimal("0.00"),
            ).label("total_revenue"),
            func.coalesce(
                func.sum(case((eligible_cond, 1), else_=0)),
                0,
            ).label("eligible_orders"),
            func.coalesce(
                func.sum(case((Order.status == OrderStatus.PENDING, 1), else_=0)),
                0,
            ).label("pending_orders"),
            func.coalesce(
                func.sum(case((Order.status == OrderStatus.DELIVERED, 1), else_=0)),
                0,
            ).label("completed_orders"),
            func.coalesce(
                func.sum(case((Order.status == OrderStatus.CANCELLED, 1), else_=0)),
                0,
            ).label("cancelled_orders"),
        ).where(
            Order.created_at >= start_at,
            Order.created_at < end_at,
        )
        row = (await self._session.execute(stmt)).one()
        return {
            "total_orders": int(row.total_orders or 0),
            "eligible_orders": int(row.eligible_orders or 0),
            "total_revenue": Decimal(str(row.total_revenue or 0)),
            "pending_orders": int(row.pending_orders or 0),
            "completed_orders": int(row.completed_orders or 0),
            "cancelled_orders": int(row.cancelled_orders or 0),
        }

    async def get_total_processed_refunds(
        self,
        *,
        start_at: datetime,
        end_at: datetime,
    ) -> Decimal:
        """Sum PROCESSED refund amounts within ``[start_at, end_at)``."""
        stmt = select(func.coalesce(func.sum(Refund.amount), Decimal("0.00"))).where(
            Refund.status == RefundStatus.PROCESSED,
            Refund.created_at >= start_at,
            Refund.created_at < end_at,
        )
        return Decimal(str((await self._session.execute(stmt)).scalar_one() or 0))

    async def get_global_entity_counts(self) -> dict[str, int]:
        """Return total customers, active products, and low-stock SKU count."""
        customer_count = int(
            (
                await self._session.execute(
                    select(func.count(User.id)).where(User.role == UserRole.CUSTOMER)
                )
            ).scalar_one()
            or 0
        )
        product_count = int(
            (
                await self._session.execute(
                    select(func.count(Product.id)).where(Product.is_active.is_(True))
                )
            ).scalar_one()
            or 0
        )
        sellable_expr = Inventory.quantity_available - Inventory.quantity_reserved
        low_stock_count = int(
            (
                await self._session.execute(
                    select(func.count(Inventory.id)).where(
                        sellable_expr <= Inventory.reorder_level
                    )
                )
            ).scalar_one()
            or 0
        )
        return {
            "total_customers": customer_count,
            "total_products": product_count,
            "low_stock_product_count": low_stock_count,
        }

    async def get_sales_time_series(
        self,
        *,
        start_at: datetime,
        end_at: datetime,
        group_by: SalesGroupBy,
    ) -> list[dict[str, Any]]:
        """Group eligible revenue and order counts by day, week, or month in SQL."""
        bucket = _period_bucket_expr(self._session, Order.created_at, group_by).label(
            "period_start"
        )
        stmt = (
            select(
                bucket,
                func.coalesce(func.sum(Order.total_amount), Decimal("0.00")).label(
                    "revenue"
                ),
                func.count(Order.id).label("orders"),
            )
            .where(
                Order.created_at >= start_at,
                Order.created_at < end_at,
                Order.status.in_(ELIGIBLE_SALES_STATUSES),
                Order.payment_status != PaymentStatus.FAILED,
            )
            .group_by(bucket)
            .order_by(bucket.asc())
        )
        rows = (await self._session.execute(stmt)).all()
        return [
            {
                "period_start": str(row.period_start),
                "revenue": Decimal(str(row.revenue or 0)),
                "orders": int(row.orders or 0),
            }
            for row in rows
        ]

    async def get_orders_by_status(
        self,
        *,
        start_at: datetime,
        end_at: datetime,
    ) -> list[dict[str, Any]]:
        stmt = (
            select(
                Order.status.label("key"),
                func.count(Order.id).label("count"),
                func.coalesce(func.sum(Order.total_amount), Decimal("0.00")).label(
                    "total_amount"
                ),
            )
            .where(Order.created_at >= start_at, Order.created_at < end_at)
            .group_by(Order.status)
            .order_by(Order.status.asc())
        )
        rows = (await self._session.execute(stmt)).all()
        return [
            {
                "key": row.key.value if hasattr(row.key, "value") else str(row.key),
                "count": int(row.count or 0),
                "total_amount": Decimal(str(row.total_amount or 0)),
            }
            for row in rows
        ]

    async def get_orders_by_payment_status(
        self,
        *,
        start_at: datetime,
        end_at: datetime,
    ) -> list[dict[str, Any]]:
        stmt = (
            select(
                Order.payment_status.label("key"),
                func.count(Order.id).label("count"),
                func.coalesce(func.sum(Order.total_amount), Decimal("0.00")).label(
                    "total_amount"
                ),
            )
            .where(Order.created_at >= start_at, Order.created_at < end_at)
            .group_by(Order.payment_status)
            .order_by(Order.payment_status.asc())
        )
        rows = (await self._session.execute(stmt)).all()
        return [
            {
                "key": row.key.value if hasattr(row.key, "value") else str(row.key),
                "count": int(row.count or 0),
                "total_amount": Decimal(str(row.total_amount or 0)),
            }
            for row in rows
        ]

    async def get_orders_by_payment_method(
        self,
        *,
        start_at: datetime,
        end_at: datetime,
    ) -> list[dict[str, Any]]:
        """Group paid/initiated orders by payment gateway method."""
        stmt = (
            select(
                Payment.gateway.label("key"),
                func.count(func.distinct(Payment.order_id)).label("count"),
                func.coalesce(func.sum(Payment.amount), Decimal("0.00")).label(
                    "total_amount"
                ),
            )
            .join(Order, Payment.order_id == Order.id)
            .where(Order.created_at >= start_at, Order.created_at < end_at)
            .group_by(Payment.gateway)
            .order_by(Payment.gateway.asc())
        )
        rows = (await self._session.execute(stmt)).all()
        return [
            {
                "key": row.key.value if hasattr(row.key, "value") else str(row.key),
                "count": int(row.count or 0),
                "total_amount": Decimal(str(row.total_amount or 0)),
            }
            for row in rows
        ]

    async def get_refund_statistics(
        self,
        *,
        start_at: datetime,
        end_at: datetime,
    ) -> dict[str, Any]:
        stmt = select(
            func.coalesce(
                func.sum(case((Refund.status == RefundStatus.PROCESSED, 1), else_=0)),
                0,
            ).label("processed_count"),
            func.coalesce(
                func.sum(
                    case(
                        (Refund.status == RefundStatus.PROCESSED, Refund.amount),
                        else_=0,
                    )
                ),
                Decimal("0.00"),
            ).label("processed_amount"),
            func.coalesce(
                func.sum(case((Refund.status == RefundStatus.PENDING, 1), else_=0)),
                0,
            ).label("pending_count"),
            func.coalesce(
                func.sum(
                    case(
                        (Refund.status == RefundStatus.PENDING, Refund.amount),
                        else_=0,
                    )
                ),
                Decimal("0.00"),
            ).label("pending_amount"),
            func.coalesce(
                func.sum(case((Refund.status == RefundStatus.FAILED, 1), else_=0)),
                0,
            ).label("failed_count"),
        ).where(Refund.created_at >= start_at, Refund.created_at < end_at)
        row = (await self._session.execute(stmt)).one()
        return {
            "processed_count": int(row.processed_count or 0),
            "processed_amount": Decimal(str(row.processed_amount or 0)),
            "pending_count": int(row.pending_count or 0),
            "pending_amount": Decimal(str(row.pending_amount or 0)),
            "failed_count": int(row.failed_count or 0),
        }

    async def get_top_selling_products(
        self,
        *,
        start_at: datetime,
        end_at: datetime,
        page: int,
        page_size: int,
    ) -> tuple[list[dict[str, Any]], int]:
        """Aggregate best-selling products directly from order_items snapshots."""
        base_filters = (
            Order.created_at >= start_at,
            Order.created_at < end_at,
            Order.status.in_(ELIGIBLE_SALES_STATUSES),
            Order.payment_status != PaymentStatus.FAILED,
        )
        grouped = (
            select(
                OrderItem.product_id.label("product_id"),
                OrderItem.product_name_snapshot.label("product_name"),
                OrderItem.sku_snapshot.label("sku"),
                func.coalesce(func.sum(OrderItem.quantity), 0).label(
                    "total_units_sold"
                ),
                func.coalesce(func.sum(OrderItem.line_total), Decimal("0.00")).label(
                    "total_revenue"
                ),
                func.count(func.distinct(OrderItem.order_id)).label("order_count"),
            )
            .join(Order, OrderItem.order_id == Order.id)
            .where(*base_filters)
            .group_by(
                OrderItem.product_id,
                OrderItem.product_name_snapshot,
                OrderItem.sku_snapshot,
            )
        )
        subq = grouped.subquery()
        total = int(
            (
                await self._session.execute(select(func.count()).select_from(subq))
            ).scalar_one()
            or 0
        )

        offset = (page - 1) * page_size
        stmt = (
            select(subq)
            .order_by(subq.c.total_revenue.desc(), subq.c.total_units_sold.desc())
            .offset(offset)
            .limit(page_size)
        )
        rows = (await self._session.execute(stmt)).all()
        items = [
            {
                "product_id": row.product_id,
                "product_name": row.product_name,
                "sku": row.sku,
                "total_units_sold": int(row.total_units_sold or 0),
                "total_revenue": Decimal(str(row.total_revenue or 0)),
                "order_count": int(row.order_count or 0),
            }
            for row in rows
        ]
        return items, total

    async def get_category_performance(
        self,
        *,
        start_at: datetime,
        end_at: datetime,
    ) -> list[dict[str, Any]]:
        """Aggregate revenue, units sold, and orders grouped by Category."""
        stmt = (
            select(
                Category.id.label("category_id"),
                Category.name.label("category_name"),
                func.coalesce(func.sum(OrderItem.quantity), 0).label("products_sold"),
                func.coalesce(func.sum(OrderItem.line_total), Decimal("0.00")).label(
                    "total_revenue"
                ),
                func.count(func.distinct(OrderItem.order_id)).label("order_count"),
            )
            .join(Product, OrderItem.product_id == Product.id)
            .join(Category, Product.category_id == Category.id)
            .join(Order, OrderItem.order_id == Order.id)
            .where(
                Order.created_at >= start_at,
                Order.created_at < end_at,
                Order.status.in_(ELIGIBLE_SALES_STATUSES),
                Order.payment_status != PaymentStatus.FAILED,
            )
            .group_by(Category.id, Category.name)
            .order_by(func.sum(OrderItem.line_total).desc(), Category.name.asc())
        )
        rows = (await self._session.execute(stmt)).all()
        return [
            {
                "rank": idx,
                "category_id": row.category_id,
                "category_name": row.category_name,
                "products_sold": int(row.products_sold or 0),
                "total_revenue": Decimal(str(row.total_revenue or 0)),
                "order_count": int(row.order_count or 0),
            }
            for idx, row in enumerate(rows, start=1)
        ]

    async def get_inventory_health(
        self,
        *,
        approaching_buffer: int = 5,
        limit: int = 50,
    ) -> dict[str, Any]:
        """Compute aggregate stock totals and fetch low/out/approaching alerts."""
        sellable = Inventory.quantity_available - Inventory.quantity_reserved
        totals_stmt = select(
            func.count(Inventory.id).label("total_skus"),
            func.coalesce(func.sum(Inventory.quantity_available), 0).label(
                "total_available"
            ),
            func.coalesce(func.sum(Inventory.quantity_reserved), 0).label(
                "total_reserved"
            ),
            func.coalesce(
                func.sum(case((sellable <= Inventory.reorder_level, 1), else_=0)), 0
            ).label("low_stock_count"),
            func.coalesce(func.sum(case((sellable <= 0, 1), else_=0)), 0).label(
                "out_of_stock_count"
            ),
            func.coalesce(
                func.sum(
                    case(
                        (
                            (sellable > Inventory.reorder_level)
                            & (
                                sellable <= Inventory.reorder_level + approaching_buffer
                            ),
                            1,
                        ),
                        else_=0,
                    )
                ),
                0,
            ).label("approaching_count"),
        )
        totals = (await self._session.execute(totals_stmt)).one()

        def _alert_stmt(condition: Any):
            return (
                select(
                    Inventory.id.label("inventory_id"),
                    Inventory.product_id.label("product_id"),
                    Product.name.label("product_name"),
                    Product.sku.label("sku"),
                    Inventory.quantity_available,
                    Inventory.quantity_reserved,
                    sellable.label("sellable_stock"),
                    Inventory.reorder_level,
                )
                .join(Product, Inventory.product_id == Product.id)
                .where(condition)
                .order_by(sellable.asc(), Product.name.asc())
                .limit(limit)
            )

        def _map_rows(rows: Any) -> list[dict[str, Any]]:
            return [
                {
                    "inventory_id": r.inventory_id,
                    "product_id": r.product_id,
                    "product_name": r.product_name,
                    "sku": r.sku,
                    "quantity_available": int(r.quantity_available),
                    "quantity_reserved": int(r.quantity_reserved),
                    "sellable_stock": int(r.sellable_stock),
                    "reorder_level": int(r.reorder_level),
                }
                for r in rows
            ]

        low_rows = (
            await self._session.execute(
                _alert_stmt(sellable <= Inventory.reorder_level)
            )
        ).all()
        out_rows = (await self._session.execute(_alert_stmt(sellable <= 0))).all()
        approaching_rows = (
            await self._session.execute(
                _alert_stmt(
                    (sellable > Inventory.reorder_level)
                    & (sellable <= Inventory.reorder_level + approaching_buffer)
                )
            )
        ).all()

        total_available = int(totals.total_available or 0)
        total_reserved = int(totals.total_reserved or 0)
        return {
            "total_skus": int(totals.total_skus or 0),
            "total_inventory_quantity": total_available,
            "total_reserved_quantity": total_reserved,
            "total_sellable_quantity": total_available - total_reserved,
            "low_stock_count": int(totals.low_stock_count or 0),
            "out_of_stock_count": int(totals.out_of_stock_count or 0),
            "approaching_threshold_count": int(totals.approaching_count or 0),
            "low_stock_products": _map_rows(low_rows),
            "out_of_stock_products": _map_rows(out_rows),
            "approaching_threshold_products": _map_rows(approaching_rows),
        }

    async def get_customer_metrics(
        self,
        *,
        start_at: datetime,
        end_at: datetime,
        top_limit: int = 10,
    ) -> dict[str, Any]:
        """Compute non-sensitive customer acquisition, retention, and spend stats."""
        total_customers = int(
            (
                await self._session.execute(
                    select(func.count(User.id)).where(User.role == UserRole.CUSTOMER)
                )
            ).scalar_one()
            or 0
        )
        new_customers = int(
            (
                await self._session.execute(
                    select(func.count(User.id)).where(
                        User.role == UserRole.CUSTOMER,
                        User.created_at >= start_at,
                        User.created_at < end_at,
                    )
                )
            ).scalar_one()
            or 0
        )

        # Eligible completed orders per customer within range.
        per_customer = (
            select(
                Order.user_id.label("user_id"),
                func.count(Order.id).label("order_count"),
                func.coalesce(func.sum(Order.total_amount), Decimal("0.00")).label(
                    "total_spent"
                ),
                func.max(Order.created_at).label("last_order_at"),
            )
            .where(
                Order.status == OrderStatus.DELIVERED,
                Order.payment_status != PaymentStatus.FAILED,
                Order.created_at >= start_at,
                Order.created_at < end_at,
            )
            .group_by(Order.user_id)
            .subquery()
        )
        summary_stmt = select(
            func.count(per_customer.c.user_id).label("buyers"),
            func.coalesce(
                func.sum(case((per_customer.c.order_count > 1, 1), else_=0)),
                0,
            ).label("repeat_buyers"),
            func.coalesce(func.sum(per_customer.c.order_count), 0).label(
                "total_completed_orders"
            ),
        )
        summary_row = (await self._session.execute(summary_stmt)).one()

        top_stmt = (
            select(
                User.id.label("user_id"),
                User.full_name.label("full_name"),
                per_customer.c.order_count.label("completed_orders"),
                per_customer.c.total_spent.label("total_spent"),
                per_customer.c.last_order_at.label("last_order_at"),
            )
            .join(per_customer, User.id == per_customer.c.user_id)
            .order_by(
                per_customer.c.total_spent.desc(),
                per_customer.c.order_count.desc(),
            )
            .limit(top_limit)
        )
        top_rows = (await self._session.execute(top_stmt)).all()
        return {
            "total_registered_customers": total_customers,
            "new_customers_in_range": new_customers,
            "customers_with_completed_orders": int(summary_row.buyers or 0),
            "repeat_customers": int(summary_row.repeat_buyers or 0),
            "total_completed_orders": int(summary_row.total_completed_orders or 0),
            "top_customers": [
                {
                    "user_id": r.user_id,
                    "full_name": r.full_name,
                    "completed_orders": int(r.completed_orders or 0),
                    "total_spent": Decimal(str(r.total_spent or 0)),
                    "last_order_at": r.last_order_at,
                }
                for r in top_rows
            ],
        }
