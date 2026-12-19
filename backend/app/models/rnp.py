"""Pydantic schemas for RNP sales plans, pacing, monitoring, and daily pulse."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

MarketplaceOrAll = Literal["wb", "ozon", "ym", "all"]
PacingStatus = Literal["no_plan", "ahead", "on_track", "behind_mild", "behind_critical"]
GroupByMode = Literal["sku", "account"]

_MIN_PLAN_DATE = date(2015, 1, 1)
_MAX_PLAN_DATE = date(2100, 12, 31)


def _normalize_month(value: date) -> date:
    if value < _MIN_PLAN_DATE or value > _MAX_PLAN_DATE:
        raise ValueError("plan_month must be between 2015-01-01 and 2100-12-31")
    return value.replace(day=1)


class SalesPlanUpsert(BaseModel):
    plan_id: str | None = Field(default=None, max_length=64)
    marketplace: MarketplaceOrAll = "all"
    account_id: str = Field(default="", max_length=64)
    plan_month: date
    product_id: str = Field(default="", max_length=128)
    offer_id: str = Field(default="", max_length=300)
    group_sku: str = Field(default="", max_length=300)
    plan_margin_rub: float = Field(default=0.0, ge=0.0, le=1_000_000_000_000.0, allow_inf_nan=False)
    plan_avg_check_rub: float = Field(
        default=0.0, ge=0.0, le=1_000_000_000_000.0, allow_inf_nan=False
    )
    plan_buyout_pct: float = Field(default=0.0, ge=0.0, le=100.0, allow_inf_nan=False)
    plan_margin_pct: float = Field(default=0.0, ge=0.0, le=100.0, allow_inf_nan=False)
    plan_drr_pct: float = Field(default=0.0, ge=0.0, le=1000.0, allow_inf_nan=False)
    plan_orders_qty: int | None = Field(default=None, ge=0, le=1_000_000_000)
    competitor_ref_url: str = Field(default="", max_length=1000)
    competitor_monthly_qty: int = Field(default=0, ge=0, le=1_000_000_000)
    competitor_avg_check_rub: float = Field(
        default=0.0, ge=0.0, le=1_000_000_000_000.0, allow_inf_nan=False
    )

    @field_validator("plan_month")
    @classmethod
    def validate_plan_month(cls, value: date) -> date:
        return _normalize_month(value)

    @field_validator("account_id", "product_id", "offer_id", "group_sku", "competitor_ref_url")
    @classmethod
    def strip_text(cls, value: str) -> str:
        return value.strip()

    @model_validator(mode="after")
    def validate_scope(self) -> SalesPlanUpsert:
        if self.marketplace == "all" and self.account_id:
            raise ValueError("account_id must be empty when marketplace is 'all'")
        return self


class SalesPlanBatchUpsert(BaseModel):
    plans: list[SalesPlanUpsert] = Field(min_length=1, max_length=5000)


class SalesPlanItem(BaseModel):
    plan_id: str
    organization_id: str
    marketplace: MarketplaceOrAll
    account_id: str
    plan_month: date
    product_id: str
    offer_id: str = ""
    group_sku: str = ""
    plan_margin_rub: float
    plan_avg_check_rub: float
    plan_buyout_pct: float
    plan_margin_pct: float
    plan_drr_pct: float
    plan_orders_qty: int
    plan_orders_rub: float
    plan_revenue_rub: float
    plan_ad_spend_rub: float
    competitor_ref_url: str = ""
    competitor_monthly_qty: int = 0
    competitor_avg_check_rub: float = 0.0
    updated_at: datetime | None = None


class CopyPreviousPlanRequest(BaseModel):
    target_month: date
    marketplace: MarketplaceOrAll | None = None
    account_id: str = Field(default="", max_length=64)
    overwrite: bool = True

    @field_validator("target_month")
    @classmethod
    def validate_target_month(cls, value: date) -> date:
        return _normalize_month(value)

    @field_validator("account_id")
    @classmethod
    def strip_account(cls, value: str) -> str:
        return value.strip()

    @model_validator(mode="after")
    def validate_scope(self) -> CopyPreviousPlanRequest:
        if self.marketplace == "all" and self.account_id:
            raise ValueError("account_id must be empty when marketplace is 'all'")
        return self


class AutofillPlanRequest(BaseModel):
    target_month: date
    marketplace: MarketplaceOrAll | None = None
    account_id: str = Field(default="", max_length=64)
    lookback_days: int = Field(default=30, ge=7, le=180)
    overwrite: bool = False
    as_of_date: date | None = None

    @field_validator("target_month")
    @classmethod
    def validate_target_month(cls, value: date) -> date:
        return _normalize_month(value)

    @field_validator("account_id")
    @classmethod
    def strip_account(cls, value: str) -> str:
        return value.strip()

    @model_validator(mode="after")
    def validate_scope(self) -> AutofillPlanRequest:
        if self.marketplace == "all" and self.account_id:
            raise ValueError("account_id must be empty when marketplace is 'all'")
        return self


class RnpWindowMetrics(BaseModel):
    date_from: str
    date_to: str
    days_count: int
    orders_qty: int
    orders_rub: float
    buyouts_qty: int
    revenue_rub: float
    organic_revenue_rub: float
    self_buyout_revenue_rub: float
    internal_ad_rub: float
    external_ad_rub: float
    total_ad_spend_rub: float
    drr_orders_pct: float | None
    drr_buyouts_pct: float | None
    margin_after_tax_rub: float | None
    margin_pct: float | None
    plan_orders_qty: float
    plan_orders_rub: float
    plan_revenue_rub: float
    plan_margin_rub: float
    plan_ad_spend_rub: float


class RnpPacingBlock(BaseModel):
    month_plan: float
    fact_mtd: float
    days_in_month: int
    remaining_days: int
    elapsed_ratio: float
    plan_attainment: float
    pace_gap: float
    required_daily_pace: float | None
    status: PacingStatus
    by_metric: dict[str, dict[str, Any]] = Field(default_factory=dict)


class RnpInventoryBlock(BaseModel):
    stock_qty: float
    stock_cost_rub: float | None
    turnover_days: float | None
