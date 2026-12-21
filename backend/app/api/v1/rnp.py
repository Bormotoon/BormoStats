"""Operational RNP endpoints: sales plans, pacing, monitoring, daily pulse, and XLSX export."""

from __future__ import annotations

import io
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from app.api.errors import API_ERROR_RESPONSES
from app.core.auth import AuthContext, ManagerAuth, ViewerAuth
from app.core.deps import ChClientDependency, QueryCacheDependency
from app.models.rnp import (
    AutofillPlanRequest,
    CopyPreviousPlanRequest,
    GroupByMode,
    MarketplaceOrAll,
    SalesPlanBatchUpsert,
    SalesPlanItem,
    SalesPlanUpsert,
)
from app.services.rnp_service import RnpService
from app.services.tenancy import AccountAccessError
from fastapi import APIRouter, HTTPException, Query, status
from fastapi.responses import StreamingResponse

router = APIRouter(prefix="/rnp", tags=["rnp"], responses=API_ERROR_RESPONSES)

_MSK = ZoneInfo("Europe/Moscow")
_MAX_RANGE_DAYS = 366


def _svc(ch: ChClientDependency, auth: AuthContext) -> RnpService:
    return RnpService(ch, auth.organization_id)


def _resolve_date_range(date_from: date | None, date_to: date | None) -> tuple[date, date]:
    resolved_to = date_to or (datetime.now(_MSK).date() - timedelta(days=1))
    resolved_from = date_from or (resolved_to - timedelta(days=29))
    if resolved_from > resolved_to:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="date_from must be on or before date_to",
        )
    if (resolved_to - resolved_from).days > _MAX_RANGE_DAYS:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"date window must not exceed {_MAX_RANGE_DAYS} days",
        )
    return resolved_from, resolved_to


def _extract_plans_payload(
    body: SalesPlanUpsert | SalesPlanBatchUpsert | list[SalesPlanUpsert],
) -> list[SalesPlanUpsert]:
    if isinstance(body, SalesPlanBatchUpsert):
        return body.plans
    if isinstance(body, list):
        if not body:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="plans list must not be empty",
            )
        return body
    return [body]


@router.get("/plans")
def list_plans(
    ch: ChClientDependency,
    auth: ViewerAuth,
    plan_month: date | None = Query(default=None),
    marketplace: MarketplaceOrAll | None = Query(default=None),
    account_id: str | None = Query(default=None, max_length=64),
) -> list[SalesPlanItem]:
    return _svc(ch, auth).list_plans(
        plan_month=plan_month,
        marketplace=marketplace,
        account_id=account_id,
    )


@router.put("/plans")
def put_plans(
    body: SalesPlanUpsert | SalesPlanBatchUpsert | list[SalesPlanUpsert],
    ch: ChClientDependency,
    auth: ManagerAuth,
    cache: QueryCacheDependency,
) -> list[SalesPlanItem]:
    items = _extract_plans_payload(body)
    try:
        saved = _svc(ch, auth).upsert_plans(items)
    except AccountAccessError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    if cache is not None:
        cache.invalidate()
    return saved


@router.post("/plans")
def post_plans(
    body: SalesPlanUpsert | SalesPlanBatchUpsert | list[SalesPlanUpsert],
    ch: ChClientDependency,
    auth: ManagerAuth,
    cache: QueryCacheDependency,
) -> list[SalesPlanItem]:
    items = _extract_plans_payload(body)
    try:
        saved = _svc(ch, auth).upsert_plans(items)
    except AccountAccessError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    if cache is not None:
        cache.invalidate()
    return saved


@router.delete("/plans/{plan_id}")
def delete_plan(
    plan_id: str,
    ch: ChClientDependency,
    auth: ManagerAuth,
    cache: QueryCacheDependency,
) -> dict[str, bool]:
    try:
        deleted = _svc(ch, auth).delete_plan(plan_id)
    except AccountAccessError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="sales plan not found")
    if cache is not None:
        cache.invalidate()
    return {"deleted": True}


@router.post("/plans/copy-previous")
def copy_previous_plans(
    body: CopyPreviousPlanRequest,
    ch: ChClientDependency,
    auth: ManagerAuth,
    cache: QueryCacheDependency,
) -> dict[str, Any]:
    try:
        result = _svc(ch, auth).copy_previous_plans(body)
    except AccountAccessError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    if cache is not None:
        cache.invalidate()
    return result


@router.post("/plans/autofill")
def autofill_plans(
    body: AutofillPlanRequest,
    ch: ChClientDependency,
    auth: ManagerAuth,
    cache: QueryCacheDependency,
) -> dict[str, Any]:
    try:
        result = _svc(ch, auth).autofill_plans(body)
    except AccountAccessError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    if cache is not None:
        cache.invalidate()
    return result


@router.get("/monitoring")
def get_monitoring(
    ch: ChClientDependency,
    auth: ViewerAuth,
    as_of_date: date | None = Query(default=None),
    marketplace: MarketplaceOrAll | None = Query(default=None),
    account_id: str | None = Query(default=None, max_length=64),
) -> dict[str, Any]:
    return _svc(ch, auth).get_monitoring(
        as_of_date=as_of_date,
        marketplace=marketplace,
        account_id=account_id,
    )


@router.get("/pulse")
def get_pulse(
    ch: ChClientDependency,
    auth: ViewerAuth,
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    marketplace: MarketplaceOrAll | None = Query(default=None),
    account_id: str | None = Query(default=None, max_length=64),
    group_by: GroupByMode = Query(default="sku"),
) -> dict[str, Any]:
    resolved_from, resolved_to = _resolve_date_range(date_from, date_to)
    return _svc(ch, auth).get_pulse(
        date_from=resolved_from,
        date_to=resolved_to,
        marketplace=marketplace,
        account_id=account_id,
        group_by=group_by,
    )


@router.get("/export.xlsx")
def export_rnp_xlsx(
    ch: ChClientDependency,
    auth: ViewerAuth,
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    marketplace: MarketplaceOrAll | None = Query(default=None),
    account_id: str | None = Query(default=None, max_length=64),
) -> StreamingResponse:
    resolved_from, resolved_to = _resolve_date_range(date_from, date_to)
    payload = _svc(ch, auth).export_xlsx(
        date_from=resolved_from,
        date_to=resolved_to,
        marketplace=marketplace,
        account_id=account_id,
    )
    filename = f"rnp_{resolved_from.isoformat()}_{resolved_to.isoformat()}.xlsx"
    return StreamingResponse(
        io.BytesIO(payload),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
