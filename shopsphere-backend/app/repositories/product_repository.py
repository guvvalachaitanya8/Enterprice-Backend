"""Database repository for Product and ProductImage persistence and queries."""

import uuid
from decimal import Decimal

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.slugs import escape_like_pattern
from app.models.product import Product
from app.models.product_image import ProductImage
from app.schemas.product import ProductSortBy, SortOrder


class ProductRepository:
    """Encapsulates parameterized async SQLAlchemy queries for catalogue items."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_by_id(
        self,
        product_id: uuid.UUID,
        *,
        only_active: bool = False,
    ) -> Product | None:
        """Fetch a product by UUID with eager-loaded ordered images."""
        conditions = [Product.id == product_id]
        if only_active:
            conditions.append(Product.is_active.is_(True))

        stmt = select(Product).options(selectinload(Product.images)).where(*conditions)
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_slug(
        self,
        slug: str,
        *,
        only_active: bool = False,
    ) -> Product | None:
        """Fetch a product by unique slug with eager-loaded ordered images."""
        conditions = [Product.slug == slug]
        if only_active:
            conditions.append(Product.is_active.is_(True))

        stmt = select(Product).options(selectinload(Product.images)).where(*conditions)
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_sku(self, sku: str) -> Product | None:
        """Fetch a product by normalized SKU."""
        result = await self._session.execute(select(Product).where(Product.sku == sku))
        return result.scalar_one_or_none()

    async def list_products(
        self,
        *,
        search: str | None = None,
        category_id: uuid.UUID | None = None,
        brand: str | None = None,
        min_price: Decimal | None = None,
        max_price: Decimal | None = None,
        is_featured: bool | None = None,
        only_active: bool = True,
        sort_by: ProductSortBy = ProductSortBy.CREATED_AT,
        sort_order: SortOrder = SortOrder.DESC,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[Product], int]:
        """Search, filter, sort deterministically, and paginate catalogue products."""
        conditions = []
        if only_active:
            conditions.append(Product.is_active.is_(True))

        if search and search.strip():
            escaped = escape_like_pattern(search.strip())
            pattern = f"%{escaped}%"
            conditions.append(
                or_(
                    Product.name.ilike(pattern, escape="\\"),
                    Product.short_description.ilike(pattern, escape="\\"),
                    Product.description.ilike(pattern, escape="\\"),
                )
            )

        if category_id is not None:
            conditions.append(Product.category_id == category_id)

        if brand and brand.strip():
            conditions.append(func.lower(Product.brand) == brand.strip().lower())

        if min_price is not None:
            conditions.append(Product.price >= min_price)

        if max_price is not None:
            conditions.append(Product.price <= max_price)

        if is_featured is not None:
            conditions.append(Product.is_featured.is_(is_featured))

        count_stmt = select(func.count(Product.id)).where(*conditions)
        total = int((await self._session.execute(count_stmt)).scalar_one())

        sort_column_map = {
            ProductSortBy.PRICE: Product.price,
            ProductSortBy.NAME: Product.name,
            ProductSortBy.CREATED_AT: Product.created_at,
        }
        sort_column = sort_column_map[sort_by]
        if sort_order == SortOrder.ASC:
            order_by = (sort_column.asc(), Product.id.asc())
        else:
            order_by = (sort_column.desc(), Product.id.desc())

        offset = (page - 1) * page_size
        items_stmt = (
            select(Product)
            .options(selectinload(Product.images))
            .where(*conditions)
            .order_by(*order_by)
            .offset(offset)
            .limit(page_size)
        )
        items = list((await self._session.execute(items_stmt)).scalars().all())
        return items, total

    async def create(
        self,
        *,
        name: str,
        slug: str,
        description: str,
        short_description: str,
        sku: str,
        category_id: uuid.UUID,
        price: Decimal,
        compare_at_price: Decimal | None,
        currency: str,
        brand: str | None,
        is_active: bool,
        is_featured: bool,
    ) -> Product:
        """Insert a new product record and flush so generated fields populate."""
        product = Product(
            name=name,
            slug=slug,
            description=description,
            short_description=short_description,
            sku=sku,
            category_id=category_id,
            price=price,
            compare_at_price=compare_at_price,
            currency=currency,
            brand=brand,
            is_active=is_active,
            is_featured=is_featured,
        )
        self._session.add(product)
        await self._session.flush()
        return product

    async def list_images(self, product_id: uuid.UUID) -> list[ProductImage]:
        """List all images for a product ordered by display_order and created_at."""
        stmt = (
            select(ProductImage)
            .where(ProductImage.product_id == product_id)
            .order_by(ProductImage.display_order.asc(), ProductImage.created_at.asc())
        )
        return list((await self._session.execute(stmt)).scalars().all())

    async def get_image_by_id(
        self,
        product_id: uuid.UUID,
        image_id: uuid.UUID,
    ) -> ProductImage | None:
        """Fetch an image scoped strictly to ``product_id``."""
        stmt = select(ProductImage).where(
            ProductImage.id == image_id,
            ProductImage.product_id == product_id,
        )
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def clear_primary_image(
        self,
        product_id: uuid.UUID,
        *,
        exclude_image_id: uuid.UUID | None = None,
    ) -> None:
        """Unset ``is_primary`` on all existing primary images for a product."""
        conditions = [
            ProductImage.product_id == product_id,
            ProductImage.is_primary.is_(True),
        ]
        if exclude_image_id is not None:
            conditions.append(ProductImage.id != exclude_image_id)

        stmt = update(ProductImage).where(*conditions).values(is_primary=False)
        await self._session.execute(stmt)
        await self._session.flush()

    async def create_image(
        self,
        *,
        product_id: uuid.UUID,
        image_url: str,
        alt_text: str | None,
        display_order: int,
        is_primary: bool,
    ) -> ProductImage:
        """Attach a new image URL record to a product."""
        image = ProductImage(
            product_id=product_id,
            image_url=image_url,
            alt_text=alt_text,
            display_order=display_order,
            is_primary=is_primary,
        )
        self._session.add(image)
        await self._session.flush()
        await self._session.refresh(image)
        return image

    async def delete_image(self, image: ProductImage) -> None:
        """Delete a product image record within the active transaction."""
        await self._session.delete(image)
        await self._session.flush()
