"""Authenticated customer payment creation, verification, and history routes."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response, status

from app.dependencies.auth import CurrentActiveUserDep, DbSessionDep
from app.models.user import UserRole
from app.schemas.payment import (
    CreatePaymentOrderRequest,
    CreatePaymentOrderResponse,
    PaymentListResponse,
    PaymentResponse,
    VerifyPaymentRequest,
)
from app.services.payment_service import (
    PaymentConflictError,
    PaymentNotFoundError,
    PaymentService,
    PaymentValidationError,
)
from app.services.payment_verification_service import (
    PaymentVerificationError,
    PaymentVerificationService,
)
from app.services.razorpay_service import (
    RazorpayConfigurationError,
    RazorpayGatewayError,
    RazorpayService,
)

router = APIRouter(prefix="/payments", tags=["Payments"])


def get_razorpay_service() -> RazorpayService:
    """Provide the Razorpay gateway client (overridable in tests)."""
    return RazorpayService()


RazorpayServiceDep = Annotated[RazorpayService, Depends(get_razorpay_service)]


def get_payment_service(
    session: DbSessionDep,
    razorpay: RazorpayServiceDep,
) -> PaymentService:
    """Provide a PaymentService scoped to the current request session."""
    return PaymentService(session, razorpay=razorpay)


def get_payment_verification_service(
    session: DbSessionDep,
    razorpay: RazorpayServiceDep,
) -> PaymentVerificationService:
    """Provide a PaymentVerificationService scoped to the current session."""
    return PaymentVerificationService(session, razorpay=razorpay)


PaymentServiceDep = Annotated[PaymentService, Depends(get_payment_service)]
VerificationServiceDep = Annotated[
    PaymentVerificationService,
    Depends(get_payment_verification_service),
]


@router.post(
    "/create-order",
    response_model=CreatePaymentOrderResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a Razorpay order for an existing unpaid order",
    responses={
        status.HTTP_200_OK: {"description": "Idempotent replay of existing order."},
        status.HTTP_400_BAD_REQUEST: {"description": "Missing/invalid header."},
        status.HTTP_404_NOT_FOUND: {"description": "Order not found."},
        status.HTTP_409_CONFLICT: {
            "description": "Order cancelled, already paid, or idempotency mismatch."
        },
        status.HTTP_502_BAD_GATEWAY: {"description": "Gateway request failed."},
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "description": "Razorpay credentials not configured."
        },
    },
)
async def create_payment_order(
    payload: CreatePaymentOrderRequest,
    response: Response,
    current_user: CurrentActiveUserDep,
    service: PaymentServiceDep,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> CreatePaymentOrderResponse:
    """Create a Razorpay payment order using strictly database-stored totals."""
    try:
        result, is_replay = await service.create_payment_order(
            user=current_user,
            payload=payload,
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
    return result


@router.post(
    "/verify",
    response_model=PaymentResponse,
    summary="Verify Razorpay payment signature and confirm order/stock",
    responses={
        status.HTTP_400_BAD_REQUEST: {"description": "Verification failed."},
        status.HTTP_404_NOT_FOUND: {"description": "Payment not found."},
        status.HTTP_409_CONFLICT: {"description": "Conflicting gateway payment ID."},
        status.HTTP_502_BAD_GATEWAY: {"description": "Gateway fetch failed."},
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "description": "Razorpay credentials not configured."
        },
    },
)
async def verify_payment(
    payload: VerifyPaymentRequest,
    current_user: CurrentActiveUserDep,
    service: VerificationServiceDep,
) -> PaymentResponse:
    """Verify HMAC-SHA256 signature and authoritative Razorpay payment state."""
    try:
        return await service.verify_payment(user=current_user, payload=payload)
    except PaymentVerificationError as exc:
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


# Static '/me' route MUST precede '/{payment_id}'.
@router.get(
    "/me",
    response_model=PaymentListResponse,
    summary="List payments belonging to the authenticated customer",
)
async def list_my_payments(
    current_user: CurrentActiveUserDep,
    service: PaymentServiceDep,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> PaymentListResponse:
    """Return paginated payment records owned by the caller."""
    return await service.list_my_payments(
        user=current_user,
        page=page,
        page_size=page_size,
    )


@router.get(
    "/{payment_id}",
    response_model=PaymentResponse,
    summary="Retrieve details of a payment record",
    responses={status.HTTP_404_NOT_FOUND: {"description": "Payment not found."}},
)
async def get_payment(
    payment_id: uuid.UUID,
    current_user: CurrentActiveUserDep,
    service: PaymentServiceDep,
) -> PaymentResponse:
    """Return a customer's own payment (or any payment for ADMIN/MANAGER)."""
    scoped_user = (
        None
        if current_user.role in {UserRole.ADMIN, UserRole.MANAGER}
        else current_user
    )
    try:
        return await service.get_payment_detail(
            payment_id=payment_id,
            user=scoped_user,
        )
    except PaymentNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
