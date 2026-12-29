"""Explicit NO_DATA must complete only the affected Market report window."""

from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import Mock

import pytest
from app.tasks import ym_collect as ym
from app.utils import marketplace_credentials as mc
from test_ym_shows_sales_quota_and_parity import _noop_lock, _PersistentRedis, _single_shop_conn

WINDOWS = [
    ["2026-09-25", "2026-10-24"],
    ["2026-10-25", "2026-11-23"],
    ["2026-11-24", "2026-11-24"],
]
NOW = datetime(2026, 12, 24, tzinfo=UTC)


@pytest.mark.parametrize("empty", [(0,), (1,), (2,), (0, 1, 2)])
def test_funnel_resume_after_no_data(
    monkeypatch: pytest.MonkeyPatch, empty: tuple[int, ...]
) -> None:
    redis = _PersistentRedis()
    requested = []
    inserted = []
    now = NOW
    history = empty in [(1,), (2,)]
    ch = Mock()
    ch.query.return_value.result_rows = [(1,)] if history else []

    class Client:
        report_no_data = False

        def start_report(self, kind: str, body: dict, **kwargs: Any) -> str:
            assert kind == "shows-sales"
            requested.append([body["dateFrom"], body["dateTo"]])
            return str(len(requested))

        def poll_and_fetch_report(self, report_id: str, **kwargs: Any) -> list:
            i = int(report_id) - 1
            self.report_no_data = i in empty
            if self.report_no_data:
                return []
            return [{"DATE": WINDOWS[i][1], "SHOP_SKU": f"sku-{i}", "SHOWS": 10}]

        def close(self) -> None:
            pass

    monkeypatch.setattr(mc, "snapshot", _single_shop_conn)
    monkeypatch.setattr(ym, "_client", Client)
    monkeypatch.setattr(ym, "get_ch_client", lambda: ch)
    monkeypatch.setattr(ym, "get_redis_client", lambda: redis)
    monkeypatch.setattr(ym, "lock_scope", _noop_lock)
    monkeypatch.setattr(ym, "_utc_now", lambda: now)
    monkeypatch.setattr(ym, "_enrich_product_ids", lambda c, rows, **kw: rows)
    monkeypatch.setattr(ym, "_schedule_ym_retry", lambda *a, **kw: True)
    for name in (
        "ensure_ym_account_registered",
        "log_task_run",
        "observe_empty_payload",
        "trigger_post_backfill_rebuild",
    ):
        monkeypatch.setattr(ym, name, Mock())

    def insert(ch: Any, table: str, cols: list, rows: list) -> int:
        assert table == "raw_ym_funnel"
        inserted.extend(rows)
        return len(rows)

    monkeypatch.setattr(ym, "insert_rows", insert)
    job_id = None
    for i in range(3):
        result = ym.ym_funnel_backfill_days(
            days=61,
            date_from=WINDOWS[0][0],
            date_to=WINDOWS[-1][1],
            account_id="10001",
            job_id=job_id,
        )
        assert result["completed_windows"] == WINDOWS[: i + 1]
        assert len(inserted) == sum(j not in empty for j in range(i + 1))
        job_id = result["job_id"]
        now += timedelta(seconds=601)
    assert result["status"] == "success"
    assert result["remaining_windows"] == []
    assert result["empty_windows"] == [WINDOWS[i] for i in empty]
    assert requested == WINDOWS
    prefix = "Предупреждение:" if history else "Нет данных:"
    assert ym.log_task_run.call_args.args[6].startswith(prefix)


@pytest.mark.parametrize("specialized", [True, False])
def test_ads_no_data_preserves_history_and_continues(
    monkeypatch: pytest.MonkeyPatch, specialized: bool
) -> None:
    requested = []
    captured = []
    ch = Mock()
    ch.query.return_value.result_rows = [(1,)]

    class Client:
        report_no_data = False

        def generate_and_fetch_report(self, kind: str, body: dict) -> list:
            assert kind == "shows-boost"
            requested.append([body["dateFrom"], body["dateTo"]])
            self.report_no_data = len(requested) == 2
            if self.report_no_data:
                return []
            return [{"SALE_CAMPAIGN_ID": "90001", "date": body["dateFrom"], "realCost": 300}]

    class BoostClient(Client):
        def generate_and_fetch_shows_boost_report(self, body: dict) -> dict:
            return {"campaigns": self.generate_and_fetch_report("shows-boost", body), "offers": []}

    def collect(*args: Any, **kwargs: Any) -> dict:
        captured.extend(args[4](BoostClient() if specialized else Client(), NOW))
        return {"status": "success"}

    monkeypatch.setattr(ym, "_collect", collect)
    monkeypatch.setattr(ym, "get_ch_client", lambda: ch)
    monkeypatch.setattr(ym, "YM_BUSINESS_ID", "111")
    monkeypatch.setattr(ym, "YM_CAMPAIGN_ID", "222")
    monkeypatch.setattr(ym, "YM_ACCOUNT_ID", "222")
    ym._collect_report(
        "ym_ads_backfill_days",
        "shows-boost",
        61,
        "raw_ym_ads",
        [],
        lambda x: x,
        date_from=WINDOWS[0][0],
        date_to=WINDOWS[-1][1],
    )
    assert requested == WINDOWS
    assert len(captured) == 2
    deleted = [
        call.kwargs["parameters"]["d1"].isoformat()
        for call in ch.command.call_args_list
        if "DELETE" in call.args[0]
    ]
    assert deleted == [WINDOWS[0][0], WINDOWS[2][0]]


@pytest.mark.parametrize("report", ["ads", "finance", "services", "bonuses"])
@pytest.mark.parametrize("history", [True, False])
def test_no_data_operator_message(
    monkeypatch: pytest.MonkeyPatch, report: str, history: bool
) -> None:
    ch = Mock()
    ch.query.return_value.result_rows = [(1,)] if history else []
    client = Mock(report_no_data=False)

    def empty_boost(body: dict) -> dict:
        client.report_no_data = True
        return {"campaigns": [], "offers": []}

    def empty_dispatch(api: Any, redis: Any, kind: str, body: dict, *args: Any, **kw: Any) -> Any:
        assert api is client
        api.report_no_data = True
        if report == "bonuses":
            assert kw["sheet_name"] == "netting_bonuses"
        return {} if kind == "united-marketplace-services" else []

    client.generate_and_fetch_shows_boost_report.side_effect = empty_boost
    monkeypatch.setattr(ym, "_client", lambda: client)
    monkeypatch.setattr(ym, "get_ch_client", lambda: ch)
    monkeypatch.setattr(ym, "get_redis_client", _PersistentRedis)
    monkeypatch.setattr(ym, "lock_scope", _noop_lock)
    monkeypatch.setattr(ym, "YM_BUSINESS_ID", "111")
    monkeypatch.setattr(ym, "YM_CAMPAIGN_ID", "222")
    monkeypatch.setattr(ym, "YM_ACCOUNT_ID", "222")
    monkeypatch.setattr(ym, "_enrich_product_ids", lambda c, rows, **kw: rows)
    monkeypatch.setattr(ym, "_load_ym_partner_directory", lambda *a, **kw: ({}, {"222"}, False))
    monkeypatch.setattr(ym, "_account_has_orders_or_sales", lambda *a, **kw: False)
    monkeypatch.setattr(ym, "insert_rows", Mock(return_value=0))
    monkeypatch.setattr(ym.ym_dispatch, "fetch_report", empty_dispatch)
    monkeypatch.setattr(ym.ym_dispatch, "commit_download", Mock())
    for name in (
        "ensure_ym_account_registered",
        "log_task_run",
        "observe_empty_payload",
        "reset_rate_limit_budget",
        "trigger_post_backfill_rebuild",
    ):
        monkeypatch.setattr(ym, name, Mock())

    dates = {"date_from": WINDOWS[0][0], "date_to": WINDOWS[0][1]}
    if report == "ads":
        result = ym.ym_ads_backfill_days(**dates)
    elif report == "finance":
        result = ym._collect_report(
            "ym_finance_backfill_days",
            "united-netting",
            30,
            "raw_ym_finance",
            ym.FINANCE_COLUMNS,
            ym.parse_united_netting,
            **dates,
        )
    elif report == "services":
        result = ym.ym_marketplace_services_collect(**dates)
    else:
        result = ym.ym_netting_bonuses_month(year=2026, month=10)
    assert client.report_no_data
    assert result["status"] == "success"
    assert not any("DELETE" in call.args[0] for call in ch.command.call_args_list)
    assert not any(call.args[3] for call in ym.insert_rows.call_args_list)
    if report != "ads":
        ym.ym_dispatch.commit_download.assert_called_once()
    prefix = "Предупреждение:" if history else "Нет данных:"
    assert ym.log_task_run.call_args.args[6].startswith(prefix)
