"""Pydantic schemas for Cashflow (DDS), Payment Calendar, and Financing Instruments."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

MarketplaceOrAll = Literal["wb", "ozon", "ym", "all"]
MarketplaceScoped = Literal["", "wb", "ozon", "ym"]
CashAccountKind = Literal["bank", "cash", "acquiring", "other"]
CategoryGroup = Literal["operating", "investing", "financing"]
OperationSource = Literal["manual", "mp_auto_payout", "bank_import", "loan_schedule"]
RecurrenceKind = Literal["once", "weekly", "monthly"]
PlannedStatus = Literal["planned", "paid", "skipped"]
InstrumentKind = Literal["loan", "credit_line", "investment"]
InstrumentStatus = Literal["active", "closed"]
RepaymentType = Literal["bullet_end", "annuity", "differentiated"]
ImportFormat = Literal["auto", "csv", "xlsx", "1c"]


def _normalize_mp_scope(value: str | None) -> str:
    raw = (value or "").strip().lower()
    if raw == "all":
        return ""
    return raw


class CashAccountCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    kind: CashAccountKind = "bank"
    currency: str = Field(default="RUB", min_length=3, max_length=10)
    opening_balance_rub: float = Field(
        default=0.0, ge=-1_000_000_000_000.0, le=1_000_000_000_000.0, allow_inf_nan=False
    )
    opening_date: date | None = None
    is_active: bool = True

    @field_validator("name", "currency")
    @classmethod
    def strip_text(cls, value: str) -> str:
        return value.strip()

    @field_validator("currency")
    @classmethod
    def upper_currency(cls, value: str) -> str:
        return value.strip().upper()


class CashAccountUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    kind: CashAccountKind | None = None
    currency: str | None = Field(default=None, min_length=3, max_length=10)
    opening_balance_rub: float | None = Field(
        default=None, ge=-1_000_000_000_000.0, le=1_000_000_000_000.0, allow_inf_nan=False
    )
    opening_date: date | None = None
    is_active: bool | None = None

    @field_validator("name")
    @classmethod
    def strip_name(cls, value: str | None) -> str | None:
        return value.strip() if value is not None else None

    @field_validator("currency")
    @classmethod
    def upper_currency(cls, value: str | None) -> str | None:
        return value.strip().upper() if value is not None else None


class CashAccountRead(BaseModel):
    cash_account_id: str
    organization_id: str
    name: str
    kind: CashAccountKind
    currency: str
    opening_balance_rub: float
    opening_date: date
    current_balance_rub: float
    is_active: bool
    created_at: datetime | None = None
    updated_at: datetime | None = None


class CashflowOperationCreate(BaseModel):
    cash_account_id: str = Field(default="main", min_length=1, max_length=64)
    op_date: date
    amount_rub: float = Field(ge=-1_000_000_000_000.0, le=1_000_000_000_000.0, allow_inf_nan=False)
    category_group: CategoryGroup = "operating"
    category: str = Field(default="other", min_length=1, max_length=128)
    counterparty: str = Field(default="", max_length=255)
    marketplace: MarketplaceOrAll | Literal[""] = ""
    account_id: str = Field(default="", max_length=64)
    source: OperationSource = "manual"
    external_ref: str = Field(default="", max_length=255)
    comment: str = Field(default="", max_length=1000)

    @field_validator(
        "cash_account_id", "category", "counterparty", "account_id", "external_ref", "comment"
    )
    @classmethod
    def strip_text(cls, value: str) -> str:
        return value.strip()

    @field_validator("marketplace", mode="before")
    @classmethod
    def normalize_mp(cls, value: str | None) -> str:
        return _normalize_mp_scope(value)

    @model_validator(mode="after")
    def validate_scope(self) -> CashflowOperationCreate:
        if not self.marketplace and self.account_id:
            raise ValueError("account_id requires a specific marketplace ('wb', 'ozon', or 'ym')")
        return self


class CashflowOperationUpdate(BaseModel):
    cash_account_id: str | None = Field(default=None, min_length=1, max_length=64)
    op_date: date | None = None
    amount_rub: float | None = Field(
        default=None, ge=-1_000_000_000_000.0, le=1_000_000_000_000.0, allow_inf_nan=False
    )
    category_group: CategoryGroup | None = None
    category: str | None = Field(default=None, min_length=1, max_length=128)
    counterparty: str | None = Field(default=None, max_length=255)
    marketplace: MarketplaceOrAll | Literal[""] | None = None
    account_id: str | None = Field(default=None, max_length=64)
    comment: str | None = Field(default=None, max_length=1000)

    @field_validator("cash_account_id", "category", "counterparty", "account_id", "comment")
    @classmethod
    def strip_opt_text(cls, value: str | None) -> str | None:
        return value.strip() if value is not None else None

    @field_validator("marketplace", mode="before")
    @classmethod
    def normalize_mp(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _normalize_mp_scope(value)


class CashflowOperationRead(BaseModel):
    op_id: str
    organization_id: str
    cash_account_id: str
    op_date: date
    amount_rub: float
    category_group: CategoryGroup
    category: str
    counterparty: str
    marketplace: MarketplaceScoped
    account_id: str
    source: OperationSource
    external_ref: str
    comment: str
    created_at: datetime | None = None
    updated_at: datetime | None = None


class PaginationMeta(BaseModel):
    total: int
    limit: int
    offset: int


class CashflowOperationListResponse(BaseModel):
    items: list[CashflowOperationRead]
    opening_cash_rub: float
    total_inflows_rub: float
    total_outflows_rub: float
    net_cashflow_rub: float
    closing_cash_rub: float
    reconciliation_ok: bool
    pagination: PaginationMeta


class CashflowImportRequest(BaseModel):
    content: str | None = Field(default=None, max_length=15_000_000)
    file_base64: str | None = Field(default=None, max_length=20_000_000)
    filename: str = Field(default="", max_length=255)
    cash_account_id: str = Field(default="main", min_length=1, max_length=64)
    format: ImportFormat = "auto"
    default_category_group: CategoryGroup = "operating"
    default_category: str = Field(default="other", min_length=1, max_length=128)

    @field_validator("filename", "cash_account_id", "default_category")
    @classmethod
    def strip_text(cls, value: str) -> str:
        return value.strip()

    @model_validator(mode="after")
    def validate_payload(self) -> CashflowImportRequest:
        if not (self.content and self.content.strip()) and not (
            self.file_base64 and self.file_base64.strip()
        ):
            raise ValueError("Either content or file_base64 must be provided")
        return self


class CashflowImportResult(BaseModel):
    detected_format: Literal["csv", "xlsx", "1c"]
    imported: int
    skipped_duplicates: int
    errors: list[str] = Field(default_factory=list)
    items: list[CashflowOperationRead] = Field(default_factory=list)


class MonthlyCashflowRow(BaseModel):
    month: str
    opening_cash_rub: float
    operating_inflows_rub: float
    operating_outflows_rub: float
    operating_net_rub: float
    investing_inflows_rub: float
    investing_outflows_rub: float
    investing_net_rub: float
    financing_inflows_rub: float
    financing_outflows_rub: float
    financing_net_rub: float
    total_inflows_rub: float
    total_outflows_rub: float
    net_cashflow_rub: float
    closing_cash_rub: float
    reconciliation_ok: bool
    by_marketplace: dict[str, float]
    by_category: dict[str, float]


class MonthlyCashflowResponse(BaseModel):
    months: list[MonthlyCashflowRow]
    totals: MonthlyCashflowRow


class SyncPayoutsRequest(BaseModel):
    date_from: date | None = None
    date_to: date | None = None
    marketplace: MarketplaceOrAll = "all"
    cash_account_id: str | None = Field(default=None, max_length=64)

    @field_validator("cash_account_id")
    @classmethod
    def strip_account(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @model_validator(mode="after")
    def validate_dates(self) -> SyncPayoutsRequest:
        if (
            self.date_from is not None
            and self.date_to is not None
            and self.date_from > self.date_to
        ):
            raise ValueError("date_from must be on or before date_to")
        return self


class SyncPayoutsMarketplaceStatus(BaseModel):
    synced: int
    skipped_existing: int
    total_amount_rub: float = 0.0
    status: str = "ok"
    note: str = ""


class SyncPayoutsResponse(BaseModel):
    date_from: date
    date_to: date
    cash_account_id: str
    synced: int
    skipped_existing: int
    by_marketplace: dict[str, SyncPayoutsMarketplaceStatus]


class PlannedCashflowCreate(BaseModel):
    cash_account_id: str = Field(default="", max_length=64)
    planned_date: date
    amount_rub: float = Field(ge=-1_000_000_000_000.0, le=1_000_000_000_000.0, allow_inf_nan=False)
    category_group: CategoryGroup = "operating"
    category: str = Field(default="other", min_length=1, max_length=128)
    counterparty: str = Field(default="", max_length=255)
    marketplace: MarketplaceOrAll | Literal[""] = ""
    account_id: str = Field(default="", max_length=64)
    recurrence: RecurrenceKind = "once"
    recurrence_end_date: date | None = None
    status: PlannedStatus = "planned"
    instrument_id: str = Field(default="", max_length=64)
    comment: str = Field(default="", max_length=1000)

    @field_validator(
        "cash_account_id", "category", "counterparty", "account_id", "instrument_id", "comment"
    )
    @classmethod
    def strip_text(cls, value: str) -> str:
        return value.strip()

    @field_validator("marketplace", mode="before")
    @classmethod
    def normalize_mp(cls, value: str | None) -> str:
        return _normalize_mp_scope(value)

    @model_validator(mode="after")
    def validate_scope(self) -> PlannedCashflowCreate:
        if not self.marketplace and self.account_id:
            raise ValueError("account_id requires a specific marketplace ('wb', 'ozon', or 'ym')")
        if self.recurrence_end_date is not None and self.recurrence_end_date < self.planned_date:
            raise ValueError("recurrence_end_date must be on or after planned_date")
        return self


class PlannedCashflowUpdate(BaseModel):
    cash_account_id: str | None = Field(default=None, max_length=64)
    planned_date: date | None = None
    amount_rub: float | None = Field(
        default=None, ge=-1_000_000_000_000.0, le=1_000_000_000_000.0, allow_inf_nan=False
    )
    category_group: CategoryGroup | None = None
    category: str | None = Field(default=None, min_length=1, max_length=128)
    counterparty: str | None = Field(default=None, max_length=255)
    marketplace: MarketplaceOrAll | Literal[""] | None = None
    account_id: str | None = Field(default=None, max_length=64)
    recurrence: RecurrenceKind | None = None
    recurrence_end_date: date | None = None
    status: PlannedStatus | None = None
    comment: str | None = Field(default=None, max_length=1000)

    @field_validator("cash_account_id", "category", "counterparty", "account_id", "comment")
    @classmethod
    def strip_opt_text(cls, value: str | None) -> str | None:
        return value.strip() if value is not None else None

    @field_validator("marketplace", mode="before")
    @classmethod
    def normalize_mp(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _normalize_mp_scope(value)


class PlannedCashflowRead(BaseModel):
    planned_id: str
    organization_id: str
    cash_account_id: str
    planned_date: date
    amount_rub: float
    category_group: CategoryGroup
    category: str
    counterparty: str
    marketplace: MarketplaceScoped
    account_id: str
    recurrence: RecurrenceKind
    recurrence_end_date: date | None = None
    status: PlannedStatus
    instrument_id: str
    comment: str
    created_at: datetime | None = None
    updated_at: datetime | None = None


class CalendarEventItem(BaseModel):
    source_type: Literal["planned", "loan_installment"]
    source_id: str
    title: str
    category_group: CategoryGroup
    category: str
    counterparty: str
    marketplace: MarketplaceScoped
    amount_rub: float


class DailyCashProjectionRow(BaseModel):
    day: date
    opening_cash_rub: float
    inflows_rub: float
    outflows_rub: float
    net_rub: float
    closing_cash_rub: float
    is_cash_gap: bool
    events: list[CalendarEventItem] = Field(default_factory=list)


class CashGapItem(BaseModel):
    start_date: date
    end_date: date
    worst_date: date
    min_balance_rub: float
    shortfall_rub: float
    drivers: list[str] = Field(default_factory=list)


class CashCalendarResponse(BaseModel):
    as_of_date: date
    horizon_days: Literal[30, 60, 90]
    starting_cash_rub: float
    min_projected_cash_rub: float
    min_projected_date: date
    has_cash_gap: bool
    cash_gaps: list[CashGapItem]
    daily_projection: list[DailyCashProjectionRow]


class FinancingInstrumentCreate(BaseModel):
    kind: InstrumentKind = "loan"
    counterparty: str = Field(min_length=1, max_length=255)
    cash_account_id: str = Field(default="main", max_length=64)
    principal_rub: float = Field(gt=0.0, le=1_000_000_000_000.0, allow_inf_nan=False)
    received_date: date
    term_months: int = Field(ge=1, le=600)
    annual_rate_pct: float = Field(default=0.0, ge=0.0, le=1000.0, allow_inf_nan=False)
    repayment_type: RepaymentType = "annuity"
    status: InstrumentStatus = "active"
    comment: str = Field(default="", max_length=1000)
    record_receipt_in_dds: bool = True

    @field_validator("counterparty", "cash_account_id", "comment")
    @classmethod
    def strip_text(cls, value: str) -> str:
        return value.strip()


class FinancingInstrumentUpdate(BaseModel):
    kind: InstrumentKind | None = None
    counterparty: str | None = Field(default=None, min_length=1, max_length=255)
    cash_account_id: str | None = Field(default=None, max_length=64)
    principal_rub: float | None = Field(
        default=None, gt=0.0, le=1_000_000_000_000.0, allow_inf_nan=False
    )
    received_date: date | None = None
    term_months: int | None = Field(default=None, ge=1, le=600)
    annual_rate_pct: float | None = Field(default=None, ge=0.0, le=1000.0, allow_inf_nan=False)
    repayment_type: RepaymentType | None = None
    status: InstrumentStatus | None = None
    comment: str | None = Field(default=None, max_length=1000)

    @field_validator("counterparty", "cash_account_id", "comment")
    @classmethod
    def strip_opt_text(cls, value: str | None) -> str | None:
        return value.strip() if value is not None else None


class FinancingInstrumentRead(BaseModel):
    instrument_id: str
    organization_id: str
    kind: InstrumentKind
    counterparty: str
    cash_account_id: str
    principal_rub: float
    received_date: date
    term_months: int
    annual_rate_pct: float
    repayment_type: RepaymentType
    monthly_interest_pnl_rub: float
    monthly_cashflow_dds_rub: float
    remaining_principal_rub: float
    status: InstrumentStatus
    comment: str
    created_at: datetime | None = None
    updated_at: datetime | None = None


class LoansSummary(BaseModel):
    active_count: int
    total_principal_rub: float
    remaining_debt_rub: float
    monthly_interest_pnl_rub: float
    monthly_cashflow_dds_rub: float


class LoansListResponse(BaseModel):
    items: list[FinancingInstrumentRead]
    summary: LoansSummary


class ScheduleInstallmentRead(BaseModel):
    period_index: int
    due_date: date
    opening_principal_rub: float
    principal_payment_rub: float
    interest_payment_rub: float
    total_payment_rub: float
    closing_principal_rub: float


class LoanScheduleResponse(BaseModel):
    instrument: FinancingInstrumentRead
    schedule: list[ScheduleInstallmentRead]
