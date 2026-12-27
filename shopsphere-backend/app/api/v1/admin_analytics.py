"""Admin analytics dashboard API endpoints (ADMIN, MANAGER)."""

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.dependencies.auth import DbSessionDep, require_roles
from app.models.user import User, UserRole
from app.schemas.analytics import (
    CategoryPerformanceResponse,
    CustomerAnalyticsResponse,
    DateRangeInfo,
    DateRangePreset,
    InventoryAnalyticsResponse,
    OrderAnalyticsResponse,
    OverviewAnalyticsResponse,
    SalesAnalyticsResponse,
    SalesGroupBy,
    TopSellingProductsResponse,
)
from app.services.analytics_service import (
    AnalyticsService,
    AnalyticsValidationError,
    resolve_date_range,
)

router = APIRouter(prefix="/admin/analytics", tags=["Admin Analytics"])

AnalyticsStaffDep = Annotated[
    User,
    Depends(require_roles(UserRole.ADMIN, UserRole.MANAGER)),
]


def get_analytics_service(session: DbSessionDep) -> AnalyticsService:
    """Provide an AnalyticsService scoped to the current request session."""
    return AnalyticsService(session)


AnalyticsServiceDep = Annotated[AnalyticsService, Depends(get_analytics_service)]


def _parse_date_range(
    date_range: DateRangePreset,
    start_date: datetime | None,
    end_date: datetime | None,
) -> DateRangeInfo:
    try:
        return resolve_date_range(
            preset=date_range,
            start_date=start_date,
            end_date=end_date,
        )
    except AnalyticsValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc


@router.get(
    "/overview",
    response_model=OverviewAnalyticsResponse,
    summary="Overview KPI analytics (ADMIN, MANAGER)",
    responses={status.HTTP_400_BAD_REQUEST: {"description": "Invalid date range."}},
)
async def get_analytics_overview(
    _actor: AnalyticsStaffDep,
    service: AnalyticsServiceDep,
    date_range: Annotated[DateRangePreset, Query()] = DateRangePreset.LAST_30_DAYS,
    start_date: Annotated[datetime | None, Query()] = None,
    end_date: Annotated[datetime | None, Query()] = None,
) -> OverviewAnalyticsResponse:
    """Return high-level revenue, order, customer, product, and refund KPIs."""
    resolved = _parse_date_range(date_range, start_date, end_date)
    return await service.get_overview(date_range=resolved)


@router.get(
    "/sales",
    response_model=SalesAnalyticsResponse,
    summary="Sales trend analytics (ADMIN, MANAGER)",
    responses={status.HTTP_400_BAD_REQUEST: {"description": "Invalid date range."}},
)
async def get_sales_analytics(
    _actor: AnalyticsStaffDep,
    service: AnalyticsServiceDep,
    date_range: Annotated[DateRangePreset, Query()] = DateRangePreset.LAST_30_DAYS,
    start_date: Annotated[datetime | None, Query()] = None,
    end_date: Annotated[datetime | None, Query()] = None,
    group_by: Annotated[SalesGroupBy, Query()] = SalesGroupBy.DAY,
) -> SalesAnalyticsResponse:
    """Return daily, weekly, or monthly revenue and order trends."""
    resolved = _parse_date_range(date_range, start_date, end_date)
    return await service.get_sales_analytics(date_range=resolved, group_by=group_by)


@router.get(
    "/orders",
    response_model=OrderAnalyticsResponse,
    summary="Order and refund analytics (ADMIN, MANAGER)",
    responses={status.HTTP_400_BAD_REQUEST: {"description": "Invalid date range."}},
)
async def get_order_analytics(
    _actor: AnalyticsStaffDep,
    service: AnalyticsServiceDep,
    date_range: Annotated[DateRangePreset, Query()] = DateRangePreset.LAST_30_DAYS,
    start_date: Annotated[datetime | None, Query()] = None,
    end_date: Annotated[datetime | None, Query()] = None,
) -> OrderAnalyticsResponse:
    """Return orders grouped by status, payment status, gateway, and refunds."""
    resolved = _parse_date_range(date_range, start_date, end_date)
    return await service.get_order_analytics(date_range=resolved)


@router.get(
    "/products/top-selling",
    response_model=TopSellingProductsResponse,
    summary="Best-selling products report (ADMIN, MANAGER)",
    responses={status.HTTP_400_BAD_REQUEST: {"description": "Invalid date range."}},
)
async def get_top_selling_products(
    _actor: AnalyticsStaffDep,
    service: AnalyticsServiceDep,
    date_range: Annotated[DateRangePreset, Query()] = DateRangePreset.LAST_30_DAYS,
    start_date: Annotated[datetime | None, Query()] = None,
    end_date: Annotated[datetime | None, Query()] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 10,
) -> TopSellingProductsResponse:
    """Return paginated top-selling products derived from order_items snapshots."""
    resolved = _parse_date_range(date_range, start_date, end_date)
    return await service.get_top_selling_products(
        date_range=resolved,
        page=page,
        page_size=page_size,
    )


@router.get(
    "/categories",
    response_model=CategoryPerformanceResponse,
    summary="Category performance analytics (ADMIN, MANAGER)",
    responses={status.HTTP_400_BAD_REQUEST: {"description": "Invalid date range."}},
)
async def get_category_performance(
    _actor: AnalyticsStaffDep,
    service: AnalyticsServiceDep,
    date_range: Annotated[DateRangePreset, Query()] = DateRangePreset.LAST_30_DAYS,
    start_date: Annotated[datetime | None, Query()] = None,
    end_date: Annotated[datetime | None, Query()] = None,
) -> CategoryPerformanceResponse:
    """Return ranked category performance metrics."""
    resolved = _parse_date_range(date_range, start_date, end_date)
    return await service.get_category_performance(date_range=resolved)


@router.get(
    "/inventory",
    response_model=InventoryAnalyticsResponse,
    summary="Inventory health analytics (ADMIN, MANAGER)",
)
async def get_inventory_analytics(
    _actor: AnalyticsStaffDep,
    service: AnalyticsServiceDep,
    approaching_buffer: Annotated[int, Query(ge=1, le=100)] = 5,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> InventoryAnalyticsResponse:
    """Return low-stock, out-of-stock, and approaching-threshold inventory metrics."""
    return await service.get_inventory_analytics(
        approaching_buffer=approaching_buffer,
        limit=limit,
    )


@router.get(
    "/customers",
    response_model=CustomerAnalyticsResponse,
    summary="Customer acquisition and spend analytics (ADMIN, MANAGER)",
    responses={status.HTTP_400_BAD_REQUEST: {"description": "Invalid date range."}},
)
async def get_customer_analytics(
    _actor: AnalyticsStaffDep,
    service: AnalyticsServiceDep,
    date_range: Annotated[DateRangePreset, Query()] = DateRangePreset.LAST_30_DAYS,
    start_date: Annotated[datetime | None, Query()] = None,
    end_date: Annotated[datetime | None, Query()] = None,
    top_limit: Annotated[int, Query(ge=1, le=100)] = 10,
) -> CustomerAnalyticsResponse:
    """Return non-sensitive customer counts, retention, and top spenders."""
    resolved = _parse_date_range(date_range, start_date, end_date)
    return await service.get_customer_analytics(
        date_range=resolved,
        top_limit=top_limit,
    )
