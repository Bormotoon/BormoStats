import json
from unittest.mock import Mock

from app.services import ozon_sync_status
from app.services.sync_service import SyncService


def _service(*events):
    ch = Mock()

    def query(sql, **kwargs):
        if "FROM sys_task_runs" in sql:
            assert "LIMIT 300" not in sql
            return Mock(result_rows=events)
        if sql.startswith("SELECT marketplace, account_id FROM dim_account"):
            assert kwargs["parameters"]["oid"] == "org"
            return Mock(result_rows=[("ozon", "local")])
        return Mock(result_rows=[])

    ch.query.side_effect = query
    return SyncService(ch, Mock(), "org")


def _event(name, rid, status, time, **meta):
    ts = "2026-12-25 " + time
    return ("tasks.ozon_collect.ozon_" + name, rid, status, ts, ts, 10, "secret", json.dumps(meta))


def test_ozon_chronology_scope_and_progress(monkeypatch):
    service = _service(
        _event(
            "postings_incremental",
            "foreign",
            "success",
            "12:05",
            account_id="local",
            organization_id="foreign",
        ),
        _event("postings_incremental", "unscoped", "success", "12:03"),
        _event("postings_incremental", "other", "success", "12:01", account_id="other"),
        _event("postings_incremental", "new", "failed", "12:00", account_id="local"),
        _event("postings_incremental", "old", "success", "11:50", account_id="local"),
        _event("postings_backfill_days", "older", "success", "11:40", account_id="local"),
    )
    jobs = {
        "stocks": {
            "status": "waiting_quota",
            "completed_units": 15,
            "total_units": 28,
            "next_attempt_at": "2026-12-25T09:05:00Z",
            "job_id": "test",
            "secret": "secret",
        },
        "ads_sku": {"status": "partial"},
        "ads": {"status": "success"},
    }
    monkeypatch.setattr(ozon_sync_status, "read_jobs", lambda *_: {"local": jobs})
    result = service.status("ozon", "local")
    ds = {x["dataset"]: x for x in result["datasets"]}
    assert "secret" not in str(result)
    assert ds["orders"]["run_id"] == "new"
    assert ds["orders"]["last_success_at"] == "2026-12-25 11:50"
    assert ds["stocks"]["status_label"] == "Ожидание лимита Ozon"
    assert ds["stocks"]["completed_units"] == 15
    assert not ds["ads_sku"]["status_only"] and ds["ads_sku"]["status"] == "partial"
    assert ds["ads"]["status"] == "completed"
    assert result["overall_status"] == "partial"


def test_unowned_account_has_no_local_job_access():
    assert ozon_sync_status.read_jobs("org", ["local"], "foreign") == {}


def test_manual_priority(monkeypatch):
    producer = Mock()
    monkeypatch.setattr("app.services.sync_service.get_producer", lambda _: producer)
    _service().run_sync(marketplace="ozon", account_id="local", datasets=["orders"])
    assert producer.send_task.call_args_list[0].kwargs["headers"]["ozon_priority"] == "manual"


def test_fallback_outage_and_partial_coverage():
    for key, reason, label in [
        ("stocks", "fallback", "Разбивка по складам уточняется"),
        ("ads_sku", "sku_gap", "Данные загружены частично"),
        ("orders", "worker_unavailable", "Обработчик Ozon недоступен"),
    ]:
        ds = dict(dataset=key, status="completed", reason="secret")
        ozon_sync_status.enrich(ds, {key: dict(status="partial", reason_code=reason)})
        assert ds["status_label"] == label
        assert "secret" not in str(ds)
        if key == "ads_sku":
            assert "расходов" in ds["reason_label"]


def test_jobs_do_not_override_newer_ch_attempt():
    ds = dict(dataset="stocks", status="completed", started_at="2026-12-25 12:00")
    ozon_sync_status.enrich(
        ds, {"stocks": dict(status="failed", updated_at="2026-12-25T08:59:59Z")}
    )
    assert ds["status"] == "completed"


def test_unscoped_ozon_history_stays_hidden_and_incomplete(monkeypatch):
    monkeypatch.setattr(ozon_sync_status, "read_jobs", lambda *_: {})
    response = _service(_event("stocks_snapshot", "unscoped", "success", "12:02")).status("ozon")
    stocks = next(d for d in response["datasets"] if d["dataset"] == "stocks")
    assert stocks["run_id"] is None
    assert stocks["status"] == "not_run"
    assert stocks["label"] in response["incomplete_datasets"]


def test_stock_quota_display(monkeypatch):
    from app.services.ozon_sync_status import enrich

    monkeypatch.setenv("OZON_STOCKS_INTERVAL_SECONDS", "60")
    ds = {"dataset": "stocks", "status": "running"}
    enrich(
        ds, {"stocks": {"status": "waiting_quota", "next_attempt_at": "2026-12-25T19:00:00+00:00"}}
    )
    assert ds["ozon_quota"] == {
        "interval_seconds": 60,
        "next_attempt_at": "2026-12-25T19:00:00+00:00",
    }


def test_manual_all_includes_sku(monkeypatch):
    producer = Mock()
    monkeypatch.setattr("app.services.sync_service.get_producer", lambda _: producer)
    _service().run_sync(marketplace="ozon", account_id="local", datasets=[])
    calls = producer.send_task.call_args_list
    sku = next(c for c in calls if c.args[0].endswith("ozon_sku_ad_reports_daily"))
    assert sku.kwargs["headers"]["ozon_priority"] == "manual"
    assert sku.kwargs["kwargs"]["days"] > 0


def test_legacy_sku_error_is_visible_without_raw_exception():
    ds = {
        "dataset": "ads_sku",
        "status": "failed",
        "error_message": "Performance report missing campaign 30681826",
    }
    ozon_sync_status.enrich(ds, {})
    assert ds["reason_label"] == "Performance report missing campaign 30681826"
    assert ds["error_message"] == ""
