"""Business logic for hierarchical Category management."""

import math
import uuid

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.cache import CacheService, category_list_key
from app.core.slugs import slugify
from app.models.category import Category
from app.repositories.category_repository import CategoryRepository
from app.schemas.category import (
    CategoryCreateRequest,
    CategoryListResponse,
    CategoryResponse,
    CategoryUpdateRequest,
)

_MAX_HIERARCHY_DEPTH = 100


class CategoryError(Exception):
    """Base error for category domain operations."""


class CategoryNotFoundError(CategoryError):
    """Raised when a requested category does not exist."""


class CategoryConflictError(CategoryError):
    """Raised on duplicate name/slug or unsafe deletion."""


class InvalidCategoryHierarchyError(CategoryError):
    """Raised on self-parenting or circular parent relationships."""


class CategoryService:
    """Enforces category uniqueness, tree integrity, and safe deletion rules."""

    def __init__(
        self,
        session: AsyncSession,
        cache: CacheService | None = None,
    ) -> None:
        self._session = session
        self._repo = CategoryRepository(session)
        self._cache = cache or CacheService()

    async def _ensure_parent_is_valid(
        self,
        *,
        parent_id: uuid.UUID,
        category_id: uuid.UUID | None = None,
    ) -> None:
        if category_id is not None and parent_id == category_id:
            raise InvalidCategoryHierarchyError("A category cannot be its own parent.")

        parent = await self._repo.get_by_id(parent_id)
        if parent is None:
            raise CategoryNotFoundError("Parent category was not found.")

        if category_id is None:
            return

        # Walk upward through ancestors to detect cycles before updating.
        visited: set[uuid.UUID] = {category_id}
        current_id: uuid.UUID | None = parent.id
        for _ in range(_MAX_HIERARCHY_DEPTH):
            if current_id is None:
                return
            if current_id in visited:
                raise InvalidCategoryHierarchyError(
                    "Circular category hierarchy is not allowed."
                )
            visited.add(current_id)
            current = await self._repo.get_by_id(current_id)
            if current is None:
                return
            current_id = current.parent_id

        raise InvalidCategoryHierarchyError(
            "Category hierarchy exceeds maximum supported depth."
        )

    async def create_category(self, payload: CategoryCreateRequest) -> Category:
        """Create a new category with validated slug and optional parent."""
        slug = payload.slug or slugify(payload.name)

        if await self._repo.get_by_name(payload.name) is not None:
            raise CategoryConflictError("A category with this name already exists.")
        if await self._repo.get_by_slug(slug) is not None:
            raise CategoryConflictError("A category with this slug already exists.")

        if payload.parent_id is not None:
            await self._ensure_parent_is_valid(parent_id=payload.parent_id)

        try:
            category = await self._repo.create(
                name=payload.name,
                slug=slug,
                description=payload.description,
                parent_id=payload.parent_id,
                is_active=payload.is_active,
            )
            await self._session.commit()
        except IntegrityError as exc:
            await self._session.rollback()
            raise CategoryConflictError(
                "Category conflicts with an existing record."
            ) from exc

        await self._cache.invalidate_category_cache()
        return category

    async def get_category(self, category_id: uuid.UUID) -> Category:
        """Fetch a single category by ID."""
        category = await self._repo.get_by_id(category_id)
        if category is None:
            raise CategoryNotFoundError("Category was not found.")
        return category

    async def list_categories(
        self,
        *,
        parent_id: uuid.UUID | None = None,
        root_only: bool = False,
        only_active: bool = True,
        page: int = 1,
        page_size: int = 20,
    ) -> CategoryListResponse:
        """Return paginated categories optionally filtered by parent or root."""
        filter_by_parent = root_only or parent_id is not None
        effective_parent_id = None if root_only else parent_id
        cache_key = category_list_key(
            {
                "parent_id": effective_parent_id,
                "root_only": root_only,
                "only_active": only_active,
                "page": page,
                "page_size": page_size,
            }
        )
        if only_active:
            cached = await self._cache.get_json(cache_key)
            if isinstance(cached, dict):
                return CategoryListResponse.model_validate(cached)

        items, total = await self._repo.list_categories(
            parent_id=effective_parent_id,
            filter_by_parent=filter_by_parent,
            only_active=only_active,
            page=page,
            page_size=page_size,
        )
        total_pages = math.ceil(total / page_size) if total > 0 else 0
        response = CategoryListResponse(
            items=[CategoryResponse.model_validate(item) for item in items],
            total=total,
            page=page,
            page_size=page_size,
            total_pages=total_pages,
        )
        if only_active:
            await self._cache.set_json(cache_key, response.model_dump(mode="json"))
        return response

    async def update_category(
        self,
        category_id: uuid.UUID,
        payload: CategoryUpdateRequest,
    ) -> Category:
        """Partially update a category while enforcing uniqueness and tree rules."""
        category = await self.get_category(category_id)
        fields_set = payload.model_fields_set

        if "name" in fields_set and payload.name is not None:
            existing = await self._repo.get_by_name(payload.name)
            if existing is not None and existing.id != category.id:
                raise CategoryConflictError("A category with this name already exists.")
            category.name = payload.name

        if "slug" in fields_set:
            if payload.slug is None:
                raise InvalidCategoryHierarchyError("Slug cannot be null.")
            existing_slug = await self._repo.get_by_slug(payload.slug)
            if existing_slug is not None and existing_slug.id != category.id:
                raise CategoryConflictError("A category with this slug already exists.")
            category.slug = payload.slug

        if "description" in fields_set:
            category.description = payload.description

        if "parent_id" in fields_set:
            if payload.parent_id is not None:
                await self._ensure_parent_is_valid(
                    parent_id=payload.parent_id,
                    category_id=category.id,
                )
            category.parent_id = payload.parent_id

        if "is_active" in fields_set and payload.is_active is not None:
            category.is_active = payload.is_active

        try:
            await self._session.commit()
            await self._session.refresh(category)
        except IntegrityError as exc:
            await self._session.rollback()
            raise CategoryConflictError(
                "Category update conflicts with an existing record."
            ) from exc

        await self._cache.invalidate_category_cache()
        return category

    async def delete_category(self, category_id: uuid.UUID) -> None:
        """Safely delete a category only if it has no children or products."""
        category = await self.get_category(category_id)

        child_count = await self._repo.count_children(category.id)
        if child_count > 0:
            raise CategoryConflictError(
                "Cannot delete category while child categories exist."
            )

        product_count = await self._repo.count_products(category.id)
        if product_count > 0:
            raise CategoryConflictError(
                "Cannot delete category while products are assigned to it."
            )

        try:
            await self._repo.delete(category)
            await self._session.commit()
        except IntegrityError as exc:
            await self._session.rollback()
            raise CategoryConflictError(
                "Cannot delete category because dependent records exist."
            ) from exc
        await self._cache.invalidate_category_cache()
