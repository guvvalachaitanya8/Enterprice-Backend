"""Product and ProductImage API endpoints."""

import uuid
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.dependencies.auth import DbSessionDep, require_roles
from app.models.user import User, UserRole
from app.schemas.auth import MessageResponse
from app.schemas.product import (
    ProductCreateRequest,
    ProductListResponse,
    ProductResponse,
    ProductSortBy,
    ProductStatusUpdateRequest,
    ProductUpdateRequest,
    SortOrder,
)
from app.schemas.product_image import (
    ProductImageCreateRequest,
    ProductImageResponse,
    ProductImageUpdateRequest,
)
from app.services.product_service import (
    ProductConflictError,
    ProductNotFoundError,
    ProductService,
    ProductValidationError,
)

router = APIRouter(prefix="/products", tags=["Products"])

CatalogManagerDep = Annotated[
    User,
    Depends(require_roles(UserRole.ADMIN, UserRole.MANAGER)),
]
AdminOnlyDep = Annotated[User, Depends(require_roles(UserRole.ADMIN))]


def get_product_service(session: DbSessionDep) -> ProductService:
    """Provide a ProductService scoped to the current request session."""
    return ProductService(session)


ProductServiceDep = Annotated[ProductService, Depends(get_product_service)]


@router.post(
    "",
    response_model=ProductResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a product (ADMIN, MANAGER)",
    responses={
        status.HTTP_400_BAD_REQUEST: {"description": "Invalid category or pricing."},
        status.HTTP_409_CONFLICT: {"description": "Duplicate SKU or slug."},
    },
)
async def create_product(
    payload: ProductCreateRequest,
    _actor: CatalogManagerDep,
    service: ProductServiceDep,
) -> ProductResponse:
    """Create a new catalogue product."""
    try:
        product = await service.create_product(payload)
    except ProductValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except ProductConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc

    return ProductResponse.model_validate(product)


@router.get(
    "",
    response_model=ProductListResponse,
    summary="Search, filter, sort, and paginate products (Public)",
    responses={
        status.HTTP_422_UNPROCESSABLE_CONTENT: {
            "description": "Invalid query parameter or price range."
        }
    },
)
async def list_products(
    service: ProductServiceDep,
    search: Annotated[str | None, Query(max_length=200)] = None,
    category_id: Annotated[uuid.UUID | None, Query()] = None,
    brand: Annotated[str | None, Query(max_length=120)] = None,
    min_price: Annotated[Decimal | None, Query(ge=0)] = None,
    max_price: Annotated[Decimal | None, Query(ge=0)] = None,
    is_featured: Annotated[bool | None, Query()] = None,
    sort_by: Annotated[ProductSortBy, Query()] = ProductSortBy.CREATED_AT,
    sort_order: Annotated[SortOrder, Query()] = SortOrder.DESC,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> ProductListResponse:
    """Return paginated active products matching the supplied filters."""
    try:
        return await service.list_products(
            search=search,
            category_id=category_id,
            brand=brand,
            min_price=min_price,
            max_price=max_price,
            is_featured=is_featured,
            sort_by=sort_by,
            sort_order=sort_order,
            page=page,
            page_size=page_size,
        )
    except ProductValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc


# Static prefix '/slug/{slug}' is registered before '/{product_id}' so FastAPI
# never attempts to parse the literal segment 'slug' as a UUID.
@router.get(
    "/slug/{slug}",
    response_model=ProductResponse,
    summary="Get active product by slug (Public)",
    responses={status.HTTP_404_NOT_FOUND: {"description": "Product not found."}},
)
async def get_product_by_slug(
    slug: str,
    service: ProductServiceDep,
) -> ProductResponse:
    """Retrieve a single active product by its unique URL slug."""
    try:
        return await service.get_public_product_response_by_slug(slug)
    except ProductNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc


@router.get(
    "/{product_id}",
    response_model=ProductResponse,
    summary="Get active product by ID (Public)",
    responses={status.HTTP_404_NOT_FOUND: {"description": "Product not found."}},
)
async def get_product(
    product_id: uuid.UUID,
    service: ProductServiceDep,
) -> ProductResponse:
    """Retrieve a single active product by UUID."""
    try:
        return await service.get_public_product_response_by_id(product_id)
    except ProductNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc


@router.patch(
    "/{product_id}",
    response_model=ProductResponse,
    summary="Update a product (ADMIN, MANAGER)",
    responses={
        status.HTTP_400_BAD_REQUEST: {"description": "Invalid category or pricing."},
        status.HTTP_404_NOT_FOUND: {"description": "Product not found."},
        status.HTTP_409_CONFLICT: {"description": "Duplicate SKU or slug."},
    },
)
async def update_product(
    product_id: uuid.UUID,
    payload: ProductUpdateRequest,
    _actor: CatalogManagerDep,
    service: ProductServiceDep,
) -> ProductResponse:
    """Partially update an existing product."""
    try:
        product = await service.update_product(product_id, payload)
    except ProductNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except ProductValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except ProductConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc

    return ProductResponse.model_validate(product)


@router.patch(
    "/{product_id}/status",
    response_model=ProductResponse,
    summary="Activate or deactivate a product (ADMIN, MANAGER)",
    responses={status.HTTP_404_NOT_FOUND: {"description": "Product not found."}},
)
async def update_product_status(
    product_id: uuid.UUID,
    payload: ProductStatusUpdateRequest,
    _actor: CatalogManagerDep,
    service: ProductServiceDep,
) -> ProductResponse:
    """Toggle a product's active visibility flag."""
    try:
        product = await service.set_product_status(
            product_id,
            is_active=payload.is_active,
        )
    except ProductNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc

    return ProductResponse.model_validate(product)


@router.delete(
    "/{product_id}",
    response_model=ProductResponse,
    summary="Soft-delete (deactivate) a product (ADMIN only)",
    responses={status.HTTP_404_NOT_FOUND: {"description": "Product not found."}},
)
async def delete_product(
    product_id: uuid.UUID,
    _actor: AdminOnlyDep,
    service: ProductServiceDep,
) -> ProductResponse:
    """Deactivate a product instead of hard-deleting future order references."""
    try:
        product = await service.set_product_status(product_id, is_active=False)
    except ProductNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc

    return ProductResponse.model_validate(product)


@router.post(
    "/{product_id}/images",
    response_model=ProductImageResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Add a product image URL (ADMIN, MANAGER)",
    responses={
        status.HTTP_404_NOT_FOUND: {"description": "Product not found."},
        status.HTTP_409_CONFLICT: {"description": "Primary image conflict."},
    },
)
async def add_product_image(
    product_id: uuid.UUID,
    payload: ProductImageCreateRequest,
    _actor: CatalogManagerDep,
    service: ProductServiceDep,
) -> ProductImageResponse:
    """Attach an ordered external image URL to a product."""
    try:
        image = await service.add_image(product_id, payload)
    except ProductNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except ProductConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc

    return ProductImageResponse.model_validate(image)


@router.get(
    "/{product_id}/images",
    response_model=list[ProductImageResponse],
    summary="List images for an active product (Public)",
    responses={status.HTTP_404_NOT_FOUND: {"description": "Product not found."}},
)
async def list_product_images(
    product_id: uuid.UUID,
    service: ProductServiceDep,
) -> list[ProductImageResponse]:
    """Return ordered image URLs attached to an active product."""
    try:
        images = await service.list_images(product_id, only_active_product=True)
    except ProductNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc

    return [ProductImageResponse.model_validate(img) for img in images]


@router.patch(
    "/{product_id}/images/{image_id}",
    response_model=ProductImageResponse,
    summary="Update a product image (ADMIN, MANAGER)",
    responses={
        status.HTTP_404_NOT_FOUND: {"description": "Product or image not found."},
        status.HTTP_409_CONFLICT: {"description": "Primary image conflict."},
    },
)
async def update_product_image(
    product_id: uuid.UUID,
    image_id: uuid.UUID,
    payload: ProductImageUpdateRequest,
    _actor: CatalogManagerDep,
    service: ProductServiceDep,
) -> ProductImageResponse:
    """Update image URL, alt text, display order, or primary image flag."""
    try:
        image = await service.update_image(product_id, image_id, payload)
    except ProductNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except ProductConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc

    return ProductImageResponse.model_validate(image)


@router.delete(
    "/{product_id}/images/{image_id}",
    response_model=MessageResponse,
    summary="Delete a product image (ADMIN, MANAGER)",
    responses={
        status.HTTP_404_NOT_FOUND: {"description": "Product or image not found."}
    },
)
async def delete_product_image(
    product_id: uuid.UUID,
    image_id: uuid.UUID,
    _actor: CatalogManagerDep,
    service: ProductServiceDep,
) -> MessageResponse:
    """Remove an image URL record from a product."""
    try:
        await service.delete_image(product_id, image_id)
    except ProductNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc

    return MessageResponse(message="Product image deleted successfully.")
