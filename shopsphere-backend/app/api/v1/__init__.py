"""Version 1 API router aggregation point."""

from fastapi import APIRouter

from app.api.v1.admin import router as admin_router
from app.api.v1.admin_analytics import router as admin_analytics_router
from app.api.v1.admin_orders import router as admin_orders_router
from app.api.v1.admin_payments import router as admin_payments_router
from app.api.v1.admin_reviews import router as admin_reviews_router
from app.api.v1.auth import router as auth_router
from app.api.v1.cart import router as cart_router
from app.api.v1.categories import router as categories_router
from app.api.v1.checkout import router as checkout_router
from app.api.v1.inventory import router as inventory_router
from app.api.v1.orders import router as orders_router
from app.api.v1.payments import router as payments_router
from app.api.v1.products import router as products_router
from app.api.v1.reviews import router as reviews_router
from app.api.v1.users import router as users_router
from app.api.v1.webhooks import router as webhooks_router

api_v1_router = APIRouter()
api_v1_router.include_router(auth_router)
api_v1_router.include_router(users_router)
api_v1_router.include_router(admin_router)
api_v1_router.include_router(categories_router)
api_v1_router.include_router(products_router)
api_v1_router.include_router(reviews_router)
api_v1_router.include_router(admin_reviews_router)
api_v1_router.include_router(inventory_router)
api_v1_router.include_router(cart_router)
api_v1_router.include_router(checkout_router)
api_v1_router.include_router(orders_router)
api_v1_router.include_router(admin_orders_router)
api_v1_router.include_router(payments_router)
api_v1_router.include_router(webhooks_router)
api_v1_router.include_router(admin_payments_router)
api_v1_router.include_router(admin_analytics_router)
