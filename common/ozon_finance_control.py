"""Independent checks of Ozon source amounts, never a source of synthetic profit."""

from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

ZERO = Decimal(0)
CENT = Decimal("0.01")


def source_amount(value: Any, *, field: str = "amount") -> Decimal:
    """Strictly distinguish missing/invalid money from a legitimate zero."""
    if isinstance(value, dict):
        value = value.get(field)
    if value is None or isinstance(value, bool):
        raise ValueError(f"Missing Ozon {field}")
    try:
        amount = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError(f"Invalid Ozon {field}") from exc
    if not amount.is_finite():
        raise ValueError(f"Non-finite Ozon {field}")
    return amount


def balance_accrued(payload: Any) -> Decimal:
    """Use the raw balance API's total.accrued, NOT payouts or balance change."""
    if not isinstance(payload, dict) or not isinstance(payload.get("total"), dict):
        raise ValueError("Missing Ozon balance total")
    value = payload["total"].get("accrued")
    if isinstance(value, dict) and value.get("currency_code") not in (None, "", "RUB"):
        raise ValueError("Non-RUB Ozon balance")
    return source_amount(value, field="value")


def reconcile_balance_days(
    days: list[date],
    accruals: dict[date, Decimal],
    balances: dict[date, Decimal],
    *,
    confirmed_empty: set[date] | None = None,
    source_errors: bool = False,
) -> dict[str, Any]:
    """Verify same-day net accruals; do not offset one day's difference with another.

    An absent accrual day is not automatically zero. A valid collector receipt for
    a zero-row day is required to certify it, including a zero balance day.
    """
    empty = confirmed_empty or set()
    known = set(accruals) | empty
    missing_accruals = [d.isoformat() for d in days if d not in known]
    missing_balances = [d.isoformat() for d in days if d not in balances]
    differences = []
    daily = []
    accrued_total = ZERO
    balance_total = ZERO
    compared = 0
    for day in days:
        actual = accruals.get(day, ZERO) if day in known else None
        target = balances.get(day)
        daily.append(
            {
                "day": day.isoformat(),
                "accrual_rub": float(actual) if actual is not None else None,
                "balance_rub": float(target) if target is not None else None,
                "delta_rub": float(target - actual)
                if actual is not None and target is not None
                else None,
            }
        )
        if actual is None or target is None:
            continue
        accrued_total += actual
        balance_total += target
        compared += 1
        delta = target - actual
        if abs(delta) >= CENT:
            differences.append(
                {
                    "day": day.isoformat(),
                    "accrual_rub": float(actual),
                    "balance_rub": float(target),
                    "delta_rub": float(delta),
                }
            )
    status = (
        (
            "mismatch"
            if differences
            else "partial"
            if source_errors or missing_accruals or missing_balances
            else "matched"
        )
        if compared
        else "unavailable"
    )
    return {
        "status": status,
        "source": "ozon_balance_api",
        "basis": "accrual_by_day (без отдельного отчёта ЕАЭС)",
        "requested_days": len(days),
        "compared_days": compared,
        "missing_accrual_days": missing_accruals,
        "missing_balance_days": missing_balances,
        "differing_days": differences,
        "daily": daily,
        "accrual_compared_rub": float(accrued_total),
        "balance_compared_rub": float(balance_total),
        "signed_delta_rub": float(balance_total - accrued_total) if compared else None,
        "absolute_delta_rub": float(
            sum((abs(Decimal(str(r["delta_rub"]))) for r in differences), ZERO)
        )
        if compared
        else None,
        "source_errors": source_errors,
    }
