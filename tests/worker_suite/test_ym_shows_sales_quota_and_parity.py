"""Regression tests for YM shows-sales quota coordination, resume, and 3-platform retry parity."""

from __future__ import annotations

import contextlib
import itertools
import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from app.tasks import ozon_collect, wb_collect, ym_collect
from app.utils import marketplace_credentials as mc
from app.utils.report_quota import (
    ReportQuotaCoordinator,
    resolve_ym_shows_sales_interval_seconds,
    split_inclusive_windows,
)
from app.utils.sync_control import handle_collector_rate_limit

from collectors.ym.errors import YmRateLimitError
from common.marketplace_credentials import Connection

FIXTURE_DIR = (
    Path(__file__).resolve().parents[2] / "docs" / "collaborators" / "231226" / "BormoStats-YM"
)


class _PersistentRedis:
    """In-memory Redis stub that persists across simulated worker restarts."""

    def __init__(self) -> None:
        self.data: dict[str, str] = {}

    def get(self, key: str) -> str | None:
        return self.data.get(key)

    def set(self, key: str, val: Any, nx: bool = False, ex: int | None = None) -> bool:
        if nx and key in self.data:
            return False
        self.data[key] = str(val)
        return True

    def incr(self, key: str) -> int:
        val = int(self.data.get(key) or "0") + 1
        self.data[key] = str(val)
        return val

    def expire(self, key: str, ttl: int) -> bool:
        return key in self.data

    def delete(self, key: str) -> int:
        return 1 if self.data.pop(key, None) is not None else 0


@contextlib.contextmanager
def _noop_lock(*_a: Any, **_kw: Any) -> Any:
    yield type("Lock", (), {"ensure_held": staticmethod(lambda: None)})()


def _single_shop_conn() -> dict[str, Connection]:
    return {
        "wb": Connection("wb", "default", "default", "env", {}),
        "ozon": Connection("ozon", "default", "default", "env", {}),
        "ym": Connection(
            "ym",
            "10001",
            "default",
            "managed",
            {
                "YM_API_KEY": "SUPER_SECRET_YM_TOKEN_999",
                "YM_BUSINESS_ID": "30001",
                "YM_CAMPAIGN_ID": "10001",
                "YM_API_KEY_PRICING": "",
                "YM_API_KEY_REVIEWS": "",
            },
            revision=1,
            campaign_accounts={"10001": "10001"},
        ),
    }


def test_split_inclusive_windows_1_30_31_61_days() -> None:
    """Verify inclusive, gap-free, overlap-free window splitting for 1, 30, 31, and 61 days."""
    assert split_inclusive_windows(date(2026, 12, 23), date(2026, 12, 23)) == [
        (date(2026, 12, 23), date(2026, 12, 23))
    ]
    assert split_inclusive_windows(date(2026, 11, 23), date(2026, 12, 22)) == [
        (date(2026, 11, 23), date(2026, 12, 22))
    ]
    w31 = split_inclusive_windows(date(2026, 11, 23), date(2026, 12, 23))
    assert w31 == [
        (date(2026, 11, 23), date(2026, 12, 22)),
        (date(2026, 12, 23), date(2026, 12, 23)),
    ]
    w61 = split_inclusive_windows(date(2026, 10, 24), date(2026, 12, 23))
    assert len(w61) == 3
    assert w61[0] == (date(2026, 10, 24), date(2026, 11, 22))
    assert w61[1] == (date(2026, 11, 23), date(2026, 12, 22))
    assert w61[2] == (date(2026, 12, 23), date(2026, 12, 23))
    for prev, nxt in itertools.pairwise(w61):
        assert prev[1] + timedelta(days=1) == nxt[0]


def test_quota_intervals_600_and_360_server_retry_after_and_no_token_in_keys() -> None:
    """Verify 600s default, 360s Medium, server Retry-After > 600s, and zero token leakage."""
    assert resolve_ym_shows_sales_interval_seconds("") == 600
    assert resolve_ym_shows_sales_interval_seconds("unknown") == 600
    assert resolve_ym_shows_sales_interval_seconds("medium") == 360
    assert resolve_ym_shows_sales_interval_seconds("Медиум") == 360

    redis = _PersistentRedis()
    clock = [datetime(2026, 12, 23, 15, 0, 0, tzinfo=UTC)]
    coord = ReportQuotaCoordinator(
        redis,
        marketplace="ym",
        report_type="shows-sales",
        scope_id="30001",
        now_fn=lambda: clock[0],
    )
    ok1, wait1, _ = coord.try_reserve(600)
    assert ok1 is True and wait1 == 0
    # Second worker at t=100s cannot send early POST
    clock[0] += timedelta(seconds=100)
    ok2, wait2, _ = coord.try_reserve(600)
    assert ok2 is False and wait2 == 500
    # Server returns Retry-After: 900 (> 600)
    wait_srv, next_srv = coord.record_rate_limit(interval_seconds=600, retry_after_seconds=900)
    assert wait_srv == 900
    assert next_srv == clock[0] + timedelta(seconds=900)
    # Key never contains any token
    assert all("SECRET" not in k for k in redis.data)


def test_funnel_json_synthetic_420_restart_and_resume_last_day_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Replay docs/collaborators/231226/BormoStats-YM/funnel.json with controllable clock."""
    fixture_path = FIXTURE_DIR / "funnel.json"
    if not fixture_path.exists():
        pytest.skip("Local collaborator fixture not present: funnel.json")
    fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
    synth = fixture["synthetic"]
    t0 = datetime(2026, 12, 23, 12, 0, 0, tzinfo=UTC)
    clock = [t0]
    redis = _PersistentRedis()
    post_log: list[tuple[int, str, str]] = []
    retries: list[dict[str, Any]] = []
    inserted_rows: list[dict[str, Any]] = []
    task_logs: list[dict[str, Any]] = []
    sleeps: list[float] = []

    class SimClient:
        def start_report(self, report_type: str, body: dict[str, Any], **_kw: Any) -> str:
            assert report_type == "shows-sales"
            t_rel = int((clock[0] - t0).total_seconds())
            post_log.append((t_rel, body["dateFrom"], body["dateTo"]))
            if body["dateFrom"] == "2026-11-23" and body["dateTo"] == "2026-12-22":
                return "rep-win1"
            if body["dateFrom"] == "2026-12-23" and t_rel < 1500:
                raise YmRateLimitError(
                    "420", retry_after_seconds=900, endpoint="/v2/reports/shows-sales/generate"
                )
            return "rep-win2"

        def poll_and_fetch_report(self, report_id: str, **_kw: Any) -> list[dict[str, Any]]:
            if report_id == "rep-win1":
                return [
                    {
                        "DATE": "2026-12-01",
                        "SHOP_SKU": f"SKU-{i}",
                        "SHOWS": 10,
                        "CLICKS": 2,
                        "TO_CART": 1,
                        "ORDERS": 1,
                        "REVENUE": 100.0,
                    }
                    for i in range(10)
                ]
            if report_id == "rep-win2":
                return [
                    {
                        "DATE": "2026-12-23",
                        "SHOP_SKU": f"SKU-LAST-{i}",
                        "SHOWS": 5,
                        "CLICKS": 1,
                        "TO_CART": 1,
                        "ORDERS": 1,
                        "REVENUE": 50.0,
                    }
                    for i in range(3)
                ]
            return []

        def close(self) -> None:
            pass

    monkeypatch.setattr(mc, "snapshot", _single_shop_conn)
    monkeypatch.setattr(ym_collect, "_client", lambda: SimClient())
    monkeypatch.setattr(ym_collect, "get_ch_client", lambda: object())
    monkeypatch.setattr(ym_collect, "get_redis_client", lambda: redis)
    monkeypatch.setattr(ym_collect, "lock_scope", _noop_lock)
    monkeypatch.setattr(ym_collect, "ensure_ym_account_registered", lambda *_a, **_k: None)
    monkeypatch.setattr(ym_collect, "_enrich_product_ids", lambda _c, r, **_k: r)
    monkeypatch.setattr(ym_collect, "_utc_now", lambda: clock[0])
    monkeypatch.setattr(ym_collect, "sleep_seconds", lambda s: sleeps.append(float(s)))
    monkeypatch.setattr(
        ym_collect,
        "insert_rows",
        lambda _ch, _tbl, _cols, rows: inserted_rows.extend(rows) or len(rows),
    )
    monkeypatch.setattr(
        ym_collect,
        "log_task_run",
        lambda _ch, _task, _rid, _st, status, rows, msg, meta=None: task_logs.append(
            {"status": status, "rows": rows, "msg": msg, "meta": meta or {}}
        ),
    )
    monkeypatch.setattr(
        ym_collect.celery_app,
        "send_task",
        lambda name, kwargs=None, countdown=None: retries.append(
            {"name": name, "kwargs": dict(kwargs or {}), "countdown": countdown}
        ),
    )
    monkeypatch.setattr(ym_collect, "trigger_post_backfill_rebuild", lambda *_a, **_k: None)

    # t=0: Start 31-day backfill (2026-11-23..2026-12-23)
    res1 = ym_collect.ym_funnel_backfill_days(
        days=31, date_from="2026-11-23", date_to="2026-12-23", account_id="10001"
    )
    assert res1["status"] == "partial"
    assert res1["reason"] == "quota_wait"
    assert res1["completed_windows"] == [["2026-11-23", "2026-12-22"]]
    assert res1["remaining_windows"] == [["2026-12-23", "2026-12-23"]]
    assert res1["retry_after_seconds"] == synth["interval_seconds"]
    assert res1["next_retry_at"].endswith("+00:00")
    assert len(retries) == 1
    assert not sleeps
    # Simulate duplicate beat/manual trigger at t=300s: NO early POST and NO second retry!
    clock[0] = t0 + timedelta(seconds=300)
    res_early = ym_collect.ym_funnel_backfill_days(
        days=31, date_from="2026-11-23", date_to="2026-12-23", account_id="10001"
    )
    assert res_early["status"] == "partial"
    assert res_early["reason"] == "quota_wait"
    assert len(post_log) == 1  # still only 1 POST!
    assert len(retries) == 1  # dedup lock prevented duplicate retry!

    # Clear retry dedup key as if countdown expired at t=600s
    clock[0] = t0 + timedelta(seconds=600)
    for k in [k for k in redis.data if k.startswith("ratelimit:")]:
        redis.delete(k)
    res2 = ym_collect.ym_funnel_backfill_days(**retries[-1]["kwargs"])
    assert res2["status"] == "partial"
    assert res2["reason"] == "rate_limited_420"
    assert res2["retry_after_seconds"] == 900
    assert len(post_log) == 2
    assert post_log[1] == (600, "2026-12-23", "2026-12-23")  # ONLY last day!
    assert len(retries) == 2

    # t=650: worker restarts (new process shares only persistent Redis!), day even rolls over!
    clock[0] = t0 + timedelta(seconds=1500)
    for k in [k for k in redis.data if k.startswith("ratelimit:")]:
        redis.delete(k)
    res3 = ym_collect.ym_funnel_backfill_days(**retries[-1]["kwargs"])
    assert res3["status"] == "success"
    assert res3["completed_from"] == "2026-11-23"
    assert res3["completed_to"] == "2026-12-23"
    assert res3["remaining_windows"] == []
    assert post_log[2] == (1500, "2026-12-23", "2026-12-23")
    # Window 1 was NEVER re-requested; total rows = 10 + 3 = 13
    assert len(inserted_rows) == 13
    assert all("SUPER_SECRET_YM_TOKEN_999" not in k for k in redis.data)


def test_shows_sales_restart_before_download_resumes_report_id_and_budget_stops(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify reportId resume after crash before download, valid empty day, and 420 budget stop."""
    t0 = datetime(2026, 12, 23, 12, 0, 0, tzinfo=UTC)
    clock = [t0]
    redis = _PersistentRedis()
    start_calls: list[dict[str, Any]] = []
    poll_calls: list[str] = []
    crash_first_poll = [True]

    class RestartClient:
        def start_report(self, report_type: str, body: dict[str, Any], **_kw: Any) -> str:
            start_calls.append(dict(body))
            return "rep-saved-123"

        def poll_and_fetch_report(self, report_id: str, **_kw: Any) -> list[dict[str, Any]]:
            poll_calls.append(report_id)
            if crash_first_poll[0]:
                crash_first_poll[0] = False
                raise ConnectionError("worker killed before download")
            return []  # Valid empty day (HTTP 200, 0 rows)

        def close(self) -> None:
            pass

    monkeypatch.setattr(mc, "snapshot", _single_shop_conn)
    monkeypatch.setattr(ym_collect, "_client", lambda: RestartClient())
    monkeypatch.setattr(ym_collect, "get_ch_client", lambda: object())
    monkeypatch.setattr(ym_collect, "get_redis_client", lambda: redis)
    monkeypatch.setattr(ym_collect, "lock_scope", _noop_lock)
    monkeypatch.setattr(ym_collect, "ensure_ym_account_registered", lambda *_a, **_k: None)
    monkeypatch.setattr(ym_collect, "_enrich_product_ids", lambda _c, r, **_k: r)
    monkeypatch.setattr(ym_collect, "_utc_now", lambda: clock[0])
    monkeypatch.setattr(ym_collect, "log_task_run", lambda *_a, **_k: None)
    monkeypatch.setattr(ym_collect, "observe_empty_payload", lambda *_a, **_k: None)
    monkeypatch.setattr(ym_collect, "trigger_post_backfill_rebuild", lambda *_a, **_k: None)

    with pytest.raises(ConnectionError):
        ym_collect.ym_funnel_backfill_days(
            days=1, date_from="2026-12-23", date_to="2026-12-23", account_id="10001"
        )
    assert len(start_calls) == 1
    # Restart worker immediately (even within 600s!): resumes saved reportId without POST!
    res = ym_collect.ym_funnel_backfill_days(
        days=1, date_from="2026-12-23", date_to="2026-12-23", account_id="10001"
    )
    assert res["status"] == "success"
    assert len(start_calls) == 1  # NO second POST!
    assert poll_calls == ["rep-saved-123", "rep-saved-123"]
    assert res["empty_windows"] == [["2026-12-23", "2026-12-23"]]

    # Now test persistent 420 budget exhaustion
    redis_b = _PersistentRedis()
    scheduled: list[dict[str, Any]] = []

    class Always420Client:
        def start_report(self, *_a: Any, **_kw: Any) -> str:
            raise YmRateLimitError("420", retry_after_seconds=600)

        def poll_and_fetch_report(self, *_a: Any, **_kw: Any) -> list[dict[str, Any]]:
            return []

        def close(self) -> None:
            pass

    monkeypatch.setattr(ym_collect, "_client", lambda: Always420Client())
    monkeypatch.setattr(ym_collect, "get_redis_client", lambda: redis_b)
    monkeypatch.setattr(
        ym_collect.celery_app,
        "send_task",
        lambda name, kwargs=None, countdown=None: scheduled.append(dict(kwargs or {})),
    )

    last_res: dict[str, Any] = {}
    job_id: str | None = None
    for step in range(4):
        clock[0] = t0 + timedelta(seconds=step * 601)
        for k in [k for k in redis_b.data if k.startswith("ratelimit:")]:
            redis_b.delete(k)
        cur_job_id = job_id
        last_res = mc.marketplace_task("ym")(
            lambda jid=cur_job_id: ym_collect._collect_shows_sales_report(
                "ym_funnel_backfill_days",
                1,
                "raw_ym_funnel",
                ym_collect.FUNNEL_COLUMNS,
                ym_collect.parse_shows_sales,
                date_from="2026-12-23",
                date_to="2026-12-23",
                account_id="10001",
                job_id=jid,
                max_retry_attempts=2,
            )
        )()
        job_id = last_res.get("job_id")
        if last_res.get("reason") == "rate_limit_budget_exhausted":
            break

    assert last_res["reason"] == "rate_limit_budget_exhausted"
    assert last_res["retry_scheduled"] is False
    assert len(scheduled) == 2


def test_cross_platform_rate_limit_parity_wb_ozon_ym(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify WB, Ozon, and YM share retry budgets, remaining dates, and retryable task kwargs."""
    import inspect

    # All incremental/recent tasks across WB, Ozon, and YM MUST accept date_from & date_to
    for fn in (
        wb_collect.wb_funnel_roll,
        wb_collect.wb_finance_report,
        ozon_collect.ozon_postings_incremental,
        ozon_collect.ozon_finance_incremental,
        ym_collect.ym_orders_recent,
        ym_collect.ym_finance_recent,
        ym_collect.ym_funnel_recent,
        ym_collect.ym_ads_recent,
    ):
        sig = inspect.signature(fn)
        assert "date_from" in sig.parameters, f"{fn.__name__} missing date_from"
        assert "date_to" in sig.parameters, f"{fn.__name__} missing date_to"

    # Verify handle_collector_rate_limit finite budget + remaining dates for WB and Ozon
    for mp in ("wb", "ozon"):
        redis = _PersistentRedis()
        sent: list[dict[str, Any]] = []
        monkeypatch.setattr("app.utils.sync_control.log_task_run", lambda *_a, **_k: None)
        monkeypatch.setattr(
            "app.utils.sync_control.celery_app.send_task",
            lambda name, kwargs=None, countdown=None, _sent=sent: _sent.append(
                {"name": name, "kwargs": kwargs, "countdown": countdown}
            ),
        )
        req = httpx.Request("POST", f"https://api.{mp}.test/v1/finance")
        resp = httpx.Response(429, headers={"Retry-After": "120"}, request=req)
        exc = httpx.HTTPStatusError("429", request=req, response=resp)

        res1 = handle_collector_rate_limit(
            object(),
            redis,
            marketplace=mp,
            exc=exc,
            task_name=f"tasks.{mp}_collect.finance",
            run_id="r1",
            started=datetime.now(UTC),
            source=f"{mp}_finance",
            account_id="acc-1",
            total_inserted=50,
            completed_from=date(2026, 12, 1),
            completed_to=date(2026, 12, 10),
            requested_from=date(2026, 12, 1),
            requested_to=date(2026, 12, 15),
            max_retry_attempts=1,
        )
        assert res1["status"] == "partial"
        assert res1["reason"] == "rate_limited_429"
        assert res1["remaining_from"] == "2026-12-11"
        assert res1["remaining_to"] == "2026-12-15"
        assert res1["retry_scheduled"] is True
        assert res1["next_retry_at"] is not None

        # Second attempt exceeds max_retry_attempts=1 -> stops cleanly
        redis.delete(f"ratelimit:{mp}:{mp}_finance:acc-1")
        res2 = handle_collector_rate_limit(
            object(),
            redis,
            marketplace=mp,
            exc=exc,
            task_name=f"tasks.{mp}_collect.finance",
            run_id="r2",
            started=datetime.now(UTC),
            source=f"{mp}_finance",
            account_id="acc-1",
            total_inserted=0,
            completed_from=date(2026, 12, 1),
            completed_to=date(2026, 12, 10),
            requested_from=date(2026, 12, 1),
            requested_to=date(2026, 12, 15),
            max_retry_attempts=1,
        )
        assert res2["reason"] == "rate_limit_budget_exhausted"
        assert res2["retry_scheduled"] is False
        assert res2["next_retry_at"] is None
        assert len(sent) == 1
