import json
import sys
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from collectors.ozon import managed_performance as p

DAY = date(2026, 12, 23)
RUB = ("RUB", "moneySpent")


def campaign(sku, amount, **extra):
    return {
        "report": {"rows": [{"sku": sku, "date": DAY.isoformat(), "moneySpent": amount, **extra}]}
    }


def test_reconcile():
    expected = {"1": (Decimal("10211.16"), RUB), "2": (Decimal("33452.40"), RUB)}
    coverage, rows = p.reconcile(DAY, expected, {"1": campaign(5, "10211,16")}, "a", "r")
    assert len(rows) == 1 and coverage["2"]["state"] == "gap"
    assert Decimal(coverage["1"]["detail"]) + Decimal(coverage["2"]["unallocated"]) == Decimal(
        "43663.56"
    )
    for block, code in [
        (campaign(1, "10211.17"), "amount_conflict"),
        (campaign(1, "10211.16", currency="USD"), "dimension_conflict"),
        ({"errorCode": "UNSUPPORTED_CAMPAIGN_TYPE"}, "unsupported"),
    ]:
        result, rows = p.reconcile(DAY, expected, {"1": block}, "a", "r")
        assert result["1"]["state"] == code and not rows


def test_uuid_gap_and_replay(monkeypatch):
    class Wait(BaseException):
        def __init__(self, seconds, reason, **kw):
            self.reason = reason

    monkeypatch.setitem(
        sys.modules, "common.ozon_jobs", SimpleNamespace(Defer=Wait, job_id=lambda: "job")
    )
    jobs = {}
    published = []

    def query(sql, parameters):
        if "raw_ozon_ads_daily" in sql:
            return SimpleNamespace(
                result_rows=[(DAY, "1", 10211.16, "{}"), (DAY, "2", 33452.40, "{}")]
            )
        if "raw_ozon_sku_ad_reports" in sql:
            return SimpleNamespace(result_rows=[])
        return SimpleNamespace(
            named_results=lambda: jobs.get((parameters["kind"], parameters["pkey"]), [])
        )

    def insert(table, rows, column_names):
        if table == "sys_ozon_report_jobs":
            job = dict(zip(column_names, rows[0], strict=True))
            jobs[(job["report_kind"], job["period_key"])] = [job]
        else:
            published.extend(rows)

    ch = SimpleNamespace(query=query, insert=insert)
    create = Mock(side_effect=["uuid1", "uuid2"])
    state = Mock(
        side_effect=[
            {"state": "NOT_STARTED"},
            {"state": "IN_PROGRESS"},
            TimeoutError(),
            {"state": "OK"},
            {"state": "OK"},
        ]
    )
    get = Mock(side_effect=[{"1": campaign(11, "10211.16")}, {"2": campaign(22, "33452.40")}])
    monkeypatch.setattr(p.reports, "request_sku_report", create)
    monkeypatch.setattr(p.reports, "check_sku_report_status", state)
    monkeypatch.setattr(p.reports, "download_sku_report", get)

    def run():
        return p.collect(ch, None, "account", DAY, DAY, "run", [], Mock(), Mock())

    for error in [Wait, Wait, Wait, TimeoutError, Wait]:
        with pytest.raises(error):
            run()
    assert [c.args[1] for c in create.call_args_list] == [["1", "2"], ["2"]]
    assert [c.args[1] for c in state.call_args_list] == ["uuid1"] * 4
    assert len(published) == 1
    assert run()["completed_units"] == 2
    assert run()["rows"] == 0 and create.call_count == 2
    assert sum(Decimal(str(t[9])) for t in published) == Decimal("43663.56")
    assert all("coverage" in json.loads(v[0]["payload"]) for v in jobs.values())
