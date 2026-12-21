"""Pydantic schemas for the Management Balance Sheet (Управленческий баланс) and reconciliation."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field

MarketplaceOrAll = Literal["wb", "ozon", "ym", "all"]
ReconciliationStatus = Literal["ok", "warn"]


class ReceivableAccountDetail(BaseModel):
    marketplace: Literal["wb", "ozon", "ym"]
    account_id: str
    account_title: str = ""
    receivable_rub: float = 0.0
    for_withdraw_rub: float | None = None
    for_withdraw_display: str = "Не применимо"
    as_of_source: str = ""
    source: str = ""
    note: str = ""


class ReceivableBreakdown(BaseModel):
    wb_rub: float = 0.0
    wb_for_withdraw_rub: float | None = None
    ozon_rub: float = 0.0
    ym_rub: float = 0.0
    total_rub: float = 0.0
    accounts: list[ReceivableAccountDetail] = Field(default_factory=list)


class InventoryMarketplaceDetail(BaseModel):
    marketplace: Literal["wb", "ozon", "ym"]
    account_id: str
    mp_warehouse_rub: float = 0.0
    source: str = ""


class InventoryBreakdown(BaseModel):
    mp_warehouse_rub: float = 0.0
    own_warehouse_rub: float = 0.0
    in_transit_rub: float = 0.0
    total_rub: float = 0.0
    own_warehouse_scope: str = "organization_level"
    in_transit_scope: str = "organization_level"
    by_marketplace: list[InventoryMarketplaceDetail] = Field(default_factory=list)


class AssetsSection(BaseModel):
    cash_rub: float = 0.0
    cash_scope: str = "organization_level"
    receivable: ReceivableBreakdown = Field(default_factory=ReceivableBreakdown)
    inventory: InventoryBreakdown = Field(default_factory=InventoryBreakdown)
    total_assets_rub: float = 0.0


class LiabilitiesSection(BaseModel):
    loans_principal_rub: float = 0.0
    loans_scope: str = "organization_level"
    tax_accrued_rub: float = 0.0
    tax_paid_rub: float = 0.0
    tax_payable_rub: float = 0.0
    vat_accrued_rub: float = 0.0
    vat_paid_rub: float = 0.0
    vat_payable_rub: float = 0.0
    accounts_payable_rub: float = 0.0
    total_liabilities_rub: float = 0.0


class EquitySection(BaseModel):
    equity_rub: float = 0.0
    equity_prev_month_rub: float | None = None
    equity_mom_growth_rub: float | None = None
    equity_mom_growth_pct: float | None = None


class CapitalKpisSection(BaseModel):
    revenue_12m_rub: float = 0.0
    ebitda_12m_rub: float = 0.0
    net_profit_12m_rub: float = 0.0
    ebitda_multiplier: float = 2.0
    valuation_rub: float = 0.0
    credit_load_pct: float | None = None
    headcount: int = 1
    payroll_monthly_rub: float = 0.0
    net_profit_12m_per_employee_rub: float | None = None
    net_profit_monthly_per_employee_rub: float | None = None
    payroll_per_employee_rub: float | None = None


class ReconciliationCheck(BaseModel):
    name: str
    title: str
    status: ReconciliationStatus
    diff_rub: float = 0.0
    expected_rub: float = 0.0
    actual_rub: float = 0.0
    detail: str = ""


class ReconciliationSection(BaseModel):
    period_from: date
    period_to: date
    pnl_net_profit_period_rub: float = 0.0
    dds_operating_net_rub: float = 0.0
    ar_delta_rub: float = 0.0
    inventory_delta_rub: float = 0.0
    tax_payable_delta_rub: float = 0.0
    working_capital_delta_rub: float = 0.0
    balance_equation_diff_rub: float = 0.0
    checks: list[ReconciliationCheck] = Field(default_factory=list)


class BalanceSheetResponse(BaseModel):
    as_of: date
    organization_id: str
    marketplace: MarketplaceOrAll = "all"
    account_id: str = ""
    scope_note: str = ""
    assets: AssetsSection
    liabilities: LiabilitiesSection
    equity: EquitySection
    kpis: CapitalKpisSection
    reconciliation: ReconciliationSection


class BalanceSnapshotRequest(BaseModel):
    as_of: date | None = None
    ebitda_multiplier: float | None = Field(default=None, ge=0.0, le=100.0, allow_inf_nan=False)
    headcount: int | None = Field(default=None, ge=0, le=100_000)


class BalanceSnapshotRow(BaseModel):
    snapshot_month: date
    organization_id: str
    cash_rub: float = 0.0
    receivable_wb_rub: float = 0.0
    receivable_ozon_rub: float = 0.0
    receivable_ym_rub: float = 0.0
    receivable_total_rub: float = 0.0
    inventory_mp_rub: float = 0.0
    inventory_own_rub: float = 0.0
    inventory_in_transit_rub: float = 0.0
    inventory_total_rub: float = 0.0
    total_assets_rub: float = 0.0
    loans_principal_rub: float = 0.0
    tax_accrued_rub: float = 0.0
    tax_paid_rub: float = 0.0
    tax_payable_rub: float = 0.0
    vat_payable_rub: float = 0.0
    accounts_payable_rub: float = 0.0
    total_liabilities_rub: float = 0.0
    equity_rub: float = 0.0
    revenue_12m_rub: float = 0.0
    ebitda_12m_rub: float = 0.0
    net_profit_12m_rub: float = 0.0
    ebitda_multiplier: float = 2.0
    valuation_rub: float = 0.0
    headcount: int = 1
    profit_per_employee_rub: float | None = None
    payroll_per_employee_rub: float | None = None
    credit_load_pct: float | None = None
    equity_mom_growth_pct: float | None = None
    reconciliation_diff_rub: float = 0.0
    updated_at: datetime | None = None


class BalanceHistoryResponse(BaseModel):
    items: list[BalanceSnapshotRow] = Field(default_factory=list)
