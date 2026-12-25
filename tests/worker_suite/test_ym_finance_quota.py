"""Exercise the real Redis Lua scripts without connecting to the installed Redis."""

import multiprocessing
import shutil
import subprocess
import time
from unittest.mock import Mock

import pytest
import redis
from app.tasks import ym_collect as ym
from app.utils import marketplace_credentials as mc
from app.utils import ym_dispatch as jobs

from collectors.ym.errors import YmRateLimitError
from common import ym_quota as q
from common.marketplace_credentials import legacy_connections
from common.ym_finance_run import finance_run


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    if not shutil.which("redis-server"):
        pytest.skip("redis-server is required for interprocess tests")
    sock = str(tmp_path / "r.sock")
    monkeypatch.setenv("YM_QUOTA_BUSINESSES", "500,501")
    monkeypatch.setenv("YM_QUOTA_DB", str(tmp_path / "q.sqlite3"))
    monkeypatch.setenv("YM_TARIFF_TIER", "base")
    monkeypatch.setattr(mc, "organization_id", lambda provider: "default")
    proc = subprocess.Popen(
        [
            "redis-server",
            "--port",
            "0",
            "--unixsocket",
            sock,
            "--dir",
            str(tmp_path),
            "--save",
            "",
            "--appendonly",
            "no",
        ],
        stdout=subprocess.DEVNULL,
    )
    r = redis.Redis(unix_socket_path=sock)
    try:
        for _ in range(100):
            try:
                if r.ping():
                    break
            except redis.ConnectionError:
                time.sleep(0.02)
        assert r.ping()
        yield r, sock
    finally:
        r.close()
        proc.terminate()
        proc.wait(timeout=5)


def compete(sock, ticket, output):
    with redis.Redis(unix_socket_path=sock) as r:
        _, value = jobs.reserve(r, q.NET, "default:500", ticket)
        output.put(value is None)


def test_two_workers_and_independent_methods(isolated, monkeypatch):
    r, sock = isolated
    ctx = multiprocessing.get_context("spawn")
    output = ctx.Queue()
    ps = [ctx.Process(target=compete, args=(sock, str(i), output)) for i in range(3)]
    for p in ps:
        p.start()
    for p in ps:
        p.join(15)
        assert p.exitcode == 0
    assert sum(output.get(timeout=1) for _ in ps) == 1
    view = q.read_quota(r, "500", q.NET)
    assert view["queue_size"] == 2 and view["reason"] == "quota_wait"
    assert jobs.reserve(r, q.SERVICES, "default:500", "services")[1] is None
    monkeypatch.setenv("YM_TARIFF_TIER", "medium")
    assert jobs.reserve(r, q.NET, "default:501", "other")[1] is None
    assert q.read_quota(r, "501", q.NET)["interval_seconds"] == 60
    assert q.read_quota(r, "500", q.NET, "other")["queue_size"] == 0


@pytest.mark.parametrize("delay", [75, 180])
def test_server_cooldown_survives_redis_loss(isolated, delay):
    r, _ = isolated
    client = Mock()
    client.start_report.side_effect = YmRateLimitError("420", retry_after_seconds=delay)
    for _ in range(3):
        with pytest.raises(jobs.DeferredError) as err:
            jobs.fetch_report(client, r, q.NET, {"businessId": 500}, ["a"])
        assert err.value.attempts == 1
        assert err.value.retry_after_seconds >= max(120, delay) - 1
        assert q.read_quota(r, 500, q.NET)["reason"] == "rate_limited"
        r.delete("quota:ym:united-netting:scope:default:500")
    client.start_report.assert_called_once()


def test_no_lua_no_post_and_resume_poll(isolated):
    r, _ = isolated
    client = Mock()
    client.start_report.return_value = "saved-id"
    client.poll_and_fetch_report.side_effect = [TimeoutError(), []]
    args = (q.NET, {"businessId": 500}, ["a"])
    with pytest.raises(jobs.DeferredError, match="quota_unavailable"):
        jobs.fetch_report(client, None, *args)
    client.start_report.assert_not_called()
    with pytest.raises(jobs.DeferredError, match="report_pending"):
        jobs.fetch_report(client, r, *args)
    assert jobs.fetch_report(client, r, *args) == []
    client.start_report.assert_called_once()
    assert [c.args for c in client.poll_and_fetch_report.call_args_list] == [("saved-id",)] * 2


def test_history_and_months_complete_once(isolated, monkeypatch):
    from contextlib import nullcontext

    r, _ = isolated
    client = Mock()
    posts = []

    def start(kind, body, **kw):
        posts.append((kind, body))
        return "ok"

    client.start_report.side_effect = start
    client.poll_and_fetch_report.return_value = []
    client.poll_multisheet_report.return_value = {}
    client.offer_mappings.return_value = []
    client.campaigns.return_value = [{"id": 123, "placementType": "FBS"}]
    monkeypatch.setattr(
        mc,
        "snapshot",
        lambda: legacy_connections(
            dict(YM_BUSINESS_ID="500", YM_ACCOUNT_ID="123", YM_CAMPAIGN_ID="123", YM_API_KEY="test")
        ),
    )
    monkeypatch.setattr(ym, "_client", lambda: client)
    monkeypatch.setattr(ym, "get_redis_client", lambda: r)
    ch = Mock()
    ch.query.return_value.result_rows = []
    ch.query.return_value.named_results.return_value = []
    monkeypatch.setattr(ym, "get_ch_client", lambda: ch)
    monkeypatch.setattr(ym, "lock_scope", lambda *a, **kw: nullcontext(Mock()))
    for attr in (
        "log_task_run",
        "set_watermark",
        "trigger_post_backfill_rebuild",
        "observe_empty_payload",
        "insert_rows",
    ):
        monkeypatch.setattr(ym, attr, Mock(return_value=0))
    monkeypatch.setattr(jobs, "_publish", lambda *a: True)
    result = ym.ym_finance_backfill_days(days=32, date_from="2025-10-25", date_to="2025-11-25")
    assert result["status"] == "partial"
    assert [p[0] for p in posts] == [q.NET, q.SERVICES]
    for _ in range(3):
        with q.transaction() as db:
            db.execute("UPDATE limits SET until=0")
            db.execute("UPDATE outbox SET due=0")
            job = db.execute("SELECT id FROM outbox ORDER BY rowid LIMIT 1").fetchone()[0]
        r.delete("quota:ym:united-netting:scope:default:500")
        jobs.resume(job)
        assert jobs.resume(job) is None
    assert finance_run(result["parent_id"])["status"] == "success"
    assert len(posts) == 5
    assert posts[2][1]["dateFrom"] == "2025-11-24"
    assert sorted(p[1]["monthOfYear"]["month"] for p in posts[3:]) == [10, 11]


def test_broker_failure_and_duplicate_delivery(isolated, monkeypatch):
    sent = []
    monkeypatch.setattr(
        mc,
        "snapshot",
        lambda: legacy_connections(
            dict(YM_BUSINESS_ID="500", YM_ACCOUNT_ID="123", YM_CAMPAIGN_ID="123", YM_API_KEY="test")
        ),
    )
    monkeypatch.setenv("YM_BUSINESS_ID", "500")
    monkeypatch.setattr(jobs, "_publish", lambda *args: False)
    name = "tasks.ym_collect.ym_netting_bonuses_month"
    kwargs = dict(year=2025, month=10, parent_id="parent")
    assert not jobs.defer(name, kwargs, 30)
    with q.transaction() as db:
        db.execute("UPDATE outbox SET due=0,lease=0")
    monkeypatch.setattr(jobs, "_publish", lambda job, due: sent.append(job) or True)
    jobs.recover()
    jobs.recover()
    assert len(sent) == 1
    work = Mock(return_value={"status": "success"})
    monkeypatch.setattr(ym, "ym_netting_bonuses_month", work)
    jobs.resume(sent[0])
    jobs.resume(sent[0])
    work.assert_called_once_with(**kwargs)


def test_fifo_prevents_newer_jobs_from_jumping_ahead(isolated):
    r, _ = isolated
    scope = "default:500"
    assert jobs.reserve(r, q.NET, scope, "first")[1] is None
    assert jobs.reserve(r, q.NET, scope, "older")[1].reason == "quota_wait"
    with q.transaction() as db:
        db.execute("UPDATE limits SET until=0")
    r.delete("quota:ym:united-netting:scope:default:500")
    assert jobs.reserve(r, q.NET, scope, "newer")[1].reason == "quota_wait"
    assert jobs.reserve(r, q.NET, scope, "older")[1] is None


def test_stopped_month_can_only_be_rearmed_once_for_its_business(isolated, monkeypatch):
    from common import ym_finance_run as runs

    monkeypatch.setenv("YM_BUSINESS_ID", "500")
    sent = Mock(return_value=True)
    monkeypatch.setattr(jobs, "_publish", sent)
    params = dict(parent_id="p", year=2025, month=11)
    runs.claim("p", "bonuses:2025-11", {}, "2025-11-01", "2025-11-30")
    jobs.defer("tasks.ym_collect.ym_netting_bonuses_month", params, 0, exhausted=True)
    runs.finish("p", "bonuses:2025-11", dict(status="rate_limited", retry_scheduled=False))
    jobs.recover()
    sent.assert_not_called()
    with q.transaction() as db:
        job = db.execute("SELECT id FROM outbox").fetchone()[0]
    with pytest.raises(ValueError):
        jobs.retry_stopped(job, "501", "default")
    assert jobs.retry_stopped(job, "500", "default")
    with pytest.raises(ValueError):
        jobs.retry_stopped(job, "500", "default")
    sent.assert_called_once()


def test_recover_skips_disabled_business_and_resume_stops_mismatch(isolated, monkeypatch):
    monkeypatch.setenv("YM_BUSINESS_ID", "500")
    sent = Mock(return_value=True)
    monkeypatch.setattr(jobs, "_publish", sent)
    jobs.defer("tasks.ym_collect.ym_finance_recent", {"days": 3}, 0)
    with q.transaction() as db:
        job = db.execute("SELECT id FROM outbox").fetchone()[0]
        db.execute("UPDATE outbox SET due=0, lease=0 WHERE id=?", (job,))

    # Rollback: business disabled -> recover must not churn Celery tasks.
    sent.reset_mock()
    monkeypatch.setenv("YM_QUOTA_BUSINESSES", "")
    jobs.recover()
    sent.assert_not_called()

    # Re-enabled with whitespace around IDs, but credentials switched to another business.
    monkeypatch.setenv("YM_QUOTA_BUSINESSES", " 499 , 500 ")
    assert q.enabled("500") is True
    monkeypatch.setenv("YM_BUSINESS_ID", "999")
    assert jobs.resume(job) is None
    with q.transaction() as db:
        failures = db.execute("SELECT failures FROM outbox WHERE id=?", (job,)).fetchone()[0]
    assert failures >= 7


def test_relative_db_path_and_wal_mode(isolated, monkeypatch, tmp_path):
    r, _ = isolated
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("YM_QUOTA_DB", "rel/ym.sqlite3")
    monkeypatch.setenv("YM_QUOTA_BUSINESSES", "500")
    with q.transaction() as db:
        mode = db.execute("PRAGMA journal_mode").fetchone()[0]
    assert str(mode).lower() == "wal"
    data = q.read_quota(r, "500", q.NET, "default")
    assert data is not None
    assert data["queue_size"] == 0
