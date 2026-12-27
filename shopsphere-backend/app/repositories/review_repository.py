"""Repository for ProductReview queries, purchase verification, and aggregations."""

import uuid
from decimal import Decimal
from typing import Any

from sqlalchemy import case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from app.models.order import Order, OrderStatus, PaymentStatus
from app.models.order_item import OrderItem
from app.models.product_review import ProductReview, ReviewStatus
from app.schemas.review import ReviewSortBy

_QUALIFYING_ORDER_STATUS = OrderStatus.DELIVERED
_EXCLUDED_PAYMENT_STATUSES = (PaymentStatus.FAILED, PaymentStatus.UNPAID)


class ReviewRepository:
    """Parameterized async SQLAlchemy queries for product reviews."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_by_id(
        self,
        review_id: uuid.UUID,
        *,
        with_user: bool = True,
    ) -> ProductReview | None:
        """Fetch a review by primary key."""
        stmt = select(ProductReview).where(ProductReview.id == review_id)
        if with_user:
            stmt = stmt.options(joinedload(ProductReview.user))
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def get_by_user_and_product(
        self,
        user_id: uuid.UUID,
        product_id: uuid.UUID,
    ) -> ProductReview | None:
        """Look up an existing review for uniqueness validation."""
        stmt = select(ProductReview).where(
            ProductReview.user_id == user_id,
            ProductReview.product_id == product_id,
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def get_order_item_with_order(
        self,
        order_item_id: uuid.UUID,
    ) -> tuple[OrderItem, Order] | None:
        """Load an OrderItem joined to its parent Order for verification checks."""
        stmt = (
            select(OrderItem, Order)
            .join(Order, OrderItem.order_id == Order.id)
            .where(OrderItem.id == order_item_id)
        )
        row = (await self._session.execute(stmt)).first()
        if row is None:
            return None
        return row[0], row[1]

    async def find_qualifying_order_item(
        self,
        *,
        user_id: uuid.UUID,
        product_id: uuid.UUID,
    ) -> OrderItem | None:
        """Find the latest DELIVERED, non-failed OrderItem for (user, product)."""
        stmt = (
            select(OrderItem)
            .join(Order, OrderItem.order_id == Order.id)
            .where(
                Order.user_id == user_id,
                OrderItem.product_id == product_id,
                Order.status == _QUALIFYING_ORDER_STATUS,
                Order.payment_status.not_in(_EXCLUDED_PAYMENT_STATUSES),
            )
            .order_by(Order.created_at.desc(), OrderItem.created_at.desc())
            .limit(1)
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def create(
        self,
        *,
        product_id: uuid.UUID,
        user_id: uuid.UUID,
        order_item_id: uuid.UUID | None,
        rating: int,
        title: str | None,
        body: str,
        verified_purchase: bool,
        status: ReviewStatus = ReviewStatus.PENDING,
    ) -> ProductReview:
        """Insert a new ProductReview row inside the active transaction."""
        review = ProductReview(
            product_id=product_id,
            user_id=user_id,
            order_item_id=order_item_id,
            rating=rating,
            title=title,
            body=body,
            verified_purchase=verified_purchase,
            status=status,
        )
        self._session.add(review)
        await self._session.flush()
        return review

    async def delete(self, review: ProductReview) -> None:
        """Remove a review row from the database."""
        await self._session.delete(review)
        await self._session.flush()

    def _apply_sort(self, stmt: Any, sort_by: ReviewSortBy) -> Any:
        if sort_by == ReviewSortBy.OLDEST:
            return stmt.order_by(ProductReview.created_at.asc(), ProductReview.id.asc())
        if sort_by == ReviewSortBy.HIGHEST_RATING:
            return stmt.order_by(
                ProductReview.rating.desc(),
                ProductReview.created_at.desc(),
                ProductReview.id.desc(),
            )
        if sort_by == ReviewSortBy.LOWEST_RATING:
            return stmt.order_by(
                ProductReview.rating.asc(),
                ProductReview.created_at.desc(),
                ProductReview.id.desc(),
            )
        return stmt.order_by(ProductReview.created_at.desc(), ProductReview.id.desc())

    async def list_reviews(
        self,
        *,
        product_id: uuid.UUID | None = None,
        user_id: uuid.UUID | None = None,
        status: ReviewStatus | None = None,
        rating: int | None = None,
        search: str | None = None,
        sort_by: ReviewSortBy = ReviewSortBy.NEWEST,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[ProductReview], int]:
        """Return paginated reviews with eager-loaded reviewer display names."""
        filters = []
        if product_id is not None:
            filters.append(ProductReview.product_id == product_id)
        if user_id is not None:
            filters.append(ProductReview.user_id == user_id)
        if status is not None:
            filters.append(ProductReview.status == status)
        if rating is not None:
            filters.append(ProductReview.rating == rating)
        if search and search.strip():
            escaped = (
                search.strip()
                .replace("\\", "\\\\")
                .replace("%", "\\%")
                .replace("_", "\\_")
            )
            pattern = f"%{escaped}%"
            filters.append(
                or_(
                    ProductReview.title.ilike(pattern, escape="\\"),
                    ProductReview.body.ilike(pattern, escape="\\"),
                )
            )

        count_stmt = select(func.count(ProductReview.id))
        if filters:
            count_stmt = count_stmt.where(*filters)
        total = int((await self._session.execute(count_stmt)).scalar_one())

        offset = (page - 1) * page_size
        stmt = select(ProductReview).options(joinedload(ProductReview.user))
        if filters:
            stmt = stmt.where(*filters)
        stmt = self._apply_sort(stmt, sort_by).offset(offset).limit(page_size)
        items = list((await self._session.execute(stmt)).scalars().unique().all())
        return items, total

    async def get_rating_summary_aggregate(
        self,
        product_id: uuid.UUID,
    ) -> dict[str, Any]:
        """Compute average and star counts in one SQL query over PUBLISHED reviews."""
        stmt = select(
            func.count(ProductReview.id).label("total_reviews"),
            func.coalesce(func.avg(ProductReview.rating), Decimal("0")).label(
                "avg_rating"
            ),
            func.coalesce(
                func.sum(case((ProductReview.rating == 5, 1), else_=0)), 0
            ).label("five_star"),
            func.coalesce(
                func.sum(case((ProductReview.rating == 4, 1), else_=0)), 0
            ).label("four_star"),
            func.coalesce(
                func.sum(case((ProductReview.rating == 3, 1), else_=0)), 0
            ).label("three_star"),
            func.coalesce(
                func.sum(case((ProductReview.rating == 2, 1), else_=0)), 0
            ).label("two_star"),
            func.coalesce(
                func.sum(case((ProductReview.rating == 1, 1), else_=0)), 0
            ).label("one_star"),
        ).where(
            ProductReview.product_id == product_id,
            ProductReview.status == ReviewStatus.PUBLISHED,
        )
        row = (await self._session.execute(stmt)).one()
        return {
            "total_reviews": int(row.total_reviews or 0),
            "avg_rating": Decimal(str(row.avg_rating or 0)),
            "five_star": int(row.five_star or 0),
            "four_star": int(row.four_star or 0),
            "three_star": int(row.three_star or 0),
            "two_star": int(row.two_star or 0),
            "one_star": int(row.one_star or 0),
        }
