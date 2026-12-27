"""Pure Decimal-based cart pricing service reusable by Phase 6 checkout."""

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from app.models.cart_item import CartItem

_TWO_PLACES = Decimal("0.01")
DEFAULT_CURRENCY = "INR"


@dataclass(frozen=True, slots=True)
class CartTotals:
    """Computed exact monetary totals for a collection of cart items."""

    subtotal: Decimal
    total_item_count: int
    unique_item_count: int
    currency: str


def quantize_money(amount: Decimal) -> Decimal:
    """Normalize a Decimal monetary value to two decimal places."""
    return amount.quantize(_TWO_PLACES, rounding=ROUND_HALF_UP)


class CartPricingService:
    """Calculates line totals and cart subtotals strictly with Decimal math.

    Phase 5 intentionally excludes taxes, discounts, shipping, and payment fees.
    """

    def calculate_line_total(self, unit_price: Decimal, quantity: int) -> Decimal:
        """Compute exact line total from unit price snapshot and quantity."""
        if quantity <= 0:
            raise ValueError("Item quantity must be greater than zero.")
        return quantize_money(Decimal(unit_price) * quantity)

    def calculate_totals(self, items: Sequence[CartItem]) -> CartTotals:
        """Aggregate exact subtotal, item counts, and currency across items."""
        subtotal = Decimal("0.00")
        total_item_count = 0
        currencies: set[str] = set()

        for item in items:
            subtotal += self.calculate_line_total(item.unit_price, item.quantity)
            total_item_count += item.quantity
            if item.product is not None:
                currencies.add(item.product.currency)

        currency = next(iter(currencies)) if len(currencies) == 1 else DEFAULT_CURRENCY
        return CartTotals(
            subtotal=quantize_money(subtotal),
            total_item_count=total_item_count,
            unique_item_count=len(items),
            currency=currency,
        )
