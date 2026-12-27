"""Async Razorpay REST gateway client and HMAC-SHA256 signature verifier."""

import hashlib
import hmac
import re
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import httpx

from app.core.config import Settings, get_settings

_MINOR_UNIT_MULTIPLIER = Decimal("100")
_GATEWAY_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _validate_gateway_id(value: str, label: str) -> str:
    cleaned = value.strip()
    if not _GATEWAY_ID_PATTERN.fullmatch(cleaned):
        raise ValueError(f"Invalid {label} format.")
    return cleaned


class RazorpayConfigurationError(Exception):
    """Raised when required Razorpay credentials are missing."""


class RazorpayGatewayError(Exception):
    """Raised when Razorpay API communication fails or returns an error."""


def to_minor_units(amount: Decimal) -> int:
    """Convert a positive Decimal amount (e.g., INR) to integer paise safely."""
    quantized = Decimal(amount).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if quantized <= Decimal("0.00"):
        raise ValueError("Payment amount must be greater than zero.")
    return int((quantized * _MINOR_UNIT_MULTIPLIER).to_integral_exact())


def from_minor_units(amount_paise: int) -> Decimal:
    """Convert integer paise from Razorpay into exact two-decimal Decimal."""
    return (Decimal(amount_paise) / _MINOR_UNIT_MULTIPLIER).quantize(
        Decimal("0.01"),
        rounding=ROUND_HALF_UP,
    )


class RazorpayService:
    """Isolates all Razorpay HTTP calls and cryptographic signature checks."""

    def __init__(self, settings: Settings | None = None) -> None:
        self._settings = settings or get_settings()

    def require_api_config(self) -> tuple[str, str]:
        """Return ``(key_id, key_secret)`` or raise if unconfigured."""
        if (
            not self._settings.is_razorpay_configured
            or self._settings.razorpay_key_id is None
            or self._settings.razorpay_key_secret is None
        ):
            raise RazorpayConfigurationError(
                "Razorpay API credentials are not configured."
            )
        return (
            self._settings.razorpay_key_id,
            self._settings.razorpay_key_secret.get_secret_value(),
        )

    def require_webhook_secret(self) -> str:
        """Return webhook signing secret or raise if unconfigured."""
        if (
            not self._settings.is_razorpay_webhook_configured
            or self._settings.razorpay_webhook_secret is None
        ):
            raise RazorpayConfigurationError(
                "Razorpay webhook secret is not configured."
            )
        return self._settings.razorpay_webhook_secret.get_secret_value()

    def get_public_key_id(self) -> str:
        """Return only the publishable Razorpay key ID for checkout clients."""
        key_id, _ = self.require_api_config()
        return key_id

    def verify_payment_signature(
        self,
        *,
        razorpay_order_id: str,
        razorpay_payment_id: str,
        razorpay_signature: str,
    ) -> bool:
        """Verify checkout callback signature using constant-time HMAC-SHA256."""
        _, key_secret = self.require_api_config()
        message = f"{razorpay_order_id}|{razorpay_payment_id}".encode()
        expected = hmac.new(
            key_secret.encode("utf-8"),
            message,
            hashlib.sha256,
        ).hexdigest()
        return hmac.compare_digest(expected, razorpay_signature.strip())

    def verify_webhook_signature(
        self,
        *,
        raw_body: bytes,
        signature: str,
    ) -> bool:
        """Verify raw webhook request bytes using constant-time HMAC-SHA256."""
        webhook_secret = self.require_webhook_secret()
        expected = hmac.new(
            webhook_secret.encode("utf-8"),
            raw_body,
            hashlib.sha256,
        ).hexdigest()
        return hmac.compare_digest(expected, signature.strip())

    async def create_order(
        self,
        *,
        amount_paise: int,
        currency: str,
        receipt: str,
        notes: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Create a Razorpay order via ``POST /v1/orders``."""
        key_id, key_secret = self.require_api_config()
        payload: dict[str, Any] = {
            "amount": amount_paise,
            "currency": currency.upper(),
            "receipt": receipt[:40],
        }
        if notes:
            payload["notes"] = notes

        return await self._request(
            "POST",
            "/orders",
            auth=(key_id, key_secret),
            json=payload,
        )

    async def fetch_payment(self, gateway_payment_id: str) -> dict[str, Any]:
        """Fetch authoritative payment state via ``GET /v1/payments/{id}``."""
        key_id, key_secret = self.require_api_config()
        safe_id = _validate_gateway_id(gateway_payment_id, "gateway_payment_id")
        return await self._request(
            "GET",
            f"/payments/{safe_id}",
            auth=(key_id, key_secret),
        )

    async def fetch_refund(self, gateway_refund_id: str) -> dict[str, Any]:
        """Fetch authoritative refund state via ``GET /v1/refunds/{id}``."""
        key_id, key_secret = self.require_api_config()
        safe_id = _validate_gateway_id(gateway_refund_id, "gateway_refund_id")
        return await self._request(
            "GET",
            f"/refunds/{safe_id}",
            auth=(key_id, key_secret),
        )

    async def create_refund(
        self,
        *,
        gateway_payment_id: str,
        amount_paise: int,
        notes: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Initiate a refund via ``POST /v1/payments/{id}/refund``."""
        key_id, key_secret = self.require_api_config()
        safe_id = _validate_gateway_id(gateway_payment_id, "gateway_payment_id")
        payload: dict[str, Any] = {"amount": amount_paise}
        if notes:
            payload["notes"] = notes

        return await self._request(
            "POST",
            f"/payments/{safe_id}/refund",
            auth=(key_id, key_secret),
            json=payload,
        )

    async def _request(
        self,
        method: str,
        path: str,
        *,
        auth: tuple[str, str],
        json: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        url = f"{self._settings.razorpay_base_url}{path}"
        try:
            async with httpx.AsyncClient(
                timeout=self._settings.razorpay_timeout_seconds
            ) as client:
                resp = await client.request(method, url, auth=auth, json=json)
        except httpx.HTTPError as exc:
            raise RazorpayGatewayError(
                "Unable to communicate with payment gateway."
            ) from exc

        if resp.status_code >= 400:
            error_desc = "Payment gateway rejected the request."
            try:
                data = resp.json()
                err = data.get("error", {})
                if isinstance(err, dict) and err.get("description"):
                    error_desc = str(err["description"])[:200]
            except ValueError:
                pass
            raise RazorpayGatewayError(error_desc)

        try:
            body = resp.json()
        except ValueError as exc:
            raise RazorpayGatewayError(
                "Payment gateway returned an invalid response."
            ) from exc
        if not isinstance(body, dict):
            raise RazorpayGatewayError(
                "Payment gateway returned an unexpected payload."
            )
        return body
