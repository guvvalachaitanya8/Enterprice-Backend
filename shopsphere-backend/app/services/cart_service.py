"""Shopping cart service enforcing ownership, snapshots, and inventory checks."""

import uuid
from decimal import Decimal

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.cart import Cart, CartStatus
from app.models.product import Product
from app.models.user import User
from app.repositories.cart_repository import CartRepository
from app.repositories.inventory_repository import InventoryRepository
from app.repositories.product_repository import ProductRepository
from app.schemas.cart import (
    CartItemAddRequest,
    CartItemResponse,
    CartItemUpdateRequest,
    CartItemValidationResult,
    CartProductSummary,
    CartResponse,
    CartValidationResponse,
)
from app.services.cart_pricing_service import (
    DEFAULT_CURRENCY,
    CartPricingService,
    quantize_money,
)

_MAX_UPSERT_RETRIES = 2


class CartError(Exception):
    """Base domain error for shopping cart operations."""


class CartItemNotFoundError(CartError):
    """Raised when a requested cart item does not exist in the caller's cart."""


class CartProductUnavailableError(CartError):
    """Raised when a product does not exist or is inactive."""


class CartInsufficientStockError(CartError):
    """Raised when requested quantity exceeds current sellable stock."""


def _pick_primary_image_url(product: Product) -> str | None:
    if not product.images:
        return None
    for image in product.images:
        if image.is_primary:
            return image.image_url
    return product.images[0].image_url


class CartService:
    """Coordinates cart lifecycle, pricing snapshots, and advisory stock checks.

    Price snapshot policy:
    - First add (``POST /cart/items``): snapshots DB ``products.price``.
    - Re-add same product (``POST /cart/items``): increments quantity and
      refreshes ``unit_price`` to current DB ``products.price``.
    - Quantity update (``PATCH /cart/items/{id}``): preserves existing snapshot
      so ``POST /cart/validate`` can transparently report price changes.
    - Validation (``POST /cart/validate``): strictly read-only / advisory; never
      mutates the cart or reserves inventory.
    """

    def __init__(
        self,
        session: AsyncSession,
        pricing_service: CartPricingService | None = None,
    ) -> None:
        self._session = session
        self._cart_repo = CartRepository(session)
        self._product_repo = ProductRepository(session)
        self._inventory_repo = InventoryRepository(session)
        self._pricing = pricing_service or CartPricingService()

    async def _get_or_create_active_cart(self, user_id: uuid.UUID) -> Cart:
        cart = await self._cart_repo.get_active_cart_by_user(user_id)
        if cart is not None:
            return cart

        try:
            cart = await self._cart_repo.create_active_cart(user_id)
            await self._session.commit()
            return cart
        except IntegrityError:
            await self._session.rollback()
            existing = await self._cart_repo.get_active_cart_by_user(user_id)
            if existing is not None:
                return existing
            raise

    async def _require_active_product_and_stock(
        self,
        product_id: uuid.UUID,
        required_quantity: int,
    ) -> Product:
        product = await self._product_repo.get_by_id(product_id, only_active=False)
        if product is None:
            raise CartProductUnavailableError("Product was not found.")
        if not product.is_active:
            raise CartProductUnavailableError("Product is currently unavailable.")

        inventory = await self._inventory_repo.get_by_product_id(product_id)
        if inventory is None or inventory.sellable_stock < required_quantity:
            raise CartInsufficientStockError(
                "Insufficient sellable stock for the requested quantity."
            )
        return product

    def _serialize_cart(self, cart: Cart) -> CartResponse:
        totals = self._pricing.calculate_totals(cart.items)
        item_responses: list[CartItemResponse] = []

        for item in cart.items:
            product = item.product
            line_total = self._pricing.calculate_line_total(
                item.unit_price,
                item.quantity,
            )
            item_responses.append(
                CartItemResponse(
                    id=item.id,
                    product_id=item.product_id,
                    quantity=item.quantity,
                    unit_price=quantize_money(item.unit_price),
                    line_total=line_total,
                    product=CartProductSummary(
                        id=product.id,
                        name=product.name,
                        slug=product.slug,
                        sku=product.sku,
                        currency=product.currency,
                        current_price=quantize_money(product.price),
                        is_active=product.is_active,
                        primary_image_url=_pick_primary_image_url(product),
                    ),
                    created_at=item.created_at,
                    updated_at=item.updated_at,
                )
            )

        return CartResponse(
            id=cart.id,
            status=cart.status,
            currency=totals.currency,
            total_item_count=totals.total_item_count,
            subtotal=totals.subtotal,
            items=item_responses,
            created_at=cart.created_at,
            updated_at=cart.updated_at,
        )

    async def get_cart(self, user: User) -> CartResponse:
        """Retrieve (auto-creating if needed) the user's active cart."""
        await self._get_or_create_active_cart(user.id)
        loaded = await self._cart_repo.get_active_cart_by_user(
            user.id,
            with_items=True,
        )
        assert loaded is not None
        return self._serialize_cart(loaded)

    async def add_item(
        self,
        *,
        user: User,
        payload: CartItemAddRequest,
    ) -> CartResponse:
        """Add a product or increment quantity safely under concurrent calls."""
        for attempt in range(_MAX_UPSERT_RETRIES):
            cart = await self._get_or_create_active_cart(user.id)
            locked_cart = await self._cart_repo.get_cart_for_update(cart.id)
            if locked_cart is None or locked_cart.status != CartStatus.ACTIVE:
                continue

            existing_item = (
                await self._cart_repo.get_item_by_cart_and_product_for_update(
                    locked_cart.id,
                    payload.product_id,
                )
            )
            target_quantity = (
                existing_item.quantity + payload.quantity
                if existing_item is not None
                else payload.quantity
            )

            product = await self._require_active_product_and_stock(
                payload.product_id,
                target_quantity,
            )

            try:
                if existing_item is not None:
                    existing_item.quantity = target_quantity
                    # Refresh snapshot when the user explicitly re-adds the item.
                    existing_item.unit_price = quantize_money(product.price)
                else:
                    await self._cart_repo.add_item(
                        cart_id=locked_cart.id,
                        product_id=product.id,
                        quantity=target_quantity,
                        unit_price=quantize_money(product.price),
                    )
                await self._session.commit()
                break
            except IntegrityError:
                await self._session.rollback()
                if attempt == _MAX_UPSERT_RETRIES - 1:
                    raise

        return await self.get_cart(user)

    async def update_item_quantity(
        self,
        *,
        user: User,
        item_id: uuid.UUID,
        payload: CartItemUpdateRequest,
    ) -> CartResponse:
        """Update item quantity for the caller's cart, preserving price snapshot."""
        cart = await self._get_or_create_active_cart(user.id)
        locked_cart = await self._cart_repo.get_cart_for_update(cart.id)
        if locked_cart is None or locked_cart.status != CartStatus.ACTIVE:
            raise CartItemNotFoundError("Cart item was not found.")

        item = await self._cart_repo.get_item_by_id_and_cart_for_update(
            item_id,
            locked_cart.id,
        )
        if item is None:
            raise CartItemNotFoundError("Cart item was not found.")

        await self._require_active_product_and_stock(
            item.product_id,
            payload.quantity,
        )

        item.quantity = payload.quantity
        await self._session.commit()
        return await self.get_cart(user)

    async def remove_item(self, *, user: User, item_id: uuid.UUID) -> CartResponse:
        """Remove a single item belonging to the caller's active cart."""
        cart = await self._get_or_create_active_cart(user.id)
        locked_cart = await self._cart_repo.get_cart_for_update(cart.id)
        if locked_cart is None or locked_cart.status != CartStatus.ACTIVE:
            raise CartItemNotFoundError("Cart item was not found.")

        item = await self._cart_repo.get_item_by_id_and_cart_for_update(
            item_id,
            locked_cart.id,
        )
        if item is None:
            raise CartItemNotFoundError("Cart item was not found.")

        await self._cart_repo.delete_item(item)
        await self._session.commit()
        return await self.get_cart(user)

    async def clear_cart(self, user: User) -> CartResponse:
        """Remove all items from the caller's active cart without deleting it."""
        cart = await self._get_or_create_active_cart(user.id)
        locked_cart = await self._cart_repo.get_cart_for_update(cart.id)
        if locked_cart is not None and locked_cart.status == CartStatus.ACTIVE:
            await self._cart_repo.clear_cart_items(locked_cart.id)
            await self._session.commit()
        return await self.get_cart(user)

    async def validate_cart(self, user: User) -> CartValidationResponse:
        """Perform advisory pre-checkout validation without mutating the cart."""
        await self._get_or_create_active_cart(user.id)
        cart = await self._cart_repo.get_active_cart_by_user(
            user.id,
            with_items=True,
        )
        assert cart is not None

        totals = self._pricing.calculate_totals(cart.items)
        cart_issues: list[str] = []
        item_results: list[CartItemValidationResult] = []
        currencies: set[str] = set()

        if cart.status != CartStatus.ACTIVE:
            cart_issues.append("CART_NOT_ACTIVE")
        if not cart.items:
            cart_issues.append("CART_EMPTY")

        for item in cart.items:
            issues: list[str] = []
            product = item.product
            snapshot_price = quantize_money(item.unit_price)
            current_price: Decimal | None = None
            sellable_stock = 0
            price_changed = False

            if product is None:
                issues.append("PRODUCT_NOT_FOUND")
                product_name = "Unavailable product"
            else:
                product_name = product.name
                currencies.add(product.currency)
                current_price = quantize_money(product.price)

                if not product.is_active:
                    issues.append("PRODUCT_INACTIVE")
                if product.category is None or not product.category.is_active:
                    issues.append("CATEGORY_INACTIVE")
                if current_price != snapshot_price:
                    price_changed = True
                    issues.append("PRICE_CHANGED")

                inventory = await self._inventory_repo.get_by_product_id(product.id)
                if inventory is None:
                    issues.append("INVENTORY_NOT_INITIALIZED")
                else:
                    sellable_stock = inventory.sellable_stock
                    if item.quantity > sellable_stock:
                        issues.append("INSUFFICIENT_STOCK")

            item_results.append(
                CartItemValidationResult(
                    item_id=item.id,
                    product_id=item.product_id,
                    product_name=product_name,
                    is_valid=len(issues) == 0,
                    quantity=item.quantity,
                    sellable_stock=sellable_stock,
                    snapshot_unit_price=snapshot_price,
                    current_unit_price=current_price,
                    price_changed=price_changed,
                    issues=issues,
                )
            )

        if len(currencies) > 1:
            cart_issues.append("MIXED_CURRENCIES")

        currency = next(iter(currencies)) if len(currencies) == 1 else DEFAULT_CURRENCY
        overall_valid = len(cart_issues) == 0 and all(
            res.is_valid for res in item_results
        )

        return CartValidationResponse(
            cart_id=cart.id,
            cart_status=cart.status,
            is_valid=overall_valid,
            is_advisory=True,
            currency=currency,
            subtotal=totals.subtotal,
            total_item_count=totals.total_item_count,
            issues=cart_issues,
            items=item_results,
        )
