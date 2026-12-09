"""Unit tests for Ozon collector Celery tasks (batching, job reuse, lock_scope)."""

from __future__ import annotations

import sys
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

_WORKERS_DIR = str(Path(__file__).resolve().parents[2] / "workers")
if _WORKERS_DIR not in sys.path:
    sys.path.insert(0, _WORKERS_DIR)

from app.tasks import ozon_collect  # noqa: E402
from app.utils import marketplace_credentials  # noqa: E402
from app.utils.locking import LockNotAcquiredError  # noqa: E402

from collectors.ozon import endpoints, sku_ad_reports  # noqa: E402


def test_finance_accrual_earliest_day() -> None:
    assert date(2024, 12, 19) == endpoints.FINANCE_ACCRUAL_EARLIEST_DAY


def test_ozon_sku_ad_reports_daily_batches_and_reuses_job(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    perf = MagicMock()
    perf.__enter__ = MagicMock(return_value=perf)
    perf.__exit__ = MagicMock(return_value=False)
    perf.campaigns.return_value = [{"id": f"c{i}"} for i in range(1, 26)]

    ch = MagicMock()
    monkeypatch.setattr(
        marketplace_credentials,
        "snapshot",
        lambda: {"ozon": SimpleNamespace(available=True, account_id="acc1")},
    )
    monkeypatch.setattr(marketplace_credentials, "permits", lambda *_a: True)
    monkeypatch.setattr(ozon_collect, "_ozon_performance_client", lambda: perf)
    monkeypatch.setattr(ozon_collect, "get_ch_client", lambda: ch)
    monkeypatch.setattr(ozon_collect, "get_redis_client", lambda: MagicMock())
    monkeypatch.setattr(ozon_collect, "log_task_run", lambda *_a, **_kw: None)

    @contextmanager
    def _fake_lock(**_kwargs: object):
        lock = MagicMock()
        yield lock

    monkeypatch.setattr(ozon_collect, "lock_scope", _fake_lock)

    inserted_batches: list[list[dict]] = []
    monkeypatch.setattr(
        ozon_collect,
        "insert_rows",
        lambda _ch, _table, _cols, rows: (inserted_batches.append(rows), len(rows))[1],
    )

    fetch_calls: list[tuple[list[str], str | None]] = []

    def _fake_load_active_job(_ch: object, _aid: str, _kind: str, pkey: str):
        if len(fetch_calls) == 1:
            return {"job_uuid": "existing-uuid-2", "status": "pending"}
        return None

    def _fake_fetch_report(
        _client: object,
        campaigns: list[str],
        _start: date,
        _stop: date,
        *,
        job_uuid: str | None = None,
        **_kwargs: object,
    ):
        fetch_calls.append((campaigns, job_uuid))
        data = {
            cid: {
                "report": {
                    "rows": [
                        {
                            "date": "2026-10-05",
                            "sku": "1001",
                            "views": 10,
                            "clicks": 2,
                            "moneySpent": "12.50",
                        }
                    ]
                }
            }
            for cid in campaigns
        }
        return {}, job_uuid or f"uuid-{len(fetch_calls)}", data

    monkeypatch.setattr(sku_ad_reports, "load_active_job", _fake_load_active_job)
    monkeypatch.setattr(sku_ad_reports, "fetch_report", _fake_fetch_report)

    res = ozon_collect.ozon_sku_ad_reports_daily(target_day="2026-10-05", account_id="acc1")

    assert res == {"status": "success", "rows": 25}
    assert [len(c) for c, _ in fetch_calls] == [10, 10, 5]
    assert fetch_calls[0][1] is None
    assert fetch_calls[1][1] == "existing-uuid-2"
    assert fetch_calls[2][1] is None
    assert sum(len(b) for b in inserted_batches) == 25


def test_ozon_tasks_return_skipped_when_lock_not_acquired(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        marketplace_credentials,
        "snapshot",
        lambda: {"ozon": SimpleNamespace(available=True, account_id="acc1")},
    )
    monkeypatch.setattr(marketplace_credentials, "permits", lambda *_a: True)
    monkeypatch.setattr(ozon_collect, "_ozon_performance_client", lambda: MagicMock())
    monkeypatch.setattr(ozon_collect, "_ozon_client", lambda: MagicMock())
    monkeypatch.setattr(ozon_collect, "get_ch_client", lambda: MagicMock())
    monkeypatch.setattr(ozon_collect, "get_redis_client", lambda: MagicMock())

    @contextmanager
    def _failing_lock(**_kwargs: object):
        raise LockNotAcquiredError("busy")
        yield

    monkeypatch.setattr(ozon_collect, "lock_scope", _failing_lock)

    assert ozon_collect.ozon_campaigns_snapshot(account_id="acc1") == {
        "status": "skipped",
        "reason": "lock_not_acquired",
    }
    assert ozon_collect.ozon_realization_monthly(year_month="2026-10", account_id="acc1") == {
        "status": "skipped",
        "reason": "lock_not_acquired",
    }
    assert ozon_collect.ozon_cis_buyouts_daily(target_day="2026-10-05", account_id="acc1") == {
        "status": "skipped",
        "reason": "lock_not_acquired",
    }
    assert ozon_collect.ozon_sku_ad_reports_daily(target_day="2026-10-05", account_id="acc1") == {
        "status": "skipped",
        "reason": "lock_not_acquired",
    }


def test_ozon_cis_buyouts_daily_chunks_90_days(monkeypatch) -> None:
    from app.tasks import ozon_collect

    calls: list[tuple[date, date]] = []

    class FakeOzon:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def finance_buyouts(self, from_day: date, to_day: date):
            calls.append((from_day, to_day))
            assert (to_day - from_day).days < 31
            return {"products": []}

    @contextmanager
    def _ok_lock(**_kwargs: object):
        yield MagicMock()

    rebuild_calls: list[tuple[int, date | None]] = []
    from types import SimpleNamespace

    from app.utils import marketplace_credentials

    monkeypatch.setattr(
        marketplace_credentials,
        "snapshot",
        lambda: {"ozon": SimpleNamespace(available=True, source="env", account_id="acc1")},
    )
    monkeypatch.setattr(marketplace_credentials, "permits", lambda *_a: True)
    monkeypatch.setattr(ozon_collect, "_ozon_client", lambda: FakeOzon())
    monkeypatch.setattr(ozon_collect, "get_ch_client", lambda: MagicMock())
    monkeypatch.setattr(ozon_collect, "get_redis_client", lambda: MagicMock())
    monkeypatch.setattr(ozon_collect, "lock_scope", _ok_lock)
    monkeypatch.setattr(ozon_collect, "insert_rows", lambda *_a, **_kw: 0)
    monkeypatch.setattr(ozon_collect, "log_task_run", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        ozon_collect, "ensure_marketplace_account_registered", lambda *_a, **_kw: None
    )
    monkeypatch.setattr(
        ozon_collect,
        "trigger_post_backfill_rebuild",
        lambda days, _redis=None, *, start_day=None: rebuild_calls.append((days, start_day)),
    )

    res = ozon_collect.ozon_cis_buyouts_daily(days=90, account_id="acc1")
    assert res["status"] == "success"
    assert len(calls) >= 3
    assert all((end - start).days <= 29 for start, end in calls)
    assert rebuild_calls and rebuild_calls[0][1] == calls[0][0]


def test_wb_ads_daily_chunks_90_days(monkeypatch) -> None:
    from datetime import date

    from app.tasks import wb_collect

    from collectors.wb.client import WbApiClient

    post_intervals: list[tuple[date, date]] = []
    client = WbApiClient("s", "a", "f", "p")
    monkeypatch.setattr(
        client.advert,
        "post",
        lambda _path, headers=None, json=None: (
            post_intervals.append(
                (
                    date.fromisoformat(json[0]["interval"]["begin"]),
                    date.fromisoformat(json[0]["interval"]["end"]),
                )
            )
            or []
        ),
    )

    class FakeWb:
        def promotion_campaigns(self):
            return [{"advertId": 101, "name": "C1", "status": 9}]

        def promotion_fullstats(self, cids, d1, d2):
            return client.promotion_fullstats(cids, d1, d2)

        def close(self):
            return None

    @contextmanager
    def _ok_lock(**_kwargs: object):
        yield MagicMock()

    rebuild_calls: list[tuple[int, date | None]] = []
    from types import SimpleNamespace

    from app.utils import marketplace_credentials

    monkeypatch.setattr(
        marketplace_credentials,
        "snapshot",
        lambda: {"wb": SimpleNamespace(available=True, source="env", account_id="wb1")},
    )
    monkeypatch.setattr(marketplace_credentials, "permits", lambda *_a: True)
    monkeypatch.setattr(wb_collect, "_wb_client", lambda _scope=None: FakeWb())
    monkeypatch.setattr(wb_collect, "get_ch_client", lambda: MagicMock())
    monkeypatch.setattr(wb_collect, "get_redis_client", lambda: MagicMock())
    monkeypatch.setattr(wb_collect, "lock_scope", _ok_lock)
    monkeypatch.setattr(wb_collect, "insert_rows", lambda *_a, **_kw: 0)
    monkeypatch.setattr(wb_collect, "log_task_run", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        wb_collect, "ensure_marketplace_account_registered", lambda *_a, **_kw: None
    )
    monkeypatch.setattr(
        wb_collect,
        "trigger_post_backfill_rebuild",
        lambda days, _redis=None, *, start_day=None: rebuild_calls.append((days, start_day)),
    )

    res = wb_collect.wb_ads_daily(days=90, account_id="wb1")
    assert res["status"] == "success"
    assert len(post_intervals) >= 3
    assert all((end - start).days <= 30 for start, end in post_intervals)
    assert rebuild_calls and rebuild_calls[0][1] is not None


def test_trigger_post_backfill_rebuild_chains_marts(monkeypatch) -> None:
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo

    from app.tasks import transforms
    from app.utils import sync_control

    sent: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        sync_control.celery_app,
        "send_task",
        lambda name, kwargs=None, **_kw: sent.append((name, kwargs or {})),
    )
    monkeypatch.setattr(
        transforms.celery_app,
        "send_task",
        lambda name, kwargs=None, **_kw: sent.append((name, kwargs or {})),
    )

    old_start = datetime.now(ZoneInfo("Europe/Moscow")).date() - timedelta(days=45)
    sync_control.trigger_post_backfill_rebuild(10, redis_client=None, start_day=old_start)
    assert sent == [("tasks.transforms.transform_backfill_days", {"days": 46, "chain_marts": True})]

    sent.clear()
    monkeypatch.setattr(
        transforms,
        "_run_transform",
        lambda days, task_name: {"status": "success", "days": days, "run_id": "r1"},
    )
    transforms.transform_backfill_days(days=46, chain_marts=True)
    assert sent == [("tasks.marts.build_marts_backfill_days", {"days": 46})]
