from __future__ import annotations

from contextlib import nullcontext
from typing import Any

import pytest
from app.tasks import marts

from common.query_cache import GENERATION_KEY
from tests.fakes import FakeClickHouse


class FakeRedis:
    def __init__(self) -> None:
        self.values: dict[str, int] = {}

    def incr(self, key: str) -> int:
        self.values[key] = self.values.get(key, 0) + 1
        return self.values[key]


def _patch(monkeypatch: pytest.MonkeyPatch, ch: Any, redis_client: FakeRedis) -> None:
    monkeypatch.setattr(marts, "get_ch_client", lambda: ch)
    monkeypatch.setattr(marts, "get_redis_client", lambda: redis_client)
    monkeypatch.setattr(marts, "rebuild_task_scope", lambda **_: nullcontext())
    monkeypatch.setattr(marts, "log_task_run", lambda *args, **kwargs: None)


def test_successful_mart_build_invalidates_api_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    redis_client = FakeRedis()
    _patch(monkeypatch, FakeClickHouse(), redis_client)

    assert marts.build_marts_recent()["status"] == "success"
    assert redis_client.values[GENERATION_KEY] == 1


def test_failed_mart_build_keeps_api_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    class FailingClickHouse(FakeClickHouse):
        def command(self, sql: str, parameters: dict[str, Any] | None = None, **_: Any) -> None:
            raise RuntimeError("clickhouse is down")

    redis_client = FakeRedis()
    _patch(monkeypatch, FailingClickHouse(), redis_client)

    with pytest.raises(RuntimeError):
        marts.build_marts_recent()
    assert GENERATION_KEY not in redis_client.values


def test_atomic_replace_partitions_extends_to_month_start_and_avoids_pre_delete() -> None:
    """DATA-02: staging table + REPLACE PARTITION preserves 1st-of-month days without pre-delete."""
    from datetime import date

    from app.utils.rebuilds import atomic_replace_partitions

    executed: list[tuple[str, dict[str, Any] | None]] = []

    class RecordingCh:
        def command(self, sql: str, parameters: dict[str, Any] | None = None, **_: Any) -> None:
            executed.append((sql, parameters))

    parts = atomic_replace_partitions(
        RecordingCh(),
        "mrt_sales_daily",
        ["INSERT INTO mrt_sales_daily SELECT * FROM stg_sales WHERE day >= today() - %(days)s"],
        days=14,
        today=date(2026, 12, 22),
    )
    assert parts == ["202612"]
    sqls = [sql for sql, _ in executed]
    assert not any("ALTER TABLE mrt_sales_daily DELETE" in s for s in sqls)
    assert any("CREATE TABLE mrt_sales_daily__staging AS mrt_sales_daily" in s for s in sqls)
    assert any("INSERT INTO mrt_sales_daily__staging" in s for s in sqls)
    assert any(
        "ALTER TABLE mrt_sales_daily REPLACE PARTITION '202612' FROM mrt_sales_daily__staging" in s
        for s in sqls
    )
    # 14 days before Dec 22 is Dec 8, so full_days must extend back to Dec 1 (21 days)
    insert_params = next(p for s, p in executed if "INSERT INTO mrt_sales_daily__staging" in s)
    assert insert_params == {"days": 21}


def test_account_circuit_breaker_opens_on_401_and_3x_5xx() -> None:
    """API-03: 401/403 opens immediately; 429/5xx opens after 3 consecutive failures."""
    from app.utils.marketplace_actions import (
        STATUS_APPLIED,
        STATUS_FAILED,
        AccountCircuitBreaker,
    )

    from collectors.marketplace_actions import ActionResult

    breaker = AccountCircuitBreaker(failure_threshold=3)
    wb_key = ("wb", "wb-1")
    oz_key = ("ozon", "oz-1")

    # Immediate trip on 401
    wrapped, holder = breaker.wrap(lambda: ActionResult(ok=False, status_code=401, body="unauth"))
    assert wrapped is not None
    wrapped()
    breaker.record(wb_key, STATUS_FAILED, holder)
    assert breaker.is_open(wb_key)
    assert not breaker.is_open(oz_key)

    # 2 failures + 1 success resets; then 3 consecutive 500s open
    for code in (429, 500):
        w, h = breaker.wrap(lambda c=code: ActionResult(ok=False, status_code=c, body="err"))
        assert w is not None
        w()
        breaker.record(oz_key, STATUS_FAILED, h)
        assert not breaker.is_open(oz_key)
    breaker.record(oz_key, STATUS_APPLIED, [])
    for _ in range(3):
        w, h = breaker.wrap(lambda: ActionResult(ok=False, status_code=503, body="down"))
        assert w is not None
        w()
        breaker.record(oz_key, STATUS_FAILED, h)
    assert breaker.is_open(oz_key)


def test_bidder_load_turnover_days_returns_none_on_empty_stock_snapshot() -> None:
    """API-01: empty mrt_stock_daily snapshot (row_cnt=0) must not yield 0.0 turnover."""
    from app.tasks.bidder import BidRule, _load_turnover_days

    class _FakeResult:
        def __init__(self, rows: list[dict[str, Any]]) -> None:
            self._rows = rows

        def named_results(self) -> list[dict[str, Any]]:
            return self._rows

    class _FakeCh:
        def query(self, sql: str, parameters: dict[str, Any] | None = None) -> _FakeResult:
            if "FROM mrt_stock_daily" in sql:
                return _FakeResult([{"total_stock": 0, "row_cnt": 0}])
            if "FROM mrt_sales_daily" in sql:
                return _FakeResult([{"sold_30d": 90}])
            return _FakeResult([])

    rule = BidRule(
        rule_id="r1",
        organization_id="default",
        marketplace="wb",
        account_id="wb-1",
        campaign_id="100",
        product_id="12345",
        target_cpm=200.0,
        max_cpm=500.0,
        placement="combined",
        dry_run=True,
        strategy="target_cpo",
    )
    assert _load_turnover_days(_FakeCh(), rule) is None
