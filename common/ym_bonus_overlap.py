"""Match the same confirmed debit across the two YM report layouts, one for one."""

import json
import re
from collections import defaultdict
from collections.abc import Iterable
from decimal import Decimal, InvalidOperation
from typing import Any

MONTHS = [
    "январь",
    "февраль",
    "март",
    "апрель",
    "май",
    "июнь",
    "июль",
    "август",
    "сентябрь",
    "октябрь",
    "ноябрь",
    "декабрь",
]


def _month(value: object) -> str | None:
    text = str(value).strip().lower()
    if re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", text):
        return text
    parts = text.split()
    if len(parts) >= 2 and parts[0] in MONTHS and re.fullmatch("[0-9]{4}", parts[1]):
        return f"{parts[1]}-{MONTHS.index(parts[0]) + 1:02d}"
    return None


def distinct_bonus_rows(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep max(daily count, monthly count) per exact match; preserve source multiplicity."""
    rows = list(rows)
    groups: dict[tuple[Any, ...], tuple[list[int], list[int]]] = defaultdict(lambda: ([], []))
    for idx, row in enumerate(rows):
        if row.get("bonus_status") != "confirmed_netting" or not row.get("order_id"):
            continue
        month = _month(row.get("bonus_account_year_month"))
        if not month:
            continue
        try:
            raw = json.loads(row.get("payload") or "{}")
        except ValueError, TypeError:
            continue
        if not isinstance(raw, dict) or not raw.get("businessId") or not raw.get("partnerId"):
            continue
        if raw.get("transactionId") or "bonusAccountYearMonth" not in raw:
            continue
        markers = ("bankOrderId", "actId", "transactionId")
        if all(k in raw for k in markers):
            source = 0
        elif all(k not in raw for k in markers):
            source = 1
        else:
            continue
        try:
            amount = Decimal(str(row.get("amount") or 0))
        except InvalidOperation, ValueError, TypeError:
            continue
        key = (
            month,
            amount,
            str(row.get("account_id") or ""),
            str(row.get("event_date") or "")[:10],
            str(row.get("order_id") or ""),
            *(
                row.get(k)
                for k in (
                    "offer_id",
                    "transaction_type",
                    "transaction_source",
                    "service_name",
                    "payment_status",
                )
            ),
            *(
                str(raw.get(k, ""))
                for k in (
                    "businessId",
                    "partnerId",
                    "shopOrderId",
                    "shopSku",
                    "offerOrServiceName",
                    "count",
                    "comments",
                )
            ),
        )
        groups[key][source].append(idx)
    remove: set[int] = set()
    for daily, monthly in groups.values():
        monthly.sort(key=lambda i: str(rows[i].get("transaction_id")))
        remove.update(monthly[: len(daily)])
    return [row for idx, row in enumerate(rows) if idx not in remove]
