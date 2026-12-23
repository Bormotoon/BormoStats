"""Unified tax rules: USN Income, USN Income-Expense, OSNO, and optional VAT."""

from __future__ import annotations

import calendar
import os
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

CENT = Decimal("0.01")
ZERO = Decimal("0")
HUNDRED = Decimal("100")

VALID_TAX_REGIMES = frozenset({"none", "usn_income", "usn_income_expense", "osno"})
VALID_VAT_MODES = frozenset({"included", "on_top"})

REGIME_LABELS_RU: dict[str, str] = {
    "none": "Без налога",
    "usn_income": "УСН «Доходы»",
    "usn_income_expense": "УСН «Доходы - Расходы»",
    "osno": "ОСНО",
}


def money(value: Any) -> Decimal:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError("Invalid realization money value") from exc
    if not result.is_finite():
        raise ValueError("Non-finite realization amount")
    return result


def realization_totals(payload: dict[str, Any], month: date) -> tuple[Decimal, Decimal]:
    """Validate a closed monthly report; do not substitute payouts or seller list prices."""
    result = payload.get("result")
    if not isinstance(result, dict):
        raise ValueError("Realization report is unavailable: missing result")
    header = result.get("header") or {}
    last = month.replace(day=calendar.monthrange(month.year, month.month)[1])
    if (
        str(header.get("start_date"))[:10] != month.isoformat()
        or str(header.get("stop_date"))[:10] != last.isoformat()
    ):
        raise ValueError("Realization report period does not match requested month")
    if header.get("currency_sys_name") != "RUB":
        raise ValueError("Expected a RUB realization report")
    rows = result.get("rows")
    if not isinstance(rows, list):
        raise ValueError("Realization report rows are missing")
    sales, returns = Decimal(0), Decimal(0)
    seen: set[int] = set()
    for row in rows:
        row_num = row.get("rowNumber")
        if row_num is None or row_num in seen:
            raise ValueError("Missing or duplicate realization row number")
        seen.add(row_num)
        for field, is_return in [("delivery_commission", False), ("return_commission", True)]:
            section = row.get(field)
            if section is None:
                continue
            amount = money(section["amount"])
            if amount < 0:
                raise ValueError("Negative realization section amount")
            if is_return:
                returns += amount
            else:
                sales += amount
    return sales.quantize(CENT), returns.quantize(CENT)


def tax_amount(base: Decimal, rate: Decimal) -> Decimal:
    if not rate.is_finite() or not ZERO <= rate <= HUNDRED:
        raise ValueError("Tax rate must be between 0 and 100 percent")
    return (max(base, ZERO) * rate / HUNDRED).quantize(CENT, rounding=ROUND_HALF_UP)


def vat_amount(base: Decimal, vat_rate: Decimal, vat_mode: str = "included") -> Decimal:
    if not vat_rate.is_finite() or not ZERO <= vat_rate <= HUNDRED:
        raise ValueError("VAT rate must be between 0 and 100 percent")
    positive_base = max(base, ZERO)
    if positive_base == ZERO or vat_rate == ZERO:
        return ZERO.quantize(CENT)
    if vat_mode == "on_top":
        return (positive_base * vat_rate / HUNDRED).quantize(CENT, rounding=ROUND_HALF_UP)
    return (positive_base * vat_rate / (HUNDRED + vat_rate)).quantize(CENT, rounding=ROUND_HALF_UP)


def _fmt_pct(rate: Decimal) -> str:
    normalized = rate.normalize()
    text = format(normalized, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


@dataclass(frozen=True)
class TaxProfile:
    enabled: bool = False
    regime: str = "none"
    tax_rate_pct: Decimal = ZERO
    vat_enabled: bool = False
    vat_rate_pct: Decimal = ZERO
    vat_mode: str = "included"
    min_tax_rate_pct: Decimal = Decimal("1")
    source: str = "disabled"

    @property
    def is_active(self) -> bool:
        return self.enabled and self.regime != "none"

    def regime_label(self) -> str:
        return REGIME_LABELS_RU.get(self.regime, self.regime)

    def summary_label(self) -> str:
        if not self.is_active:
            return "Без налога"
        base_label = f"{self.regime_label()} {_fmt_pct(self.tax_rate_pct)}%"
        if self.vat_enabled and self.vat_rate_pct > ZERO:
            vat_suffix = f" + НДС {_fmt_pct(self.vat_rate_pct)}%"
            if self.vat_mode == "on_top":
                vat_suffix += " (сверх)"
            return base_label + vat_suffix
        return base_label


@dataclass(frozen=True)
class TaxCalculationResult:
    tax_base_rub: Decimal
    income_tax_rub: Decimal
    vat_rub: Decimal
    total_tax_rub: Decimal
    min_tax_applied: bool = False


def calculate_tax(
    profile: TaxProfile,
    *,
    revenue_base: Decimal,
    profit_before_tax: Decimal | None = None,
    expenses_base: Decimal | None = None,
) -> TaxCalculationResult:
    """Compute income tax and VAT according to the configured TaxProfile.

    For ``usn_income`` without VAT, the result is cent-identical to
    ``tax_amount(revenue_base, profile.tax_rate_pct)``.
    """
    if not profile.is_active:
        zero_c = ZERO.quantize(CENT)
        return TaxCalculationResult(
            tax_base_rub=zero_c,
            income_tax_rub=zero_c,
            vat_rub=zero_c,
            total_tax_rub=zero_c,
            min_tax_applied=False,
        )

    pos_rev = max(revenue_base, ZERO)
    vat = (
        vat_amount(pos_rev, profile.vat_rate_pct, profile.vat_mode)
        if profile.vat_enabled and profile.vat_rate_pct > ZERO
        else ZERO.quantize(CENT)
    )
    # Per Russian Tax Code (НК РФ), VAT included in the buyer price is excluded
    # from the income base of USN / corporate profit tax.
    net_of_vat_rev = max(pos_rev - vat, ZERO) if profile.vat_mode == "included" else pos_rev

    if profile.regime == "usn_income":
        income_tax = tax_amount(net_of_vat_rev, profile.tax_rate_pct)
        total_tax = (income_tax + vat).quantize(CENT, rounding=ROUND_HALF_UP)
        return TaxCalculationResult(
            tax_base_rub=net_of_vat_rev.quantize(CENT, rounding=ROUND_HALF_UP),
            income_tax_rub=income_tax,
            vat_rub=vat,
            total_tax_rub=total_tax,
            min_tax_applied=False,
        )

    if profit_before_tax is not None:
        raw_profit_base = profit_before_tax - (vat if profile.vat_mode == "included" else ZERO)
    elif expenses_base is not None:
        raw_profit_base = net_of_vat_rev - max(expenses_base, ZERO)
    else:
        raw_profit_base = net_of_vat_rev

    pos_profit = max(raw_profit_base, ZERO)

    if profile.regime == "usn_income_expense":
        regular_tax = tax_amount(pos_profit, profile.tax_rate_pct)
        min_tax = (
            tax_amount(net_of_vat_rev, profile.min_tax_rate_pct)
            if profile.min_tax_rate_pct > ZERO
            else ZERO.quantize(CENT)
        )
        min_applied = min_tax > regular_tax and min_tax > ZERO
        income_tax = min_tax if min_applied else regular_tax
        chosen_base = net_of_vat_rev if min_applied else pos_profit
        total_tax = (income_tax + vat).quantize(CENT, rounding=ROUND_HALF_UP)
        return TaxCalculationResult(
            tax_base_rub=chosen_base.quantize(CENT, rounding=ROUND_HALF_UP),
            income_tax_rub=income_tax,
            vat_rub=vat,
            total_tax_rub=total_tax,
            min_tax_applied=min_applied,
        )

    if profile.regime == "osno":
        income_tax = tax_amount(pos_profit, profile.tax_rate_pct)
        total_tax = (income_tax + vat).quantize(CENT, rounding=ROUND_HALF_UP)
        return TaxCalculationResult(
            tax_base_rub=pos_profit.quantize(CENT, rounding=ROUND_HALF_UP),
            income_tax_rub=income_tax,
            vat_rub=vat,
            total_tax_rub=total_tax,
            min_tax_applied=False,
        )

    raise ValueError(f"Unsupported tax regime: {profile.regime}")


def is_tax_applicable(organization_id: str, marketplace: str, account_id: str) -> bool:
    """Return True if legacy ENV tax overlay is applicable to the given org/mp/account."""
    if os.getenv("PNL_REALIZATION_TAX_ENABLED", "false").strip().lower() != "true":
        return False
    if organization_id.strip() != os.getenv("PNL_TAX_ORGANIZATION_ID", "default").strip():
        return False

    allowed_marketplaces = {
        m.strip().lower()
        for m in os.getenv("PNL_TAX_MARKETPLACES", "ozon,wb,ym").split(",")
        if m.strip()
    }
    mp = marketplace.strip().lower()
    if not mp or mp not in allowed_marketplaces:
        return False

    account_rule = os.getenv("PNL_TAX_ACCOUNT_ID", "default").strip()
    if account_rule.lower() in ("*", "all"):
        return True

    allowed_accounts = {a.strip() for a in account_rule.split(",") if a.strip()}
    aid = account_id.strip()
    pair = f"{mp}:{aid}"
    return aid in allowed_accounts or pair in allowed_accounts


def env_tax_profile(organization_id: str, marketplace: str, account_id: str) -> TaxProfile:
    """Build a TaxProfile from legacy PNL_TAX_* environment variables."""
    if not is_tax_applicable(organization_id, marketplace, account_id):
        return TaxProfile(enabled=False, regime="none", source="disabled")
    raw_rate = (os.getenv("PNL_TAX_RATE_PCT", "8") or "8").strip()
    try:
        rate = Decimal(raw_rate)
    except InvalidOperation:
        rate = Decimal("8")
    if not rate.is_finite() or rate < ZERO or rate > HUNDRED:
        rate = Decimal("8")
    return TaxProfile(
        enabled=True,
        regime="usn_income",
        tax_rate_pct=rate,
        vat_enabled=False,
        vat_rate_pct=ZERO,
        vat_mode="included",
        min_tax_rate_pct=Decimal("1"),
        source="env",
    )
