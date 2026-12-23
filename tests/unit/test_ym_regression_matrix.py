"""Regression test matrix for YM-only stability, HTTP 420, 240 911.24 RUB, TRE778, ROI, and Sync."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import httpx
import pytest
from app.core.config import Settings
from app.services.article_economics_service import ArticleEconomicsService
from app.services.daily_pnl_service import DailyPnlService
from app.services.sync_service import SyncService

from collectors.ym.client import YmClient
from collectors.ym.errors import YmRateLimitError
from collectors.ym.parsers import parse_shows_boost
from common.article_economics import ZERO, metric_row
from common.env_validation import collect_marketplace_warnings, collect_worker_startup_issues


class _Result:
    def __init__(
        self, named: list[dict[str, Any]] | None = None, rows: list[tuple[Any, ...]] | None = None
    ) -> None:
        self._named = named or []
        self.result_rows = rows or []

    def named_results(self) -> list[dict[str, Any]]:
        return self._named


def test_1_worker_config_only_ym() -> None:
    env = {
        "CH_USER": "app_user",
        "CH_PASSWORD": "strong_password_123",
        "YM_API_KEY": "ym_key",
        "YM_BUSINESS_ID": "1001",
        "YM_CAMPAIGN_ID": "2002",
    }
    assert collect_worker_startup_issues(env) == []
    assert collect_marketplace_warnings(env) == []

    partial_env = {**env, "YM_CAMPAIGN_ID": ""}
    warnings = collect_marketplace_warnings(partial_env)
    assert len(warnings) == 1
    assert warnings[0]["source"] == "ym"
    assert "YM_CAMPAIGN_ID" in warnings[0]["missing"]
    assert "YM_CAMPAIGN_ID" in warnings[0]["message"]


def test_2_ym_fallback_sql_uses_price_gross_and_surfaces_sql_errors() -> None:
    seen_sql: list[str] = []

    class FailingSalesCH:
        def query(self, sql: str, parameters: dict[str, Any] | None = None) -> _Result:
            seen_sql.append(sql)
            if "FROM dim_account" in sql:
                return _Result(rows=[("ym", "2002")])
            if "FROM stg_sales" in sql:
                raise RuntimeError("ClickHouse syntax error")
            return _Result()

    res = ArticleEconomicsService(FailingSalesCH(), "default").build(  # type: ignore[arg-type]
        date(2026, 11, 8), date(2026, 12, 7), marketplace="ym"
    )
    sales_sql = next(s for s in seen_sql if "FROM stg_sales" in s and "s.order_id" in s)
    assert "s.sales_rub" not in sales_sql
    assert "s.price_gross" in sales_sql
    assert res["status"] == "error"
    assert res["errors"]


def test_3_http_420_rate_limit_partial_window_and_retry_after(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.tasks import ym_collect

    monkeypatch.setattr("collectors.common.http_client.sleep_seconds", lambda _s: None)
    monkeypatch.setattr(ym_collect, "REPORT_WINDOW_PAUSE_SECONDS", 0.0)
    monkeypatch.setattr(ym_collect, "YM_BUSINESS_ID", "111")
    monkeypatch.setattr(ym_collect, "YM_CAMPAIGN_ID", "222")
    monkeypatch.setattr(ym_collect, "YM_ACCOUNT_ID", "222")

    req = httpx.Request(
        "POST", "https://api.partner.market.yandex.ru/v2/reports/united-netting/generate"
    )
    resp = httpx.Response(420, headers={"Retry-After": "90"}, request=req)
    client = YmClient("test-key")
    monkeypatch.setattr(client.http, "post", lambda *_a, **_kw: resp.raise_for_status())
    with pytest.raises(YmRateLimitError) as exc_info:
        client.generate_and_fetch_report(
            "united-netting", {"dateFrom": "2026-11-08", "dateTo": "2026-12-07"}
        )
    assert exc_info.value.retry_after_seconds == 90
    assert "united-netting" in exc_info.value.endpoint

    # Now test _collect_report saves window 1 and marks partial on window 2 HTTP 420
    inserted_batches: list[int] = []
    task_runs: list[tuple[str, dict[str, Any]]] = []
    watermarks: list[Any] = []
    scheduled: list[tuple[str, int]] = []

    class FakeRedis:
        def __init__(self) -> None:
            self.keys: set[str] = set()

        def set(self, key: str, value: str, nx: bool = False, ex: int = 0) -> bool:
            if nx and key in self.keys:
                return False
            self.keys.add(key)
            return True

    class FakeLock:
        def __enter__(self) -> FakeLock:
            return self

        def __exit__(self, *_: object) -> None:
            pass

        def ensure_held(self) -> None:
            pass

    class WindowClient:
        def __init__(self) -> None:
            self.calls = 0

        def generate_and_fetch_report(
            self, _rt: str, _body: dict[str, Any]
        ) -> list[dict[str, Any]]:
            self.calls += 1
            if self.calls == 1:
                return [
                    {
                        "partnerId": "222",
                        "transactionDate": "2026-11-10",
                        "transactionType": "charge",
                        "serviceType": "FEE",
                        "amount": -100.0,
                    }
                ]
            raise YmRateLimitError(
                "rate_limited_420",
                retry_after_seconds=90,
                endpoint="/v2/reports/united-netting/generate",
            )

        def close(self) -> None:
            pass

    fake_redis = FakeRedis()
    monkeypatch.setattr(ym_collect, "_client", lambda: WindowClient())
    monkeypatch.setattr(ym_collect, "get_ch_client", lambda: object())
    monkeypatch.setattr(ym_collect, "get_redis_client", lambda: fake_redis)
    monkeypatch.setattr(ym_collect, "lock_scope", lambda *_a, **_kw: FakeLock())
    monkeypatch.setattr(ym_collect, "ensure_ym_account_registered", lambda *_a, **_kw: False)
    monkeypatch.setattr(ym_collect, "_with_product_ids", lambda _c, r, **_kw: r)
    monkeypatch.setattr(
        ym_collect,
        "insert_rows",
        lambda _ch, _t, _c, rows: inserted_batches.append(len(rows)) or len(rows),
    )
    monkeypatch.setattr(
        ym_collect, "set_watermark", lambda _ch, _s, _a, ts: watermarks.append(ts) or True
    )
    monkeypatch.setattr(
        ym_collect,
        "log_task_run",
        lambda _ch, _t, _r, _s, status, _rows, _msg, meta=None: task_runs.append(
            (status, meta or {})
        ),
    )
    monkeypatch.setattr(
        ym_collect.celery_app,
        "send_task",
        lambda name, kwargs=None, countdown=0: scheduled.append((name, countdown)),
    )

    out = ym_collect._collect_report(
        "ym_finance_backfill_days",
        "united-netting",
        40,
        "raw_ym_finance",
        ym_collect.FINANCE_COLUMNS,
        ym_collect.parse_united_netting,
    )
    assert out["status"] == "partial"
    assert sum(inserted_batches) == 1
    assert task_runs[-1][0] == "partial"
    assert task_runs[-1][1]["reason"] == "rate_limited_420"
    assert len(scheduled) == 1 and scheduled[0][1] == 90


def test_4_and_5_no_phantom_240911_and_tre778_returns_consistency() -> None:
    class TestCH:
        def query(self, sql: str, parameters: dict[str, Any] | None = None) -> _Result:
            if "FROM dim_account" in sql:
                return _Result(rows=[("ym", "2002")])
            if "FROM dim_product" in sql:
                return _Result(
                    named=[
                        {
                            "marketplace": "ym",
                            "account_id": "2002",
                            "product_id": "1001",
                            "offer_id": "TRE778",
                            "title": "Товар TRE778",
                            "image_url": None,
                        },
                        {
                            "marketplace": "ym",
                            "account_id": "2002",
                            "product_id": "1002",
                            "offer_id": "OTHER98",
                            "title": "Другие товары",
                            "image_url": None,
                        },
                    ]
                )
            if "FROM stg_sales" in sql:
                return _Result(
                    named=[
                        {
                            "day": date(2026, 11, 20),
                            "account_id": "2002",
                            "product_id": "1001",
                            "sales_qty": 1,
                            "sales_rub": 2979.0,
                            "returns_qty": 1,
                            "returns_rub": 2979.0,
                            "commission_pct": 5.0,
                            "acquiring_rub": 0.0,
                            "logistics_rub": 0.0,
                        },
                        {
                            "day": date(2026, 11, 20),
                            "account_id": "2002",
                            "product_id": "1002",
                            "sales_qty": 98,
                            "sales_rub": 260000.0,
                            "returns_qty": 0,
                            "returns_rub": 0.0,
                            "commission_pct": 8.0,
                            "acquiring_rub": 10.0,
                            "logistics_rub": 5.0,
                        },
                    ]
                )
            if "FROM mrt_finance_daily" in sql:
                return _Result(
                    named=[
                        {
                            "account_id": "2002",
                            "total_net_accrued": 0.0,
                            "fin_days": 0,
                            "last_day": None,
                        }
                    ]
                )
            if "FROM sys_task_runs" in sql:
                return _Result(rows=[("rate_limited", datetime.now(UTC), "{}", "420")])
            return _Result()

    res = ArticleEconomicsService(TestCH(), "default").build(  # type: ignore[arg-type]
        date(2026, 11, 8), date(2026, 12, 7), marketplace="ym"
    )
    assert res["finance_status"] == "rate_limited"
    assert res["total"]["sales_qty"] == 99
    assert res["total"]["returns_qty"] == -1
    assert res["total"]["qty"] == 98
    tre_row = next(r for r in res["items"] if r["offer_id"] == "TRE778")
    assert tre_row["sales_qty"] == 1
    assert tre_row["returns_qty"] == -1
    assert tre_row["qty"] == 0
    unalloc = next((r for r in res["items"] if r["sku"] == "unallocated"), None)
    assert unalloc is None or unalloc["other_accruals"] == 0.0


def test_6_daily_pnl_forbids_false_zeros_when_finance_missing() -> None:
    class MissingFinCH:
        def query(self, sql: str, parameters: dict[str, Any] | None = None, **_kw: Any) -> _Result:
            if "FROM stg_sales" in sql:
                return _Result(
                    named=[
                        {
                            "day": date(2026, 11, 20),
                            "marketplace": "ym",
                            "account_id": "2002",
                            "qty": 98,
                            "sales_revenue": 262979.0,
                            "returns_amount": 2979.0,
                            "payout_after_commission": 261244.0,
                            "cogs": 87671.50,
                            "missing_costs": 0,
                        }
                    ]
                )
            if "FROM dim_account" in sql and "FROM mrt_stock_daily" not in sql:
                return _Result(rows=[("ym", "2002")])
            if "FROM sys_task_runs" in sql:
                return _Result(rows=[("rate_limited", datetime.now(UTC), "HTTP 420")])
            return _Result()

    res = DailyPnlService(MissingFinCH(), "default").build(
        date(2026, 11, 8), date(2026, 12, 7), marketplace="ym"
    )
    assert res["finance_status"] == "rate_limited"
    assert res["profit_available"] is False
    assert res["sales_revenue"] == 262979.0
    assert res["payout_after_commission"] == 261244.0
    assert res["ads_status"] == "missing"
    day_row = next(r for r in res["items"] if r["day"] == "2026-11-20")
    assert day_row["profit"] is None
    assert day_row["before_tax"] is None


def test_7_ads_cash_and_bonuses_separated() -> None:
    parsed = parse_shows_boost(
        [
            {
                "date": "2026-11-20",
                "offerId": "13003HR",
                "shows": 1000,
                "clicks": 50,
                "cost": 2071.0,
                "bonusSpend": 1500.0,
                "bonusAccrued": 200.0,
                "bonusCompensated": 50.0,
                "orders": 5,
                "revenue": 10000.0,
            }
        ],
        run_id="r1",
        account_id="2002",
    )
    assert len(parsed) == 1
    assert parsed[0]["cost_cash_rub"] == 571.0
    assert parsed[0]["cost_bonuses"] == 1500.0
    assert parsed[0]["bonus_accrued"] == 200.0
    assert parsed[0]["bonus_compensated"] == 50.0
    assert parsed[0]["amount"] == 571.0


def test_8_roi_and_margin_calculation() -> None:
    row = metric_row(
        {
            "sales_qty": Decimal(10),
            "returns_qty": ZERO,
            "revenue": Decimal("15000"),
            "commission": Decimal("1000"),
            "cogs": Decimal("4816"),
            "other_services": Decimal("3326.4128"),
            "external": ZERO,
            "tax": ZERO,
        }
    )
    assert abs(float(row["profit"]) - 5857.5872) < 1e-4
    assert abs(float(row["roi"]) - 1.216276) < 1e-5

    no_cogs = metric_row(
        {
            "sales_qty": Decimal(1),
            "returns_qty": ZERO,
            "revenue": Decimal("1000"),
            "commission": ZERO,
            "cogs": ZERO,
            "external": ZERO,
            "tax": ZERO,
        }
    )
    assert no_cogs["roi"] is None


def test_9_sync_service_run_dedup_and_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[tuple[str, dict[str, Any]]] = []
    stored_settings: list[dict[str, Any]] = []

    class FakeCelery:
        def send_task(self, name: str, kwargs: dict[str, Any] | None = None, **_kw: Any) -> None:
            sent.append((name, kwargs or {}))

    class FakeRedis:
        def __init__(self) -> None:
            self.kv: dict[str, str] = {}

        def get(self, k: str) -> str | None:
            return self.kv.get(k)

        def set(self, k: str, v: str, nx: bool = False, ex: int = 0) -> bool:
            if nx and k in self.kv:
                return False
            self.kv[k] = v
            return True

    class FakeCH:
        def query(self, sql: str, parameters: dict[str, Any] | None = None) -> _Result:
            if "FROM sys_sync_settings" in sql:
                return _Result(named=stored_settings)
            return _Result()

        def command(self, sql: str, parameters: dict[str, Any] | None = None) -> None:
            if parameters and "ds" in parameters:
                stored_settings.append(
                    {
                        "dataset": parameters["ds"],
                        "enabled": parameters["en"],
                        "interval_minutes": parameters["iv"],
                        "history_days": parameters["hd"],
                        "overlap_days": parameters["od"],
                        "updated_at": parameters["ts"],
                    }
                )

    monkeypatch.setattr("app.services.sync_service.get_producer", lambda _s: FakeCelery())
    svc = SyncService(FakeCH(), Settings(), "default", FakeRedis())  # type: ignore[arg-type]

    first = svc.run_sync(marketplace="ym", datasets=["finance"], days=30)
    second = svc.run_sync(marketplace="ym", datasets=["finance"], days=30)
    assert first["runs"][0]["deduplicated"] is False
    assert second["runs"][0]["deduplicated"] is True
    assert second["runs"][0]["run_id"] == first["runs"][0]["run_id"]

    updated = svc.update_settings(
        [
            {
                "dataset": "finance",
                "enabled": True,
                "interval_minutes": 180,
                "history_days": 60,
                "overlap_days": 5,
            }
        ]
    )
    fin_cfg = next(i for i in updated if i["dataset"] == "finance")
    assert fin_cfg["interval_minutes"] == 180
    assert fin_cfg["history_days"] == 60
    assert fin_cfg["overlap_days"] == 5


def test_10_ym_collect_reads_sys_sync_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.tasks import ym_collect

    class DisabledSettingsCH:
        def query(self, sql: str, parameters: dict[str, Any] | None = None) -> _Result:
            if "FROM sys_sync_settings" in sql:
                return _Result(rows=[(0, 45, 5)])
            return _Result()

    class DummyClient:
        def close(self) -> None:
            pass

    monkeypatch.setattr(ym_collect, "_client", lambda: DummyClient())
    monkeypatch.setattr(ym_collect, "get_ch_client", lambda: DisabledSettingsCH())
    monkeypatch.setattr(ym_collect, "get_redis_client", lambda: object())
    res = ym_collect._collect_report(
        "ym_finance_recent",
        "united-netting",
        3,
        "raw_ym_finance",
        ym_collect.FINANCE_COLUMNS,
        ym_collect.parse_united_netting,
    )
    assert res["status"] == "skipped"
    assert res["reason"] == "disabled_in_sync_settings"

    observed_from: list[date] = []
    wm_dt = datetime(2026, 12, 1, tzinfo=UTC)

    class OverlapCH:
        def query(self, sql: str, parameters: dict[str, Any] | None = None) -> _Result:
            if "FROM sys_sync_settings" in sql:
                return _Result(rows=[(1, 45, 5)])
            return _Result()

    class FakeLock:
        def __enter__(self) -> FakeLock:
            return self

        def __exit__(self, *_: object) -> None:
            pass

        def ensure_held(self) -> None:
            pass

    class OrdersClient:
        def orders(
            self, _biz: str, date_from: date, _date_to: date, **_kw: Any
        ) -> list[dict[str, Any]]:
            observed_from.append(date_from)
            return []

        def offer_mappings(self, _biz: str) -> list[dict[str, Any]]:
            return []

        def close(self) -> None:
            pass

    monkeypatch.setattr(ym_collect, "_client", lambda: OrdersClient())
    monkeypatch.setattr(ym_collect, "get_ch_client", lambda: OverlapCH())
    monkeypatch.setattr(ym_collect, "lock_scope", lambda *_a, **_kw: FakeLock())
    monkeypatch.setattr(ym_collect, "get_watermark", lambda *_a, **_kw: wm_dt)
    monkeypatch.setattr(ym_collect, "set_watermark", lambda *_a, **_kw: True)
    monkeypatch.setattr(ym_collect, "log_task_run", lambda *_a, **_kw: None)
    monkeypatch.setattr(ym_collect, "ensure_ym_account_registered", lambda *_a, **_kw: False)

    ym_collect._orders(30, recent=True)
    assert observed_from[0] == date(2026, 11, 26)


def test_11_pnl_service_prevents_phantom_loss_when_finance_missing() -> None:
    from app.services.pnl_service import PnlService

    class PnlCH:
        def query(self, sql: str, parameters: dict[str, Any] | None = None, **_kw: Any) -> _Result:
            if "FROM mrt_pnl_monthly" in sql:
                return _Result(
                    named=[
                        {
                            "month": date(2026, 11, 1),
                            "organization_id": "default",
                            "marketplace": "ym",
                            "account_id": "2002",
                            "revenue_rub": 0.0,
                            "commission_rub": 0.0,
                            "logistics_rub": 0.0,
                            "returns_cost_rub": 0.0,
                            "storage_rub": 0.0,
                            "other_costs_rub": 0.0,
                            "net_accrued_rub": 0.0,
                            "cogs_rub": 87671.50,
                            "gross_profit_rub": -87671.50,
                            "ad_cost_rub": 0.0,
                            "additional_expenses_rub": 0.0,
                            "operating_profit_rub": -87671.50,
                            "ebitda_rub": -87671.50,
                            "net_profit_rub": -87671.50,
                            "margin_pct": 0.0,
                        }
                    ]
                )
            if "FROM dim_account" in sql:
                return _Result(rows=[("ym", "2002")])
            if "FROM stg_sales" in sql:
                return _Result(
                    named=[
                        {
                            "m": "2026-11",
                            "marketplace": "ym",
                            "account_id": "2002",
                            "sales_rev": 262979.0,
                        }
                    ]
                )
            return _Result()

    rows = PnlService(PnlCH(), "default").get_pnl()  # type: ignore[arg-type]
    assert len(rows) == 1
    assert rows[0].finance_status == "missing"
    assert rows[0].sales_revenue_rub == 262979.0
    assert rows[0].net_profit_rub is None
    assert rows[0].profit_before_tax_rub is None


def test_12_unattributed_costs_not_double_counted() -> None:
    class UnallocCH:
        def query(self, sql: str, parameters: dict[str, Any] | None = None) -> _Result:
            if "FROM dim_account" in sql:
                return _Result(rows=[("ym", "2002")])
            if "FROM raw_ym_finance" in sql:
                return _Result(
                    named=[
                        {
                            "account_id": "2002",
                            "transaction_id": "tx-storage",
                            "event_date": date(2026, 11, 20),
                            "order_id": None,
                            "offer_id": "",
                            "transaction_type": "charge",
                            "service_type": "STORAGE",
                            "amount": -500.0,
                            "payout": 0.0,
                        }
                    ]
                )
            if "FROM mrt_finance_daily" in sql:
                return _Result(
                    named=[
                        {
                            "account_id": "2002",
                            "total_net_accrued": -500.0,
                            "fin_days": 1,
                            "last_day": date(2026, 11, 20),
                        }
                    ]
                )
            return _Result()

    res = ArticleEconomicsService(UnallocCH(), "default").build(  # type: ignore[arg-type]
        date(2026, 11, 20), date(2026, 11, 20), marketplace="ym"
    )
    unalloc_row = next(r for r in res["items"] if r["sku"] == "unallocated")
    assert unalloc_row["storage"] == 500.0
    assert res["unattributed_costs"] == {}
    assert res["unattributed_breakdown"] == {"STORAGE (2026-11-20)": 500.0}


def test_13_http_420_resumes_from_next_window_and_sync_passes_dates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.tasks import ym_collect

    scheduled_calls: list[tuple[str, dict[str, Any], int]] = []
    monkeypatch.setattr(
        ym_collect.celery_app,
        "send_task",
        lambda name, kwargs=None, countdown=0: scheduled_calls.append(
            (name, kwargs or {}, countdown)
        ),
    )

    class MemRedis:
        def __init__(self) -> None:
            self.kv: dict[str, str] = {}

        def get(self, k: str) -> str | None:
            return self.kv.get(k)

        def set(self, k: str, v: str, nx: bool = False, ex: int = 0) -> bool:
            if nx and k in self.kv:
                return False
            self.kv[k] = v
            return True

    monkeypatch.setattr(ym_collect, "log_task_run", lambda *_a, **_kw: None)
    res = ym_collect._handle_ym_rate_limit(
        object(),
        MemRedis(),
        exc=YmRateLimitError(
            "420",
            retry_after_seconds=90,
            endpoint="/v2/reports/united-netting/generate",
        ),
        task_name="tasks.ym_collect.ym_finance_backfill_days",
        run_id="r1",
        started=datetime.now(UTC),
        source="ym_finance",
        account_id="2002",
        total_inserted=10,
        completed_from=date(2026, 10, 1),
        completed_to=date(2026, 10, 30),
        requested_from=date(2026, 10, 1),
        requested_to=date(2026, 11, 15),
        watermark=False,
        backfill_days=46,
    )
    assert res["status"] == "partial"
    assert scheduled_calls[0][1]["date_from"] == "2026-10-31"
    assert scheduled_calls[0][1]["date_to"] == "2026-11-15"

    sent_sync: list[tuple[str, dict[str, Any]]] = []

    class FakeCelery:
        def send_task(self, name: str, kwargs: dict[str, Any] | None = None, **_kw: Any) -> None:
            sent_sync.append((name, kwargs or {}))

    monkeypatch.setattr("app.services.sync_service.get_producer", lambda _s: FakeCelery())
    svc = SyncService(object(), Settings(), "default", MemRedis())  # type: ignore[arg-type]
    svc.run_sync(
        marketplace="ym",
        datasets=["finance"],
        date_from=date(2026, 11, 1),
        date_to=date(2026, 11, 15),
    )
    assert sent_sync[0][1]["date_from"] == "2026-11-01"
    assert sent_sync[0][1]["date_to"] == "2026-11-15"
    assert sent_sync[0][1]["days"] >= (date.today() - date(2026, 11, 1)).days + 1


def test_14_sync_endpoints_work_without_x_admin_key() -> None:
    from app.api.v1.sync import router

    route_paths = {route.path for route in router.routes}  # type: ignore[attr-defined]
    assert "/sync/run" in route_paths
    assert "/sync/status" in route_paths
    assert "/sync/settings" in route_paths
