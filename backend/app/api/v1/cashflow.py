"""Cashflow (DDS), payment calendar, statement import, payout sync, and loans API."""

from __future__ import annotations

import io
from datetime import date

from app.api.errors import API_ERROR_RESPONSES
from app.core.auth import AdminAuth, AuthContext
from app.core.deps import ChClientDependency, QueryCacheDependency
from app.models.cashflow import (
    CashAccountCreate,
    CashAccountRead,
    CashAccountUpdate,
    CashCalendarResponse,
    CashflowImportRequest,
    CashflowImportResult,
    CashflowOperationCreate,
    CashflowOperationListResponse,
    CashflowOperationRead,
    CashflowOperationUpdate,
    CategoryGroup,
    FinancingInstrumentCreate,
    FinancingInstrumentRead,
    FinancingInstrumentUpdate,
    LoanScheduleResponse,
    LoansListResponse,
    MarketplaceOrAll,
    MonthlyCashflowResponse,
    OperationSource,
    PlannedCashflowCreate,
    PlannedCashflowRead,
    PlannedCashflowUpdate,
    PlannedStatus,
    SyncPayoutsRequest,
    SyncPayoutsResponse,
)
from app.services.cashflow_service import CashflowService
from app.services.tenancy import AccountAccessError
from fastapi import APIRouter, HTTPException, Query, status
from fastapi.responses import StreamingResponse

router = APIRouter(prefix="/cashflow", tags=["cashflow"], responses=API_ERROR_RESPONSES)


def _svc(ch: ChClientDependency, auth: AuthContext) -> CashflowService:
    return CashflowService(ch, auth.organization_id)


def _validate_dates(date_from: date | None, date_to: date | None) -> None:
    if date_from is not None and date_to is not None and date_from > date_to:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="date_from must be on or before date_to",
        )


def _validate_horizon_days(horizon_days: int) -> None:
    if horizon_days not in (30, 60, 90):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="horizon_days must be 30, 60, or 90",
        )


# -- Cash Accounts ------------------------------------------------------------------------


@router.get("/accounts")
def list_cash_accounts(
    ch: ChClientDependency,
    auth: AdminAuth,
) -> list[CashAccountRead]:
    return _svc(ch, auth).list_accounts()


@router.post("/accounts", status_code=status.HTTP_201_CREATED)
def create_cash_account(
    body: CashAccountCreate,
    ch: ChClientDependency,
    auth: AdminAuth,
    cache: QueryCacheDependency,
) -> CashAccountRead:
    created = _svc(ch, auth).create_account(body)
    if cache is not None:
        cache.invalidate()
    return created


@router.patch("/accounts/{cash_account_id}")
def update_cash_account(
    cash_account_id: str,
    body: CashAccountUpdate,
    ch: ChClientDependency,
    auth: AdminAuth,
    cache: QueryCacheDependency,
) -> CashAccountRead:
    updated = _svc(ch, auth).update_account(cash_account_id, body)
    if updated is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="cash account not found")
    if cache is not None:
        cache.invalidate()
    return updated


@router.delete("/accounts/{cash_account_id}")
def delete_cash_account(
    cash_account_id: str,
    ch: ChClientDependency,
    auth: AdminAuth,
    cache: QueryCacheDependency,
) -> dict[str, bool]:
    if not _svc(ch, auth).delete_account(cash_account_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="cash account not found")
    if cache is not None:
        cache.invalidate()
    return {"deleted": True}


# -- Operations Ledger & Statement Import -------------------------------------------------


@router.get("/operations")
def list_operations(
    ch: ChClientDependency,
    auth: AdminAuth,
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    cash_account_id: str | None = Query(default=None, max_length=64),
    category_group: CategoryGroup | None = Query(default=None),
    marketplace: MarketplaceOrAll | None = Query(default=None),
    account_id: str | None = Query(default=None, max_length=64),
    source: OperationSource | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=5000),
    offset: int = Query(default=0, ge=0),
) -> CashflowOperationListResponse:
    _validate_dates(date_from, date_to)
    return _svc(ch, auth).list_operations(
        date_from=date_from,
        date_to=date_to,
        cash_account_id=cash_account_id,
        category_group=category_group,
        marketplace=marketplace,
        account_id=account_id,
        source=source,
        limit=limit,
        offset=offset,
    )


@router.post("/operations", status_code=status.HTTP_201_CREATED)
def create_operation(
    body: CashflowOperationCreate,
    ch: ChClientDependency,
    auth: AdminAuth,
    cache: QueryCacheDependency,
) -> CashflowOperationRead:
    try:
        created = _svc(ch, auth).create_operation(body)
    except AccountAccessError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    if cache is not None:
        cache.invalidate()
    return created


@router.patch("/operations/{op_id}")
def update_operation(
    op_id: str,
    body: CashflowOperationUpdate,
    ch: ChClientDependency,
    auth: AdminAuth,
    cache: QueryCacheDependency,
) -> CashflowOperationRead:
    try:
        updated = _svc(ch, auth).update_operation(op_id, body)
    except AccountAccessError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    if updated is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="cashflow operation not found"
        )
    if cache is not None:
        cache.invalidate()
    return updated


@router.delete("/operations/{op_id}")
def delete_operation(
    op_id: str,
    ch: ChClientDependency,
    auth: AdminAuth,
    cache: QueryCacheDependency,
) -> dict[str, bool]:
    if not _svc(ch, auth).delete_operation(op_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="cashflow operation not found"
        )
    if cache is not None:
        cache.invalidate()
    return {"deleted": True}


@router.post("/operations/import")
def import_operations(
    body: CashflowImportRequest,
    ch: ChClientDependency,
    auth: AdminAuth,
    cache: QueryCacheDependency,
) -> CashflowImportResult:
    result = _svc(ch, auth).import_operations(body)
    if cache is not None:
        cache.invalidate()
    return result


# -- Monthly DDS & Marketplace Auto-Payout Sync -------------------------------------------


@router.get("/monthly")
def get_monthly_cashflow(
    ch: ChClientDependency,
    auth: AdminAuth,
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    cash_account_id: str | None = Query(default=None, max_length=64),
    marketplace: MarketplaceOrAll | None = Query(default=None),
    account_id: str | None = Query(default=None, max_length=64),
) -> MonthlyCashflowResponse:
    _validate_dates(date_from, date_to)
    return _svc(ch, auth).get_monthly(
        date_from=date_from,
        date_to=date_to,
        cash_account_id=cash_account_id,
        marketplace=marketplace,
        account_id=account_id,
    )


@router.post("/sync-payouts")
def sync_marketplace_payouts(
    ch: ChClientDependency,
    auth: AdminAuth,
    cache: QueryCacheDependency,
    body: SyncPayoutsRequest | None = None,
) -> SyncPayoutsResponse:
    result = _svc(ch, auth).sync_payouts(body)
    if cache is not None:
        cache.invalidate()
    return result


# -- Planned Cashflow & Payment Calendar --------------------------------------------------


@router.get("/planned")
def list_planned_cashflow(
    ch: ChClientDependency,
    auth: AdminAuth,
    status_filter: PlannedStatus | None = Query(default=None, alias="status"),
) -> list[PlannedCashflowRead]:
    return _svc(ch, auth).list_planned(status_filter=status_filter)


@router.post("/planned", status_code=status.HTTP_201_CREATED)
def create_planned_cashflow(
    body: PlannedCashflowCreate,
    ch: ChClientDependency,
    auth: AdminAuth,
    cache: QueryCacheDependency,
) -> PlannedCashflowRead:
    try:
        created = _svc(ch, auth).create_planned(body)
    except AccountAccessError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    if cache is not None:
        cache.invalidate()
    return created


@router.patch("/planned/{planned_id}")
def update_planned_cashflow(
    planned_id: str,
    body: PlannedCashflowUpdate,
    ch: ChClientDependency,
    auth: AdminAuth,
    cache: QueryCacheDependency,
) -> PlannedCashflowRead:
    try:
        updated = _svc(ch, auth).update_planned(planned_id, body)
    except AccountAccessError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    if updated is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="planned cashflow item not found"
        )
    if cache is not None:
        cache.invalidate()
    return updated


@router.delete("/planned/{planned_id}")
def delete_planned_cashflow(
    planned_id: str,
    ch: ChClientDependency,
    auth: AdminAuth,
    cache: QueryCacheDependency,
) -> dict[str, bool]:
    if not _svc(ch, auth).delete_planned(planned_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="planned cashflow item not found"
        )
    if cache is not None:
        cache.invalidate()
    return {"deleted": True}


@router.get("/calendar")
def get_payment_calendar(
    ch: ChClientDependency,
    auth: AdminAuth,
    horizon_days: int = Query(default=30),
    as_of_date: date | None = Query(default=None),
    cash_account_id: str | None = Query(default=None, max_length=64),
    marketplace: MarketplaceOrAll | None = Query(default=None),
    include_loans: bool = Query(default=True),
) -> CashCalendarResponse:
    _validate_horizon_days(horizon_days)
    return _svc(ch, auth).get_calendar(
        horizon_days=horizon_days,
        as_of_date=as_of_date,
        cash_account_id=cash_account_id,
        marketplace=marketplace,
        include_loans=include_loans,
    )


# -- Loans & Financing Instruments --------------------------------------------------------


@router.get("/loans")
def list_loans(
    ch: ChClientDependency,
    auth: AdminAuth,
    as_of_date: date | None = Query(default=None),
) -> LoansListResponse:
    return _svc(ch, auth).list_loans(as_of_date=as_of_date)


@router.get("/loans/{instrument_id}/schedule")
def get_loan_schedule(
    instrument_id: str,
    ch: ChClientDependency,
    auth: AdminAuth,
) -> LoanScheduleResponse:
    res = _svc(ch, auth).get_loan_schedule(instrument_id)
    if res is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="financing instrument not found"
        )
    return res


@router.post("/loans", status_code=status.HTTP_201_CREATED)
def create_loan(
    body: FinancingInstrumentCreate,
    ch: ChClientDependency,
    auth: AdminAuth,
    cache: QueryCacheDependency,
) -> FinancingInstrumentRead:
    created = _svc(ch, auth).create_loan(body)
    if cache is not None:
        cache.invalidate()
    return created


@router.patch("/loans/{instrument_id}")
def update_loan(
    instrument_id: str,
    body: FinancingInstrumentUpdate,
    ch: ChClientDependency,
    auth: AdminAuth,
    cache: QueryCacheDependency,
) -> FinancingInstrumentRead:
    updated = _svc(ch, auth).update_loan(instrument_id, body)
    if updated is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="financing instrument not found"
        )
    if cache is not None:
        cache.invalidate()
    return updated


@router.delete("/loans/{instrument_id}")
def delete_loan(
    instrument_id: str,
    ch: ChClientDependency,
    auth: AdminAuth,
    cache: QueryCacheDependency,
) -> dict[str, bool]:
    if not _svc(ch, auth).delete_loan(instrument_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="financing instrument not found"
        )
    if cache is not None:
        cache.invalidate()
    return {"deleted": True}


# -- Multi-Sheet XLSX Export --------------------------------------------------------------


@router.get("/export.xlsx")
def export_cashflow_xlsx(
    ch: ChClientDependency,
    auth: AdminAuth,
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    cash_account_id: str | None = Query(default=None, max_length=64),
    marketplace: MarketplaceOrAll | None = Query(default=None),
    account_id: str | None = Query(default=None, max_length=64),
    horizon_days: int = Query(default=30),
) -> StreamingResponse:
    _validate_dates(date_from, date_to)
    _validate_horizon_days(horizon_days)
    payload = _svc(ch, auth).export_xlsx(
        date_from=date_from,
        date_to=date_to,
        cash_account_id=cash_account_id,
        marketplace=marketplace,
        account_id=account_id,
        horizon_days=horizon_days,
    )
    suffix = f"{date_from.isoformat()}_{date_to.isoformat()}" if date_from and date_to else "all"
    filename = f"cashflow_{suffix}.xlsx"
    return StreamingResponse(
        io.BytesIO(payload),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
