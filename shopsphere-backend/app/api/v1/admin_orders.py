"""Administrative order management endpoints (ADMIN, MANAGER)."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.dependencies.auth import DbSessionDep, require_roles
from app.models.order import OrderStatus
from app.models.user import User, UserRole
from app.repositories.order_repository import OrderSortField, SortDirection
from app.schemas.order import (
    AdminOrderStatusUpdateRequest,
    OrderListResponse,
    OrderResponse,
)
from app.services.order_service import (
    OrderNotFoundError,
    OrderService,
    OrderTransitionConflictError,
)

router = APIRouter(prefix="/admin/orders", tags=["Admin Orders"])

OrderStaffDep = Annotated[
    User,
    Depends(require_roles(UserRole.ADMIN, UserRole.MANAGER)),
]


def get_order_service(session: DbSessionDep) -> OrderService:
    """Provide an OrderService scoped to the current request session."""
    return OrderService(session)


OrderServiceDep = Annotated[OrderService, Depends(get_order_service)]


@router.get(
    "",
    response_model=OrderListResponse,
    summary="List all customer orders (ADMIN, MANAGER)",
)
async def list_all_orders(
    _actor: OrderStaffDep,
    service: OrderServiceDep,
    order_status: Annotated[OrderStatus | None, Query(alias="status")] = None,
    user_id: Annotated[uuid.UUID | None, Query()] = None,
    sort_by: Annotated[OrderSortField, Query()] = "created_at",
    sort_dir: Annotated[SortDirection, Query()] = "desc",
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> OrderListResponse:
    """Return paginated order summaries across all customers."""
    return await service.list_admin_orders(
        status=order_status,
        user_id=user_id,
        sort_by=sort_by,
        sort_dir=sort_dir,
        page=page,
        page_size=page_size,
    )


@router.get(
    "/{order_id}",
    response_model=OrderResponse,
    summary="Get full order details for staff (ADMIN, MANAGER)",
    responses={status.HTTP_404_NOT_FOUND: {"description": "Order not found."}},
)
async def get_order_admin(
    order_id: uuid.UUID,
    _actor: OrderStaffDep,
    service: OrderServiceDep,
) -> OrderResponse:
    """Return full order details including snapshots and immutable status history."""
    try:
        return await service.get_admin_order(order_id=order_id)
    except OrderNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc


@router.patch(
    "/{order_id}/status",
    response_model=OrderResponse,
    summary="Transition order status via state machine (ADMIN, MANAGER)",
    responses={
        status.HTTP_404_NOT_FOUND: {"description": "Order not found."},
        status.HTTP_409_CONFLICT: {
            "description": "Invalid order status transition requested."
        },
    },
)
async def update_order_status(
    order_id: uuid.UUID,
    payload: AdminOrderStatusUpdateRequest,
    actor: OrderStaffDep,
    service: OrderServiceDep,
) -> OrderResponse:
    """Apply a permitted order status transition and record immutable history."""
    try:
        return await service.update_order_status_admin(
            order_id=order_id,
            target_status=payload.status,
            actor=actor,
            reason=payload.reason,
        )
    except OrderNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except OrderTransitionConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
