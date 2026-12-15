"""Stocks endpoints."""

from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo

from app.api.errors import API_ERROR_RESPONSES
from app.core.auth import AnalyticsReadAuth
from app.core.deps import ChClientDependency, QueryCacheDependency
from app.models.api import ListQueryParams, build_paginated_response, get_list_query_params
from app.models.organization import OrgMemberRole
from app.services.metrics_service import MetricsService
from fastapi import APIRouter, Depends, Query

router = APIRouter(prefix="/stocks", tags=["stocks"], responses=API_ERROR_RESPONSES)


@router.get("/current")
def stocks_current(
    *,
    auth: AnalyticsReadAuth,
    filters: ListQueryParams = Depends(get_list_query_params),
    as_of: date | None = Query(default=None),
    fulfillment_model: str | None = Query(default=None, pattern=r"^(fbo|fbs|dbs)$"),
    client: ChClientDependency,
    cache: QueryCacheDependency,
) -> dict[str, object]:
    resolved_as_of = as_of or datetime.now(ZoneInfo("Europe/Moscow")).date()
    service = MetricsService(client, cache)
    can_view_costs = auth.allows(OrgMemberRole.manager)
    items = service.stocks_current(
        organization_id=auth.organization_id,
        marketplace=filters.marketplace,
        account_id=filters.account_id,
        as_of=resolved_as_of,
        limit=filters.query_limit,
        offset=filters.offset,
        include_costs=can_view_costs,
        fulfillment_model=fulfillment_model or "",
    )
    if not can_view_costs:
        items = [{**row, "cost_price_rub": None, "stock_value_rub": None} for row in items]
    return build_paginated_response(
        items=items,
        limit=filters.limit,
        offset=filters.offset,
        as_of=resolved_as_of.isoformat(),
    )
