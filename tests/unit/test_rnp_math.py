"""Unit tests for pure RNP plan decomposition, pacing, and DRR math."""

from __future__ import annotations

import math
from datetime import date

import pytest

from common.rnp_math import (
    compute_pacing,
    decompose_sales_plan,
    drr_by_buyouts_pct,
    drr_by_orders_pct,
    normalize_plan_month,
)


def test_normalize_plan_month() -> None:
    assert normalize_plan_month(date(2026, 10, 17)) == date(2026, 10, 1)
    assert normalize_plan_month(date(2026, 2, 1)) == date(2026, 2, 1)


def test_decompose_sales_plan_standard_math() -> None:
    res = decompose_sales_plan(
        plan_margin_rub=250_000.0,
        plan_avg_check_rub=1_500.0,
        plan_buyout_pct=80.0,
        plan_margin_pct=25.0,
        plan_drr_pct=10.0,
    )
    assert res["plan_revenue_rub"] == 1_000_000.0
    assert res["plan_orders_rub"] == 1_250_000.0
    assert res["plan_orders_qty"] == math.ceil(1_250_000.0 / 1_500.0)
    assert res["plan_orders_qty"] == 834
    assert res["plan_ad_spend_rub"] == 100_000.0


def test_decompose_sales_plan_explicit_orders_qty_override() -> None:
    res = decompose_sales_plan(
        plan_margin_rub=100_000.0,
        plan_avg_check_rub=2_000.0,
        plan_buyout_pct=50.0,
        plan_margin_pct=20.0,
        plan_drr_pct=5.0,
        plan_orders_qty=600,
    )
    assert res["plan_revenue_rub"] == 600_000.0
    assert res["plan_orders_rub"] == 1_200_000.0
    assert res["plan_orders_qty"] == 600
    assert res["plan_ad_spend_rub"] == 30_000.0


@pytest.mark.parametrize(
    ("margin_rub", "avg_check", "buyout_pct", "margin_pct", "drr_pct", "expected"),
    [
        (100_000.0, 1_000.0, 80.0, 0.0, 10.0, (0.0, 0.0, 0, 0.0)),
        (100_000.0, 1_000.0, 0.0, 20.0, 10.0, (500_000.0, 0.0, 0, 50_000.0)),
        (100_000.0, 0.0, 80.0, 20.0, 10.0, (500_000.0, 625_000.0, 0, 50_000.0)),
        (0.0, 1_000.0, 80.0, 20.0, 10.0, (0.0, 0.0, 0, 0.0)),
        (-100.0, -50.0, -10.0, -5.0, -2.0, (0.0, 0.0, 0, 0.0)),
        (float("nan"), float("inf"), 80.0, 20.0, 10.0, (0.0, 0.0, 0, 0.0)),
    ],
)
def test_decompose_sales_plan_zero_division_and_non_finite_safe(
    margin_rub: float,
    avg_check: float,
    buyout_pct: float,
    margin_pct: float,
    drr_pct: float,
    expected: tuple[float, float, int, float],
) -> None:
    res = decompose_sales_plan(
        plan_margin_rub=margin_rub,
        plan_avg_check_rub=avg_check,
        plan_buyout_pct=buyout_pct,
        plan_margin_pct=margin_pct,
        plan_drr_pct=drr_pct,
    )
    assert (
        res["plan_revenue_rub"],
        res["plan_orders_rub"],
        res["plan_orders_qty"],
        res["plan_ad_spend_rub"],
    ) == expected


def test_compute_pacing_statuses_and_boundaries() -> None:
    pm = date(2026, 10, 1)  # 31 days

    # Before month start
    p_before = compute_pacing(
        month_plan=310_000.0,
        fact_mtd=0.0,
        as_of_date=date(2026, 9, 28),
        plan_month=pm,
    )
    assert p_before["elapsed_ratio"] == 0.0
    assert p_before["remaining_days"] == 31
    assert p_before["required_daily_pace"] == 10_000.0
    assert p_before["status"] == "on_track"

    # First day of month (closed day 1) with 50k fact -> elapsed = 1/31, remaining = 30
    p_ahead = compute_pacing(
        month_plan=310_000.0,
        fact_mtd=50_000.0,
        as_of_date=date(2026, 10, 1),
        plan_month=pm,
    )
    assert p_ahead["elapsed_ratio"] == pytest.approx(1 / 31)
    assert p_ahead["remaining_days"] == 30
    assert p_ahead["status"] == "ahead"
    assert p_ahead["required_daily_pace"] == round(260_000.0 / 30, 2)

    # Day 10 => elapsed = 10/31 (~0.32258), remaining = 21 (FIN-13 counterexample)
    p_mild = compute_pacing(
        month_plan=310_000.0,
        fact_mtd=95_000.0,
        as_of_date=date(2026, 12, 10),
        plan_month=date(2026, 12, 1),
    )
    assert p_mild["pace_gap"] == pytest.approx(-0.016129, abs=1e-4)
    assert p_mild["status"] == "behind_mild"
    assert p_mild["required_daily_pace"] == 10_238.10

    # Day 10 (closed) => elapsed = 10/31 (~0.32258), remaining = 21
    p_on_track = compute_pacing(
        month_plan=310_000.0,
        fact_mtd=100_000.0,
        as_of_date=date(2026, 10, 10),
        plan_month=pm,
    )
    assert p_on_track["elapsed_ratio"] == pytest.approx(10 / 31)
    assert p_on_track["remaining_days"] == 21
    assert p_on_track["status"] == "on_track"
    assert p_on_track["required_daily_pace"] == 10_000.0

    # Mild lag: pace_gap in [-0.10, -0.01)
    p_mild = compute_pacing(
        month_plan=310_000.0,
        fact_mtd=85_000.0,  # 0.27419 - 0.32258 = -0.04839
        as_of_date=date(2026, 10, 10),
        plan_month=pm,
    )
    assert p_mild["status"] == "behind_mild"

    # Critical lag: pace_gap < -0.10
    p_crit = compute_pacing(
        month_plan=310_000.0,
        fact_mtd=50_000.0,  # 0.16129 - 0.32258 = -0.16129
        as_of_date=date(2026, 10, 10),
        plan_month=pm,
    )
    assert p_crit["status"] == "behind_critical"

    # After month end with shortfall -> remaining_days == 0, required_daily_pace is None
    p_after_short = compute_pacing(
        month_plan=310_000.0,
        fact_mtd=280_000.0,
        as_of_date=date(2026, 11, 2),
        plan_month=pm,
    )
    assert p_after_short["remaining_days"] == 0
    assert p_after_short["elapsed_ratio"] == 1.0
    assert p_after_short["required_daily_pace"] is None
    assert p_after_short["status"] == "behind_mild"

    # After month end with target met -> required_daily_pace == 0.0
    p_after_met = compute_pacing(
        month_plan=310_000.0,
        fact_mtd=320_000.0,
        as_of_date=date(2026, 11, 2),
        plan_month=pm,
    )
    assert p_after_met["remaining_days"] == 0
    assert p_after_met["required_daily_pace"] == 0.0
    assert p_after_met["status"] == "ahead"

    # No plan
    p_no_plan = compute_pacing(
        month_plan=0.0,
        fact_mtd=10_000.0,
        as_of_date=date(2026, 10, 11),
        plan_month=pm,
    )
    assert p_no_plan["status"] == "no_plan"


def test_compute_pacing_leap_year_february() -> None:
    res = compute_pacing(
        month_plan=290_000.0,
        fact_mtd=140_000.0,
        as_of_date=date(2024, 2, 15),
        plan_month=date(2024, 2, 1),
    )
    assert res["days_in_month"] == 29
    assert res["remaining_days"] == 14
    assert res["elapsed_ratio"] == pytest.approx(15 / 29)
    assert res["required_daily_pace"] == round(150_000.0 / 14, 2)


def test_drr_helpers() -> None:
    assert drr_by_orders_pct(1_500.0, 10_000.0) == 15.0
    assert drr_by_orders_pct(1_500.0, 0.0) is None
    assert drr_by_orders_pct(1_500.0, -50.0) is None
    assert drr_by_orders_pct(None, 10_000.0) is None
    assert drr_by_orders_pct(100.0, float("nan")) is None

    assert drr_by_buyouts_pct(1_200.0, 8_000.0) == 15.0
    assert drr_by_buyouts_pct(1_200.0, 0.0) is None
    assert drr_by_buyouts_pct(1_200.0, -10.0) is None
    assert drr_by_buyouts_pct(0.0, 8_000.0) == 0.0
