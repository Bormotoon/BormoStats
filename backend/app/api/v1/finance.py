"""Finance endpoints: marketplace charges, accruals, payouts and balances."""

from __future__ import annotations

import base64
import binascii
from datetime import date, datetime, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

from app.api.errors import API_ERROR_RESPONSES
from app.core.auth import AnalyticsReadAuth, ManagerAuth
from app.core.deps import ChClientDependency, QueryCacheDependency
from app.models.api import (
    DEFAULT_DATE_WINDOW_DAYS,
    MAX_DATE_WINDOW_DAYS,
    DateRangeQueryParams,
    ListQueryParams,
    MarketplaceFilter,
    build_paginated_response,
    get_date_range_query_params,
    get_list_query_params,
)
from app.services.finance_ym_service import FinanceSummaryService
from app.services.metrics_service import MetricsService
from app.services.tenancy import AccountAccessError
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status

router = APIRouter(prefix="/finance", tags=["finance"], responses=API_ERROR_RESPONSES)

_MOSCOW_TZ = ZoneInfo("Europe/Moscow")
_MAX_AGENT_REPORT_BYTES = 20 * 1024 * 1024
_XLSX_MAGIC = b"PK\x03\x04"


@router.get("/daily")
def finance_daily(
    *,
    auth: AnalyticsReadAuth,
    filters: DateRangeQueryParams = Depends(get_date_range_query_params),
    client: ChClientDependency,
    cache: QueryCacheDependency,
) -> dict[str, object]:
    service = MetricsService(client, cache)
    items = service.finance_daily(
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


@router.get("/balance")
def finance_balance(
    *,
    auth: AnalyticsReadAuth,
    filters: ListQueryParams = Depends(get_list_query_params),
    client: ChClientDependency,
    cache: QueryCacheDependency,
    as_of: date | None = None,
) -> dict[str, object]:
    service = MetricsService(client, cache)
    items = service.finance_balance(
        as_of=as_of,
        organization_id=auth.organization_id,
        marketplace=filters.marketplace,
        account_id=filters.account_id,
        limit=filters.query_limit,
        offset=filters.offset,
    )
    return build_paginated_response(items=items, limit=filters.limit, offset=filters.offset)


def _resolve_finance_window(date_from: date | None, date_to: date | None) -> tuple[date, date]:
    resolved_to = date_to or datetime.now(_MOSCOW_TZ).date()
    resolved_from = date_from or (resolved_to - timedelta(days=DEFAULT_DATE_WINDOW_DAYS))
    if resolved_from > resolved_to:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="date_from must be on or before date_to",
        )
    if (resolved_to - resolved_from).days > MAX_DATE_WINDOW_DAYS:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"date window must not exceed {MAX_DATE_WINDOW_DAYS} days",
        )
    return resolved_from, resolved_to


@router.get("/summary")
def finance_summary(
    *,
    auth: AnalyticsReadAuth,
    client: ChClientDependency,
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    marketplace: MarketplaceFilter = Query(default=None),
    account_id: str | None = Query(
        default=None, min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._:-]+$"
    ),
    fulfillment_model: Literal["", "fbo", "fbs", "dbs"] = Query(default=""),
    recognition_mode: Literal["operations", "bank_orders", "orders"] = Query(default="operations"),
) -> dict[str, Any]:
    resolved_from, resolved_to = _resolve_finance_window(date_from, date_to)
    return FinanceSummaryService(client).summary(
        organization_id=auth.organization_id,
        date_from=resolved_from,
        date_to=resolved_to,
        marketplace=marketplace,
        account_id=account_id,
        fulfillment_model=fulfillment_model,
        recognition_mode=recognition_mode,
    )


@router.get("/operations")
def finance_operations(
    *,
    auth: AnalyticsReadAuth,
    client: ChClientDependency,
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    marketplace: MarketplaceFilter = Query(default=None),
    account_id: str | None = Query(
        default=None, min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._:-]+$"
    ),
    category: str | None = Query(default=None, max_length=64),
    limit: int = Query(default=500, ge=1, le=5000),
    offset: int = Query(default=0, ge=0, le=50_000),
) -> dict[str, Any]:
    resolved_from, resolved_to = _resolve_finance_window(date_from, date_to)
    return FinanceSummaryService(client).operations(
        organization_id=auth.organization_id,
        date_from=resolved_from,
        date_to=resolved_to,
        marketplace=marketplace,
        account_id=account_id,
        category=category,
        limit=limit,
        offset=offset,
    )


@router.post("/agent-report/import")
async def import_ym_agent_report(
    *,
    request: Request,
    auth: ManagerAuth,
    client: ChClientDependency,
    account_id: str | None = Query(
        default=None, min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._:-]+$"
    ),
    period_month: str = Query(default="", max_length=7),
) -> dict[str, Any]:
    """Import a Yandex Market monthly agent report XLSX.

    Accepts either a raw binary XLSX body (with ``account_id`` and optional
    ``period_month`` query params) or a JSON body containing ``account_id``,
    ``period_month``, and base64-encoded ``content_base64``.
    """
    content_type = (request.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
    raw_body = await request.body()
    if len(raw_body) > _MAX_AGENT_REPORT_BYTES * 2:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail="Размер файла отчёта агента превышает 20 МБ",
        )

    resolved_account_id = account_id or ""
    resolved_period_month = period_month.strip()
    content: bytes

    if content_type == "application/json":
        try:
            payload = await request.json()
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Некорректный JSON-запрос",
            ) from exc
        if not isinstance(payload, dict):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Ожидался JSON-объект",
            )
        resolved_account_id = str(payload.get("account_id") or resolved_account_id).strip()
        resolved_period_month = str(payload.get("period_month") or resolved_period_month).strip()
        encoded = payload.get("content_base64")
        if not isinstance(encoded, str) or not encoded.strip():
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Поле content_base64 обязательно для JSON-импорта",
            )
        try:
            content = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Некорректное base64-содержимое файла",
            ) from exc
    else:
        content = raw_body

    if not resolved_account_id:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Укажите account_id кабинета Яндекс Маркета",
        )
    if not content:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Файл отчёта агента пустой",
        )
    if len(content) > _MAX_AGENT_REPORT_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail="Размер файла отчёта агента превышает 20 МБ",
        )
    if not content.startswith(_XLSX_MAGIC):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Ожидался файл XLSX (ZIP-контейнер)",
        )

    try:
        return FinanceSummaryService(client).import_agent_report(
            organization_id=auth.organization_id,
            account_id=resolved_account_id,
            content=content,
            period_month=resolved_period_month,
        )
    except AccountAccessError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc
    except NotImplementedError as exc:
        raise HTTPException(
            status_code=status.HTTP_501_NOT_IMPLEMENTED, detail=str(exc)
        ) from exc
