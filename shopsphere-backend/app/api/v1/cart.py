"""Authenticated shopping cart API endpoints."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status

from app.dependencies.auth import CurrentActiveUserDep, DbSessionDep
from app.schemas.cart import (
    CartItemAddRequest,
    CartItemUpdateRequest,
    CartResponse,
    CartValidationResponse,
)
from app.services.cart_service import (
    CartInsufficientStockError,
    CartItemNotFoundError,
    CartProductUnavailableError,
    CartService,
)

router = APIRouter(prefix="/cart", tags=["Shopping Cart"])


def get_cart_service(session: DbSessionDep) -> CartService:
    """Provide a CartService scoped to the current request session."""
    return CartService(session)


CartServiceDep = Annotated[CartService, Depends(get_cart_service)]


@router.get(
    "",
    response_model=CartResponse,
    summary="Retrieve the authenticated user's active cart",
)
async def get_cart(
    current_user: CurrentActiveUserDep,
    service: CartServiceDep,
) -> CartResponse:
    """Return the user's active cart (auto-created if none exists)."""
    return await service.get_cart(current_user)


@router.post(
    "/items",
    response_model=CartResponse,
    summary="Add a product to the active cart",
    responses={
        status.HTTP_404_NOT_FOUND: {"description": "Product not found or inactive."},
        status.HTTP_409_CONFLICT: {"description": "Insufficient sellable stock."},
    },
)
async def add_cart_item(
    payload: CartItemAddRequest,
    current_user: CurrentActiveUserDep,
    service: CartServiceDep,
) -> CartResponse:
    """Add a product or increment quantity without reserving inventory."""
    try:
        return await service.add_item(user=current_user, payload=payload)
    except CartProductUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except CartInsufficientStockError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc


@router.patch(
    "/items/{item_id}",
    response_model=CartResponse,
    summary="Update quantity of an item in the active cart",
    responses={
        status.HTTP_404_NOT_FOUND: {
            "description": "Cart item or active product not found."
        },
        status.HTTP_409_CONFLICT: {"description": "Insufficient sellable stock."},
    },
)
async def update_cart_item(
    item_id: uuid.UUID,
    payload: CartItemUpdateRequest,
    current_user: CurrentActiveUserDep,
    service: CartServiceDep,
) -> CartResponse:
    """Set item quantity after verifying ownership and sellable stock."""
    try:
        return await service.update_item_quantity(
            user=current_user,
            item_id=item_id,
            payload=payload,
        )
    except (CartItemNotFoundError, CartProductUnavailableError) as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except CartInsufficientStockError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc


@router.delete(
    "/items/{item_id}",
    response_model=CartResponse,
    summary="Remove an item from the active cart",
    responses={status.HTTP_404_NOT_FOUND: {"description": "Cart item not found."}},
)
async def remove_cart_item(
    item_id: uuid.UUID,
    current_user: CurrentActiveUserDep,
    service: CartServiceDep,
) -> CartResponse:
    """Delete a single item belonging to the user's active cart."""
    try:
        return await service.remove_item(user=current_user, item_id=item_id)
    except CartItemNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc


@router.delete(
    "",
    response_model=CartResponse,
    summary="Clear all items from the active cart",
)
async def clear_cart(
    current_user: CurrentActiveUserDep,
    service: CartServiceDep,
) -> CartResponse:
    """Remove all line items while preserving the active cart record."""
    return await service.clear_cart(current_user)


@router.post(
    "/validate",
    response_model=CartValidationResponse,
    summary="Validate the active cart before checkout (advisory)",
)
async def validate_cart(
    current_user: CurrentActiveUserDep,
    service: CartServiceDep,
) -> CartValidationResponse:
    """Check product status, categories, price changes, and sellable stock."""
    return await service.validate_cart(current_user)
