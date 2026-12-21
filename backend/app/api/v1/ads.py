"""Ads endpoints."""

from __future__ import annotations

import io
from typing import Literal

from app.api.errors import API_ERROR_RESPONSES
from app.core.auth import AnalyticsReadAuth
from app.core.deps import ChClientDependency, QueryCacheDependency
from app.models.api import (
    DateRangeQueryParams,
    build_paginated_response,
    get_date_range_query_params,
)
from app.services.ads_service import AdsService
from app.services.metrics_service import MetricsService
from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse

router = APIRouter(prefix="/ads", tags=["ads"], responses=API_ERROR_RESPONSES)


@router.get("/daily")
def ads_daily(
    *,
    auth: AnalyticsReadAuth,
    filters: DateRangeQueryParams = Depends(get_date_range_query_params),
    client: ChClientDependency,
    cache: QueryCacheDependency,
) -> dict[str, object]:
    service = MetricsService(client, cache)
    items = service.ads_daily(
        organization_id=auth.organization_id,
        date_from=filters.date_from,
        date_to=filters.date_to,
        marketplace=filters.marketplace,
        account_id=filters.account_id,
        limit=filters.query_limit,
        offset=filters.offset,
    )
    return build_paginated_response(
        items=items,
        limit=filters.limit,
        offset=filters.offset,
        **{
            "from": filters.date_from.isoformat(),
            "to": filters.date_to.isoformat(),
        },
    )


@router.get("/overview")
def ads_overview(
    *,
    auth: AnalyticsReadAuth,
    filters: DateRangeQueryParams = Depends(get_date_range_query_params),
    fulfillment_model: str = Query(default=""),
    attribution_type: Literal["CLICKS", "SHOWS"] = Query(default="CLICKS"),
    client: ChClientDependency,
    cache: QueryCacheDependency,
) -> dict[str, object]:
    service = AdsService(client, cache)
    return service.overview(
        organization_id=auth.organization_id,
        date_from=filters.date_from,
        date_to=filters.date_to,
        marketplace=filters.marketplace,
        account_id=filters.account_id,
        fulfillment_model=fulfillment_model,
        attribution_type=attribution_type,
    )


@router.get("/export.xlsx")
def ads_export_xlsx(
    *,
    auth: AnalyticsReadAuth,
    filters: DateRangeQueryParams = Depends(get_date_range_query_params),
    fulfillment_model: str = Query(default=""),
    attribution_type: Literal["CLICKS", "SHOWS"] = Query(default="CLICKS"),
    client: ChClientDependency,
    cache: QueryCacheDependency,
) -> StreamingResponse:
    service = AdsService(client, cache)
    payload = service.export_xlsx(
        organization_id=auth.organization_id,
        date_from=filters.date_from,
        date_to=filters.date_to,
        marketplace=filters.marketplace,
        account_id=filters.account_id,
        fulfillment_model=fulfillment_model,
        attribution_type=attribution_type,
    )
    filename = f"ads_{filters.date_from.isoformat()}_{filters.date_to.isoformat()}.xlsx"
    return StreamingResponse(
        io.BytesIO(payload),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
