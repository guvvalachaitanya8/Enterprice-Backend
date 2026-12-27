"""Database repository for Order, OrderItem, and OrderStatusHistory persistence."""

import uuid
from decimal import Decimal
from typing import Any, Literal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.order import Order, OrderStatus, PaymentStatus
from app.models.order_item import OrderItem
from app.models.order_status_history import OrderStatusHistory

OrderSortField = Literal["created_at", "total_amount", "status"]
SortDirection = Literal["asc", "desc"]

_SORT_COLUMNS = {
    "created_at": Order.created_at,
    "total_amount": Order.total_amount,
    "status": Order.status,
}


class OrderRepository:
    """Encapsulates parameterized async SQLAlchemy queries for orders."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    def _with_details(self, stmt):
        return stmt.options(
            selectinload(Order.items),
            selectinload(Order.status_history),
        )

    async def get_by_id(
        self,
        order_id: uuid.UUID,
        *,
        user_id: uuid.UUID | None = None,
        with_details: bool = True,
    ) -> Order | None:
        """Fetch an order by ID, optionally scoped strictly to ``user_id``."""
        stmt = select(Order).where(Order.id == order_id)
        if user_id is not None:
            stmt = stmt.where(Order.user_id == user_id)
        if with_details:
            stmt = self._with_details(stmt)
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_id_for_update(
        self,
        order_id: uuid.UUID,
        *,
        user_id: uuid.UUID | None = None,
    ) -> Order | None:
        """Lock and fetch an order row via SELECT ... FOR UPDATE."""
        stmt = select(Order).where(Order.id == order_id)
        if user_id is not None:
            stmt = stmt.where(Order.user_id == user_id)
        stmt = stmt.with_for_update()
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_user_and_idempotency_key(
        self,
        user_id: uuid.UUID,
        idempotency_key: str,
        *,
        with_details: bool = True,
    ) -> Order | None:
        """Look up an order by its customer-scoped idempotency key."""
        stmt = select(Order).where(
            Order.user_id == user_id,
            Order.idempotency_key == idempotency_key,
        )
        if with_details:
            stmt = self._with_details(stmt)
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def create_order(
        self,
        *,
        order_number: str,
        user_id: uuid.UUID,
        currency: str,
        subtotal: Decimal,
        discount_amount: Decimal,
        tax_amount: Decimal,
        shipping_amount: Decimal,
        total_amount: Decimal,
        shipping_address: dict[str, Any],
        billing_address: dict[str, Any] | None,
        customer_note: str | None,
        idempotency_key: str,
        idempotency_fingerprint: str,
    ) -> Order:
        """Insert a new PENDING / UNPAID order inside the active transaction."""
        order = Order(
            order_number=order_number,
            user_id=user_id,
            status=OrderStatus.PENDING,
            payment_status=PaymentStatus.UNPAID,
            currency=currency,
            subtotal=subtotal,
            discount_amount=discount_amount,
            tax_amount=tax_amount,
            shipping_amount=shipping_amount,
            total_amount=total_amount,
            shipping_address=shipping_address,
            billing_address=billing_address,
            customer_note=customer_note,
            idempotency_key=idempotency_key,
            idempotency_fingerprint=idempotency_fingerprint,
        )
        self._session.add(order)
        await self._session.flush()
        return order

    async def add_order_item(
        self,
        *,
        order_id: uuid.UUID,
        product_id: uuid.UUID | None,
        product_name_snapshot: str,
        sku_snapshot: str,
        unit_price: Decimal,
        quantity: int,
        line_total: Decimal,
    ) -> OrderItem:
        """Insert an immutable order item snapshot inside the active transaction."""
        item = OrderItem(
            order_id=order_id,
            product_id=product_id,
            product_name_snapshot=product_name_snapshot,
            sku_snapshot=sku_snapshot,
            unit_price=unit_price,
            quantity=quantity,
            line_total=line_total,
        )
        self._session.add(item)
        await self._session.flush()
        return item

    async def add_status_history(
        self,
        *,
        order_id: uuid.UUID,
        previous_status: OrderStatus | None,
        new_status: OrderStatus,
        changed_by: uuid.UUID | None,
        reason: str | None = None,
    ) -> OrderStatusHistory:
        """Append an immutable order status transition entry."""
        entry = OrderStatusHistory(
            order_id=order_id,
            previous_status=previous_status,
            new_status=new_status,
            changed_by=changed_by,
            reason=reason,
        )
        self._session.add(entry)
        await self._session.flush()
        return entry

    async def list_orders(
        self,
        *,
        user_id: uuid.UUID | None = None,
        status: OrderStatus | None = None,
        sort_by: OrderSortField = "created_at",
        sort_dir: SortDirection = "desc",
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[Order], int]:
        """Return paginated orders with items eager-loaded for item counts."""
        filters = []
        if user_id is not None:
            filters.append(Order.user_id == user_id)
        if status is not None:
            filters.append(Order.status == status)

        count_stmt = select(func.count(Order.id))
        if filters:
            count_stmt = count_stmt.where(*filters)
        total = int((await self._session.execute(count_stmt)).scalar_one())

        column = _SORT_COLUMNS.get(sort_by, Order.created_at)
        order_expr = column.asc() if sort_dir == "asc" else column.desc()
        offset = (page - 1) * page_size

        stmt = select(Order).options(selectinload(Order.items))
        if filters:
            stmt = stmt.where(*filters)
        stmt = (
            stmt.order_by(order_expr, Order.id.desc()).offset(offset).limit(page_size)
        )
        items = list((await self._session.execute(stmt)).scalars().all())
        return items, total
