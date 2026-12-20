"""Management Balance Sheet (Управленческий баланс) endpoints."""

from __future__ import annotations

import io
from datetime import date, datetime
from zoneinfo import ZoneInfo

from app.api.errors import API_ERROR_RESPONSES
from app.core.auth import AdminAuth, Scope, require_role
from app.core.deps import ChClientDependency, QueryCacheDependency
from app.models.balance import (
    BalanceHistoryResponse,
    BalanceSheetResponse,
    BalanceSnapshotRequest,
    BalanceSnapshotRow,
    MarketplaceOrAll,
)
from app.models.organization import OrgMemberRole
from app.services.balance_sheet_service import BalanceSheetService
from fastapi import APIRouter, Body, Depends, Query
from fastapi.responses import StreamingResponse

router = APIRouter(
    prefix="/balance",
    tags=["balance"],
    responses=API_ERROR_RESPONSES,
    dependencies=[Depends(require_role(OrgMemberRole.admin, scope=Scope.write_settings))],
)

_MSK = ZoneInfo("Europe/Moscow")


def _svc(ch: ChClientDependency, auth: AdminAuth) -> BalanceSheetService:
    return BalanceSheetService(ch, auth.organization_id)


@router.get("")
def get_balance_sheet(
    ch: ChClientDependency,
    auth: AdminAuth,
    as_of: date | None = Query(default=None),
    marketplace: MarketplaceOrAll | None = Query(default=None),
    account_id: str | None = Query(
        default=None, min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._:-]+$"
    ),
    ebitda_multiplier: float | None = Query(default=None, ge=0.0, le=100.0),
    headcount: int | None = Query(default=None, ge=0, le=100_000),
) -> BalanceSheetResponse:
    return _svc(ch, auth).get_balance_sheet(
        as_of=as_of,
        marketplace=marketplace,
        account_id=account_id,
        ebitda_multiplier=ebitda_multiplier,
        headcount=headcount,
    )


@router.post("/snapshot")
def create_balance_snapshot(
    ch: ChClientDependency,
    auth: AdminAuth,
    cache: QueryCacheDependency,
    body: BalanceSnapshotRequest | None = Body(default=None),
) -> BalanceSnapshotRow:
    req = body or BalanceSnapshotRequest()
    row = _svc(ch, auth).create_snapshot(
        as_of=req.as_of,
        ebitda_multiplier=req.ebitda_multiplier,
        headcount=req.headcount,
    )
    if cache is not None:
        cache.invalidate()
    return row


@router.get("/history")
def list_balance_history(
    ch: ChClientDependency,
    auth: AdminAuth,
    limit: int = Query(default=24, ge=1, le=240),
    offset: int = Query(default=0, ge=0, le=10_000),
) -> BalanceHistoryResponse:
    return _svc(ch, auth).list_history(limit=limit, offset=offset)


@router.get("/export.xlsx")
def export_balance_xlsx(
    ch: ChClientDependency,
    auth: AdminAuth,
    as_of: date | None = Query(default=None),
    marketplace: MarketplaceOrAll | None = Query(default=None),
    account_id: str | None = Query(
        default=None, min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._:-]+$"
    ),
    ebitda_multiplier: float | None = Query(default=None, ge=0.0, le=100.0),
    headcount: int | None = Query(default=None, ge=0, le=100_000),
) -> StreamingResponse:
    resolved_as_of = as_of or datetime.now(_MSK).date()
    payload = _svc(ch, auth).export_xlsx(
        as_of=resolved_as_of,
        marketplace=marketplace,
        account_id=account_id,
        ebitda_multiplier=ebitda_multiplier,
        headcount=headcount,
    )
    filename = f"balance_sheet_{resolved_as_of.isoformat()}.xlsx"
    return StreamingResponse(
        io.BytesIO(payload),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
