from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, model_validator

TaxRegime = Literal["none", "usn_income", "usn_income_expense", "osno"]
VatMode = Literal["included", "on_top"]
TaxMarketplace = Literal["", "ozon", "wb", "ym"]


class TaxSettingItem(BaseModel):
    organization_id: str
    marketplace: str = ""
    account_id: str = ""
    account_name: str = ""
    enabled: bool = False
    tax_regime: TaxRegime = "none"
    tax_rate_pct: float = 0.0
    vat_enabled: bool = False
    vat_rate_pct: float = 0.0
    vat_mode: VatMode = "included"
    min_tax_rate_pct: float = 1.0
    source: Literal["account", "marketplace", "organization", "env", "disabled"] = "disabled"
    summary_label: str = "Без налога"
    updated_by: str = ""
    updated_at: datetime | None = None


class TaxSettingUpsert(BaseModel):
    marketplace: TaxMarketplace = ""
    account_id: str = Field(default="", max_length=128)
    enabled: bool = True
    tax_regime: TaxRegime = "usn_income"
    tax_rate_pct: float = Field(default=6.0, ge=0.0, le=100.0, allow_inf_nan=False)
    vat_enabled: bool = False
    vat_rate_pct: float = Field(default=0.0, ge=0.0, le=100.0, allow_inf_nan=False)
    vat_mode: VatMode = "included"
    min_tax_rate_pct: float = Field(default=1.0, ge=0.0, le=100.0, allow_inf_nan=False)

    @model_validator(mode="after")
    def normalize_fields(self) -> TaxSettingUpsert:
        self.account_id = self.account_id.strip()
        if self.account_id and not self.marketplace:
            raise ValueError("marketplace is required when account_id is specified")
        if self.tax_regime == "none" or not self.enabled:
            self.enabled = False
            self.tax_regime = "none"
        if not self.vat_enabled:
            self.vat_rate_pct = 0.0
        return self


class TaxSettingsResponse(BaseModel):
    organization_id: str
    default_setting: TaxSettingItem
    accounts: list[TaxSettingItem]
    regimes: list[dict[str, object]]
