"""Pure, I/O-free math for RNP sales plans, pacing, and advertising DRR."""

from __future__ import annotations

import calendar
import math
from datetime import date
from typing import Literal, TypedDict

PacingStatus = Literal["no_plan", "ahead", "on_track", "behind_mild", "behind_critical"]


class SalesPlanDecomposition(TypedDict):
    plan_revenue_rub: float
    plan_orders_rub: float
    plan_orders_qty: int
    plan_ad_spend_rub: float


class PacingResult(TypedDict):
    month_plan: float
    fact_mtd: float
    days_in_month: int
    remaining_days: int
    elapsed_ratio: float
    plan_attainment: float
    pace_gap: float
    required_daily_pace: float | None
    status: PacingStatus


def _finite_non_negative(value: float | None) -> float:
    if value is None or not math.isfinite(value) or value <= 0.0:
        return 0.0
    return float(value)


def normalize_plan_month(value: date) -> date:
    """Normalize any calendar date to the 1st day of its month."""
    return value.replace(day=1)


def decompose_sales_plan(
    *,
    plan_margin_rub: float,
    plan_avg_check_rub: float,
    plan_buyout_pct: float,
    plan_margin_pct: float,
    plan_drr_pct: float,
    plan_orders_qty: int | None = None,
) -> SalesPlanDecomposition:
    """Decompose a monthly margin target into revenue, orders, units, and ad budget.

    Zero-division safe: any non-positive divisor (``plan_margin_pct <= 0``,
    ``plan_buyout_pct <= 0``, ``plan_avg_check_rub <= 0``) yields ``0.0`` / ``0``
    without raising.
    """
    margin_rub = _finite_non_negative(plan_margin_rub)
    avg_check = _finite_non_negative(plan_avg_check_rub)
    buyout_pct = _finite_non_negative(plan_buyout_pct)
    margin_pct = _finite_non_negative(plan_margin_pct)
    drr_pct = _finite_non_negative(plan_drr_pct)

    margin_ratio = margin_pct / 100.0
    buyout_ratio = buyout_pct / 100.0
    drr_ratio = drr_pct / 100.0

    plan_revenue_rub = (
        round(margin_rub / margin_ratio, 2) if margin_ratio > 0.0 and margin_rub > 0.0 else 0.0
    )
    plan_orders_rub = (
        round(plan_revenue_rub / buyout_ratio, 2)
        if buyout_ratio > 0.0 and plan_revenue_rub > 0.0
        else 0.0
    )
    computed_orders_qty = (
        math.ceil(plan_orders_rub / avg_check) if avg_check > 0.0 and plan_orders_rub > 0.0 else 0
    )
    if plan_orders_qty is not None and plan_orders_qty > 0:
        final_orders_qty = int(plan_orders_qty)
        if avg_check > 0.0:
            plan_orders_rub = round(final_orders_qty * avg_check, 2)
            plan_revenue_rub = (
                round(plan_orders_rub * buyout_ratio, 2) if buyout_ratio > 0.0 else 0.0
            )
    else:
        final_orders_qty = computed_orders_qty
    plan_ad_spend_rub = (
        round(plan_revenue_rub * drr_ratio, 2)
        if drr_ratio >= 0.0 and plan_revenue_rub > 0.0
        else 0.0
    )

    return SalesPlanDecomposition(
        plan_revenue_rub=plan_revenue_rub,
        plan_orders_rub=plan_orders_rub,
        plan_orders_qty=final_orders_qty,
        plan_ad_spend_rub=plan_ad_spend_rub,
    )


def compute_pacing(
    *,
    month_plan: float,
    fact_mtd: float,
    as_of_date: date,
    plan_month: date,
) -> PacingResult:
    """Compute month-to-date attainment, pace gap, and dynamic daily target."""
    safe_plan = _finite_non_negative(month_plan)
    safe_fact = float(fact_mtd) if math.isfinite(fact_mtd) else 0.0

    month_start = normalize_plan_month(plan_month)
    days_in_month = calendar.monthrange(month_start.year, month_start.month)[1]
    month_end = month_start.replace(day=days_in_month)

    if as_of_date < month_start:
        elapsed_ratio = 0.0
        remaining_days = days_in_month
    elif as_of_date > month_end:
        elapsed_ratio = 1.0
        remaining_days = 0
    else:
        elapsed_days = min(days_in_month, max(0, as_of_date.day))
        elapsed_ratio = elapsed_days / days_in_month
        remaining_days = max(0, days_in_month - elapsed_days)

    if safe_plan > 0.0:
        plan_attainment = safe_fact / safe_plan
    elif safe_fact > 0.0:
        plan_attainment = 1.0
    else:
        plan_attainment = 0.0

    pace_gap = plan_attainment - elapsed_ratio

    required_daily_pace: float | None
    if remaining_days <= 0:
        required_daily_pace = 0.0 if safe_fact >= safe_plan else None
    else:
        required_daily_pace = round(max(0.0, (safe_plan - safe_fact) / remaining_days), 2)

    status: PacingStatus
    if safe_plan <= 0.0:
        status = "no_plan"
    elif pace_gap > 0.01:
        status = "ahead"
    elif pace_gap >= -0.01:
        status = "on_track"
    elif pace_gap >= -0.10:
        status = "behind_mild"
    else:
        status = "behind_critical"

    return PacingResult(
        month_plan=round(safe_plan, 2),
        fact_mtd=round(safe_fact, 2),
        days_in_month=days_in_month,
        remaining_days=remaining_days,
        elapsed_ratio=elapsed_ratio,
        plan_attainment=plan_attainment,
        pace_gap=pace_gap,
        required_daily_pace=required_daily_pace,
        status=status,
    )


def drr_by_orders_pct(ad_spend: float | None, orders_rub: float | None) -> float | None:
    """Return DRR (%) relative to ordered revenue, or ``None`` when orders <= 0."""
    if (
        ad_spend is None
        or orders_rub is None
        or not math.isfinite(ad_spend)
        or not math.isfinite(orders_rub)
        or orders_rub <= 0.0
    ):
        return None
    return round((ad_spend / orders_rub) * 100.0, 2)


def drr_by_buyouts_pct(ad_spend: float | None, buyout_revenue_rub: float | None) -> float | None:
    """Return DRR (%) relative to buyout/organic revenue, or ``None`` when revenue <= 0."""
    if (
        ad_spend is None
        or buyout_revenue_rub is None
        or not math.isfinite(ad_spend)
        or not math.isfinite(buyout_revenue_rub)
        or buyout_revenue_rub <= 0.0
    ):
        return None
    return round((ad_spend / buyout_revenue_rub) * 100.0, 2)
