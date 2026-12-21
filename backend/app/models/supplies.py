"""Pydantic models for supply batches, landed cost, and organization accounting settings."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from app.models.pricing import OFFER_ID_MAX
from pydantic import BaseModel, Field, field_validator, model_validator

CogsMethod = Literal["flat", "fifo", "weighted_avg"]
BatchStage = Literal["in_transit", "own_warehouse", "mp_warehouse", "written_off"]
BatchMarketplace = Literal["wb", "ozon", "ym", ""]


def _normalize_batch_marketplace(v: object) -> str:
    if v is None:
        return ""
    s = str(v).strip().lower()
    if s in ("", "*", "all"):
        return ""
    return s


class OrgAccountingSettings(BaseModel):
    organization_id: str
    cogs_method: CogsMethod = "flat"
    ebitda_multiplier: float = 2.0
    headcount: int = 1
    payroll_monthly_rub: float = 0.0
    tax_reserve_rate_pct: float = 0.0
    updated_at: datetime | None = None


class OrgAccountingSettingsUpdate(BaseModel):
    cogs_method: CogsMethod | None = None
    ebitda_multiplier: float | None = Field(default=None, ge=0.0, le=100.0, allow_inf_nan=False)
    headcount: int | None = Field(default=None, ge=0, le=1_000_000)
    payroll_monthly_rub: float | None = Field(
        default=None, ge=0.0, le=10_000_000_000.0, allow_inf_nan=False
    )
    tax_reserve_rate_pct: float | None = Field(default=None, ge=0.0, le=100.0, allow_inf_nan=False)


class SupplyBatchCreate(BaseModel):
    marketplace: BatchMarketplace = ""
    account_id: str = Field(default="", max_length=64)
    product_id: str = Field(default="", max_length=64)
    offer_id: str = Field(min_length=1, max_length=OFFER_ID_MAX)
    size: str = Field(default="", max_length=64)
    batch_date: date
    stage: BatchStage = "own_warehouse"
    qty_initial: float = Field(gt=0.0, le=10_000_000.0, allow_inf_nan=False)
    qty_remaining: float | None = Field(default=None, ge=0.0, le=10_000_000.0, allow_inf_nan=False)
    purchase_rub: float = Field(default=0.0, ge=0.0, le=10_000_000_000.0, allow_inf_nan=False)
    inbound_logistics_rub: float = Field(
        default=0.0, ge=0.0, le=10_000_000_000.0, allow_inf_nan=False
    )
    fulfillment_rub: float = Field(default=0.0, ge=0.0, le=10_000_000_000.0, allow_inf_nan=False)
    packaging_rub: float = Field(default=0.0, ge=0.0, le=10_000_000_000.0, allow_inf_nan=False)
    other_cost_rub: float = Field(default=0.0, ge=0.0, le=10_000_000_000.0, allow_inf_nan=False)
    unit_landed_cost_rub: float | None = Field(
        default=None, ge=0.0, le=1_000_000_000.0, allow_inf_nan=False
    )
    source: str = Field(default="manual", max_length=64)
    external_ref: str = Field(default="", max_length=128)
    comment: str = Field(default="", max_length=500)

    @field_validator("marketplace", mode="before")
    @classmethod
    def _norm_mp(cls, v: object) -> str:
        return _normalize_batch_marketplace(v)

    @field_validator("offer_id", "account_id", "product_id", "size", mode="before")
    @classmethod
    def _strip_str(cls, v: object) -> str:
        return "" if v is None else str(v).strip()

    @model_validator(mode="after")
    def _check_qty_bounds(self) -> SupplyBatchCreate:
        if self.qty_remaining is not None and self.qty_remaining > self.qty_initial:
            raise ValueError("qty_remaining must not exceed qty_initial")
        return self


class SupplyBatchUpdate(BaseModel):
    marketplace: BatchMarketplace | None = None
    account_id: str | None = Field(default=None, max_length=64)
    product_id: str | None = Field(default=None, max_length=64)
    offer_id: str | None = Field(default=None, min_length=1, max_length=OFFER_ID_MAX)
    size: str | None = Field(default=None, max_length=64)
    batch_date: date | None = None
    stage: BatchStage | None = None
    qty_initial: float | None = Field(default=None, gt=0.0, le=10_000_000.0, allow_inf_nan=False)
    qty_remaining: float | None = Field(default=None, ge=0.0, le=10_000_000.0, allow_inf_nan=False)
    purchase_rub: float | None = Field(
        default=None, ge=0.0, le=10_000_000_000.0, allow_inf_nan=False
    )
    inbound_logistics_rub: float | None = Field(
        default=None, ge=0.0, le=10_000_000_000.0, allow_inf_nan=False
    )
    fulfillment_rub: float | None = Field(
        default=None, ge=0.0, le=10_000_000_000.0, allow_inf_nan=False
    )
    packaging_rub: float | None = Field(
        default=None, ge=0.0, le=10_000_000_000.0, allow_inf_nan=False
    )
    other_cost_rub: float | None = Field(
        default=None, ge=0.0, le=10_000_000_000.0, allow_inf_nan=False
    )
    unit_landed_cost_rub: float | None = Field(
        default=None, ge=0.0, le=1_000_000_000.0, allow_inf_nan=False
    )
    comment: str | None = Field(default=None, max_length=500)

    @field_validator("marketplace", mode="before")
    @classmethod
    def _norm_mp(cls, v: object) -> str | None:
        if v is None:
            return None
        return _normalize_batch_marketplace(v)


class SupplyBatch(BaseModel):
    batch_id: str
    organization_id: str
    marketplace: BatchMarketplace = ""
    account_id: str = ""
    product_id: str = ""
    offer_id: str
    size: str = ""
    batch_date: date
    stage: BatchStage = "own_warehouse"
    qty_initial: float
    qty_remaining: float
    purchase_rub: float = 0.0
    inbound_logistics_rub: float = 0.0
    fulfillment_rub: float = 0.0
    packaging_rub: float = 0.0
    other_cost_rub: float = 0.0
    unit_landed_cost_rub: float = 0.0
    total_landed_cost_rub: float = 0.0
    remaining_value_rub: float = 0.0
    source: str = "manual"
    external_ref: str = ""
    comment: str = ""
    created_at: datetime | None = None
    updated_at: datetime | None = None


class SupplyBatchStageSummary(BaseModel):
    in_transit: float = 0.0
    own_warehouse: float = 0.0
    mp_warehouse: float = 0.0
    written_off: float = 0.0


class SupplyBatchSummary(BaseModel):
    total_batches: int = 0
    total_qty_initial: float = 0.0
    total_qty_remaining: float = 0.0
    total_landed_value_rub: float = 0.0
    by_stage: SupplyBatchStageSummary = Field(default_factory=SupplyBatchStageSummary)


class SupplyBatchPagination(BaseModel):
    limit: int
    offset: int
    total: int


class SupplyBatchListResponse(BaseModel):
    items: list[SupplyBatch]
    summary: SupplyBatchSummary
    pagination: SupplyBatchPagination


class SupplyBatchImportRequest(BaseModel):
    csv_text: str | None = None
    xlsx_base64: str | None = None
    filename: str | None = None
    default_marketplace: BatchMarketplace = ""
    default_account_id: str = Field(default="", max_length=64)
    default_stage: BatchStage = "own_warehouse"

    @field_validator("default_marketplace", mode="before")
    @classmethod
    def _norm_mp(cls, v: object) -> str:
        return _normalize_batch_marketplace(v)


class SupplyBatchImportResult(BaseModel):
    imported: int
    skipped: int
    errors: list[str] = Field(default_factory=list)


class BridgeBatchSyncResult(BaseModel):
    synced: int
    created: int
    updated: int
    status: str = "ok"
    detail: str = ""
