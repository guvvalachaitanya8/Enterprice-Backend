"""Transactional checkout service integrating cart, catalogue, stock, and orders."""

import hashlib
import json
import uuid
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.models.cart import CartStatus
from app.models.order import Order, OrderStatus
from app.models.user import User
from app.repositories.cart_repository import CartRepository
from app.repositories.order_repository import OrderRepository
from app.schemas.checkout import CheckoutRequest
from app.schemas.order import OrderResponse
from app.services.cart_pricing_service import CartPricingService, quantize_money
from app.services.outbox_service import OutboxService
from app.services.reservation_service import (
    InsufficientStockError,
    ReservationConflictError,
    ReservationNotFoundError,
    ReservationService,
)


class CheckoutError(Exception):
    """Base domain error for checkout operations."""


class CheckoutValidationError(CheckoutError):
    """Raised when the request or Idempotency-Key header is invalid."""


class CheckoutEmptyCartError(CheckoutError):
    """Raised when the customer attempts checkout without items in an active cart."""


class CheckoutConflictError(CheckoutError):
    """Raised on unavailable products, insufficient stock, or currency mismatch."""


class CheckoutIdempotencyConflictError(CheckoutError):
    """Raised when an Idempotency-Key is reused with a different payload."""


def _normalize_idempotency_key(raw_key: str | None) -> str:
    if raw_key is None:
        raise CheckoutValidationError("Idempotency-Key header is required.")
    key = raw_key.strip()
    if not key:
        raise CheckoutValidationError("Idempotency-Key header cannot be blank.")
    if len(key) > 128:
        raise CheckoutValidationError(
            "Idempotency-Key header must not exceed 128 characters."
        )
    if any(ch.isspace() or ord(ch) < 33 or ord(ch) > 126 for ch in key):
        raise CheckoutValidationError(
            "Idempotency-Key header must contain only printable ASCII characters."
        )
    return key


def _compute_payload_fingerprint(payload: CheckoutRequest) -> str:
    canonical = json.dumps(
        payload.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _generate_order_number() -> str:
    date_part = datetime.now(UTC).strftime("%Y%m%d")
    suffix = uuid.uuid4().hex[:8].upper()
    return f"ORD-{date_part}-{suffix}"


class CheckoutService:
    """Executes atomic, idempotent checkout turning an active cart into an order."""

    def __init__(
        self,
        session: AsyncSession,
        settings: Settings | None = None,
        pricing_service: CartPricingService | None = None,
    ) -> None:
        self._session = session
        self._settings = settings or get_settings()
        self._cart_repo = CartRepository(session)
        self._order_repo = OrderRepository(session)
        self._reservation_service = ReservationService(session, settings=self._settings)
        self._outbox_service = OutboxService(session, settings=self._settings)
        self._pricing = pricing_service or CartPricingService()

    async def _resolve_existing_order(
        self,
        *,
        user_id: uuid.UUID,
        idempotency_key: str,
        fingerprint: str,
    ) -> Order | None:
        existing = await self._order_repo.get_by_user_and_idempotency_key(
            user_id,
            idempotency_key,
            with_details=True,
        )
        if existing is None:
            return None
        if existing.idempotency_fingerprint != fingerprint:
            raise CheckoutIdempotencyConflictError(
                "Idempotency-Key was already used with a different checkout request."
            )
        return existing

    async def checkout(
        self,
        *,
        user: User,
        payload: CheckoutRequest,
        idempotency_key: str | None,
    ) -> tuple[OrderResponse, bool]:
        """Convert the caller's active cart into an order atomically.

        Returns ``(order_response, is_idempotent_replay)``.
        """
        key = _normalize_idempotency_key(idempotency_key)
        fingerprint = _compute_payload_fingerprint(payload)

        # 1. Fast idempotency check before locking cart or inventory.
        existing = await self._resolve_existing_order(
            user_id=user.id,
            idempotency_key=key,
            fingerprint=fingerprint,
        )
        if existing is not None:
            return OrderResponse.model_validate(existing), True

        # 2. Retrieve and lock the caller's active cart.
        cart = await self._cart_repo.get_active_cart_by_user(user.id)
        if cart is None:
            # Handle race where an identical request just converted this cart.
            replayed = await self._resolve_existing_order(
                user_id=user.id,
                idempotency_key=key,
                fingerprint=fingerprint,
            )
            if replayed is not None:
                return OrderResponse.model_validate(replayed), True
            raise CheckoutEmptyCartError("No active cart with items was found.")

        locked_cart = await self._cart_repo.get_cart_for_update(cart.id)
        if locked_cart is None or locked_cart.status != CartStatus.ACTIVE:
            await self._session.rollback()
            replayed = await self._resolve_existing_order(
                user_id=user.id,
                idempotency_key=key,
                fingerprint=fingerprint,
            )
            if replayed is not None:
                return OrderResponse.model_validate(replayed), True
            raise CheckoutEmptyCartError("No active cart with items was found.")

        loaded_cart = await self._cart_repo.get_active_cart_by_user(
            user.id,
            with_items=True,
        )
        if loaded_cart is None or not loaded_cart.items:
            await self._session.rollback()
            raise CheckoutEmptyCartError("Cannot checkout with an empty cart.")

        # 3. Validate products/categories and compute totals from CURRENT DB prices.
        currencies: set[str] = set()
        line_specs: list[tuple[uuid.UUID, str, str, Decimal, int, Decimal]] = []
        subtotal = Decimal("0.00")

        for item in loaded_cart.items:
            product = item.product
            if product is None or not product.is_active:
                await self._session.rollback()
                raise CheckoutConflictError(
                    "One or more products in your cart are no longer available."
                )
            if product.category is None or not product.category.is_active:
                await self._session.rollback()
                raise CheckoutConflictError(
                    f"Category for '{product.name}' is currently inactive."
                )
            currencies.add(product.currency)
            current_price = quantize_money(product.price)
            line_total = self._pricing.calculate_line_total(
                current_price,
                item.quantity,
            )
            subtotal += line_total
            line_specs.append(
                (
                    product.id,
                    product.name,
                    product.sku,
                    current_price,
                    item.quantity,
                    line_total,
                )
            )

        if len(currencies) != 1:
            await self._session.rollback()
            raise CheckoutConflictError(
                "Cart contains items with mixed currencies and cannot be checked out."
            )

        currency = next(iter(currencies))
        subtotal = quantize_money(subtotal)
        discount_amount = Decimal("0.00")
        tax_amount = Decimal("0.00")
        shipping_amount = Decimal("0.00")
        total_amount = quantize_money(
            subtotal - discount_amount + tax_amount + shipping_amount
        )

        # 4. Atomic tx: order -> reservations -> items -> history -> cart.
        shipping_snapshot = payload.shipping_address.model_dump(mode="json")
        billing_snapshot = (
            payload.billing_address.model_dump(mode="json")
            if payload.billing_address is not None
            else None
        )

        try:
            order = await self._order_repo.create_order(
                order_number=_generate_order_number(),
                user_id=user.id,
                currency=currency,
                subtotal=subtotal,
                discount_amount=discount_amount,
                tax_amount=tax_amount,
                shipping_amount=shipping_amount,
                total_amount=total_amount,
                shipping_address=shipping_snapshot,
                billing_address=billing_snapshot,
                customer_note=payload.customer_note,
                idempotency_key=key,
                idempotency_fingerprint=fingerprint,
            )

            reservation_items = [
                (product_id, quantity, f"order:{order.id}:item:{idx}")
                for idx, (product_id, _, _, _, quantity, _) in enumerate(line_specs)
            ]
            await self._reservation_service.reserve_items_in_transaction(
                items=reservation_items,
                order_id=order.id,
                user=user,
            )

            for (
                product_id,
                product_name,
                sku,
                unit_price,
                quantity,
                line_total,
            ) in line_specs:
                await self._order_repo.add_order_item(
                    order_id=order.id,
                    product_id=product_id,
                    product_name_snapshot=product_name,
                    sku_snapshot=sku,
                    unit_price=unit_price,
                    quantity=quantity,
                    line_total=line_total,
                )

            await self._order_repo.add_status_history(
                order_id=order.id,
                previous_status=None,
                new_status=OrderStatus.PENDING,
                changed_by=user.id,
                reason="Order created at checkout.",
            )

            await self._outbox_service.record_event_in_transaction(
                event_type="order.created",
                aggregate_type="order",
                aggregate_id=str(order.id),
                idempotency_key=f"order.created:{order.id}",
                payload={
                    "order_id": str(order.id),
                    "order_number": order.order_number,
                    "user_id": str(user.id),
                    "user_email": user.email,
                    "total_amount": str(total_amount),
                    "currency": currency,
                },
            )

            locked_cart.status = CartStatus.CONVERTED
            await self._session.commit()
        except (
            InsufficientStockError,
            ReservationNotFoundError,
            ReservationConflictError,
        ) as exc:
            await self._session.rollback()
            raise CheckoutConflictError(str(exc)) from exc
        except IntegrityError as exc:
            await self._session.rollback()
            replayed = await self._resolve_existing_order(
                user_id=user.id,
                idempotency_key=key,
                fingerprint=fingerprint,
            )
            if replayed is not None:
                return OrderResponse.model_validate(replayed), True
            raise CheckoutConflictError(
                "Could not complete checkout due to a conflicting concurrent update."
            ) from exc

        created = await self._order_repo.get_by_id(order.id, with_details=True)
        assert created is not None
        return OrderResponse.model_validate(created), False
