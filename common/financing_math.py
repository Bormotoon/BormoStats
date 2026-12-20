"""Pure financing math for loans, credit lines, and investments.

All calculations use ``Decimal`` with ``ROUND_HALF_UP`` to ``0.01`` RUB and are
completely I/O-free so API services, P&L overlays, Balance Sheet snapshots, and
workers share identical numbers.
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

RepaymentType = Literal["bullet_end", "annuity", "differentiated"]

_ZERO = Decimal("0.00")
_CENT = Decimal("0.01")
_HUNDRED = Decimal("100")
_TWELVE = Decimal("12")
_VALID_REPAYMENT_TYPES = frozenset({"bullet_end", "annuity", "differentiated"})


@dataclass(frozen=True)
class ScheduleInstallment:
    period_index: int
    due_date: date
    opening_principal_rub: Decimal
    principal_payment_rub: Decimal
    interest_payment_rub: Decimal
    total_payment_rub: Decimal
    closing_principal_rub: Decimal


def _q2(value: Decimal) -> Decimal:
    return value.quantize(_CENT, rounding=ROUND_HALF_UP)


def add_months(d: date, months: int) -> date:
    """Add ``months`` calendar months to ``d``, clamping to the target month's end."""
    total_months = (d.year * 12 + (d.month - 1)) + months
    year, zero_based_month = divmod(total_months, 12)
    month = zero_based_month + 1
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, min(d.day, last_day))


def build_repayment_schedule(
    principal_rub: Decimal | float | int | str,
    received_date: date,
    term_months: int,
    annual_rate_pct: Decimal | float | int | str,
    repayment_type: RepaymentType,
) -> list[ScheduleInstallment]:
    """Build a penny-exact schedule for ``bullet_end``, ``annuity``, or ``differentiated``.

    Guarantees ``sum(i.principal_payment_rub for i in schedule) == q2(principal_rub)``
    and ``schedule[-1].closing_principal_rub == Decimal("0.00")``.
    """
    if repayment_type not in _VALID_REPAYMENT_TYPES:
        raise ValueError(f"Unsupported repayment_type: {repayment_type}")
    if term_months < 1:
        raise ValueError("term_months must be >= 1")

    principal = _q2(Decimal(str(principal_rub)))
    if principal <= _ZERO:
        raise ValueError("principal_rub must be > 0")

    annual_rate = Decimal(str(annual_rate_pct))
    if annual_rate < Decimal("0"):
        raise ValueError("annual_rate_pct must be >= 0")

    monthly_rate = annual_rate / (_HUNDRED * _TWELVE)
    n = term_months
    balance = principal
    schedule: list[ScheduleInstallment] = []

    if repayment_type == "bullet_end":
        monthly_interest = _q2(principal * monthly_rate)
        for idx in range(1, n + 1):
            due = add_months(received_date, idx)
            opening = balance
            principal_pay = balance if idx == n else _ZERO
            interest_pay = monthly_interest
            total_pay = principal_pay + interest_pay
            closing = opening - principal_pay
            schedule.append(
                ScheduleInstallment(
                    period_index=idx,
                    due_date=due,
                    opening_principal_rub=opening,
                    principal_payment_rub=principal_pay,
                    interest_payment_rub=interest_pay,
                    total_payment_rub=total_pay,
                    closing_principal_rub=closing,
                )
            )
            balance = closing
        return schedule

    if repayment_type == "differentiated":
        base_principal = _q2(principal / Decimal(n))
        for idx in range(1, n + 1):
            due = add_months(received_date, idx)
            opening = balance
            interest_pay = _q2(opening * monthly_rate)
            principal_pay = balance if idx == n else min(base_principal, balance)
            total_pay = principal_pay + interest_pay
            closing = opening - principal_pay
            schedule.append(
                ScheduleInstallment(
                    period_index=idx,
                    due_date=due,
                    opening_principal_rub=opening,
                    principal_payment_rub=principal_pay,
                    interest_payment_rub=interest_pay,
                    total_payment_rub=total_pay,
                    closing_principal_rub=closing,
                )
            )
            balance = closing
        return schedule

    # repayment_type == "annuity"
    if monthly_rate == Decimal("0"):
        base_principal = _q2(principal / Decimal(n))
        for idx in range(1, n + 1):
            due = add_months(received_date, idx)
            opening = balance
            principal_pay = balance if idx == n else min(base_principal, balance)
            interest_pay = _ZERO
            total_pay = principal_pay
            closing = opening - principal_pay
            schedule.append(
                ScheduleInstallment(
                    period_index=idx,
                    due_date=due,
                    opening_principal_rub=opening,
                    principal_payment_rub=principal_pay,
                    interest_payment_rub=interest_pay,
                    total_payment_rub=total_pay,
                    closing_principal_rub=closing,
                )
            )
            balance = closing
        return schedule

    one_plus_r_pow_n = (Decimal("1") + monthly_rate) ** n
    annuity_payment = _q2(
        principal * (monthly_rate * one_plus_r_pow_n) / (one_plus_r_pow_n - Decimal("1"))
    )
    for idx in range(1, n + 1):
        due = add_months(received_date, idx)
        opening = balance
        interest_pay = _q2(opening * monthly_rate)
        if idx == n:
            principal_pay = balance
            total_pay = principal_pay + interest_pay
        else:
            raw_principal = annuity_payment - interest_pay
            if raw_principal < _ZERO:
                principal_pay = _ZERO
            elif raw_principal > balance:
                principal_pay = balance
            else:
                principal_pay = raw_principal
            total_pay = principal_pay + interest_pay
        closing = opening - principal_pay
        schedule.append(
            ScheduleInstallment(
                period_index=idx,
                due_date=due,
                opening_principal_rub=opening,
                principal_payment_rub=principal_pay,
                interest_payment_rub=interest_pay,
                total_payment_rub=total_pay,
                closing_principal_rub=closing,
            )
        )
        balance = closing
    return schedule


def remaining_principal_as_of(
    schedule: list[ScheduleInstallment],
    received_date: date,
    principal_rub: Decimal | float | int | str,
    as_of_date: date,
) -> Decimal:
    """Return remaining unpaid loan principal as of ``as_of_date``."""
    if as_of_date < received_date:
        return _ZERO
    remaining = _q2(Decimal(str(principal_rub)))
    for inst in schedule:
        if inst.due_date <= as_of_date:
            remaining = inst.closing_principal_rub
        else:
            break
    return remaining


def monthly_interest_for_month(
    schedule: list[ScheduleInstallment],
    target_month_start: date,
) -> Decimal:
    """Return scheduled P&L interest expense falling in ``target_month_start``'s calendar month."""
    total = _ZERO
    for inst in schedule:
        if (
            inst.due_date.year == target_month_start.year
            and inst.due_date.month == target_month_start.month
        ):
            total += inst.interest_payment_rub
    return _q2(total)


def summary_monthly_metrics(
    principal_rub: Decimal | float | int | str,
    term_months: int,
    annual_rate_pct: Decimal | float | int | str,
    repayment_type: RepaymentType,
) -> tuple[Decimal, Decimal]:
    """Return ``(monthly_interest_pnl_rub, monthly_cashflow_dds_rub)`` for Month-1 display."""
    schedule = build_repayment_schedule(
        principal_rub=principal_rub,
        received_date=date(2026, 1, 1),
        term_months=term_months,
        annual_rate_pct=annual_rate_pct,
        repayment_type=repayment_type,
    )
    first = schedule[0]
    return first.interest_payment_rub, first.total_payment_rub
