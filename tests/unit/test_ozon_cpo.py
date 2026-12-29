from datetime import date
from decimal import Decimal as D  # noqa: N817

import pytest

from common.ozon_cpo import cpo_daily_payloads, parse_cpo_day

DAY = date(2026, 12, 1)


def order(sku="123", promoted="456", key="o-1", amount="100,00"):
    return {
        "date": "01.12.2026",
        "order_id": key,
        "order_number": f"p-{key}",
        "sku": sku,
        "adv_sku": promoted,
        "vendor_code": "article",
        "adv_money_spent": amount,
    }


def payload(rows):
    return {"selected": {"rows": [], "overExpenses": 0}, "all": {"rows": rows}}


def test_cpo_missing_scope_unknown_expense_duplicate_and_explicit_empty():
    with pytest.raises(ValueError):
        cpo_daily_payloads({"all": {"rows": []}}, DAY, DAY)
    with pytest.raises(ValueError):
        parse_cpo_day(payload([order(), order()]), DAY)
    with pytest.raises(ValueError):
        parse_cpo_day(payload([order(amount=None)]), DAY)
    with pytest.raises(ValueError):
        parse_cpo_day({"selected": {"rows": [], "overExpenses": 1}, "all": {"rows": []}}, DAY)
    assert parse_cpo_day(payload([]), DAY) == []


def test_cpo_signed_refund():
    rows = parse_cpo_day(payload([order(amount="-100")]), DAY)
    assert rows[0]["cost"] == D(-100)
