"""Inventory management and stock reservation API endpoints."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.dependencies.auth import (
    CurrentActiveUserDep,
    DbSessionDep,
    require_roles,
)
from app.models.user import User, UserRole
from app.schemas.inventory import (
    InventoryAdjustRequest,
    InventoryInitializeRequest,
    InventoryResponse,
    LowStockListResponse,
)
from app.schemas.reservation import (
    ReservationListResponse,
    ReservationResponse,
    ReserveStockRequest,
)
from app.services.inventory_service import (
    InventoryConflictError,
    InventoryNotFoundError,
    InventoryService,
    InventoryValidationError,
)
from app.services.reservation_service import (
    InsufficientStockError,
    ReservationConflictError,
    ReservationForbiddenError,
    ReservationNotFoundError,
    ReservationService,
)

router = APIRouter(prefix="/inventory", tags=["Inventory"])

InventoryManagerDep = Annotated[
    User,
    Depends(require_roles(UserRole.ADMIN, UserRole.MANAGER)),
]


def get_inventory_service(session: DbSessionDep) -> InventoryService:
    """Provide an InventoryService scoped to the current request session."""
    return InventoryService(session)


def get_reservation_service(session: DbSessionDep) -> ReservationService:
    """Provide a ReservationService scoped to the current request session."""
    return ReservationService(session)


InventoryServiceDep = Annotated[InventoryService, Depends(get_inventory_service)]
ReservationServiceDep = Annotated[
    ReservationService,
    Depends(get_reservation_service),
]


# Static paths MUST be registered before '/{product_id}' routes so FastAPI does
# not attempt to parse 'low-stock' or 'reservations' as a UUID.
@router.get(
    "/low-stock",
    response_model=LowStockListResponse,
    summary="List low-stock inventory items (ADMIN, MANAGER)",
)
async def list_low_stock(
    _actor: InventoryManagerDep,
    service: InventoryServiceDep,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> LowStockListResponse:
    """Return paginated inventory records where sellable_stock <= reorder_level."""
    return await service.list_low_stock(page=page, page_size=page_size)


@router.get(
    "/reservations/me",
    response_model=ReservationListResponse,
    summary="List current user's stock reservations",
)
async def list_my_reservations(
    current_user: CurrentActiveUserDep,
    service: ReservationServiceDep,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> ReservationListResponse:
    """Return paginated stock reservations owned by the authenticated user."""
    return await service.list_my_reservations(
        user=current_user,
        page=page,
        page_size=page_size,
    )


@router.post(
    "/reservations/{reservation_id}/confirm",
    response_model=ReservationResponse,
    summary="Confirm an active stock reservation",
    responses={
        status.HTTP_403_FORBIDDEN: {"description": "Not owner or admin/manager."},
        status.HTTP_404_NOT_FOUND: {"description": "Reservation not found."},
        status.HTTP_409_CONFLICT: {
            "description": "Reservation expired or invalid status transition."
        },
    },
)
async def confirm_reservation(
    reservation_id: uuid.UUID,
    current_user: CurrentActiveUserDep,
    service: ReservationServiceDep,
) -> ReservationResponse:
    """Transition an ACTIVE reservation to CONFIRMED and deduct stock."""
    try:
        reservation = await service.confirm_reservation(
            reservation_id=reservation_id,
            actor=current_user,
        )
    except ReservationForbiddenError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc
    except ReservationNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except ReservationConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc

    return ReservationResponse.model_validate(reservation)


@router.post(
    "/reservations/{reservation_id}/release",
    response_model=ReservationResponse,
    summary="Release an active stock reservation",
    responses={
        status.HTTP_403_FORBIDDEN: {"description": "Not owner or admin/manager."},
        status.HTTP_404_NOT_FOUND: {"description": "Reservation not found."},
        status.HTTP_409_CONFLICT: {
            "description": "Reservation is not in ACTIVE status."
        },
    },
)
async def release_reservation(
    reservation_id: uuid.UUID,
    current_user: CurrentActiveUserDep,
    service: ReservationServiceDep,
) -> ReservationResponse:
    """Transition an ACTIVE reservation to RELEASED and free reserved stock."""
    try:
        reservation = await service.release_reservation(
            reservation_id=reservation_id,
            actor=current_user,
        )
    except ReservationForbiddenError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc
    except ReservationNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except ReservationConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc

    return ReservationResponse.model_validate(reservation)


@router.post(
    "/{product_id}/initialize",
    response_model=InventoryResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Initialize inventory for a product (ADMIN, MANAGER)",
    responses={
        status.HTTP_400_BAD_REQUEST: {"description": "Referenced product missing."},
        status.HTTP_409_CONFLICT: {"description": "Inventory already initialized."},
    },
)
async def initialize_inventory(
    product_id: uuid.UUID,
    payload: InventoryInitializeRequest,
    actor: InventoryManagerDep,
    service: InventoryServiceDep,
) -> InventoryResponse:
    """Create the single inventory record for a product."""
    try:
        inventory = await service.initialize_inventory(
            product_id=product_id,
            payload=payload,
            actor_user_id=actor.id,
        )
    except InventoryValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except InventoryConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc

    return InventoryResponse.model_validate(inventory)


@router.get(
    "/{product_id}",
    response_model=InventoryResponse,
    summary="Get inventory state for a product (ADMIN, MANAGER)",
    responses={status.HTTP_404_NOT_FOUND: {"description": "Inventory not found."}},
)
async def get_inventory(
    product_id: uuid.UUID,
    _actor: InventoryManagerDep,
    service: InventoryServiceDep,
) -> InventoryResponse:
    """Retrieve physical, reserved, and sellable stock for a product."""
    try:
        inventory = await service.get_inventory(product_id)
    except InventoryNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc

    return InventoryResponse.model_validate(inventory)


@router.post(
    "/{product_id}/adjust",
    response_model=InventoryResponse,
    summary="Manually adjust product inventory (ADMIN, MANAGER)",
    responses={
        status.HTTP_400_BAD_REQUEST: {"description": "Invalid adjustment."},
        status.HTTP_404_NOT_FOUND: {"description": "Inventory not found."},
        status.HTTP_409_CONFLICT: {
            "description": "Adjustment conflicts with reserved stock."
        },
    },
)
async def adjust_inventory(
    product_id: uuid.UUID,
    payload: InventoryAdjustRequest,
    actor: InventoryManagerDep,
    service: InventoryServiceDep,
) -> InventoryResponse:
    """Add, remove, or set physical stock with mandatory audit reason."""
    try:
        inventory = await service.adjust_inventory(
            product_id=product_id,
            payload=payload,
            actor_user_id=actor.id,
        )
    except InventoryNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except InventoryValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except InventoryConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc

    return InventoryResponse.model_validate(inventory)


@router.post(
    "/{product_id}/reserve",
    response_model=ReservationResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Reserve sellable stock for the authenticated user",
    responses={
        status.HTTP_404_NOT_FOUND: {"description": "Inventory not found."},
        status.HTTP_409_CONFLICT: {
            "description": "Insufficient stock or idempotency key mismatch."
        },
    },
)
async def reserve_stock(
    product_id: uuid.UUID,
    payload: ReserveStockRequest,
    current_user: CurrentActiveUserDep,
    service: ReservationServiceDep,
) -> ReservationResponse:
    """Atomically reserve sellable stock using row-level locking."""
    try:
        reservation = await service.reserve_stock(
            product_id=product_id,
            payload=payload,
            user=current_user,
        )
    except ReservationNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except (InsufficientStockError, ReservationConflictError) as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc

    return ReservationResponse.model_validate(reservation)
