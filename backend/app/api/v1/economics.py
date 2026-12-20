from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

from app.api.errors import API_ERROR_RESPONSES
from app.core.auth import ManagerAuth
from app.core.deps import ChClientDependency
from app.services.article_economics_service import ArticleEconomicsService
from fastapi import APIRouter, HTTPException, Query

router = APIRouter(prefix="/economics", tags=["economics"], responses=API_ERROR_RESPONSES)


@router.get("")
def economics(
    ch: ChClientDependency,
    auth: ManagerAuth,
    date_from: date | None = None,
    date_to: date | None = None,
    marketplace: Literal["ozon", "wb", "ym"] | None = Query(default=None),
    account_id: str | None = Query(default=None, max_length=64),
    calc_version: Literal["v2", "legacy"] = Query(default="v2"),
    eaeu_mode: Literal["exclude", "confirmed", "preliminary"] = Query(default="confirmed"),
    ad_mode: Literal["strict", "disabled"] = Query(default="strict"),
    fulfillment_model: str | None = Query(default=None, pattern=r"^(fbo|fbs|dbs)$"),
    recognition_mode: Literal["operations", "delivery"] = Query(default="operations"),
    cogs_method: Literal["flat", "fifo", "weighted_avg"] | None = Query(default=None),
) -> dict[str, Any]:
    stop = date_to or datetime.now(ZoneInfo("Europe/Moscow")).date()
    start = date_from or stop - timedelta(days=29)
    if start > stop or (stop - start).days > 730:
        raise HTTPException(status_code=422, detail="Выберите корректный период не более 730 дней")
    return ArticleEconomicsService(ch, auth.organization_id).build(
        start,
        stop,
        account_id=account_id,
        marketplace=marketplace,
        calc_version=calc_version,
        eaeu_mode=eaeu_mode,
        ad_mode=ad_mode,
        fulfillment_model=fulfillment_model or "",
        recognition_mode=recognition_mode,
        cogs_method=cogs_method,
    )


@router.get("/operations")
def economics_operations(
    ch: ChClientDependency,
    auth: ManagerAuth,
    date_from: date | None = None,
    date_to: date | None = None,
    marketplace: Literal["ozon", "wb", "ym"] | None = Query(default=None),
    account_id: str | None = Query(default=None, max_length=64),
    sku: str | None = Query(default=None, max_length=128),
    bucket: Literal[
        "all",
        "F",
        "recalculation",
        "E",
        "A",
        "C",
        "tax",
        "external",
        "unallocated",
    ] = Query(default="all"),
    eaeu_mode: Literal["exclude", "confirmed", "preliminary"] = Query(default="confirmed"),
    ad_mode: Literal["strict", "disabled"] = Query(default="strict"),
    fulfillment_model: str | None = Query(default=None, pattern=r"^(fbo|fbs|dbs)$"),
    recognition_mode: Literal["operations", "delivery"] = Query(default="operations"),
    cogs_method: Literal["flat", "fifo", "weighted_avg"] | None = Query(default=None),
) -> dict[str, Any]:
    stop = date_to or datetime.now(ZoneInfo("Europe/Moscow")).date()
    start = date_from or stop - timedelta(days=29)
    if start > stop or (stop - start).days > 730:
        raise HTTPException(status_code=422, detail="Выберите корректный период не более 730 дней")
    return ArticleEconomicsService(ch, auth.organization_id).operations(
        start,
        stop,
        account_id=account_id,
        marketplace=marketplace,
        sku=sku,
        bucket=bucket,
        eaeu_mode=eaeu_mode,
        ad_mode=ad_mode,
        fulfillment_model=fulfillment_model or "",
        recognition_mode=recognition_mode,
        cogs_method=cogs_method,
    )
