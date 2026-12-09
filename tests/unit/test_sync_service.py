"""Unit tests for SyncService overall_status and completeness checks."""

from __future__ import annotations

from typing import Any

from app.core.config import Settings
from app.services.sync_service import SyncService


class _FakeResult:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self.result_rows = rows


class _FakeCh:
    def __init__(self, *, task_rows: list[tuple[Any, ...]], has_sales: bool, has_fin: bool) -> None:
        self._task_rows = task_rows
        self._has_sales = has_sales
        self._has_fin = has_fin

    def query(self, sql: str, parameters: dict[str, Any] | None = None) -> _FakeResult:
        if "FROM sys_task_runs" in sql:
            return _FakeResult(self._task_rows)
        if "FROM stg_sales" in sql:
            return _FakeResult([("ym",)] if self._has_sales else [])
        if "FROM mrt_finance_daily" in sql:
            return _FakeResult([("ym",)] if self._has_fin else [])
        return _FakeResult([])


def test_sync_status_is_partial_when_optional_funnel_fails() -> None:
    d = "2026-12-08"
    tasks = [
        ("tasks.ym_collect.ym_offer_mappings", "r1", "success", d, d, 10, "", "{}"),
        ("tasks.ym_collect.ym_prices", "r2", "success", d, d, 10, "", "{}"),
        ("tasks.ym_collect.ym_stocks", "r3", "success", d, d, 10, "", "{}"),
        ("tasks.ym_collect.ym_orders_backfill_days", "r4", "success", d, d, 53, "", "{}"),
        ("tasks.ym_collect.ym_finance_backfill_days", "r5", "success", d, d, 100, "", "{}"),
        ("tasks.ym_collect.ym_ads_backfill_days", "r6", "success", d, d, 5, "", "{}"),
        (
            "tasks.ym_collect.ym_funnel_backfill_days",
            "r7",
            "failed",
            d,
            d,
            0,
            "NoneType.lower",
            "{}",
        ),
    ]
    ch = _FakeCh(task_rows=tasks, has_sales=True, has_fin=True)
    res = SyncService(ch, Settings(), "default").status("ym")
    assert res["overall_status"] == "partial"
    assert res["overall_label"] != "Полностью обновлён"
    assert "Воронка продаж (shows-sales)" in res["incomplete_datasets"]


def test_sync_status_is_partial_when_finance_has_zero_rows_with_orders() -> None:
    d = "2026-12-08"
    tasks = [
        ("tasks.ym_collect.ym_offer_mappings", "r1", "success", d, d, 10, "", "{}"),
        ("tasks.ym_collect.ym_orders_backfill_days", "r4", "success", d, d, 53, "", "{}"),
        ("tasks.ym_collect.ym_finance_backfill_days", "r5", "success", d, d, 0, "", "{}"),
        ("tasks.ym_collect.ym_ads_backfill_days", "r6", "success", d, d, 5, "", "{}"),
    ]
    ch = _FakeCh(task_rows=tasks, has_sales=True, has_fin=False)
    res = SyncService(ch, Settings(), "default").status("ym")
    assert res["overall_status"] == "partial"
    fin_ds = next(ds for ds in res["datasets"] if ds["dataset"] == "finance")
    assert fin_ds["status"] == "partial"
    assert "0 строк" in fin_ds["error_message"]


def test_sync_status_honest_for_wb_and_ozon_too() -> None:
    d = "2026-12-08"
    wb_tasks = [
        ("tasks.wb_collect.wb_stocks_snapshot", "r1", "failed", d, d, 0, "HTTP 429", "{}"),
        ("tasks.wb_collect.wb_sales_backfill_days", "r2", "success", d, d, 10, "", "{}"),
        ("tasks.wb_collect.wb_finance_report_backfill_days", "r3", "success", d, d, 50, "", "{}"),
    ]
    ch_wb = _FakeCh(task_rows=wb_tasks, has_sales=True, has_fin=True)
    res_wb = SyncService(ch_wb, Settings(), "default").status("wb")
    assert res_wb["overall_status"] == "partial"
    assert "Остатки на складах" in res_wb["incomplete_datasets"]

    ozon_tasks = [
        ("tasks.ozon_collect.ozon_stocks_snapshot", "r1", "success", d, d, 10, "", "{}"),
        ("tasks.ozon_collect.ozon_postings_backfill_days", "r2", "success", d, d, 10, "", "{}"),
        ("tasks.ozon_collect.ozon_finance_backfill_days", "r3", "success", d, d, 50, "", "{}"),
        ("tasks.ozon_collect.ozon_cis_buyouts_daily", "r4", "failed", d, d, 0, "err", "{}"),
        ("tasks.ozon_collect.ozon_ads_daily", "r5", "success", d, d, 5, "", "{}"),
    ]
    ch_ozon = _FakeCh(task_rows=ozon_tasks, has_sales=True, has_fin=True)
    res_ozon = SyncService(ch_ozon, Settings(), "default").status("ozon")
    assert res_ozon["overall_status"] == "partial"
    assert "Отчёты о выкупах в СНГ" in res_ozon["incomplete_datasets"]


def test_sync_status_filters_foreign_account_runs_and_scopes_queries() -> None:
    import json

    d = "2026-12-08"
    tasks = [
        (
            "tasks.ym_collect.ym_orders_backfill_days",
            "r-foreign",
            "failed",
            d,
            d,
            0,
            "foreign err",
            json.dumps({"account_id": "foreign-acc"}),
        ),
        (
            "tasks.ym_collect.ym_orders_backfill_days",
            "r-own",
            "success",
            d,
            d,
            42,
            "",
            json.dumps({"account_id": "own-acc"}),
        ),
    ]

    class _TenantCh(_FakeCh):
        def __init__(self) -> None:
            super().__init__(task_rows=tasks, has_sales=True, has_fin=True)
            self.queries: list[tuple[str, dict[str, Any] | None]] = []

        def query(self, sql: str, parameters: dict[str, Any] | None = None) -> _FakeResult:
            self.queries.append((sql, parameters))
            if "SELECT account_id FROM dim_account" in sql:
                return _FakeResult([("own-acc",)])
            return super().query(sql, parameters)

    ch = _TenantCh()
    res = SyncService(ch, Settings(), "org-1").status("ym")
    orders_ds = next(ds for ds in res["datasets"] if ds["dataset"] == "orders")
    assert orders_ds["run_id"] == "r-own"
    assert orders_ds["status"] == "completed"
    sales_q = next(sql for sql, _ in ch.queries if "FROM stg_sales" in sql)
    fin_q = next(sql for sql, _ in ch.queries if "FROM mrt_finance_daily" in sql)
    assert "organization_id = {oid:String}" in sales_q
    assert "organization_id = {oid:String}" in fin_q
