"""Typed admin request and response models."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field, model_validator

BACKFILL_MAX_DAYS: dict[tuple[str, str], int] = {
    ("wb", "sales"): 90,
    ("wb", "orders"): 90,
    ("wb", "funnel"): 364,
    ("wb", "ads"): 365,
    ("ozon", "postings"): 730,
    ("ozon", "finance"): 730,
    ("ozon", "balance"): 730,
    ("ozon", "ads"): 365,
    # WB keeps realization reports from 2025-01-01; the task clamps earlier days
    ("wb", "finance"): 730,
    ("ym", "orders"): 365,
    ("ym", "sales"): 365,
    ("ym", "funnel"): 365,
    ("ym", "finance"): 730,
    ("ym", "ads"): 730,
    ("marts", "build"): 730,
}


class BackfillMarketplace(StrEnum):
    WB = "wb"
    OZON = "ozon"
    YM = "ym"
    MARTS = "marts"


class BackfillDataset(StrEnum):
    SALES = "sales"
    ORDERS = "orders"
    FUNNEL = "funnel"
    POSTINGS = "postings"
    FINANCE = "finance"
    BALANCE = "balance"
    ADS = "ads"
    BUILD = "build"


@dataclass(frozen=True)
class AdminRequestContext:
    path: str
    method: str
    remote_addr: str
    forwarded_for: str | None
    user_agent: str | None
    request_id: str | None = None


class ActionQueueResponse(BaseModel):
    action: str
    task_name: str
    task_id: str
    queued_at: str
    parameters: dict[str, Any] = Field(default_factory=dict)


class BackfillRequest(BaseModel):
    marketplace: BackfillMarketplace
    dataset: BackfillDataset
    days: int = Field(default=14, ge=1, le=730)
    account_id: str | None = Field(default=None, max_length=64)

    @model_validator(mode="after")
    def validate_target(self) -> BackfillRequest:
        target = (self.marketplace.value, self.dataset.value)
        max_days = BACKFILL_MAX_DAYS.get(target)
        if max_days is None:
            raise ValueError(
                f"unsupported backfill target: {self.marketplace.value}:{self.dataset.value}"
            )
        if self.days > max_days:
            raise ValueError(
                f"days exceeds limit for {self.marketplace.value}:{self.dataset.value} "
                f"(max {max_days})"
            )
        return self


class TransformRecentRequest(BaseModel):
    pass


class TransformBackfillRequest(BaseModel):
    days: int = Field(default=14, ge=1, le=730)


class BuildMartsRecentRequest(BaseModel):
    pass


class BuildMartsBackfillRequest(BaseModel):
    days: int = Field(default=14, ge=1, le=730)


class RunAutomationRulesRequest(BaseModel):
    pass


class PruneOldRawRequest(BaseModel):
    days: int = Field(default=120, ge=30, le=3650)


class ProductCostCreate(BaseModel):
    marketplace: str = Field(min_length=2, max_length=10, pattern=r"^(wb|ozon|ym)$")
    product_id: int = Field(ge=1)
    cost_price_rub: float = Field(ge=0.0)


class ProductCostUpdate(BaseModel):
    cost_price_rub: float = Field(ge=0.0)
