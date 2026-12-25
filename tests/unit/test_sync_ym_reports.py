from unittest.mock import Mock

from app.services.sync_service import SyncService


def test_ym_quota_and_manual_failure(monkeypatch):
    monkeypatch.setenv("YM_QUOTA_BUSINESSES", "321")
    redis, celery, connection = Mock(), Mock(), Mock()
    service = SyncService(Mock(), Mock(), "org", redis)
    monkeypatch.setattr("app.services.sync_service.get_producer", lambda settings: celery)
    monkeypatch.setattr(
        "app.services.marketplace_credentials.connections", lambda ch, cfg: {"ym": connection}
    )
    read = Mock(return_value={"reason": "quota_wait", "next_allowed_at": "2026-12-24T11:00:00Z"})
    monkeypatch.setattr("common.ym_quota.read_quota", read)
    connection.account_ids = ("123",)
    connection.value.return_value = "321"
    connection.permits.return_value = False

    def run():
        return service.run_sync(marketplace="ym", datasets=["finance"], account_id="123")["runs"][0]

    assert run()["status"] == "failed"
    connection.permits.assert_called_once_with("123", "org")
    celery.send_task.assert_not_called()
    connection.permits.return_value = True
    redis.set.return_value = True
    celery.send_task.side_effect = RuntimeError("secret")
    failed = run()
    assert failed["status"] == "failed" and "secret" not in failed["message"]
    redis.eval.assert_called_once()
    read.assert_not_called()
    celery.send_task.side_effect = None
    queued = run()
    assert queued["status"] == "queued" and queued["next_retry_at"] == "2026-12-24T11:00:00Z"
    read.assert_called_once_with(redis, "321", "united-netting", organization_id="org")
    redis.set.return_value = False
    redis.get.return_value = b"sending:in-progress"
    assert run()["status"] == "failed"
    redis.get.return_value = queued["run_id"]
    assert run()["deduplicated"]
    assert celery.send_task.call_count == 2


def test_ym_finance_total_and_services(monkeypatch):
    service = SyncService(Mock(), Mock(), "org", Mock())
    entry = {"run_id": "id", "status": "completed", "meta": {}, "message": ""}
    run = {
        "status": "partial",
        "organization_id": "other",
        "account_id": "123",
        "next_retry_at": "2026-12-24T11:00:00Z",
        "parts": {
            "main": {"status": "success"},
            "services": {"status": "success", "rows": 9},
            "bonuses:2026-11": {"status": "rate_limited", "reason": "quota_wait"},
        },
    }
    monkeypatch.setattr("common.ym_finance_run.finance_run_for_main", lambda rid: run)
    service._finance_status(entry, "123")
    assert entry["status"] == "completed" and not entry["meta"]
    run["organization_id"] = "org"
    service._finance_status(entry, "123")
    assert entry["status"] == "partial" and "2026-11" in entry["message"]
    assert entry["meta"]["next_retry_at"] == run["next_retry_at"]
    service._finance_status(entry, "123", services=True)
    assert entry["status"] == "completed" and entry["rows_ingested"] == 9
    assert entry["meta"]["next_retry_at"] is None
