from datetime import date, datetime
from decimal import Decimal as D  # noqa: N817
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from common.article_economics import AccrualEconomics, category
from workers.app.utils.ozon_accrual_refresh import reconcile_accrual_day

DAY = date(2026, 12, 9)


def test_cpc_one_cent_rounding_only_full_verified_campaign_days():
    e = AccrualEconomics(collect_operations=True)
    e.add(
        {
            "date": "2026-12-09",
            "accrual_id": "id",
            "unit_number": "c",
            "total_amount": {"amount": "-10.00"},
            "non_item_fee": {"type_id": 41, "accrued": {"amount": "-10.00"}},
        }
    )
    e.allocate()
    assert e.bind_ad_costs(
        [("2026-12-09", "c", "1", D("6.00")), ("2026-12-09", "c", "2", D("4.01"))]
    )[0] == D("10.00")
    assert e.rows["unallocated"]["marketing"] == 0
    assert e.ad_reconciliation["rounding_net_rub"] == -0.01
    assert e.ad_reconciliation["rounding_adjustments"][0]["sku"] == "1"
    assert e.net() == e.raw_total == D("-10")


def test_actual_ozon_dictionary_logistics_and_partner_delivery_types():
    assert category(32, "Logistic") == "logistics"
    assert category(59, "ReturnFlowLogistic") == "reverse_logistics"
    assert category(143, "CourierDeliveryReinvoiceReturn") == "partners"
    assert category(46, "Placements") == "storage"


class FakeCH:
    def __init__(self):
        stamp = int(
            datetime.combine(DAY, datetime.min.time(), tzinfo=ZoneInfo("Europe/Moscow")).timestamp()
        )
        self.rows = [("new", stamp), ("new", stamp + 3600), ("stale", stamp)]
        self.archive = []
        self.commands = []

    def query(self, sql, parameters):
        if "SELECT operation_id" in sql:
            return SimpleNamespace(result_rows=self.rows.copy())
        if "FROM raw_ozon_finance_superseded" in sql:
            return SimpleNamespace(result_rows=[(len(self.archive),)])
        if "SELECT count()" in sql:
            return SimpleNamespace(result_rows=[(len(self.candidates(sql, parameters)),)])
        raise AssertionError(sql)

    def candidates(self, sql, p):
        if "NOT (" in sql:
            return [r for r in self.rows if not (r[0] in p["ids"] and r[1] == p["canonical"])]
        return [r for r in self.rows if r[0] in p["ids"] and r[1] != p["canonical"]]

    def command(self, sql, parameters):
        self.commands.append(sql)
        candidates = self.candidates(sql, parameters)
        if sql.startswith("INSERT"):
            self.archive.extend(candidates)
        elif sql.startswith("ALTER"):
            self.rows = [r for r in self.rows if r not in candidates]
        else:
            raise AssertionError(sql)


def test_refresh_day_archives_and_removes_only_verified_stale_rows():
    ch = FakeCH()
    raw = [{"accrual_id": "new", "total_amount": {"amount": "10"}}]
    assert reconcile_accrual_day(
        ch,
        account_id="a",
        day=DAY,
        run_id="r",
        records=raw,
        get_balance=lambda: {"total": {"accrued": {"value": "10"}}},
    )
    assert [r[0] for r in ch.rows] == ["new"]
    assert (
        len(ch.archive) == 2
        and ch.commands[0].startswith("INSERT")
        and ch.commands[1].startswith("ALTER")
    )


def test_refresh_day_does_not_remove_absent_id_when_balance_does_not_match():
    ch = FakeCH()
    raw = [{"accrual_id": "new", "total_amount": {"amount": "10"}}]
    assert not reconcile_accrual_day(
        ch,
        account_id="a",
        day=DAY,
        run_id="r",
        records=raw,
        get_balance=lambda: {"total": {"accrued": {"value": "11"}}},
    )
    assert [r[0] for r in ch.rows] == ["new", "stale"]
    assert len(ch.archive) == 1
