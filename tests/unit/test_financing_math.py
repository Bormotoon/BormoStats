"""Unit tests for pure financing math (``common.financing_math``)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from common.financing_math import (
    add_months,
    build_repayment_schedule,
    monthly_interest_for_month,
    remaining_principal_as_of,
    summary_monthly_metrics,
)


def test_add_months_clamping_and_year_rollover() -> None:
    assert add_months(date(2026, 1, 31), 1) == date(2026, 2, 28)
    assert add_months(date(2024, 1, 31), 1) == date(2024, 2, 29)  # leap year
    assert add_months(date(2026, 1, 31), 2) == date(2026, 3, 31)
    assert add_months(date(2026, 11, 30), 2) == date(2027, 1, 30)
    assert add_months(date(2026, 12, 31), 2) == date(2027, 2, 28)


@pytest.mark.parametrize("repayment_type", ["bullet_end", "annuity", "differentiated"])
@pytest.mark.parametrize(
    ("principal", "term", "rate"),
    [
        ("1000000.00", 12, "18.0"),
        ("100000.00", 7, "21.5"),
        ("500000.00", 6, "0.0"),
        ("123456.78", 11, "14.75"),
    ],
)
def test_schedule_principal_sum_is_penny_exact(
    repayment_type: str,
    principal: str,
    term: int,
    rate: str,
) -> None:
    p_dec = Decimal(principal)
    sched = build_repayment_schedule(
        principal_rub=p_dec,
        received_date=date(2026, 1, 31),
        term_months=term,
        annual_rate_pct=Decimal(rate),
        repayment_type=repayment_type,  # type: ignore[arg-type]
    )
    assert len(sched) == term
    assert sched[0].period_index == 1
    assert sched[-1].period_index == term
    assert sched[0].due_date == date(2026, 2, 28)
    assert sum((i.principal_payment_rub for i in sched), Decimal("0.00")) == p_dec
    assert sched[-1].closing_principal_rub == Decimal("0.00")
    for idx, inst in enumerate(sched):
        assert inst.total_payment_rub == inst.principal_payment_rub + inst.interest_payment_rub
        assert inst.opening_principal_rub - inst.principal_payment_rub == inst.closing_principal_rub
        if idx > 0:
            assert inst.opening_principal_rub == sched[idx - 1].closing_principal_rub


def test_bullet_end_schedule_details() -> None:
    sched = build_repayment_schedule(
        principal_rub=Decimal("1200000.00"),
        received_date=date(2026, 3, 15),
        term_months=4,
        annual_rate_pct=Decimal("24.0"),
        repayment_type="bullet_end",
    )
    # 24% annual = 2% monthly = 24,000.00 RUB interest per month
    for inst in sched[:3]:
        assert inst.principal_payment_rub == Decimal("0.00")
        assert inst.interest_payment_rub == Decimal("24000.00")
        assert inst.total_payment_rub == Decimal("24000.00")
        assert inst.closing_principal_rub == Decimal("1200000.00")
    last = sched[3]
    assert last.principal_payment_rub == Decimal("1200000.00")
    assert last.interest_payment_rub == Decimal("24000.00")
    assert last.total_payment_rub == Decimal("1224000.00")
    assert last.closing_principal_rub == Decimal("0.00")


def test_differentiated_decreasing_interest_and_totals() -> None:
    sched = build_repayment_schedule(
        principal_rub=Decimal("600000.00"),
        received_date=date(2026, 1, 10),
        term_months=6,
        annual_rate_pct=Decimal("12.0"),
        repayment_type="differentiated",
    )
    assert [i.principal_payment_rub for i in sched] == [Decimal("100000.00")] * 6
    assert sched[0].interest_payment_rub == Decimal("6000.00")
    assert sched[1].interest_payment_rub == Decimal("5000.00")
    assert sched[5].interest_payment_rub == Decimal("1000.00")
    assert sched[0].total_payment_rub > sched[5].total_payment_rub


def test_annuity_constant_payment_until_final_penny_adjustment() -> None:
    sched = build_repayment_schedule(
        principal_rub=Decimal("1000000.00"),
        received_date=date(2026, 1, 1),
        term_months=12,
        annual_rate_pct=Decimal("12.0"),
        repayment_type="annuity",
    )
    first_total = sched[0].total_payment_rub
    for inst in sched[:-1]:
        assert inst.total_payment_rub == first_total
    assert abs(sched[-1].total_payment_rub - first_total) <= Decimal("0.20")


def test_remaining_principal_as_of_and_monthly_interest_and_summary() -> None:
    rec = date(2026, 1, 15)
    principal = Decimal("600000.00")
    sched = build_repayment_schedule(principal, rec, 6, Decimal("12.0"), "differentiated")

    assert remaining_principal_as_of(sched, rec, principal, date(2026, 1, 14)) == Decimal("0.00")
    assert remaining_principal_as_of(sched, rec, principal, date(2026, 1, 15)) == Decimal(
        "600000.00"
    )
    assert remaining_principal_as_of(sched, rec, principal, date(2026, 2, 14)) == Decimal(
        "600000.00"
    )
    assert remaining_principal_as_of(sched, rec, principal, date(2026, 2, 15)) == Decimal(
        "500000.00"
    )
    assert remaining_principal_as_of(sched, rec, principal, date(2026, 7, 15)) == Decimal("0.00")

    assert monthly_interest_for_month(sched, date(2026, 1, 1)) == Decimal("0.00")
    assert monthly_interest_for_month(sched, date(2026, 2, 1)) == Decimal("6000.00")
    assert monthly_interest_for_month(sched, date(2026, 7, 1)) == Decimal("1000.00")

    m_pnl, m_dds = summary_monthly_metrics(principal, 6, Decimal("12.0"), "differentiated")
    assert m_pnl == Decimal("6000.00")
    assert m_dds == Decimal("106000.00")


def test_invalid_inputs_raise_value_error() -> None:
    with pytest.raises(ValueError):
        build_repayment_schedule(0, date(2026, 1, 1), 12, 10, "annuity")
    with pytest.raises(ValueError):
        build_repayment_schedule(1000, date(2026, 1, 1), 0, 10, "annuity")
    with pytest.raises(ValueError):
        build_repayment_schedule(1000, date(2026, 1, 1), 12, -1, "annuity")
    with pytest.raises(ValueError):
        build_repayment_schedule(1000, date(2026, 1, 1), 12, 10, "unknown")  # type: ignore[arg-type]
