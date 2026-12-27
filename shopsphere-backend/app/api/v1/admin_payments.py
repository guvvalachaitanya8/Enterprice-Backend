"""Administrative payment inspection and refund endpoints (ADMIN, MANAGER)."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response, status

from app.api.v1.payments import PaymentServiceDep, RazorpayServiceDep
from app.dependencies.auth import DbSessionDep, require_roles
from app.models.payment import PaymentRecordStatus
from app.models.user import User, UserRole
from app.schemas.payment import PaymentListResponse
from app.schemas.refund import CreateRefundRequest, RefundResponse
from app.services.payment_service import (
    PaymentConflictError,
    PaymentNotFoundError,
    PaymentValidationError,
)
from app.services.razorpay_service import (
    RazorpayConfigurationError,
    RazorpayGatewayError,
)
from app.services.refund_service import RefundService

# Note: refund endpoint is mounted directly at /api/v1/payments/{payment_id}/refund
# while admin listing lives at /api/v1/admin/payments.
router = APIRouter(tags=["Admin Payments"])

PaymentStaffDep = Annotated[
    User,
    Depends(require_roles(UserRole.ADMIN, UserRole.MANAGER)),
]


def get_refund_service(
    session: DbSessionDep,
    razorpay: RazorpayServiceDep,
) -> RefundService:
    """Provide a RefundService scoped to the current request session."""
    return RefundService(session, razorpay=razorpay)


RefundServiceDep = Annotated[RefundService, Depends(get_refund_service)]


@router.get(
    "/admin/payments",
    response_model=PaymentListResponse,
    summary="List payment records across all customers (ADMIN, MANAGER)",
)
async def list_admin_payments(
    _actor: PaymentStaffDep,
    service: PaymentServiceDep,
    order_id: Annotated[uuid.UUID | None, Query()] = None,
    payment_status: Annotated[PaymentRecordStatus | None, Query(alias="status")] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> PaymentListResponse:
    """Return paginated payment metadata without exposing gateway secrets."""
    return await service.list_admin_payments(
        order_id=order_id,
        status=payment_status,
        page=page,
        page_size=page_size,
    )


@router.post(
    "/payments/{payment_id}/refund",
    response_model=RefundResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Initiate a partial or full refund (ADMIN, MANAGER)",
    responses={
        status.HTTP_200_OK: {"description": "Idempotent replay of existing refund."},
        status.HTTP_400_BAD_REQUEST: {"description": "Missing/invalid header."},
        status.HTTP_404_NOT_FOUND: {"description": "Payment not found."},
        status.HTTP_409_CONFLICT: {
            "description": "Uncaptured payment or amount exceeds refundable balance."
        },
        status.HTTP_502_BAD_GATEWAY: {"description": "Gateway refund request failed."},
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "description": "Razorpay credentials not configured."
        },
    },
)
async def refund_payment(
    payment_id: uuid.UUID,
    payload: CreateRefundRequest,
    response: Response,
    actor: PaymentStaffDep,
    service: RefundServiceDep,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> RefundResponse:
    """Create a partial or full refund against a captured Razorpay payment."""
    try:
        refund, is_replay = await service.create_refund(
            payment_id=payment_id,
            payload=payload,
            actor=actor,
            idempotency_key=idempotency_key,
        )
    except PaymentValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except PaymentNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except PaymentConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    except RazorpayConfigurationError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except RazorpayGatewayError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc

    if is_replay:
        response.status_code = status.HTTP_200_OK
    return refund
