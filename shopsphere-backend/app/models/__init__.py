"""SQLAlchemy ORM models package.

Importing all model modules here ensures Alembic autogenerate discovers every
table attached to ``Base.metadata``.
"""

from app.models.cart import Cart, CartStatus
from app.models.cart_item import CartItem
from app.models.category import Category
from app.models.inventory import Inventory
from app.models.inventory_movement import InventoryMovement, MovementType
from app.models.inventory_reservation import (
    InventoryReservation,
    ReservationStatus,
)
from app.models.order import Order, OrderStatus, PaymentStatus
from app.models.order_item import OrderItem
from app.models.order_status_history import OrderStatusHistory
from app.models.outbox_event import OutboxEvent, OutboxStatus
from app.models.payment import Payment, PaymentGateway, PaymentRecordStatus
from app.models.product import Product
from app.models.product_image import ProductImage
from app.models.product_review import ProductReview, ReviewStatus
from app.models.refresh_token import RefreshToken
from app.models.refund import Refund, RefundStatus
from app.models.user import User, UserRole
from app.models.webhook_event import WebhookEvent, WebhookProcessingStatus

__all__ = [
    "Cart",
    "CartItem",
    "CartStatus",
    "Category",
    "Inventory",
    "InventoryMovement",
    "InventoryReservation",
    "MovementType",
    "Order",
    "OrderItem",
    "OrderStatus",
    "OrderStatusHistory",
    "OutboxEvent",
    "OutboxStatus",
    "Payment",
    "PaymentGateway",
    "PaymentRecordStatus",
    "PaymentStatus",
    "Product",
    "ProductImage",
    "ProductReview",
    "RefreshToken",
    "Refund",
    "RefundStatus",
    "ReservationStatus",
    "ReviewStatus",
    "User",
    "UserRole",
    "WebhookEvent",
    "WebhookProcessingStatus",
]
