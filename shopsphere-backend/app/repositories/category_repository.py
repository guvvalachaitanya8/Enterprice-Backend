"""Database repository for Category persistence and hierarchy checks."""

import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.category import Category
from app.models.product import Product


class CategoryRepository:
    """Encapsulates parameterized async SQLAlchemy queries for categories."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_by_id(self, category_id: uuid.UUID) -> Category | None:
        """Fetch a category by UUID primary key."""
        result = await self._session.execute(
            select(Category).where(Category.id == category_id)
        )
        return result.scalar_one_or_none()

    async def get_by_slug(self, slug: str) -> Category | None:
        """Fetch a category by unique slug."""
        result = await self._session.execute(
            select(Category).where(Category.slug == slug)
        )
        return result.scalar_one_or_none()

    async def get_by_name(self, name: str) -> Category | None:
        """Fetch a category matching ``name`` case-insensitively."""
        result = await self._session.execute(
            select(Category).where(func.lower(Category.name) == name.strip().lower())
        )
        return result.scalar_one_or_none()

    async def list_categories(
        self,
        *,
        parent_id: uuid.UUID | None = None,
        filter_by_parent: bool = False,
        only_active: bool = True,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[Category], int]:
        """List categories with optional parent filter and deterministic pagination."""
        conditions = []
        if only_active:
            conditions.append(Category.is_active.is_(True))
        if filter_by_parent:
            if parent_id is None:
                conditions.append(Category.parent_id.is_(None))
            else:
                conditions.append(Category.parent_id == parent_id)

        count_stmt = select(func.count(Category.id)).where(*conditions)
        total = int((await self._session.execute(count_stmt)).scalar_one())

        offset = (page - 1) * page_size
        items_stmt = (
            select(Category)
            .where(*conditions)
            .order_by(Category.name.asc(), Category.id.asc())
            .offset(offset)
            .limit(page_size)
        )
        items = list((await self._session.execute(items_stmt)).scalars().all())
        return items, total

    async def count_children(self, category_id: uuid.UUID) -> int:
        """Count direct child categories referencing ``category_id``."""
        stmt = select(func.count(Category.id)).where(Category.parent_id == category_id)
        return int((await self._session.execute(stmt)).scalar_one())

    async def count_products(self, category_id: uuid.UUID) -> int:
        """Count products referencing ``category_id``."""
        stmt = select(func.count(Product.id)).where(Product.category_id == category_id)
        return int((await self._session.execute(stmt)).scalar_one())

    async def create(
        self,
        *,
        name: str,
        slug: str,
        description: str | None,
        parent_id: uuid.UUID | None,
        is_active: bool,
    ) -> Category:
        """Insert a new category and flush so generated fields populate."""
        category = Category(
            name=name,
            slug=slug,
            description=description,
            parent_id=parent_id,
            is_active=is_active,
        )
        self._session.add(category)
        await self._session.flush()
        await self._session.refresh(category)
        return category

    async def delete(self, category: Category) -> None:
        """Delete a category row within the active transaction."""
        await self._session.delete(category)
        await self._session.flush()
