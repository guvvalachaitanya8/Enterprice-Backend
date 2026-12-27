"""Business logic for Product and ProductImage catalogue operations."""

import math
import uuid
from decimal import Decimal

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.cache import (
    FEATURED_PRODUCTS_KEY,
    CacheService,
    product_detail_key,
    product_list_key,
    product_slug_key,
)
from app.core.slugs import slugify
from app.models.product import Product
from app.models.product_image import ProductImage
from app.repositories.category_repository import CategoryRepository
from app.repositories.product_repository import ProductRepository
from app.schemas.product import (
    ProductCreateRequest,
    ProductListResponse,
    ProductResponse,
    ProductSortBy,
    ProductUpdateRequest,
    SortOrder,
)
from app.schemas.product_image import (
    ProductImageCreateRequest,
    ProductImageUpdateRequest,
)


class ProductError(Exception):
    """Base error for product domain operations."""


class ProductNotFoundError(ProductError):
    """Raised when a product or product image cannot be found."""


class ProductConflictError(ProductError):
    """Raised on duplicate SKU/slug or conflicting constraints."""


class ProductValidationError(ProductError):
    """Raised when business validation fails (e.g., invalid category or prices)."""


class ProductService:
    """Enforces product pricing, uniqueness, soft deletion, and image rules."""

    def __init__(
        self,
        session: AsyncSession,
        cache: CacheService | None = None,
    ) -> None:
        self._session = session
        self._repo = ProductRepository(session)
        self._category_repo = CategoryRepository(session)
        self._cache = cache or CacheService()

    async def _require_category(self, category_id: uuid.UUID) -> None:
        category = await self._category_repo.get_by_id(category_id)
        if category is None:
            raise ProductValidationError("Referenced category does not exist.")

    def _validate_price_relationship(
        self,
        *,
        price: Decimal,
        compare_at_price: Decimal | None,
    ) -> None:
        if price <= 0:
            raise ProductValidationError("Product price must be greater than zero.")
        if compare_at_price is not None and compare_at_price < price:
            raise ProductValidationError(
                "compare_at_price must be greater than or equal to price."
            )

    async def create_product(self, payload: ProductCreateRequest) -> Product:
        """Create a new product after verifying category, SKU, slug, and prices."""
        slug = payload.slug or slugify(payload.name)

        await self._require_category(payload.category_id)
        if await self._repo.get_by_sku(payload.sku) is not None:
            raise ProductConflictError("A product with this SKU already exists.")
        if await self._repo.get_by_slug(slug) is not None:
            raise ProductConflictError("A product with this slug already exists.")

        self._validate_price_relationship(
            price=payload.price,
            compare_at_price=payload.compare_at_price,
        )

        try:
            product = await self._repo.create(
                name=payload.name,
                slug=slug,
                description=payload.description,
                short_description=payload.short_description,
                sku=payload.sku,
                category_id=payload.category_id,
                price=payload.price,
                compare_at_price=payload.compare_at_price,
                currency=payload.currency,
                brand=payload.brand,
                is_active=payload.is_active,
                is_featured=payload.is_featured,
            )
            await self._session.commit()
        except IntegrityError as exc:
            await self._session.rollback()
            raise ProductConflictError(
                "Product conflicts with an existing record."
            ) from exc

        loaded = await self._repo.get_by_id(product.id)
        if loaded is None:
            raise ProductNotFoundError("Product was not found.")
        await self._cache.invalidate_product_cache(
            product_id=loaded.id,
            slugs=(loaded.slug,),
        )
        return loaded

    async def get_product_by_id(
        self,
        product_id: uuid.UUID,
        *,
        only_active: bool = True,
    ) -> Product:
        """Fetch a product by UUID."""
        product = await self._repo.get_by_id(product_id, only_active=only_active)
        if product is None:
            raise ProductNotFoundError("Product was not found.")
        return product

    async def get_product_by_slug(
        self,
        slug: str,
        *,
        only_active: bool = True,
    ) -> Product:
        """Fetch a product by URL slug."""
        product = await self._repo.get_by_slug(
            slug.strip().lower(),
            only_active=only_active,
        )
        if product is None:
            raise ProductNotFoundError("Product was not found.")
        return product

    async def get_public_product_response_by_id(
        self,
        product_id: uuid.UUID,
    ) -> ProductResponse:
        """Return cached public product detail by UUID, falling back to PostgreSQL."""
        cache_key = product_detail_key(product_id)
        cached = await self._cache.get_json(cache_key)
        if isinstance(cached, dict):
            return ProductResponse.model_validate(cached)

        product = await self.get_product_by_id(product_id, only_active=True)
        response = ProductResponse.model_validate(product)
        await self._cache.set_json(cache_key, response.model_dump(mode="json"))
        return response

    async def get_public_product_response_by_slug(self, slug: str) -> ProductResponse:
        """Return cached public product detail by slug, falling back to PostgreSQL."""
        normalized = slug.strip().lower()
        cache_key = product_slug_key(normalized)
        cached = await self._cache.get_json(cache_key)
        if isinstance(cached, dict):
            return ProductResponse.model_validate(cached)

        product = await self.get_product_by_slug(normalized, only_active=True)
        response = ProductResponse.model_validate(product)
        await self._cache.set_json(cache_key, response.model_dump(mode="json"))
        return response

    async def list_products(
        self,
        *,
        search: str | None = None,
        category_id: uuid.UUID | None = None,
        brand: str | None = None,
        min_price: Decimal | None = None,
        max_price: Decimal | None = None,
        is_featured: bool | None = None,
        sort_by: ProductSortBy = ProductSortBy.CREATED_AT,
        sort_order: SortOrder = SortOrder.DESC,
        page: int = 1,
        page_size: int = 20,
    ) -> ProductListResponse:
        """Search, filter, sort, and paginate active public catalogue products."""
        if min_price is not None and max_price is not None and min_price > max_price:
            raise ProductValidationError(
                "min_price must be less than or equal to max_price."
            )

        is_default_featured = (
            is_featured is True
            and search is None
            and category_id is None
            and brand is None
            and min_price is None
            and max_price is None
            and sort_by == ProductSortBy.CREATED_AT
            and sort_order == SortOrder.DESC
            and page == 1
            and page_size == 20
        )
        cache_key = (
            FEATURED_PRODUCTS_KEY
            if is_default_featured
            else product_list_key(
                {
                    "search": search,
                    "category_id": category_id,
                    "brand": brand,
                    "min_price": min_price,
                    "max_price": max_price,
                    "is_featured": is_featured,
                    "sort_by": sort_by.value,
                    "sort_order": sort_order.value,
                    "page": page,
                    "page_size": page_size,
                }
            )
        )
        cached = await self._cache.get_json(cache_key)
        if isinstance(cached, dict):
            return ProductListResponse.model_validate(cached)

        items, total = await self._repo.list_products(
            search=search,
            category_id=category_id,
            brand=brand,
            min_price=min_price,
            max_price=max_price,
            is_featured=is_featured,
            only_active=True,
            sort_by=sort_by,
            sort_order=sort_order,
            page=page,
            page_size=page_size,
        )
        total_pages = math.ceil(total / page_size) if total > 0 else 0
        response = ProductListResponse(
            items=[ProductResponse.model_validate(item) for item in items],
            total=total,
            page=page,
            page_size=page_size,
            total_pages=total_pages,
        )
        await self._cache.set_json(cache_key, response.model_dump(mode="json"))
        return response

    async def update_product(
        self,
        product_id: uuid.UUID,
        payload: ProductUpdateRequest,
    ) -> Product:
        """Partially update a product while enforcing pricing and uniqueness rules."""
        product = await self.get_product_by_id(product_id, only_active=False)
        previous_slug = product.slug
        fields_set = payload.model_fields_set

        if "category_id" in fields_set:
            if payload.category_id is None:
                raise ProductValidationError("category_id cannot be null.")
            await self._require_category(payload.category_id)
            product.category_id = payload.category_id

        if "sku" in fields_set:
            if payload.sku is None:
                raise ProductValidationError("sku cannot be null.")
            existing_sku = await self._repo.get_by_sku(payload.sku)
            if existing_sku is not None and existing_sku.id != product.id:
                raise ProductConflictError("A product with this SKU already exists.")
            product.sku = payload.sku

        if "slug" in fields_set:
            if payload.slug is None:
                raise ProductValidationError("slug cannot be null.")
            existing_slug = await self._repo.get_by_slug(payload.slug)
            if existing_slug is not None and existing_slug.id != product.id:
                raise ProductConflictError("A product with this slug already exists.")
            product.slug = payload.slug

        if "name" in fields_set and payload.name is not None:
            product.name = payload.name
        if "description" in fields_set and payload.description is not None:
            product.description = payload.description
        if "short_description" in fields_set and payload.short_description is not None:
            product.short_description = payload.short_description
        if "currency" in fields_set and payload.currency is not None:
            product.currency = payload.currency
        if "brand" in fields_set:
            product.brand = payload.brand
        if "is_active" in fields_set and payload.is_active is not None:
            product.is_active = payload.is_active
        if "is_featured" in fields_set and payload.is_featured is not None:
            product.is_featured = payload.is_featured

        new_price = (
            payload.price
            if "price" in fields_set and payload.price is not None
            else product.price
        )
        new_compare_at = (
            payload.compare_at_price
            if "compare_at_price" in fields_set
            else product.compare_at_price
        )
        self._validate_price_relationship(
            price=new_price,
            compare_at_price=new_compare_at,
        )
        product.price = new_price
        product.compare_at_price = new_compare_at

        try:
            await self._session.commit()
        except IntegrityError as exc:
            await self._session.rollback()
            raise ProductConflictError(
                "Product update conflicts with an existing record."
            ) from exc

        updated = await self.get_product_by_id(product.id, only_active=False)
        await self._cache.invalidate_product_cache(
            product_id=updated.id,
            slugs=(previous_slug, updated.slug),
        )
        return updated

    async def set_product_status(
        self,
        product_id: uuid.UUID,
        *,
        is_active: bool,
    ) -> Product:
        """Activate or deactivate (soft-delete) a product."""
        product = await self.get_product_by_id(product_id, only_active=False)
        product.is_active = is_active
        await self._session.commit()
        updated = await self.get_product_by_id(product.id, only_active=False)
        await self._cache.invalidate_product_cache(
            product_id=updated.id,
            slugs=(updated.slug,),
        )
        return updated

    async def add_image(
        self,
        product_id: uuid.UUID,
        payload: ProductImageCreateRequest,
    ) -> ProductImage:
        """Add an image URL to a product, maintaining a single primary image."""
        product = await self.get_product_by_id(product_id, only_active=False)

        if payload.is_primary:
            await self._repo.clear_primary_image(product_id)

        try:
            image = await self._repo.create_image(
                product_id=product_id,
                image_url=payload.image_url,
                alt_text=payload.alt_text,
                display_order=payload.display_order,
                is_primary=payload.is_primary,
            )
            await self._session.commit()
        except IntegrityError as exc:
            await self._session.rollback()
            raise ProductConflictError(
                "Conflicting primary image state for this product."
            ) from exc

        await self._cache.invalidate_product_cache(
            product_id=product.id,
            slugs=(product.slug,),
        )
        return image

    async def list_images(
        self,
        product_id: uuid.UUID,
        *,
        only_active_product: bool = True,
    ) -> list[ProductImage]:
        """List ordered images belonging to a product."""
        await self.get_product_by_id(product_id, only_active=only_active_product)
        return await self._repo.list_images(product_id)

    async def update_image(
        self,
        product_id: uuid.UUID,
        image_id: uuid.UUID,
        payload: ProductImageUpdateRequest,
    ) -> ProductImage:
        """Update image metadata, ordering, or primary selection atomically."""
        product = await self.get_product_by_id(product_id, only_active=False)
        image = await self._repo.get_image_by_id(product_id, image_id)
        if image is None:
            raise ProductNotFoundError("Product image was not found.")

        fields_set = payload.model_fields_set
        if "image_url" in fields_set and payload.image_url is not None:
            image.image_url = payload.image_url
        if "alt_text" in fields_set:
            image.alt_text = payload.alt_text
        if "display_order" in fields_set and payload.display_order is not None:
            image.display_order = payload.display_order

        if "is_primary" in fields_set and payload.is_primary is not None:
            if payload.is_primary:
                await self._repo.clear_primary_image(
                    product_id,
                    exclude_image_id=image.id,
                )
            image.is_primary = payload.is_primary

        try:
            await self._session.commit()
            await self._session.refresh(image)
        except IntegrityError as exc:
            await self._session.rollback()
            raise ProductConflictError(
                "Conflicting primary image state for this product."
            ) from exc

        await self._cache.invalidate_product_cache(
            product_id=product.id,
            slugs=(product.slug,),
        )
        return image

    async def delete_image(
        self,
        product_id: uuid.UUID,
        image_id: uuid.UUID,
    ) -> None:
        """Remove an image record from a product."""
        product = await self.get_product_by_id(product_id, only_active=False)
        image = await self._repo.get_image_by_id(product_id, image_id)
        if image is None:
            raise ProductNotFoundError("Product image was not found.")
        await self._repo.delete_image(image)
        await self._session.commit()
        await self._cache.invalidate_product_cache(
            product_id=product.id,
            slugs=(product.slug,),
        )
