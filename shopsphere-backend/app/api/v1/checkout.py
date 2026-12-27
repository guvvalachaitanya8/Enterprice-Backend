"""Authenticated checkout API endpoint."""

from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Response, status

from app.dependencies.auth import CurrentActiveUserDep, DbSessionDep
from app.schemas.checkout import CheckoutRequest
from app.schemas.order import OrderResponse
from app.services.checkout_service import (
    CheckoutConflictError,
    CheckoutEmptyCartError,
    CheckoutIdempotencyConflictError,
    CheckoutService,
    CheckoutValidationError,
)

router = APIRouter(prefix="/checkout", tags=["Checkout"])


def get_checkout_service(session: DbSessionDep) -> CheckoutService:
    """Provide a CheckoutService scoped to the current request session."""
    return CheckoutService(session)


CheckoutServiceDep = Annotated[CheckoutService, Depends(get_checkout_service)]


@router.post(
    "",
    response_model=OrderResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Convert the authenticated user's active cart into an order",
    responses={
        status.HTTP_200_OK: {
            "description": "Idempotent replay returning the originally created order."
        },
        status.HTTP_400_BAD_REQUEST: {
            "description": "Empty cart or missing/invalid Idempotency-Key header."
        },
        status.HTTP_409_CONFLICT: {
            "description": (
                "Unavailable product, insufficient stock, mixed currencies, "
                "or Idempotency-Key payload mismatch."
            )
        },
    },
)
async def checkout(
    payload: CheckoutRequest,
    response: Response,
    current_user: CurrentActiveUserDep,
    service: CheckoutServiceDep,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> OrderResponse:
    """Execute idempotent transactional checkout using database prices and stock."""
    try:
        order, is_replay = await service.checkout(
            user=current_user,
            payload=payload,
            idempotency_key=idempotency_key,
        )
    except (CheckoutValidationError, CheckoutEmptyCartError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except (CheckoutIdempotencyConflictError, CheckoutConflictError) as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc

    if is_replay:
        response.status_code = status.HTTP_200_OK
    return order
