"""Pydantic models for SKU external advertising and self-buyout adjustments."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

AdjustmentKind = Literal["external_ad", "self_buyout"]
MarketplaceCode = Literal["wb", "ozon", "ym"]
MarketplaceOrAll = Literal["wb", "ozon", "ym", "all"]

_CH_DATE_MIN = date(1970, 1, 1)
_CH_DATE_MAX = date(2149, 6, 6)


def _normalize_adjustment_values(
    *,
    kind: AdjustmentKind,
    qty: int,
    unit_buyout_rub: float,
    extra_cost_rub: float,
    total_amount_rub: float | None,
) -> tuple[int, float, float, float]:
    if kind == "external_ad":
        amount = 0.0 if total_amount_rub is None else round(float(total_amount_rub), 2)
        if amount < 0:
            raise ValueError("total_amount_rub must be >= 0")
        return 0, 0.0, 0.0, amount

    # self_buyout
    if qty < 1:
        raise ValueError("qty must be >= 1 for self_buyout")
    unit_val = round(float(unit_buyout_rub), 2)
    extra_val = round(float(extra_cost_rub), 2)
    computed_total = round(qty * unit_val + extra_val, 2)
    amount = computed_total if total_amount_rub is None else round(float(total_amount_rub), 2)
    return qty, unit_val, extra_val, amount


class SkuAdjustmentCreate(BaseModel):
    marketplace: MarketplaceCode
    account_id: str = Field(min_length=1, max_length=64)
    product_id: str = Field(min_length=1, max_length=128)
    offer_id: str = Field(default="", max_length=128)
    size: str = Field(default="", max_length=64)
    event_date: date = Field(ge=_CH_DATE_MIN, le=_CH_DATE_MAX)
    kind: AdjustmentKind
    channel: str = Field(default="", max_length=128)
    qty: int = Field(default=0, ge=0, le=1_000_000)
    unit_buyout_rub: float = Field(default=0.0, ge=0.0, le=1_000_000_000, allow_inf_nan=False)
    extra_cost_rub: float = Field(default=0.0, ge=0.0, le=1_000_000_000, allow_inf_nan=False)
    total_amount_rub: float | None = Field(
        default=None, ge=0.0, le=1_000_000_000_000, allow_inf_nan=False
    )
    comment: str = Field(default="", max_length=1000)

    @field_validator("account_id", "product_id", mode="before")
    @classmethod
    def _strip_required(cls, value: object) -> str:
        cleaned = str(value).strip() if value is not None else ""
        if not cleaned:
            raise ValueError("value must not be empty")
        return cleaned

    @field_validator("offer_id", "size", "channel", "comment", mode="before")
    @classmethod
    def _strip_optional(cls, value: object) -> str:
        return str(value).strip() if value is not None else ""

    @model_validator(mode="after")
    def _normalize(self) -> SkuAdjustmentCreate:
        qty, unit_val, extra_val, total_val = _normalize_adjustment_values(
            kind=self.kind,
            qty=self.qty,
            unit_buyout_rub=self.unit_buyout_rub,
            extra_cost_rub=self.extra_cost_rub,
            total_amount_rub=self.total_amount_rub,
        )
        self.qty = qty
        self.unit_buyout_rub = unit_val
        self.extra_cost_rub = extra_val
        self.total_amount_rub = total_val
        return self


class SkuAdjustmentUpdate(BaseModel):
    marketplace: MarketplaceCode | None = None
    account_id: str | None = Field(default=None, min_length=1, max_length=64)
    product_id: str | None = Field(default=None, min_length=1, max_length=128)
    offer_id: str | None = Field(default=None, max_length=128)
    size: str | None = Field(default=None, max_length=64)
    event_date: date | None = Field(default=None, ge=_CH_DATE_MIN, le=_CH_DATE_MAX)
    kind: AdjustmentKind | None = None
    channel: str | None = Field(default=None, max_length=128)
    qty: int | None = Field(default=None, ge=0, le=1_000_000)
    unit_buyout_rub: float | None = Field(
        default=None, ge=0.0, le=1_000_000_000, allow_inf_nan=False
    )
    extra_cost_rub: float | None = Field(
        default=None, ge=0.0, le=1_000_000_000, allow_inf_nan=False
    )
    total_amount_rub: float | None = Field(
        default=None, ge=0.0, le=1_000_000_000_000, allow_inf_nan=False
    )
    comment: str | None = Field(default=None, max_length=1000)

    @field_validator("account_id", "product_id", mode="before")
    @classmethod
    def _strip_required_opt(cls, value: object) -> str | None:
        if value is None:
            return None
        cleaned = str(value).strip()
        if not cleaned:
            raise ValueError("value must not be empty")
        return cleaned

    @field_validator("offer_id", "size", "channel", "comment", mode="before")
    @classmethod
    def _strip_optional_opt(cls, value: object) -> str | None:
        if value is None:
            return None
        return str(value).strip()


class SkuAdjustmentItem(BaseModel):
    adjustment_id: str
    organization_id: str
    marketplace: MarketplaceCode
    account_id: str
    product_id: str
    offer_id: str = ""
    size: str = ""
    event_date: date
    kind: AdjustmentKind
    channel: str = ""
    qty: int = 0
    unit_buyout_rub: float = 0.0
    extra_cost_rub: float = 0.0
    total_amount_rub: float = 0.0
    comment: str = ""
    created_by: str = ""
    created_at: datetime | None = None
    updated_at: datetime | None = None


class SkuAdjustmentBulkImportRequest(BaseModel):
    rows: list[SkuAdjustmentCreate] = Field(min_length=1, max_length=10_000)


class SkuAdjustmentImportResult(BaseModel):
    imported_count: int
    items: list[SkuAdjustmentItem]
    errors: list[str] = Field(default_factory=list)
