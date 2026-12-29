from datetime import date
from decimal import Decimal as D  # noqa: N817

import pytest

from collectors.ozon.parsers import parse_finance_accruals, parse_finance_balance
from common.article_economics import AccrualEconomics, category, ozon_fee_name
from common.ozon_finance_control import reconcile_balance_days

A = date(2026, 12, 1)
B = date(2026, 12, 2)


def test_balance_control_does_not_cancel_differences_by_day():
    result = reconcile_balance_days([A, B], {A: D(100), B: D(-50)}, {A: D(90), B: D(-40)})
    assert result["status"] == "mismatch"
    assert result["signed_delta_rub"] == 0
    assert result["absolute_delta_rub"] == 20
    assert result["compared_days"] == 2


def test_balance_control_missing_is_not_zero_and_real_empty_can_be_matched():
    result = reconcile_balance_days([A, B], {A: D(100)}, {A: D(100), B: D(0)})
    assert result["status"] == "partial"
    assert result["missing_accrual_days"] == [B.isoformat()]
    assert result["daily"][1]["accrual_rub"] is None
    result = reconcile_balance_days([A, B], {A: D(100)}, {A: D(100), B: D(0)}, confirmed_empty={B})
    assert result["status"] == "matched"
    assert result["compared_days"] == 2
    assert reconcile_balance_days([A], {A: D(100)}, {})["status"] == "unavailable"


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"total": {}},
        {"total": {"accrued": {"value": "bad"}}},
        {"total": {"accrued": {"value": "NaN"}}},
    ],
)
def test_balance_parser_rejects_missing_amount(payload):
    with pytest.raises(ValueError):
        parse_finance_balance(payload, day=A, run_id="r", account_id="a")


def test_accrual_parser_rejects_invalid_total_but_accepts_real_zero():
    rows = parse_finance_accruals(
        [
            {"accrual_id": "invalid", "date": A.isoformat(), "total_amount": {}},
            {"accrual_id": "zero", "date": A.isoformat(), "total_amount": {"amount": "0"}},
            {"accrual_id": "nan", "date": A.isoformat(), "total_amount": {"amount": "NaN"}},
        ],
        "r",
        "a",
    )
    assert [(r["operation_id"], r["amount"]) for r in rows] == [("zero", 0)]


def test_exact_ozon_dictionary_beats_generic_label_and_unknown_is_visible():
    fee = {"type_id": 801, "type_name": "Логистика", "accrued": {"amount": "-10"}}
    payload = {"_bormostats_accrual_type_names": {"801": "Потеря по вине Ozon в логистике"}}
    assert category(801, ozon_fee_name(fee, payload)) == "compensation"
    assert category(999, "Новая неизвестная логистическая услуга") == "other_services"
    e = AccrualEconomics()
    e.fee("123", fee, ozon_fee_name(fee, payload))
    e.fee(None, {"type_id": 999, "accrued": {"amount": "-2"}}, "Новая услуга")
    assert e.rows["123"]["compensation"] == D(10)
    assert e.pool["other_services"] == D(2)
    assert (
        "999",
        "Новая услуга",
        "other_services",
        "unclassified",
        "unspecified",
    ) in e.ozon_fee_classification


def test_ozon_delivery_fees_without_subtotal_are_not_reversed():
    e = AccrualEconomics(collect_operations=True)
    e.add(
        {
            "accrual_id": "id",
            "unit_number": "post",
            "date": A.isoformat(),
            "total_amount": {"amount": "90"},
            "_bormostats_accrual_type_names": {"32": "Логистика"},
            "posting": {
                "products": [
                    {
                        "sku": "123",
                        "quantity": 1,
                        "commission": {"sale_amount": {"amount": "100"}},
                        "delivery": {"services": [{"type_id": 32, "accrued": {"amount": "-10"}}]},
                    }
                ]
            },
        }
    )
    e.allocate()
    assert e.rows["123"]["logistics"] == D(10)
    assert e.rows["123"]["other_services"] == D(0)
    assert e.net() == D(90)
    fee = next(op for op in e.operation_log if op["fee_type_id"] == "32")
    assert fee["fee_label_source"] == "official_id_dictionary"
    assert fee["amount"] == D(-10)
