"""Customer order history, detail, and cancellation endpoints."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.dependencies.auth import CurrentActiveUserDep, DbSessionDep
from app.models.order import OrderStatus
from app.repositories.order_repository import OrderSortField, SortDirection
from app.schemas.order import (
    OrderCancelRequest,
    OrderListResponse,
    OrderResponse,
)
from app.services.order_service import (
    OrderNotFoundError,
    OrderService,
    OrderTransitionConflictError,
)

router = APIRouter(prefix="/orders", tags=["Orders"])


def get_order_service(session: DbSessionDep) -> OrderService:
    """Provide an OrderService scoped to the current request session."""
    return OrderService(session)


OrderServiceDep = Annotated[OrderService, Depends(get_order_service)]


@router.get(
    "",
    response_model=OrderListResponse,
    summary="List the authenticated customer's orders",
)
async def list_my_orders(
    current_user: CurrentActiveUserDep,
    service: OrderServiceDep,
    order_status: Annotated[OrderStatus | None, Query(alias="status")] = None,
    sort_by: Annotated[OrderSortField, Query()] = "created_at",
    sort_dir: Annotated[SortDirection, Query()] = "desc",
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> OrderListResponse:
    """Return paginated order summaries owned by the authenticated customer."""
    return await service.list_customer_orders(
        user=current_user,
        status=order_status,
        sort_by=sort_by,
        sort_dir=sort_dir,
        page=page,
        page_size=page_size,
    )


@router.get(
    "/{order_id}",
    response_model=OrderResponse,
    summary="Retrieve details of a customer's own order",
    responses={status.HTTP_404_NOT_FOUND: {"description": "Order not found."}},
)
async def get_my_order(
    order_id: uuid.UUID,
    current_user: CurrentActiveUserDep,
    service: OrderServiceDep,
) -> OrderResponse:
    """Return full order details, item snapshots, and status history."""
    try:
        return await service.get_customer_order(user=current_user, order_id=order_id)
    except OrderNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc


@router.post(
    "/{order_id}/cancel",
    response_model=OrderResponse,
    summary="Cancel an eligible order owned by the authenticated customer",
    responses={
        status.HTTP_404_NOT_FOUND: {"description": "Order not found."},
        status.HTTP_409_CONFLICT: {
            "description": "Order status or payment status prohibits cancellation."
        },
    },
)
async def cancel_my_order(
    order_id: uuid.UUID,
    current_user: CurrentActiveUserDep,
    service: OrderServiceDep,
    payload: OrderCancelRequest | None = None,
) -> OrderResponse:
    """Cancel the caller's order and release active stock reservations."""
    reason = payload.reason if payload is not None else None
    try:
        return await service.cancel_customer_order(
            user=current_user,
            order_id=order_id,
            reason=reason,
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
