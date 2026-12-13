"""Exact decimal arithmetic and half-away-from-zero rounding helpers."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

ZERO = Decimal(0)
CENT = Decimal("0.01")


def safe_decimal(value: Any, *, default: Decimal = ZERO) -> Decimal:
    """Parse numeric or localized string values into a finite Decimal."""
    if isinstance(value, dict):
        value = value.get("amount")
    if value is None:
        return default
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError("Non-finite financial amount")
        return value
    raw = str(value).strip().replace("\u00a0", "").replace(" ", "").replace(",", ".")
    if not raw:
        return default
    try:
        result = Decimal(raw)
    except InvalidOperation as exc:
        raise ValueError(f"Invalid decimal value: {value}") from exc
    if not result.is_finite():
        raise ValueError("Non-finite financial amount")
    return result


def round_half_away_from_zero(value: Decimal | None, step: Decimal = CENT) -> Decimal | None:
    """Round halfway values away from zero (e.g. -1392.485 -> -1392.49, 797.585 -> 797.59)."""
    if value is None:
        return None
    return value.quantize(step, rounding=ROUND_HALF_UP)
