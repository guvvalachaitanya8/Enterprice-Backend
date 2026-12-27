"""Razorpay webhook ingestion endpoint verifying exact raw request bytes."""

from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status

from app.api.v1.payments import RazorpayServiceDep
from app.dependencies.auth import DbSessionDep
from app.schemas.payment import WebhookAckResponse
from app.services.razorpay_service import RazorpayConfigurationError
from app.services.webhook_service import (
    WebhookPayloadError,
    WebhookService,
    WebhookSignatureError,
)

router = APIRouter(prefix="/webhooks", tags=["Webhooks"])


def get_webhook_service(
    session: DbSessionDep,
    razorpay: RazorpayServiceDep,
) -> WebhookService:
    """Provide a WebhookService scoped to the current request session."""
    return WebhookService(session, razorpay=razorpay)


WebhookServiceDep = Annotated[WebhookService, Depends(get_webhook_service)]


@router.post(
    "/razorpay",
    response_model=WebhookAckResponse,
    summary="Receive and verify Razorpay webhook events",
    responses={
        status.HTTP_400_BAD_REQUEST: {
            "description": "Invalid signature or malformed webhook payload."
        },
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "description": "Razorpay webhook secret not configured."
        },
    },
)
async def razorpay_webhook(
    request: Request,
    service: WebhookServiceDep,
    signature: Annotated[
        str | None,
        Header(alias="X-Razorpay-Signature"),
    ] = None,
    event_id: Annotated[
        str | None,
        Header(alias="X-Razorpay-Event-Id"),
    ] = None,
) -> WebhookAckResponse:
    """Read exact raw bytes and verify HMAC signature before processing."""
    raw_body = await request.body()
    try:
        return await service.process_razorpay_webhook(
            raw_body=raw_body,
            signature=signature,
            event_id_header=event_id,
        )
    except RazorpayConfigurationError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except (WebhookSignatureError, WebhookPayloadError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
