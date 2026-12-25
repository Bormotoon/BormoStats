"""Worker suite tests for multi-Campaign Yandex Market (FBY + FBS)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from app.tasks import bidder as bidder_tasks
from app.tasks import history as history_tasks
from app.tasks import repricer as repricer_tasks
from app.tasks import reviews as review_tasks
from app.tasks import ym_collect
from app.utils import marketplace_credentials as mc

from collectors.ym.errors import YmRateLimitError
from common.marketplace_credentials import Connection, ensure_ym_account_registered


class _FakeLock:
    def ensure_held(self) -> None:
        pass


class _FakeLockScope:
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        pass

    def __enter__(self) -> _FakeLock:
        return _FakeLock()

    def __exit__(self, *args: Any) -> None:
        pass


class _FakeRedis:
    def __init__(self) -> None:
        self.keys: dict[str, Any] = {}

    def get(self, k: str) -> Any:
        return self.keys.get(k)

    def set(self, k: str, v: Any, nx: bool = False, ex: int | None = None) -> bool:
        if nx and k in self.keys:
            return False
        self.keys[k] = v
        return True

    def delete(self, k: str) -> None:
        self.keys.pop(k, None)


class _FakeResult:
    def __init__(self, rows: list[tuple[Any, ...]] | None = None) -> None:
        self.result_rows = rows or []

    def named_results(self):
        assert not self.result_rows, "Expected empty legacy service lookup"
        return iter(())


def _ym_two_campaigns_conn() -> dict[str, Connection]:
    return {
        "wb": Connection("wb", "default", "default", "env", {}),
        "ozon": Connection("ozon", "default", "default", "env", {}),
        "ym": Connection(
            "ym",
            "11111",
            "default",
            "managed",
            {
                "YM_API_KEY": "k",
                "YM_BUSINESS_ID": "500",
                "YM_CAMPAIGN_ID": "11111,22222",
                "YM_API_KEY_PRICING": "",
                "YM_API_KEY_REVIEWS": "",
            },
            revision=1,
            campaign_accounts={"11111": "11111", "22222": "22222"},
        ),
    }


def test_ym_stocks_snapshot_partner_mode_uses_stocks_for_fby_and_partner_for_fbs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, str]] = []
    inserted: list[tuple[str, list[dict[str, Any]]]] = []

    class FakeClient:
        def campaigns(self) -> list[dict[str, Any]]:
            return [
                {"id": 11111, "placementType": "FBY", "business": {"id": 500}},
                {"id": 22222, "placementType": "FBS", "business": {"id": 500}},
            ]

        def stocks(self, cid: str) -> list[dict[str, Any]]:
            calls.append(("stocks", cid))
            return [
                {
                    "warehouseId": 1,
                    "offers": [{"offerId": "SKU-1", "stocks": [{"type": "FIT", "count": 5}]}],
                }
            ]

        def partner_stocks(self, bid: str, cid: str) -> list[dict[str, Any]]:
            calls.append(("partner_stocks", cid))
            return [
                {
                    "warehouseId": 777,
                    "offers": [{"offerId": "SKU-1", "stocks": [{"type": "FIT", "count": 12}]}],
                }
            ]

        def offer_mappings(self, bid: str) -> list[dict[str, Any]]:
            return []

        def close(self) -> None:
            pass

    class FakeCH:
        def query(self, sql: str, parameters: dict[str, Any] | None = None) -> _FakeResult:
            if "FROM raw_ym_campaigns" in sql:
                return _FakeResult([("11111", "FBY"), ("22222", "FBS")])
            return _FakeResult([])

    monkeypatch.setenv("YM_STOCK_MODE", "partner")
    monkeypatch.setattr(mc, "snapshot", _ym_two_campaigns_conn)
    monkeypatch.setattr(ym_collect, "_client", lambda: FakeClient())
    monkeypatch.setattr(ym_collect, "get_ch_client", lambda: FakeCH())
    monkeypatch.setattr(ym_collect, "get_redis_client", lambda: _FakeRedis())
    monkeypatch.setattr(ym_collect, "lock_scope", lambda *a, **k: _FakeLockScope())
    monkeypatch.setattr(ym_collect, "ensure_ym_account_registered", lambda *a, **k: False)
    monkeypatch.setattr(ym_collect, "log_task_run", lambda *a, **k: None)
    monkeypatch.setattr(
        ym_collect,
        "insert_rows",
        lambda ch, table, cols, rows: inserted.append((table, rows)) or len(rows),
    )

    res = ym_collect.ym_stocks_snapshot()
    assert res["status"] == "success"
    assert ("stocks", "11111") in calls
    assert ("partner_stocks", "22222") in calls
    assert len(inserted) == 2
    assert inserted[0][1][0]["account_id"] == "11111"
    assert inserted[1][1][0]["account_id"] == "22222"


def test_ym_business_reports_anti_duplication_and_foreign_drop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    inserted: list[tuple[str, list[dict[str, Any]]]] = []
    report_bodies: list[tuple[str, dict[str, Any]]] = []
    watermarks_set: list[tuple[str, str]] = []

    class FakeClient:
        def campaigns(self) -> list[dict[str, Any]]:
            return [
                {"id": 11111, "placementType": "FBY", "business": {"id": 500}},
                {"id": 22222, "placementType": "FBS", "business": {"id": 500}},
            ]

        def offer_mappings(self, bid: str) -> list[dict[str, Any]]:
            return []

        def generate_and_fetch_report(
            self, kind: str, body: dict[str, Any], **kw: Any
        ) -> list[dict[str, Any]]:
            report_bodies.append((kind, body))
            if body.get("dateFrom", "") > "2026-11-05":
                return []
            if kind == "united-netting":
                return [
                    {
                        "partnerId": "11111",
                        "transactionId": "t1",
                        "transactionDate": "2026-11-01",
                        "amount": -100,
                    },
                    {
                        "partnerId": "22222",
                        "transactionId": "t2",
                        "transactionDate": "2026-11-01",
                        "amount": -50,
                    },
                    {
                        "partnerId": "33333",
                        "transactionId": "t3",
                        "transactionDate": "2026-11-01",
                        "amount": -999,
                    },  # foreign!
                    {
                        "transactionId": "t4",
                        "transactionDate": "2026-11-01",
                        "amount": -25,
                    },  # business-wide!
                ]
            if kind == "shows-boost":
                return [
                    {
                        "SALE_CAMPAIGN_ID": "22222",
                        "DATE": "2026-11-01",
                        "REAL_COST": 40,
                        "COST": 55,
                    },
                    {
                        "DATE": "2026-11-01",
                        "REAL_COST": 60,
                        "COST": 60,
                    },  # business-wide -> ONLY primary 11111!
                ]
            return []

        def generate_and_fetch_multisheet_report(
            self, kind: str, body: dict[str, Any]
        ) -> dict[str, list[dict[str, Any]]]:
            return {
                "Буст продаж, оплата за показы": [
                    {"Дата оказания услуги": "2026-11-01", "Стоимость услуги, ₽": 150.0},
                    {
                        "Номер кампании": "22222",
                        "Дата оказания услуги": "2026-11-01",
                        "Стоимость услуги, ₽": 75.0,
                    },
                    {
                        "Номер кампании": "33333",
                        "Дата оказания услуги": "2026-11-01",
                        "Стоимость услуги, ₽": 500.0,
                    },
                ]
            }

        def close(self) -> None:
            pass

    monkeypatch.setattr(ym_collect, "REPORT_WINDOW_PAUSE_SECONDS", 0.0)
    monkeypatch.setattr(mc, "snapshot", _ym_two_campaigns_conn)
    monkeypatch.setattr(ym_collect, "_client", lambda: FakeClient())
    monkeypatch.setattr(ym_collect, "get_ch_client", lambda: object())
    monkeypatch.setattr(ym_collect, "get_redis_client", lambda: _FakeRedis())
    monkeypatch.setattr(ym_collect, "lock_scope", lambda *a, **k: _FakeLockScope())
    monkeypatch.setattr(ym_collect, "ensure_ym_account_registered", lambda *a, **k: False)
    monkeypatch.setattr(ym_collect, "log_task_run", lambda *a, **k: None)
    monkeypatch.setattr(
        ym_collect, "get_watermark", lambda *a, **k: datetime(2026, 11, 1, tzinfo=UTC)
    )
    monkeypatch.setattr(
        ym_collect, "set_watermark", lambda ch, src, aid, ts: watermarks_set.append((src, aid))
    )
    monkeypatch.setattr(
        ym_collect,
        "insert_rows",
        lambda ch, table, cols, rows: inserted.append((table, rows)) or len(rows),
    )

    # 1. Finance + united-marketplace-services
    fin_res = ym_collect.ym_finance_recent()
    # t4 has no partnerId, no campaignId, and no orderId -> never auto-assigned; run is partial
    assert fin_res["status"] == "partial"
    assert fin_res["reason"] == "partial_routing_unmatched_or_conflicted"
    fin_rows = [r for tbl, rows in inserted if tbl == "raw_ym_finance" for r in rows]
    tx_to_acc = {r["transaction_id"]: r["account_id"] for r in fin_rows}
    assert tx_to_acc == {
        "t1": "11111",
        "t2": "22222",
    }  # t3 other-shop dropped, t4 unmatched excluded (never auto-assigned to primary)
    stats = fin_res["ingestion_stats"]
    assert stats["file_rows"] == 4
    assert stats["routed_rows"] == 2
    assert stats["other_shop_rows"] == 1
    assert stats["unmatched_rows"] == 1
    assert stats["conflict_rows"] == 0

    svc_rows = [r for tbl, rows in inserted if tbl == "raw_ym_marketplace_services" for r in rows]
    # Номер кампании is ad_campaign_id (NOT shop_id): all business-level rows route to 11111.
    assert len(svc_rows) == 3
    assert all(
        r["account_id"] == "11111" and r["attribution_level"] == "business" for r in svc_rows
    )
    assert sorted(r["ad_campaign_id"] for r in svc_rows) == ["", "22222", "33333"]
    assert sorted(r["cost_after_netting"] for r in svc_rows) == [75.0, 150.0, 500.0]

    # 2. Ads (shows-boost): business-level rows route to primary 11111 with shop_id=""
    ads_res = ym_collect.ym_ads_recent()
    assert ads_res["status"] == "success"
    ads_rows = [r for tbl, rows in inserted if tbl == "raw_ym_ads" for r in rows]
    assert sorted((r["account_id"], r["campaign_id"], r["cost"]) for r in ads_rows) == [
        ("11111", "", 60.0),
        ("11111", "22222", 40.0),
    ]
    assert all(r["shop_id"] == "" and r["attribution_level"] == "business" for r in ads_rows)
    assert ("ym_ads", "11111") in watermarks_set
    assert ("ym_ads", "22222") in watermarks_set


def test_ym_orders_independent_watermark_and_420_retry_for_second_campaign(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    watermarks_set: list[tuple[str, str]] = []
    retries: list[tuple[str, dict[str, Any]]] = []

    class FakeClient:
        def orders(
            self, bid: str, start: date, end: date, *, updated: bool, campaign_id: str
        ) -> list[dict[str, Any]]:
            if campaign_id == "22222":
                raise YmRateLimitError(
                    "rate limited",
                    endpoint="/v1/businesses/500/orders",
                    retry_after_seconds=60,
                    next_retry_at=datetime(2026, 11, 2, tzinfo=UTC),
                )
            return [{"id": 101, "campaignId": 11111, "status": "DELIVERED", "items": []}]

        def offer_mappings(self, bid: str) -> list[dict[str, Any]]:
            return []

        def close(self) -> None:
            pass

    monkeypatch.setattr(mc, "snapshot", _ym_two_campaigns_conn)
    monkeypatch.setattr(ym_collect, "_client", lambda: FakeClient())
    monkeypatch.setattr(ym_collect, "get_ch_client", lambda: object())
    monkeypatch.setattr(ym_collect, "get_redis_client", lambda: _FakeRedis())
    monkeypatch.setattr(ym_collect, "lock_scope", lambda *a, **k: _FakeLockScope())
    monkeypatch.setattr(ym_collect, "ensure_ym_account_registered", lambda *a, **k: False)
    monkeypatch.setattr(ym_collect, "log_task_run", lambda *a, **k: None)
    monkeypatch.setattr(
        ym_collect, "get_watermark", lambda *a, **k: datetime(2026, 11, 1, tzinfo=UTC)
    )
    monkeypatch.setattr(
        ym_collect, "set_watermark", lambda ch, src, aid, ts: watermarks_set.append((src, aid))
    )
    monkeypatch.setattr(ym_collect, "insert_rows", lambda ch, tbl, cols, rows: len(rows))
    monkeypatch.setattr(
        ym_collect.celery_app,
        "send_task",
        lambda name, kwargs=None, countdown=0: retries.append((name, kwargs or {})),
    )

    res = ym_collect.ym_orders_recent()
    assert res["status"] == "partial"
    assert res["accounts"]["11111"]["status"] == "success"
    assert res["accounts"]["22222"]["status"] == "rate_limited"
    assert ("ym_orders", "11111") in watermarks_set
    assert ("ym_orders", "22222") not in watermarks_set
    assert retries and retries[0][1]["account_id"] == "22222"


def test_repricer_separates_fby_and_fbs_campaigns(monkeypatch: pytest.MonkeyPatch) -> None:
    price_calls: list[tuple[str, list[tuple[str, float]]]] = []

    class FakeYmClient:
        def __init__(self, *, api_key: str, business_id: str, campaign_id: str) -> None:
            self._cid = campaign_id
            self.configured = bool(api_key and business_id and campaign_id)

        def __enter__(self) -> FakeYmClient:
            return self

        def __exit__(self, *args: Any) -> None:
            pass

        def set_prices(self, prices: list[tuple[str, float]]) -> Any:
            price_calls.append((self._cid, prices))
            return type("R", (), {"ok": True, "status_code": 200, "body": {}, "error": ""})()

    monkeypatch.setattr(mc, "snapshot", _ym_two_campaigns_conn)
    monkeypatch.setattr(repricer_tasks, "get_ch_client", lambda: object())
    monkeypatch.setattr(repricer_tasks, "get_redis_client", lambda: _FakeRedis())
    monkeypatch.setattr(repricer_tasks, "lock_scope", lambda *a, **k: _FakeLockScope())
    monkeypatch.setattr(repricer_tasks, "log_task_run", lambda *a, **k: None)
    monkeypatch.setattr(repricer_tasks, "emit_event", lambda *a, **k: None)
    monkeypatch.setattr(repricer_tasks, "YmActionsClient", FakeYmClient)
    monkeypatch.setattr(
        repricer_tasks,
        "WbActionsClient",
        lambda **k: FakeYmClient(api_key="", business_id="", campaign_id=""),
    )
    monkeypatch.setattr(
        repricer_tasks,
        "OzonActionsClient",
        lambda **k: FakeYmClient(api_key="", business_id="", campaign_id=""),
    )
    monkeypatch.setattr(repricer_tasks, "last_applied_at", lambda *a: None)
    monkeypatch.setattr(repricer_tasks, "reconcile_applied_actions", lambda *a: 0)
    monkeypatch.setattr(
        repricer_tasks, "execute_action", lambda ch, action, ex: (ex(), "applied")[1]
    )

    rules = [
        repricer_tasks.PriceRule(
            rule_id="r1",
            marketplace="ym",
            account_id="11111",
            organization_id="default",
            product_id="SKU-1",
            mode="seller_price",
            target_price=1000.0,
            min_price=0.0,
            max_price=0.0,
            target_margin_percent=0.0,
            dry_run=False,
        ),
        repricer_tasks.PriceRule(
            rule_id="r2",
            marketplace="ym",
            account_id="22222",
            organization_id="default",
            product_id="SKU-1",
            mode="seller_price",
            target_price=1150.0,
            min_price=0.0,
            max_price=0.0,
            target_margin_percent=0.0,
            dry_run=False,
        ),
    ]
    monkeypatch.setattr(repricer_tasks, "fetch_active_rules", lambda ch: rules)
    monkeypatch.setattr(
        repricer_tasks,
        "fetch_snapshot",
        lambda ch, rule: repricer_tasks.PriceSnapshot(
            product_id="SKU-1",
            list_price=1200.0,
            seller_discount_pct=0.0,
            seller_price=1050.0 if rule.account_id == "22222" else 920.0,
            mp_discount_pct=0.0,
            mp_discount_scope="product",
            mp_discount_samples=1,
            breakeven_price=600.0,
            price_seen_at=datetime.now(UTC),
        ),
    )

    res = repricer_tasks.repricer_evaluate_rules()
    assert res["status"] == "success"
    assert ("11111", [("SKU-1", 1000.0)]) in price_calls
    assert ("22222", [("SKU-1", 1150.0)]) in price_calls


def test_sync_reviews_collects_ym_once_and_enriches_from_fbs_catalog(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured_params: list[dict[str, Any]] = []

    class FakeCH:
        def query(self, sql: str, parameters: dict[str, Any] | None = None) -> _FakeResult:
            captured_params.append(parameters or {})
            return _FakeResult([("555", "SKU-FBS", "Товар FBS")])

    monkeypatch.setattr(mc, "snapshot", _ym_two_campaigns_conn)
    with mc._CURRENT.set(_ym_two_campaigns_conn()) if False else pytest.MonkeyPatch.context():
        token = mc._CURRENT.set(_ym_two_campaigns_conn())
        try:
            rows = [{"product_id": "555", "offer_id": "", "product_name": ""}]
            review_tasks._fill_ym_names(FakeCH(), "11111", rows)
            assert rows[0]["offer_id"] == "SKU-FBS"
            assert rows[0]["product_name"] == "Товар FBS"
            assert captured_params[0]["aids"] == ["11111", "22222"]
        finally:
            mc._CURRENT.reset(token)


def test_ym_catalog_snapshot_commits_both_campaigns(monkeypatch: pytest.MonkeyPatch) -> None:
    committed: list[str] = []
    mapping_calls = 0

    class FakeYm:
        def __init__(self, key: str) -> None:
            pass

        def __enter__(self) -> FakeYm:
            return self

        def __exit__(self, *args: Any) -> None:
            pass

        def offer_mappings(self, bid: str) -> list[dict[str, Any]]:
            nonlocal mapping_calls
            mapping_calls += 1
            return [{"offer": {"offerId": "SKU-1"}, "mapping": {"marketSku": 1}}]

        def offer_prices(self, cid: str) -> list[dict[str, Any]]:
            return [{"offerId": "SKU-1", "price": {"value": 1000 if cid == "11111" else 1200}}]

    monkeypatch.setattr(mc, "snapshot", _ym_two_campaigns_conn)
    monkeypatch.setattr(history_tasks, "YmClient", FakeYm)
    monkeypatch.setattr(
        history_tasks,
        "_commit_catalogue",
        lambda *, account_id, build, **kw: (
            build(),
            committed.append(account_id),
            {"status": "success"},
        )[2],
    )

    res = history_tasks.ym_catalog_snapshot()
    assert res["status"] == "success"
    assert mapping_calls == 1
    assert committed == ["11111", "22222"]


def test_ym_finance_rate_limit_second_window_preserves_all_accounts_and_watermarks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    watermarks_set: list[tuple[str, str, date]] = []
    retries: list[dict[str, Any]] = []
    task_run_metas: list[dict[str, Any]] = []

    class FakeCH:
        def query(self, sql: str, parameters: dict[str, Any] | None = None) -> _FakeResult:
            return _FakeResult([])

        def insert(
            self, table: str, rows: list[Any], column_names: list[str] | None = None
        ) -> None:
            pass

    class FakeYm:
        call_num = 0

        def __init__(self, key: str) -> None:
            pass

        def __enter__(self) -> FakeYm:
            return self

        def __exit__(self, *args: Any) -> None:
            pass

        def close(self) -> None:
            pass

        def campaigns(self) -> list[dict[str, Any]]:
            return [
                {"id": 11111, "placementType": "FBY"},
                {"id": 22222, "placementType": "FBS"},
            ]

        def offer_mappings(self, bid: str) -> list[dict[str, Any]]:
            return []

        def generate_and_fetch_report(
            self, kind: str, body: dict[str, Any], **kw: Any
        ) -> list[dict[str, Any]]:
            FakeYm.call_num += 1
            if FakeYm.call_num == 2:
                raise YmRateLimitError("420")
            return []

    shared_redis = _FakeRedis()
    monkeypatch.setattr(mc, "snapshot", _ym_two_campaigns_conn)
    monkeypatch.setattr(ym_collect, "get_ch_client", lambda: FakeCH())
    monkeypatch.setattr(ym_collect, "get_redis_client", lambda: shared_redis)
    monkeypatch.setattr(ym_collect, "lock_scope", lambda *a, **k: _FakeLockScope())
    monkeypatch.setattr(ym_collect, "_client", lambda: FakeYm("k"))
    monkeypatch.setattr(ym_collect, "parse_united_netting", lambda data, *a, **k: [])
    monkeypatch.setattr(ym_collect, "insert_rows", lambda ch, table, cols, rows, *a, **k: 0)
    monkeypatch.setattr(ym_collect, "observe_empty_payload", lambda *a, **k: None)
    monkeypatch.setattr(
        ym_collect,
        "get_watermark",
        lambda *a, **k: datetime.now(UTC) - timedelta(days=40),
    )
    monkeypatch.setattr(
        ym_collect,
        "set_watermark",
        lambda ch, source, aid, dt: watermarks_set.append((source, aid, dt)),
    )
    monkeypatch.setattr(
        ym_collect,
        "log_task_run",
        lambda *a, **k: task_run_metas.append(dict(k.get("meta") or {})),
    )
    monkeypatch.setattr(ym_collect, "sleep_seconds", lambda *a, **k: None)
    monkeypatch.setattr(
        ym_collect,
        "_schedule_ym_retry",
        lambda *a, **k: retries.append({"args": a, "kwargs": k}) or "retry-id",
    )

    res = ym_collect.ym_finance_recent()
    assert res["status"] == "partial"
    assert retries, "Expected retry to be scheduled on 420"
    retry_kw = retries[0]["kwargs"].get("kwargs") or {}
    assert retry_kw.get("account_id") is None
    assert {aid for _, aid, _ in watermarks_set} == {"11111", "22222"}
    assert task_run_metas
    finance_meta = next(
        (m for m in task_run_metas if m.get("source") == "ym_finance"),
        task_run_metas[-1],
    )
    assert finance_meta["accounts"]["11111"]["status"] == "partial"
    assert finance_meta["accounts"]["22222"]["status"] == "partial"


def test_ym_services_and_netting_order_id_routing_and_rate_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    inserted: list[tuple[str, list[dict[str, Any]]]] = []
    retries: list[dict[str, Any]] = []

    class FakeCH:
        def query(self, sql: str, parameters: dict[str, Any] | None = None) -> _FakeResult:
            if "FROM raw_ym_orders" in sql:
                return _FakeResult([(9002, "22222")])
            return _FakeResult([])

    class FakeYm:
        fail_420 = False

        def __init__(self, key: str) -> None:
            pass

        def __enter__(self) -> FakeYm:
            return self

        def __exit__(self, *args: Any) -> None:
            pass

        def close(self) -> None:
            pass

        def campaigns(self) -> list[dict[str, Any]]:
            return [{"id": 11111, "placementType": "FBY"}, {"id": 22222, "placementType": "FBS"}]

        def offer_mappings(self, bid: str) -> list[dict[str, Any]]:
            return []

        def generate_and_fetch_multisheet_report(
            self, kind: str, body: dict[str, Any]
        ) -> dict[str, list[dict[str, Any]]]:
            if FakeYm.fail_420:
                raise YmRateLimitError("420")
            return {
                "Буст продаж, оплата за показы": [
                    {
                        "ID магазина": "22222",
                        "Дата оказания услуги": "2026-11-01",
                        "Стоимость услуги, ₽": 10.0,
                    },
                    {
                        "ID магазина": "33333",
                        "Дата оказания услуги": "2026-11-01",
                        "Стоимость услуги, ₽": 99.0,
                    },
                    {
                        "Номер заказа": 9002,
                        "Дата оказания услуги": "2026-11-01",
                        "Стоимость услуги, ₽": 20.0,
                    },
                    {"Дата оказания услуги": "2026-11-01", "Стоимость услуги, ₽": 30.0},
                    {
                        "ID магазинов": "11111, 22222",
                        "Дата оказания услуги": "2026-11-01",
                        "Стоимость услуги, ₽": 40.0,
                    },
                    {
                        "ID магазинов": "33333, 44444",
                        "Дата оказания услуги": "2026-11-01",
                        "Стоимость услуги, ₽": 88.0,
                    },
                ]
            }

        def generate_and_fetch_report(
            self, kind: str, body: dict[str, Any], **kw: Any
        ) -> list[dict[str, Any]]:
            if FakeYm.fail_420:
                raise YmRateLimitError("420")
            return [
                {
                    "orderId": 9002,
                    "transactionId": "t-ord",
                    "transactionDate": "2026-11-01",
                    "amount": 100,
                },
            ]

    shared_redis = _FakeRedis()
    monkeypatch.setattr(mc, "snapshot", _ym_two_campaigns_conn)
    monkeypatch.setattr(ym_collect, "get_ch_client", lambda: FakeCH())
    monkeypatch.setattr(ym_collect, "get_redis_client", lambda: shared_redis)
    monkeypatch.setattr(ym_collect, "lock_scope", lambda *a, **k: _FakeLockScope())
    monkeypatch.setattr(ym_collect, "_client", lambda: FakeYm("k"))
    monkeypatch.setattr(
        ym_collect,
        "insert_rows",
        lambda ch, table, cols, rows, *a, **k: inserted.append((table, list(rows))) or len(rows),
    )
    monkeypatch.setattr(ym_collect, "observe_empty_payload", lambda *a, **k: None)
    monkeypatch.setattr(ym_collect, "log_task_run", lambda *a, **k: None)
    monkeypatch.setattr(
        ym_collect,
        "_schedule_ym_retry",
        lambda *a, **k: retries.append(k) or "r1",
    )

    res_svc = ym_collect.ym_marketplace_services_collect(days=7)
    assert res_svc["status"] == "partial"
    assert res_svc["reason"] == "partial_routing_unmatched_or_conflicted"
    svc_by_aid = {
        aid: [
            float(r["cost_after_netting"] or r["cost_before_netting"])
            for t, rows in inserted
            if t == "raw_ym_marketplace_services"
            for r in rows
            if r.get("account_id") == aid
        ]
        for aid in ("11111", "22222", "33333")
    }
    assert svc_by_aid["22222"] == [10.0, 20.0]
    assert svc_by_aid["11111"] == [30.0, 40.0]
    assert svc_by_aid["33333"] == []

    inserted.clear()
    res_net = ym_collect.ym_netting_bonuses_month(2026, 11)
    assert res_net["status"] == "success"
    assert all(r["account_id"] == "22222" for _, rows in inserted for r in rows)

    FakeYm.fail_420 = True
    assert ym_collect.ym_marketplace_services_collect(days=7)["status"] == "rate_limited"
    assert ym_collect.ym_netting_bonuses_month(2026, 11)["status"] == "rate_limited"
    assert len(retries) == 2

    from app.utils.locking import LockNotAcquiredError

    def raise_lock(*a: Any, **k: Any) -> Any:
        raise LockNotAcquiredError("busy")

    monkeypatch.setattr(ym_collect, "lock_scope", raise_lock)
    assert ym_collect.ym_marketplace_services_collect(days=7)["status"] == "skipped"
    assert ym_collect.ym_netting_bonuses_month(2026, 11)["status"] == "skipped"


def test_repricer_fail_closed_on_unknown_ym_account(monkeypatch: pytest.MonkeyPatch) -> None:
    set_price_calls: list[Any] = []

    class FakeYmActions:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            raise AssertionError("YmActionsClient must not be constructed for unknown account_id")

        def set_prices(self, *args: Any, **kwargs: Any) -> Any:
            set_price_calls.append(args)
            return {}

        def close(self) -> None:
            pass

    class FakeNoopActions:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def __enter__(self) -> FakeNoopActions:
            return self

        def __exit__(self, *args: Any) -> None:
            pass

    monkeypatch.setattr(mc, "snapshot", _ym_two_campaigns_conn)
    monkeypatch.setattr(repricer_tasks, "get_ch_client", lambda: object())
    monkeypatch.setattr(repricer_tasks, "get_redis_client", lambda: _FakeRedis())
    monkeypatch.setattr(repricer_tasks, "lock_scope", lambda *a, **k: _FakeLockScope())
    monkeypatch.setattr(repricer_tasks, "YmActionsClient", FakeYmActions)
    monkeypatch.setattr(repricer_tasks, "WbActionsClient", FakeNoopActions)
    monkeypatch.setattr(repricer_tasks, "OzonActionsClient", FakeNoopActions)
    monkeypatch.setattr(repricer_tasks, "log_task_run", lambda *a, **k: None)
    monkeypatch.setattr(repricer_tasks, "emit_event", lambda *a, **k: None)
    monkeypatch.setattr(repricer_tasks, "last_applied_at", lambda *a: None)
    monkeypatch.setattr(repricer_tasks, "reconcile_applied_actions", lambda *a: 0)
    monkeypatch.setattr(
        repricer_tasks, "execute_action", lambda ch, action, ex: (ex(), "applied")[1]
    )
    monkeypatch.setattr(
        repricer_tasks,
        "fetch_active_rules",
        lambda ch: [
            repricer_tasks.PriceRule(
                rule_id="r-bad",
                marketplace="ym",
                account_id="unknown-acc",
                organization_id="default",
                product_id="SKU-1",
                mode="seller_price",
                target_price=1000.0,
                min_price=0.0,
                max_price=0.0,
                target_margin_percent=0.0,
                dry_run=False,
            )
        ],
    )
    monkeypatch.setattr(
        repricer_tasks,
        "fetch_snapshot",
        lambda ch, rule: repricer_tasks.PriceSnapshot(
            product_id="SKU-1",
            list_price=1200.0,
            seller_discount_pct=0.0,
            seller_price=900.0,
            mp_discount_pct=0.0,
            mp_discount_scope="product",
            mp_discount_samples=1,
            breakeven_price=600.0,
            price_seen_at=datetime.now(UTC),
        ),
    )

    res = repricer_tasks.repricer_evaluate_rules()
    assert res["status"] in ("success", "partial", "completed")
    assert set_price_calls == []


def test_ensure_ym_account_registered_monotonic_created_at_and_org_preserved() -> None:
    commands: list[dict[str, Any]] = []
    future_ts = datetime.now(UTC).replace(tzinfo=None) + timedelta(minutes=10)

    class FakeCH:
        def query(self, sql: str, parameters: dict[str, Any] | None = None) -> _FakeResult:
            return _FakeResult([("Яндекс Маркет (22222)", "org2", future_ts)])

        def command(self, sql: str, parameters: dict[str, Any] | None = None) -> None:
            if parameters:
                commands.append(parameters)

    changed = ensure_ym_account_registered(
        FakeCH(),
        "22222",
        organization_id="org2",
        placement_type="FBS",
    )
    assert changed is True
    assert len(commands) == 1
    p = commands[0]
    assert p["oid"] == "org2"
    assert p["aid"] == "22222"
    assert "FBS" in p["title"]
    assert p["ts"] > future_ts


def test_remaining_ym_workers_and_bidder_secondary_account(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sleeps: list[float] = []
    inserted: list[tuple[str, list[Any]]] = []
    bid_updates: list[Any] = []

    class FakeYm:
        def __init__(self, key: str) -> None:
            pass

        def __enter__(self) -> FakeYm:
            return self

        def __exit__(self, *args: Any) -> None:
            pass

        def close(self) -> None:
            pass

        def campaigns(self) -> list[dict[str, Any]]:
            return [{"id": 11111, "placementType": "FBY"}, {"id": 22222, "placementType": "FBS"}]

        def offer_mappings(self, bid: str) -> list[dict[str, Any]]:
            return [{"offer": {"offerId": "SKU-1", "name": "Item"}, "mapping": {"marketSku": 1}}]

        def offer_prices(self, cid: str) -> list[dict[str, Any]]:
            return [{"offerId": "SKU-1", "price": {"value": 1000}}]

        def calculate_tariffs(self, cid: str, offers: list[Any]) -> list[dict[str, Any]]:
            return [{"offerId": "SKU-1", "tariffs": []}]

        def generate_and_fetch_report(
            self, kind: str, body: dict[str, Any], **kw: Any
        ) -> list[dict[str, Any]]:
            return []

        def bids_info(self, bid: str, skus: list[Any] | None = None) -> list[dict[str, Any]]:
            return [{"sku": 1, "bid": 100}]

        def _paged(self, path: str, body: dict[str, Any], limit: int = 200) -> list[dict[str, Any]]:
            return [{"sku": "1", "bid": 100}]

    class FakeCH:
        def query(self, sql: str, parameters: dict[str, Any] | None = None) -> _FakeResult:
            if "FROM dim_account" in sql:
                return _FakeResult([("Яндекс Маркет", "default", datetime(2026, 1, 1))])
            if "FROM dim_ad_rule" in sql:
                return _FakeResult(
                    [("ad-1", "ym", "22222", "1", "fixed", 150.0, 50.0, 500.0)],
                    [
                        "rule_id",
                        "marketplace",
                        "account_id",
                        "campaign_id",
                        "mode",
                        "target_bid",
                        "min_bid",
                        "max_bid",
                    ],
                )
            return _FakeResult([])

        def insert(
            self, table: str, rows: list[Any], column_names: list[str] | None = None
        ) -> None:
            inserted.append((table, list(rows)))

        def command(self, *a: Any, **k: Any) -> None:
            pass

    shared_redis = _FakeRedis()
    monkeypatch.setattr(mc, "snapshot", _ym_two_campaigns_conn)
    monkeypatch.setattr(ym_collect, "get_ch_client", lambda: FakeCH())
    monkeypatch.setattr(ym_collect, "get_redis_client", lambda: shared_redis)
    monkeypatch.setattr(ym_collect, "lock_scope", lambda *a, **k: _FakeLockScope())
    monkeypatch.setattr(ym_collect, "_client", lambda: FakeYm("k"))
    monkeypatch.setattr(
        ym_collect,
        "insert_rows",
        lambda ch, t, c, r, *a, **k: inserted.append((t, list(r))) or len(r),
    )
    monkeypatch.setattr(ym_collect, "observe_empty_payload", lambda *a, **k: None)
    monkeypatch.setattr(
        ym_collect,
        "get_watermark",
        lambda *a, **k: datetime.now(UTC) - timedelta(days=40),
    )
    monkeypatch.setattr(ym_collect, "set_watermark", lambda *a, **k: None)
    monkeypatch.setattr(ym_collect, "log_task_run", lambda *a, **k: None)
    monkeypatch.setattr(ym_collect, "sleep_seconds", lambda s: sleeps.append(float(s)))
    monkeypatch.setattr(ym_collect, "REPORT_WINDOW_PAUSE_SECONDS", 2.0)
    monkeypatch.setattr(ym_collect, "parse_shows_sales", lambda b, *a, **k: [])

    assert ym_collect.ym_campaigns_snapshot()["status"] == "success"
    assert ym_collect.ym_offer_mappings_snapshot()["status"] == "success"
    assert ym_collect.ym_prices_snapshot()["status"] == "success"
    assert ym_collect.ym_tariff_quotes_snapshot()["status"] == "success"

    sleeps.clear()
    funnel_res = ym_collect.ym_funnel_recent()
    # 40-day window splits into 30+12: campaign 1 completes window 1 & defers window 2 via quota;
    # campaign 2 is deferred immediately via shared quota (zero blocking sleeps!)
    assert funnel_res["status"] == "partial"
    assert funnel_res["accounts"]["11111"]["status"] == "partial"
    assert funnel_res["accounts"]["11111"]["reason"] == "quota_wait"
    assert funnel_res["accounts"]["22222"]["status"] == "rate_limited"
    assert funnel_res["accounts"]["22222"]["reason"] == "quota_wait"
    assert not sleeps, "ym_funnel_recent must not block worker with sleep between campaigns"

    inserted.clear()
    assert ym_collect.ym_bids_snapshot()["status"] == "success"
    bids_rows = [r for t, rows in inserted if t == "dim_ad_campaign" for r in rows]
    assert len(bids_rows) == 1 and bids_rows[0]["account_id"] == "11111"

    backfill_calls: list[dict[str, Any]] = []
    monkeypatch.setattr(
        ym_collect,
        "ym_orders_backfill_days",
        lambda *a, **kw: backfill_calls.append({"args": a, **kw}) or {"status": "success"},
    )
    monkeypatch.setattr(
        "app.tasks.transforms._run_transform", lambda *a, **k: {"status": "success"}
    )
    monkeypatch.setattr("app.tasks.marts._run_marts", lambda *a, **k: {"status": "success"})
    ym_collect.ym_backfill_pipeline("orders", 3, account_id="22222")
    assert backfill_calls and backfill_calls[0].get("account_id") == "22222"

    class FakeYmActionsBidder:
        def __init__(self, *a: Any, **k: Any) -> None:
            pass

        def __enter__(self) -> FakeYmActionsBidder:
            return self

        def __exit__(self, *args: Any) -> None:
            pass

        def set_bids(self, items: Any) -> dict[str, Any]:
            bid_updates.append(items)
            return {"status": "OK"}

        def close(self) -> None:
            pass

    monkeypatch.setattr(bidder_tasks, "get_ch_client", lambda: FakeCH())
    monkeypatch.setattr(bidder_tasks, "get_redis_client", lambda: _FakeRedis())
    monkeypatch.setattr(bidder_tasks, "lock_scope", lambda *a, **k: _FakeLockScope())
    monkeypatch.setattr(bidder_tasks, "YmActionsClient", FakeYmActionsBidder)
    monkeypatch.setattr(bidder_tasks, "log_task_run", lambda *a, **k: None)
    monkeypatch.setattr(bidder_tasks, "emit_event", lambda *a, **k: None)
    monkeypatch.setattr(bidder_tasks, "execute_action", lambda ch, action, ex: (ex(), "applied")[1])
    monkeypatch.setattr(
        bidder_tasks,
        "fetch_active_rules",
        lambda ch: [
            bidder_tasks.BidRule(
                rule_id="ad-1",
                organization_id="default",
                campaign_id="1",
                marketplace="ym",
                account_id="22222",
                target_cpm=150.0,
                max_cpm=500.0,
                product_id="1",
                placement="search",
                dry_run=False,
            )
        ],
    )
    res_bid = bidder_tasks.bidder_evaluate_rules()
    assert res_bid["status"] in ("success", "partial", "completed")
