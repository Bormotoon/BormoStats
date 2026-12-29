"""Ozon CPO orders: validated sold SKU, promoted SKU and explicit charged expense."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

ZERO = Decimal(0)
CENT = Decimal("0.01")
SCOPES = ("selected", "all")


def cpo_money(value: Any) -> Decimal:
    if value is None or value == "" or isinstance(value, bool):
        raise ValueError("Missing CPO expense")
    try:
        x = Decimal(str(value).replace(" ", "").replace("\u00a0", "").replace(",", "."))
    except InvalidOperation as exc:
        raise ValueError("Invalid CPO expense") from exc
    if not x.is_finite() or x != x.quantize(CENT):
        raise ValueError("Invalid CPO money precision")
    return x


def parse_cpo_orders(report: Any, scope: str, start: date, stop: date) -> list[dict[str, Any]]:
    """Strict schema confirmed on real API reports. Never infer cost from bid or price."""
    if (
        scope not in SCOPES
        or not isinstance(report, dict)
        or not isinstance(report.get("rows"), list)
    ):
        raise ValueError("Invalid CPO report structure")
    if "overExpenses" in report and cpo_money(report["overExpenses"]) != ZERO:
        raise ValueError("CPO report has unapportioned overExpenses")
    result = []
    for r in report["rows"]:
        if not isinstance(r, dict):
            raise ValueError("Invalid CPO row")
        try:
            day = datetime.strptime(r["date"], "%d.%m.%Y").date()
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("Invalid CPO date") from exc
        if not start <= day <= stop:
            raise ValueError("CPO row outside requested period")
        ids = {
            k: str(r.get(k) or "").strip() for k in ("order_id", "order_number", "sku", "adv_sku")
        }
        if (
            not ids["order_id"]
            or not ids["order_number"]
            or any(not ids[k].isdigit() or int(ids[k]) <= 0 for k in ("sku", "adv_sku"))
        ):
            raise ValueError("Missing CPO order/SKU identity")
        result.append(
            {
                "day": day,
                "scope": scope,
                **ids,
                "cost": cpo_money(r.get("adv_money_spent")),
                "raw": r,
            }
        )
    return result


def cpo_daily_payloads(
    reports: dict[str, Any], start: date, stop: date
) -> dict[date, dict[str, Any]]:
    """An atomic day snapshot includes both scopes, including explicit empty days."""
    if set(reports) != set(SCOPES):
        raise ValueError("Both CPO reports are required")
    days: dict[date, dict[str, Any]] = {
        start + timedelta(days=i): {s: {"rows": []} for s in SCOPES}
        for i in range((stop - start).days + 1)
    }
    seen: set[tuple[str, str, str]] = set()
    for scope in SCOPES:
        for r in parse_cpo_orders(reports[scope], scope, start, stop):
            key = (r["order_id"], r["sku"], r["adv_sku"])
            if key in seen:
                raise ValueError("Duplicate/ambiguous CPO order and sold/promoted SKU")
            seen.add(key)
            days[r["day"]][scope]["rows"].append(r["raw"])
    return days


def parse_cpo_day(payload: Any, day: date) -> list[dict[str, Any]]:
    days = cpo_daily_payloads(payload, day, day)
    return [r for scope in SCOPES for r in parse_cpo_orders(days[day][scope], scope, day, day)]
