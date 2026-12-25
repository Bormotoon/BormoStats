import json

from common.ym_bonus_overlap import distinct_bonus_rows


def debit(monthly, comment="campaign A", tx=""):
    payload = dict(businessId="1", partnerId="2", comments=comment, bonusAccountYearMonth="month")
    if not monthly:
        payload.update(bankOrderId="", actId="", transactionId=tx)
    return dict(
        order_id=15,
        account_id="a",
        amount=-120,
        bonus_status="confirmed_netting",
        payload=json.dumps(payload),
        bonus_account_year_month="ноябрь 2026\u202f\u0433." if monthly else "2026-11",
    )


def test_cross_report_overlap_keeps_legitimate_occurrences():
    a, b, c = debit(False), debit(True), debit(True, "campaign B")
    assert distinct_bonus_rows([b, a, c]) == [a, c]
    assert distinct_bonus_rows([a, a, b]) == [a, a]
    assert distinct_bonus_rows([a, b, b]) == [a, b]
    assert distinct_bonus_rows([a, a, b, b]) == [a, a]


def test_do_not_collapse_different_period_status_or_real_transaction_ids():
    a, b = debit(False), debit(True)
    rows = [
        a,
        dict(b, bonus_account_year_month="2026-12"),
        dict(b, bonus_status="pending"),
        dict(b, order_id=20),
        dict(b, payload="{}"),
        dict(b, account_id="b"),
    ]
    assert distinct_bonus_rows(rows) == rows
    assert len(distinct_bonus_rows([debit(False, tx="123"), b])) == 2
