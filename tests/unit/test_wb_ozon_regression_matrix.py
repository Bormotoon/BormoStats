"""Regression test matrix for WB & Ozon data reliability, HTTP 429, sync settings, and ads."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from app.core.config import Settings
from app.services.article_economics_service import ArticleEconomicsService
from app.services.daily_pnl_service import DailyPnlService
from app.services.pnl_service import PnlService
from app.services.sync_service import SyncService


class _Result:
    def __init__(
        self,
        named: list[dict[str, Any]] | None = None,
        rows: list[tuple[Any, ...]] | None = None,
    ) -> None:
        self._named = named or []
        self.result_rows = rows or []

    def named_results(self) -> list[dict[str, Any]]:
        return self._named


class _StreamResult:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self._rows = rows

    def __enter__(self) -> _StreamResult:
        return self

    def __exit__(self, *_: object) -> None:
        pass

    def __iter__(self) -> Any:
        if self._rows:
            yield self._rows


class _FakeRedis:
    def __init__(self) -> None:
        self.kv: dict[str, str] = {}

    def get(self, key: str) -> str | None:
        return self.kv.get(key)

    def set(self, key: str, value: str, nx: bool = False, ex: int = 0) -> bool:
        if nx and key in self.kv:
            return False
        self.kv[key] = value
        return True


class _FakeLock:
    def __enter__(self) -> _FakeLock:
        return self

    def __exit__(self, *_: object) -> None:
        pass

    def ensure_held(self) -> None:
        pass


def test_1_ads_cost_cash_rub_protection_for_wb_and_ozon() -> None:
    root = Path(__file__).resolve().parents[2]
    ozon_sql = (root / "workers" / "app" / "sql" / "transforms" / "ozon_ads_to_stg.sql").read_text(
        encoding="utf-8"
    )
    assert "cost_cash_rub" in ozon_sql
    assert "cost AS cost_cash_rub" in ozon_sql
    assert "'ozon_performance' AS promo_type" in ozon_sql

    ads_query = (root / "backend" / "app" / "db" / "queries" / "ads.sql").read_text(
        encoding="utf-8"
    )
    expected_expr = (
        "if(a.cost_cash_rub = 0 AND a.cost_bonuses = 0 AND a.cost > 0, a.cost, a.cost_cash_rub)"
    )
    assert expected_expr in ads_query


def test_2_wb_partial_weekly_realization_does_not_dump_fallback_into_other_accruals() -> None:
    d_start = date(2026, 11, 1)
    d_end = date(2026, 11, 30)

    # First 23 days covered in raw_wb_sales_report (net 150,000), last 7 days in stg_sales (50,000)
    realization_rows = [
        {
            "day": d_start + timedelta(days=i),
            "account_id": "wb1",
            "payload": json.dumps(
                {
                    "nm_id": 1001,
                    "doc_type_name": "Продажа",
                    "supplier_oper_name": "Продажа",
                    "quantity": 1,
                    "retail_price_withdisc_rub": 7000,
                    "retail_amount": 7000,
                    "ppvz_for_pay": 6521.74 if i < 22 else 6521.72,
                }
            ),
        }
        for i in range(23)
    ]

    class PartialWbCH:
        def query(self, sql: str, parameters: dict[str, Any] | None = None) -> _Result:
            if "FROM dim_account" in sql:
                return _Result(rows=[("wb", "wb1")])
            if "FROM raw_wb_sales_report" in sql:
                return _Result(named=realization_rows)
            if "FROM stg_sales AS s" in sql:
                return _Result(
                    named=[
                        {
                            "day": d_start + timedelta(days=25),
                            "account_id": "wb1",
                            "product_id": "1001",
                            "sales_qty": 5,
                            "sales_rub": 50000,
                            "returns_qty": 0,
                            "returns_rub": 0,
                            "commission_pct": 0,
                            "acquiring_rub": 0,
                            "logistics_rub": 0,
                        }
                    ]
                )
            if "FROM mrt_finance_daily" in sql:
                # 150,000.00 net accrued for the 23 closed days + 500 unattributed delta
                return _Result(
                    named=[
                        {
                            "account_id": "wb1",
                            "total_net_accrued": 150500.00,
                            "fin_days": 23,
                            "last_day": "2026-11-23",
                        }
                    ]
                )
            return _Result()

    res = ArticleEconomicsService(PartialWbCH(), "default").build(  # type: ignore[arg-type]
        d_start, d_end, marketplace="wb"
    )
    assert res["finance_status"] == "partial"
    assert "23 из 30" in (res["finance_error_message"] or "")
    unalloc = next((r for r in res["items"] if r["sku"] == "unallocated"), None)
    # 50,000 fallback revenue must NOT be dumped into unallocated.other_accruals!
    assert unalloc is None or abs(unalloc.get("other_accruals", 0.0)) < 0.01
    # Residual reconciliation difference on closed days goes to unreconciled_delta
    assert abs(res["unreconciled_delta"] - 500.0) < 1.0
    assert "wb:wb1" in res["unreconciled_breakdown"]


def test_3_ozon_unattributed_breakdown_and_missing_finance_status() -> None:
    d_start = date(2026, 11, 1)
    d_end = date(2026, 11, 5)

    op_non_item = {
        "date": "2026-11-02",
        "total_amount": -1250.0,
        "non_item_fee": {
            "type_id": 41,
            "type_name": "Продвижение в поиске",
            "accrued": -1250.0,
        },
        "posting": {"products": []},
    }

    class OzonUnallocCH:
        def query_row_block_stream(self, sql: str, **_: Any) -> _StreamResult:
            return _StreamResult([("oz1", json.dumps(op_non_item))])

        def query(self, sql: str, parameters: dict[str, Any] | None = None) -> _Result:
            if "FROM dim_account" in sql:
                return _Result(rows=[("ozon", "oz1")])
            if "FROM mrt_finance_daily" in sql:
                return _Result(
                    named=[
                        {
                            "account_id": "oz1",
                            "total_net_accrued": -1250.0,
                            "fin_days": 1,
                            "last_day": "2026-11-02",
                        }
                    ]
                )
            return _Result()

    res = ArticleEconomicsService(OzonUnallocCH(), "default").build(  # type: ignore[arg-type]
        d_start, d_end, marketplace="ozon"
    )
    assert res["finance_status"] == "partial"
    assert res["unattributed_breakdown"].get("Продвижение в поиске (2026-11-02)") == pytest.approx(
        1250.0
    )

    # Missing finance report when stg_sales has rows -> finance_status == "missing"
    class OzonMissingCH:
        def query_row_block_stream(self, sql: str, **_: Any) -> _StreamResult:
            return _StreamResult([])

        def query(self, sql: str, parameters: dict[str, Any] | None = None) -> _Result:
            if "FROM dim_account" in sql:
                return _Result(rows=[("ozon", "oz1")])
            if "SELECT count() FROM stg_sales" in sql:
                return _Result(rows=[(5,)])
            return _Result()

    res_missing = ArticleEconomicsService(OzonMissingCH(), "default").build(  # type: ignore[arg-type]
        d_start, d_end, marketplace="ozon"
    )
    assert res_missing["finance_status"] == "missing"


def test_4_same_day_sale_and_return_consistency_for_wb() -> None:
    d_day = date(2026, 11, 10)

    class SameDayReturnCH:
        def query(self, sql: str, parameters: dict[str, Any] | None = None) -> _Result:
            if "FROM dim_account" in sql:
                return _Result(rows=[("wb", "wb1")])
            if "FROM stg_sales AS s" in sql:
                return _Result(
                    named=[
                        {
                            "day": d_day,
                            "account_id": "wb1",
                            "product_id": "999",
                            "sales_qty": 1,
                            "sales_rub": 2500,
                            "returns_qty": 1,
                            "returns_rub": 2500,
                            "commission_pct": 10,
                            "acquiring_rub": 50,
                            "logistics_rub": 100,
                        }
                    ]
                )
            return _Result()

    res = ArticleEconomicsService(SameDayReturnCH(), "default").build(  # type: ignore[arg-type]
        d_day, d_day, marketplace="wb"
    )
    row = next(r for r in res["items"] if r["sku"] == "999")
    assert row["sales_qty"] == 1.0
    assert row["returns_qty"] == -1.0
    assert row["qty"] == 0.0


def test_5_dashboard_and_pnl_protect_against_false_loss_on_wb_ozon_429() -> None:
    d_start = date(2026, 11, 1)
    d_end = date(2026, 11, 3)

    class RateLimitedWbCH:
        def query(self, sql: str, parameters: dict[str, Any] | None = None, **_: Any) -> _Result:
            if "FROM stg_sales" in sql and "formatDateTime(toStartOfMonth" in sql:
                return _Result(
                    named=[
                        {
                            "m": "2026-11",
                            "marketplace": "wb",
                            "account_id": "wb1",
                            "sales_rev": 90000.0,
                        }
                    ]
                )
            if "FROM stg_sales" in sql:
                return _Result(
                    named=[
                        {
                            "day": date(2026, 11, 1),
                            "marketplace": "wb",
                            "account_id": "wb1",
                            "product_id": "101",
                            "qty": 3,
                            "cogs": 40000.0,
                            "missing_costs": 0,
                            "sales_revenue": 90000.0,
                            "returns_amount": 0.0,
                            "payout_after_commission": 80000.0,
                        }
                    ]
                )
            if "FROM dim_account" in sql:
                return _Result(rows=[("wb", "wb1")])
            if "FROM sys_task_runs" in sql:
                return _Result(rows=[("rate_limited", datetime(2026, 11, 3, 12, 0), "429")])
            if "FROM mrt_pnl_monthly" in sql:
                return _Result(
                    named=[
                        {
                            "month": date(2026, 11, 1),
                            "organization_id": "default",
                            "marketplace": "wb",
                            "account_id": "wb1",
                            "revenue_rub": 0.0,
                            "returns_cost_rub": 0.0,
                            "cogs_rub": 40000.0,
                            "net_accrued_rub": 0.0,
                            "commission_rub": 0.0,
                            "logistics_rub": 0.0,
                            "storage_rub": 0.0,
                            "ad_cost_rub": 0.0,
                            "additional_expenses_rub": 0.0,
                            "other_costs_rub": 0.0,
                            "gross_profit_rub": -40000.0,
                            "operating_profit_rub": -40000.0,
                            "ebitda_rub": -40000.0,
                            "net_profit_rub": -40000.0,
                            "margin_pct": 0.0,
                        }
                    ]
                )
            return _Result()

    daily = DailyPnlService(RateLimitedWbCH(), "default").build(d_start, d_end, marketplace="wb")  # type: ignore[arg-type]
    assert daily["finance_status"] == "rate_limited"
    assert daily["profit_available"] is False
    assert daily["sales_revenue"] == pytest.approx(90000.0)
    assert daily["items"][0]["profit"] is None

    pnl_rows = PnlService(RateLimitedWbCH(), "default").get_pnl(  # type: ignore[arg-type]
        d_start, d_end, marketplace="wb"
    )
    wb_row = next(r for r in pnl_rows if r.marketplace == "wb")
    assert wb_row.finance_status == "rate_limited"
    assert wb_row.net_profit_rub is None
    assert wb_row.sales_revenue_rub == pytest.approx(90000.0)


def test_6_wb_and_ozon_collect_read_sync_settings_and_resume_on_429(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.tasks import ozon_collect, wb_collect

    # 1. Disabled in sys_sync_settings -> skipped
    class DisabledSettingsCH:
        def query(self, sql: str, parameters: dict[str, Any] | None = None) -> _Result:
            if "FROM sys_sync_settings" in sql:
                return _Result(rows=[(0, 30, 3)])
            return _Result()

    monkeypatch.setattr(
        "app.utils.marketplace_credentials.get_ch_client",
        lambda: DisabledSettingsCH(),
    )
    monkeypatch.setattr(wb_collect, "get_ch_client", lambda: DisabledSettingsCH())
    monkeypatch.setattr(ozon_collect, "get_ch_client", lambda: DisabledSettingsCH())
    monkeypatch.setattr(wb_collect.credentials, "marketplace_task", lambda _m: lambda fn: fn)
    wb_skip = wb_collect.wb_finance_report(account_id="default")
    oz_skip = ozon_collect.ozon_finance_incremental(account_id="default")
    assert wb_skip["reason"] == "disabled_in_sync_settings"
    assert oz_skip["reason"] == "disabled_in_sync_settings"

    # 2. HTTP 429 on window 2 -> saves window 1, logs partial, schedules resume
    inserted_batches: list[int] = []
    task_runs: list[tuple[str, dict[str, Any]]] = []
    scheduled: list[dict[str, Any]] = []
    fake_redis = _FakeRedis()

    class WindowWbClient:
        def __init__(self) -> None:
            self.calls = 0

        def sales_report_lines(self, start_day: date, end_day: date) -> list[dict[str, Any]]:
            self.calls += 1
            if self.calls == 1:
                return [
                    {
                        "rrdId": 1,
                        "rrDate": start_day.isoformat(),
                        "nmId": 10,
                        "docTypeName": "Продажа",
                        "quantity": 1,
                        "retailPriceWithDisc": 600,
                        "forPay": 500,
                    }
                ]
            req = httpx.Request(
                "GET", "https://statistics-api.wildberries.ru/api/v5/supplier/reportDetailByPeriod"
            )
            resp = httpx.Response(429, headers={"Retry-After": "60"}, request=req)
            raise httpx.HTTPStatusError("429 Too Many Requests", request=req, response=resp)

        def close(self) -> None:
            pass

    class DummyCH:
        def query(self, sql: str, parameters: dict[str, Any] | None = None) -> _Result:
            return _Result(rows=[(1,)])

        def insert(self, *args: Any, **kwargs: Any) -> None:
            pass

    monkeypatch.setattr(wb_collect, "_wb_client", lambda _cap: WindowWbClient())
    monkeypatch.setattr(wb_collect, "get_ch_client", lambda: DummyCH())
    monkeypatch.setattr(wb_collect, "get_redis_client", lambda: fake_redis)
    monkeypatch.setattr(wb_collect, "lock_scope", lambda **_kw: _FakeLock())
    monkeypatch.setattr(
        wb_collect,
        "insert_rows",
        lambda _ch, _t, _c, rows: inserted_batches.append(len(rows)) or len(rows),
    )
    monkeypatch.setattr(wb_collect, "set_watermark", lambda *_a, **_kw: None)
    monkeypatch.setattr("app.utils.sync_control.set_watermark", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        "app.utils.sync_control.log_task_run",
        lambda _ch, _tn, _rid, _st, status, _rows, _msg, meta=None: task_runs.append(
            (status, meta or {})
        ),
    )
    monkeypatch.setattr(
        "app.utils.sync_control.celery_app.send_task",
        lambda name, kwargs=None, countdown=0: scheduled.append(
            {"name": name, "kwargs": kwargs or {}, "countdown": countdown}
        ),
    )

    res = wb_collect.wb_finance_report_backfill_days(
        days=14,
        account_id="default",
        date_from="2026-11-01",
        date_to="2026-11-14",
    )
    assert res["status"] == "partial"
    assert res["reason"] == "rate_limited_429"
    assert inserted_batches == [1]
    assert task_runs[-1][0] == "partial"
    assert task_runs[-1][1]["completed_to"] == "2026-11-07"
    assert scheduled and scheduled[0]["kwargs"]["date_from"] == "2026-11-08"
    assert scheduled[0]["countdown"] >= 60


def test_7_sync_service_supports_wb_ozon_and_all(monkeypatch: pytest.MonkeyPatch) -> None:
    sent_tasks: list[tuple[str, dict[str, Any]]] = []

    class FakeCelery:
        def send_task(self, name: str, kwargs: dict[str, Any] | None = None, **_: Any) -> None:
            sent_tasks.append((name, kwargs or {}))

    monkeypatch.setattr("app.services.sync_service.get_producer", lambda _s: FakeCelery())

    inserted_settings: list[dict[str, Any]] = []

    class FakeSyncCH:
        def query(self, sql: str, parameters: dict[str, Any] | None = None) -> _Result:
            if "FROM dim_account" in sql:
                return _Result(rows=[("ym", "ym1"), ("wb", "wb1"), ("ozon", "oz1")])
            if "FROM sys_sync_settings" in sql:
                return _Result(
                    named=[
                        {
                            "dataset": "finance",
                            "enabled": 1,
                            "interval_minutes": 120,
                            "history_days": 60,
                            "overlap_days": 7,
                            "updated_at": "2026-12-07 10:00:00",
                        }
                    ]
                )
            return _Result()

        def command(self, sql: str, parameters: dict[str, Any] | None = None) -> None:
            inserted_settings.append(parameters or {})

    svc = SyncService(FakeSyncCH(), Settings(), "default", _FakeRedis())  # type: ignore[arg-type]

    wb_status = svc.status(marketplace="wb")
    assert wb_status["marketplace"] == "wb"
    wb_ds_keys = {d["dataset"] for d in wb_status["datasets"]}
    assert wb_ds_keys == {"stocks", "orders", "finance", "funnel", "ads"}
    assert "wb" in wb_status["marketplaces_summary"]

    ozon_status = svc.status(marketplace="ozon")
    assert ozon_status["marketplace"] == "ozon"
    assert "cis_buyouts" in {d["dataset"] for d in ozon_status["datasets"]}

    all_run = svc.run_sync(
        marketplace="all",
        datasets=["finance"],
        date_from=date(2026, 11, 1),
        date_to=date(2026, 11, 30),
    )
    queued_names = [t[0] for t in sent_tasks]
    assert "tasks.ym_collect.ym_finance_backfill_days" in queued_names
    assert "tasks.wb_collect.wb_finance_report_backfill_days" in queued_names
    assert "tasks.ozon_collect.ozon_finance_backfill_days" in queued_names
    assert len(all_run["runs"]) == 3

    updated = svc.update_settings(
        [
            {
                "dataset": "finance",
                "enabled": True,
                "interval_minutes": 120,
                "history_days": 60,
                "overlap_days": 7,
            }
        ],
        marketplace="wb",
    )
    assert inserted_settings and inserted_settings[0]["mp"] == "wb"
    assert any(item["dataset"] == "finance" and item["overlap_days"] == 7 for item in updated)


def test_8_three_marketplace_tz13_parity_contracts() -> None:
    """Verify WB & Ozon parity with YM TZ 1.3 contracts: status reasons, tax_status,
    per-marketplace costs coverage, total nullification on missing COGS, and schema checks."""
    from app.utils.data_quality import EXPECTED_SCHEMA

    # 1. Schema-drift coverage for all three marketplaces' finance tables
    for tbl in (
        "raw_wb_sales_report",
        "raw_ozon_finance_ops",
        "raw_ozon_finance_balance",
        "raw_ozon_cis_buyouts",
        "raw_ozon_sku_ad_reports",
        "raw_ym_finance",
        "raw_ym_netting_bonuses",
        "raw_ym_marketplace_services",
    ):
        assert tbl in EXPECTED_SCHEMA, f"{tbl} missing from data_quality.EXPECTED_SCHEMA"

    # 2. Mixed WB + Ozon view: WB fallback (missing COGS), Ozon confirmed (with COGS)
    d_day = date(2026, 11, 10)
    ozon_op = {
        "date": "2026-11-10",
        "total_amount": 850.0,
        "posting": {
            "products": [
                {
                    "sku": "OZ100",
                    "quantity": 1,
                    "commission": {
                        "sale_amount": 1000.0,
                        "sale_price": 950.0,
                        "commission": -150.0,
                    },
                    "delivery": {"total_accrued": 0.0, "services": []},
                }
            ]
        },
    }

    class MixedParityCH:
        def query_row_block_stream(self, sql: str, **_: Any) -> _StreamResult:
            return _StreamResult([("oz1", json.dumps(ozon_op))])

        def query(self, sql: str, parameters: dict[str, Any] | None = None) -> _Result:
            if "FROM dim_account" in sql:
                return _Result(rows=[("ozon", "oz1"), ("wb", "wb1")])
            if "FROM dim_product" in sql:
                return _Result(
                    named=[
                        {
                            "marketplace": "ozon",
                            "account_id": "oz1",
                            "product_id": "OZ100",
                            "offer_id": "OFF-OZ",
                            "title": "Ozon Item",
                            "image_url": None,
                        },
                        {
                            "marketplace": "wb",
                            "account_id": "wb1",
                            "product_id": "WB200",
                            "offer_id": "OFF-WB",
                            "title": "WB Item",
                            "image_url": None,
                        },
                    ]
                )
            if "FROM v_offer_cost" in sql:
                # Only Ozon SKU has COGS; WB SKU is intentionally missing COGS
                return _Result(rows=[("ozon", "oz1", "OZ100", 400.0)])
            if "FROM stg_sales AS s" in sql:
                return _Result(
                    named=[
                        {
                            "day": d_day,
                            "account_id": "wb1",
                            "product_id": "WB200",
                            "sales_qty": 2,
                            "sales_rub": 4000,
                            "buyer_sales_rub": 3600,
                            "missing_buyer_sales": 0,
                            "returns_qty": 0,
                            "returns_rub": 0,
                            "buyer_returns_rub": 0,
                            "missing_buyer_returns": 0,
                            "commission_pct": 15,
                            "acquiring_rub": 20,
                            "logistics_rub": 100,
                        }
                    ]
                )
            if "FROM mrt_finance_daily" in sql and "marketplace = 'ozon'" in sql:
                return _Result(
                    named=[
                        {
                            "account_id": "oz1",
                            "total_net_accrued": 850.0,
                            "fin_days": 1,
                            "last_day": "2026-11-10",
                        }
                    ]
                )
            return _Result()

    res = ArticleEconomicsService(MixedParityCH(), "default").build(  # type: ignore[arg-type]
        d_day, d_day
    )
    assert res["tax_status"] == "disabled"
    assert res["source_coverage"]["ozon"]["costs"] == "complete"
    assert res["source_coverage"]["wb"]["costs"] == "partial"

    wb_row = next(r for r in res["items"] if r["marketplace"] == "wb")
    oz_row = next(r for r in res["items"] if r["marketplace"] == "ozon")
    assert wb_row["is_estimated"] is True
    assert wb_row["data_status_reason"] == "Оценка по продажам и тарифам WB"
    assert "stats/orders" not in (wb_row["data_status_reason"] or "")
    assert wb_row["profit"] is None
    assert wb_row["abc_profit"] is None

    assert oz_row["is_estimated"] is False
    assert oz_row["data_status_reason"] is None
    assert oz_row["profit"] is not None

    # Total profit/operating/roi must be None when any SKU lacks profit
    assert res["total"]["profit"] is None
    assert res["total"]["operating"] is None
    assert res["total"]["roi"] is None
    # WB lacks finance mart in this mixed scenario -> reconciliation status must reflect it
    assert res["reconciliation_status"] == "unavailable"
    assert res["reconciliation_message"] == "Сверка недоступна — нет финансовых данных"


def test_9_wb_and_ozon_reconciliation_unavailable_and_confirmed_zero_parity() -> None:
    """WB and Ozon must match YM parity: missing finance -> reconciliation_status='unavailable',
    while confirmed zero balance (fin_days > 0, net_accrued == 0) stays reconciled & available."""
    d_day = date(2026, 11, 12)

    class MissingOzonCH:
        def query_row_block_stream(self, sql: str, **_: Any) -> _StreamResult:
            return _StreamResult([])

        def query(self, sql: str, parameters: dict[str, Any] | None = None) -> _Result:
            if "FROM dim_account" in sql:
                return _Result(rows=[("ozon", "oz1")])
            if "FROM stg_sales FINAL" in sql:
                return _Result(rows=[(5,)])
            return _Result()

    oz_missing = ArticleEconomicsService(MissingOzonCH(), "default").build(  # type: ignore[arg-type]
        d_day, d_day, marketplace="ozon"
    )
    assert oz_missing["finance_status"] == "missing"
    assert oz_missing["reconciliation_status"] == "unavailable"
    assert oz_missing["reconciliation_message"] == "Сверка недоступна — нет финансовых данных"
    assert abs(oz_missing["unreconciled_delta"]) <= 0.01

    class ConfirmedZeroOzonCH(MissingOzonCH):
        def query(self, sql: str, parameters: dict[str, Any] | None = None) -> _Result:
            if "FROM stg_sales FINAL" in sql:
                return _Result(rows=[(0,)])
            if "FROM mrt_finance_daily" in sql and "marketplace = 'ozon'" in sql:
                return _Result(
                    named=[
                        {
                            "account_id": "oz1",
                            "total_net_accrued": 0.0,
                            "fin_days": 1,
                            "last_day": "2026-11-12",
                        }
                    ]
                )
            return super().query(sql, parameters)

    oz_zero = ArticleEconomicsService(ConfirmedZeroOzonCH(), "default").build(  # type: ignore[arg-type]
        d_day, d_day, marketplace="ozon"
    )
    assert oz_zero["finance_status"] == "complete"
    assert oz_zero["reconciliation_status"] == "available"
    assert oz_zero["reconciliation_message"] is None
    assert abs(oz_zero["unreconciled_delta"]) <= 0.01
