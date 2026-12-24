from datetime import date
from unittest.mock import Mock

from app.tasks.ym_collect import _exclude_legacy_services
from app.utils.rebuilds import atomic_replace_partitions


def test_identical_order_lines_are_matched_one_for_one():
    ch = Mock()
    row = dict(
        account_id="a",
        event_date=date(2025, 1, 1),
        order_id=12,
        service_sheet="delivery",
        offer_id="x",
        cost_after_netting="1.25",
    )
    ch.query.return_value.named_results.return_value = [row]
    first = dict(row, business_id="42", service_row_id="one")
    second = dict(first, service_row_id="two")
    other = [
        dict(first, account_id="b"),
        dict(first, order_id=None),
        dict(first, netted_bonuses=1),
        dict(first, offer_id="y"),
        dict(first, record_type="refund"),
    ]
    assert _exclude_legacy_services(ch, [first, second, *other]) == [second, *other]
    assert "business_id=''" in ch.query.call_args.args[0]
    assert "shop_id=''" in ch.query.call_args.args[0]


def test_no_legacy_lookup_for_campaign_fees():
    ch = Mock()
    rows = [dict(business_id="42", order_id=None)]
    assert _exclude_legacy_services(ch, rows) == rows
    ch.query.assert_not_called()


def test_preserve_missing_partition_and_replace_populated_month_only():
    ch = Mock()
    ch.query.return_value.result_rows = [("202502",)]
    parts = atomic_replace_partitions(
        ch,
        "mrt_sales_daily",
        ["INSERT INTO mrt_sales_daily SELECT 1"],
        days=12,
        today=date(2025, 2, 4),
    )
    assert parts == ["202502"]
    replacements = [
        c.args[0] for c in ch.command.call_args_list if "REPLACE PARTITION" in c.args[0]
    ]
    assert len(replacements) == 1 and "202502" in replacements[0]
    ch.query.return_value.result_rows = []
    assert not atomic_replace_partitions(ch, "mrt_sales_daily", [], days=2, today=date(2025, 2, 4))
