"""Composite dashboard summary endpoint (IMP-05)."""

from __future__ import annotations

from datetime import date
from typing import Annotated, Any

from app.api.errors import API_ERROR_RESPONSES
from app.core.auth import AnalyticsReadAuth
from app.core.deps import ChClientDependency, QueryCacheDependency
from app.services.daily_pnl_service import DailyPnlService
from app.services.metrics_service import MetricsService
from fastapi import APIRouter, Query

router = APIRouter(prefix="/dashboard", tags=["dashboard"], responses=API_ERROR_RESPONSES)


@router.get("/summary")
def dashboard_summary(
    *,
    auth: AnalyticsReadAuth,
    client: ChClientDependency,
    cache: QueryCacheDependency,
    date_from: date,
    date_to: date,
    marketplace: Annotated[str, Query()] = "",
    account_id: Annotated[str, Query()] = "",
    limit: Annotated[int, Query(ge=1, le=2000)] = 1000,
) -> dict[str, Any]:
    """Return all dashboard widgets in a single cached call."""
    mp = "" if marketplace in ("", "all") else marketplace.strip().lower()
    aid = account_id.strip()
    svc = MetricsService(client, cache)

    sales = svc.sales_daily(
        organization_id=auth.organization_id,
        date_from=date_from,
        date_to=date_to,
        marketplace=mp,
        account_id=aid,
        limit=limit,
        offset=0,
    )
    ads = svc.ads_daily(
        organization_id=auth.organization_id,
        date_from=date_from,
        date_to=date_to,
        marketplace=mp,
        account_id=aid,
        limit=limit,
        offset=0,
    )
    stocks = svc.stocks_current(
        organization_id=auth.organization_id,
        marketplace=mp,
        account_id=aid,
        as_of=date_to,
        limit=limit,
        offset=0,
    )
    kpis = svc.kpis(
        organization_id=auth.organization_id,
        marketplace=mp,
        account_id=aid,
        limit=limit,
        offset=0,
    )
    finance = svc.finance_daily(
        organization_id=auth.organization_id,
        date_from=date_from,
        date_to=date_to,
        marketplace=mp,
        account_id=aid,
        limit=limit,
        offset=0,
    )
    balance = svc.finance_balance(
        organization_id=auth.organization_id,
        marketplace=mp,
        account_id=aid,
        as_of=date_to,
        limit=limit,
        offset=0,
    )
    pnl_daily: dict[str, Any] | None = None
    role_val = auth.role.value if hasattr(auth.role, "value") else str(auth.role)
    if role_val in ("owner", "admin", "manager"):
        try:
            pnl_daily = DailyPnlService(client, auth.organization_id).build(
                date_from,
                date_to,
                marketplace=mp,
                account_id=aid,
            )
        except Exception:
            pnl_daily = None

    return {
        "sales": sales,
        "ads": ads,
        "stocks": stocks,
        "kpis": kpis,
        "finance": finance,
        "balance": balance,
        "pnl": pnl_daily,
    }
