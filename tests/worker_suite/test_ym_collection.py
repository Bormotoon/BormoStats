"""Yandex collection contracts without access to seller credentials."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from app.tasks import reviews as review_tasks
from app.tasks import ym_collect


@pytest.fixture(autouse=True)
def _no_report_window_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ym_collect, "REPORT_WINDOW_PAUSE_SECONDS", 0.0)


@pytest.mark.parametrize("report_type", ["shows-sales", "shows-boost", "united-netting"])
def test_report_windows_and_required_body(
    monkeypatch: pytest.MonkeyPatch, report_type: str
) -> None:
    calls: list[dict[str, Any]] = []

    class Client:
        def campaigns(self) -> list[dict[str, Any]]:
            return [{"id": 222, "business": {"id": 111}}]

        def generate_and_fetch_report(self, kind: str, body: dict[str, Any]) -> list[Any]:
            assert kind == report_type
            calls.append(body)
            return []

        def close(self) -> None:
            pass

    monkeypatch.setattr(ym_collect, "YM_BUSINESS_ID", "111")
    monkeypatch.setattr(ym_collect, "YM_CAMPAIGN_ID", "222")
    monkeypatch.setattr(ym_collect, "get_ch_client", lambda: object())
    monkeypatch.setattr(
        ym_collect,
        "get_watermark",
        lambda *_args: datetime(2026, 8, 1, tzinfo=UTC),
    )
    if report_type == "shows-sales":
        import contextlib

        @contextlib.contextmanager
        def noop_lock(*_a: Any, **_kw: Any) -> Any:
            yield type("Lock", (), {"ensure_held": staticmethod(lambda: None)})()

        now_box = [datetime(2026, 11, 2, tzinfo=UTC)]
        fake_store: dict[str, str] = {}

        class _MemRedis:
            def get(self, k: str) -> str | None:
                return fake_store.get(k)

            def set(self, k: str, v: Any, nx: bool = False, ex: int | None = None) -> bool:
                if nx and k in fake_store:
                    return False
                fake_store[k] = str(v)
                return True

            def delete(self, k: str) -> int:
                return 1 if fake_store.pop(k, None) is not None else 0

        redis = _MemRedis()
        monkeypatch.setattr(ym_collect, "_client", lambda: Client())
        monkeypatch.setattr(ym_collect, "get_redis_client", lambda: redis)
        monkeypatch.setattr(ym_collect, "lock_scope", noop_lock)
        monkeypatch.setattr(ym_collect, "log_task_run", lambda *_a, **_kw: None)
        monkeypatch.setattr(ym_collect, "observe_empty_payload", lambda *_a, **_kw: None)
        monkeypatch.setattr(ym_collect, "_enrich_product_ids", lambda _c, r, **_k: r)
        monkeypatch.setattr(ym_collect, "_utc_now", lambda: now_box[0])
        monkeypatch.setattr(ym_collect, "_schedule_ym_retry", lambda *_a, **_kw: True)
        # Step through the 4 windows respecting the 600s quota interval
        job_id: str | None = None
        for _ in range(4):
            res = ym_collect._collect_report(
                "ym_funnel_backfill_days",
                report_type,
                100,
                "raw_ym_funnel",
                ym_collect.FUNNEL_COLUMNS,
                lambda x, **_k: x,
                job_id=job_id,
            )
            job_id = res.get("job_id")
            if res["status"] == "success":
                break
            now_box[0] = now_box[0] + timedelta(seconds=601)
    else:

        def collect(*args: Any, **kwargs: Any) -> dict[str, Any]:
            args[4](Client(), datetime(2026, 11, 2, tzinfo=UTC))
            return {"status": "success"}

        monkeypatch.setattr(ym_collect, "_collect", collect)
        ym_collect._collect_report(
            "ym_finance_backfill_days", report_type, 100, "raw_ym_finance", [], lambda x: x
        )
    assert len(calls) == 4
    for body in calls:
        assert ("businessId" in body) != ("campaignId" in body)
        if report_type == "shows-sales":
            assert body["grouping"] == "OFFERS"
        if report_type == "shows-boost":
            assert body["attributionType"] == "CLICKS"


def test_product_resolution_recurses_into_orders(monkeypatch: pytest.MonkeyPatch) -> None:
    class Client:
        def offer_mappings(self, business_id: str) -> list[dict[str, Any]]:
            return [{"offer": {"offerId": "article"}, "mapping": {"marketSku": 123}}]

    rows = ym_collect._with_product_ids(Client(), [{"items": [{"offerId": "article"}]}])  # type: ignore[arg-type]
    assert rows[0]["items"][0]["marketSku"] == 123


def test_catalog_task_wires_fetch_and_parser(monkeypatch: pytest.MonkeyPatch) -> None:
    def collect(
        name: str, source: str, table: str, columns: Any, fetch: Any, parse: Any
    ) -> dict[str, Any]:
        assert name == "ym_offer_mappings_snapshot"
        assert parse is ym_collect.parse_offer_mappings
        assert callable(fetch)
        return {"status": "success"}

    monkeypatch.setattr(ym_collect, "_collect", collect)
    assert ym_collect.ym_offer_mappings_snapshot()["status"] == "success"


def test_business_wide_ads_are_not_assigned_to_one_of_multiple_shops(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Multi-shop business loads shows-boost at business level without raising ValueError."""
    captured: list[dict[str, Any]] = []

    class Client:
        def campaigns(self) -> list[dict[str, Any]]:
            return [{"id": 222, "business": {"id": 111}}, {"id": 333, "business": {"id": 111}}]

        def generate_and_fetch_report(self, kind: str, body: dict[str, Any]) -> list[Any]:
            assert kind == "shows-boost"
            return [
                {"SALE_CAMPAIGN_ID": "11263831", "date": "2026-11-01", "realCost": 300},
                {"SALE_CAMPAIGN_ID": "11263847", "date": "2026-11-01", "realCost": 300},
            ]

    def collect(*args: Any, **kwargs: Any) -> dict[str, Any]:
        captured.extend(args[4](Client(), datetime(2026, 11, 2, tzinfo=UTC)))
        return {}

    monkeypatch.setenv("YM_ALLOW_BUSINESS_WIDE_ADS", "false")
    monkeypatch.setattr(ym_collect, "YM_BUSINESS_ID", "111")
    monkeypatch.setattr(ym_collect, "YM_CAMPAIGN_ID", "222")
    monkeypatch.setattr(ym_collect, "YM_ACCOUNT_ID", "222")
    monkeypatch.setattr(ym_collect, "get_ch_client", lambda: object())
    monkeypatch.setattr(
        ym_collect,
        "get_watermark",
        lambda *_args, **_kwargs: datetime(2026, 11, 1, tzinfo=UTC),
    )
    monkeypatch.setattr(ym_collect, "_collect", collect)
    ym_collect._collect_report("ym_ads_recent", "shows-boost", 3, "raw_ym_ads", [], lambda x: x)
    assert len(captured) == 2
    assert all(r.get("_accountId") == "222" for r in captured)
    assert all(r.get("_businessId") == "111" for r in captured)
    parsed = ym_collect.parse_shows_boost_campaigns(
        captured, "run-1", "222", business_id="111", attribution_type="CLICKS"
    )
    assert len(parsed) == 2
    assert all(r["shop_id"] == "" for r in parsed)
    assert all(r["attribution_level"] == "business" for r in parsed)
    assert {r["campaign_id"] for r in parsed} == {"11263831", "11263847"}


def test_business_wide_ads_allowed_attributes_by_campaign_and_primary_shop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """shows-boost always routes business-level rows to primary_aid without shop duplication."""
    captured: list[dict[str, Any]] = []

    class Client:
        def campaigns(self) -> list[dict[str, Any]]:
            return [{"id": 222, "business": {"id": 111}}, {"id": 333, "business": {"id": 111}}]

        def generate_and_fetch_report(self, kind: str, body: dict[str, Any]) -> list[Any]:
            assert kind == "shows-boost"
            return [
                {"SALE_CAMPAIGN_ID": "222", "COST": 10},
                {"SALE_CAMPAIGN_ID": "333", "COST": 20},
                {"COST": 30},
            ]

    def collect(*args: Any, **kwargs: Any) -> dict[str, Any]:
        captured.extend(args[4](Client(), datetime(2026, 11, 2, tzinfo=UTC)))
        return {}

    monkeypatch.setenv("YM_ALLOW_BUSINESS_WIDE_ADS", "true")
    monkeypatch.setattr(ym_collect, "YM_BUSINESS_ID", "111")
    monkeypatch.setattr(ym_collect, "YM_ACCOUNT_ID", "222")
    monkeypatch.setattr(ym_collect, "get_ch_client", lambda: object())
    monkeypatch.setattr(
        ym_collect,
        "get_watermark",
        lambda *_args, **_kwargs: datetime(2026, 11, 1, tzinfo=UTC),
    )
    monkeypatch.setattr(ym_collect, "_collect", collect)

    # All shows-boost rows route to primary_aid (222 < 333) regardless of caller YM_CAMPAIGN_ID
    # and never match saleCampaignId against shop IDs.
    monkeypatch.setattr(ym_collect, "YM_CAMPAIGN_ID", "222")
    ym_collect._collect_report("ym_ads_recent", "shows-boost", 3, "raw_ym_ads", [], lambda x: x)
    assert [r.get("cost") for r in captured] == [10, 20, 30]
    assert all(r.get("_accountId") == "222" for r in captured)

    captured.clear()
    monkeypatch.setattr(ym_collect, "YM_CAMPAIGN_ID", "333")
    ym_collect._collect_report("ym_ads_recent", "shows-boost", 3, "raw_ym_ads", [], lambda x: x)
    assert [r.get("cost") for r in captured] == [10, 20, 30]
    assert all(r.get("_accountId") == "222" for r in captured)


def test_tariff_snapshot_builds_only_complete_offers(monkeypatch: pytest.MonkeyPatch) -> None:
    requests: list[dict[str, Any]] = []

    class Client:
        def offer_mappings(self, business_id: str) -> list[dict[str, Any]]:
            return [
                {
                    "offer": {
                        "offerId": "a",
                        "marketCategoryId": 5,
                        "weightDimensions": {"length": 10, "width": 20, "height": 30, "weight": 1},
                    }
                },
                {"offer": {"offerId": "incomplete"}},
            ]

        def offer_prices(self, campaign_id: str) -> list[dict[str, Any]]:
            return [{"offerId": "a", "price": {"value": 1000}}]

        def calculate_tariffs(
            self, campaign_id: str, offers: list[dict[str, Any]]
        ) -> list[dict[str, Any]]:
            requests.extend(offers)
            return [{"tariffs": [{"type": "FEE", "amount": 80}]}]

    def collect(*args: Any, **kwargs: Any) -> dict[str, Any]:
        rows = args[4](Client(), datetime.now(UTC))
        assert rows[0]["_offerId"] == "a"
        assert args[5](rows, run_id="r", account_id="a")[0]["fee"] == 80
        return {"status": "success"}

    monkeypatch.setattr(ym_collect, "_collect", collect)
    assert ym_collect.ym_tariff_quotes_snapshot()["status"] == "success"
    assert requests[0]["categoryId"] == 5 and requests[0]["price"] == 1000


def test_stats_backfill_splits_dates_and_does_not_advance_recent_watermark(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    windows: list[tuple[datetime, datetime]] = []

    class Client:
        def stats_orders(self, campaign_id: str, start: datetime, end: datetime) -> list[Any]:
            windows.append((start, end))
            return []

    def collect(*args: Any, **kwargs: Any) -> dict[str, Any]:
        assert kwargs["watermark"] is False
        args[4](Client(), datetime(2026, 11, 2, tzinfo=UTC))
        return {"status": "success", "rows": 0}

    monkeypatch.setattr(ym_collect, "_collect", collect)
    assert ym_collect.ym_order_stats_backfill_days(60)["status"] == "success"
    assert len(windows) == 3
    assert all((end - start).days <= 29 for start, end in windows)


@pytest.mark.parametrize("outage_days", [7, 30])
def test_recent_finance_recovers_from_initial_depth_after_outage(
    monkeypatch: pytest.MonkeyPatch, outage_days: int
) -> None:
    from datetime import timedelta

    now = datetime(2026, 11, 2, tzinfo=UTC)
    oldest = now - timedelta(days=outage_days)
    observed: list[tuple[str, str, int]] = []

    class Client:
        def campaigns(self) -> list[dict[str, Any]]:
            return [{"id": 222, "business": {"id": 111}}]

        def generate_and_fetch_report(self, report_type: str, body: dict[str, Any]) -> list[Any]:
            observed.append((report_type, body["dateFrom"], outage_days))
            return []

    monkeypatch.setattr(ym_collect, "YM_BUSINESS_ID", "111")
    monkeypatch.setattr(ym_collect, "YM_CAMPAIGN_ID", "222")
    monkeypatch.setattr(ym_collect, "YM_ACCOUNT_ID", "acct")
    monkeypatch.setattr(ym_collect, "get_ch_client", lambda: object())
    monkeypatch.setattr(
        ym_collect,
        "get_watermark",
        lambda *_args, **kwargs: now - timedelta(days=kwargs["initial_days"]),
    )
    monkeypatch.setattr(ym_collect, "normalize_report_row", lambda row: row)
    monkeypatch.setattr(ym_collect, "_with_product_ids", lambda _c, rows: rows)
    monkeypatch.setattr(ym_collect, "_client", lambda: Client())
    monkeypatch.setattr(ym_collect, "insert_rows", lambda *_: 0)
    monkeypatch.setattr(ym_collect, "lock_scope", lambda *_a, **_k: object())

    class Lock:
        def __enter__(self) -> Lock:
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def ensure_held(self) -> None:
            return None

    monkeypatch.setattr(ym_collect, "lock_scope", lambda *_a, **_k: Lock())
    monkeypatch.setattr(ym_collect, "get_redis_client", lambda: object())
    monkeypatch.setattr(ym_collect, "new_run_context", lambda: ("run", now))
    monkeypatch.setattr(ym_collect, "log_task_run", lambda *a, **k: None)
    monkeypatch.setattr(ym_collect, "set_watermark", lambda *a: None)
    monkeypatch.setattr(ym_collect, "_client", lambda: Client())
    monkeypatch.setattr(ym_collect, "_collect", lambda *a, **k: a[4](Client(), now))
    ym_collect._collect_report(
        "ym_finance_recent",
        "united-netting",
        outage_days,
        "raw_ym_finance",
        [],
        lambda *_a, **_k: [],
    )
    assert observed[0][1] <= oldest.date().isoformat()


def test_recent_report_reads_dataset_watermark_and_backfill_uses_requested_depth(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import date, timedelta

    watermarks: list[tuple[str, str]] = []
    bodies: list[dict[str, Any]] = []

    class Client:
        def campaigns(self) -> list[dict[str, Any]]:
            return [{"id": 222, "business": {"id": 111}}]

        def generate_and_fetch_report(self, kind: str, body: dict[str, Any]) -> list[Any]:
            bodies.append(body)
            return []

    def get_watermark(_ch: Any, source: str, account: str, *, initial_days: int = 2) -> datetime:
        watermarks.append((source, account))
        return datetime(2026, 10, 1, tzinfo=UTC)

    def collect(*args: Any, **kwargs: Any) -> dict[str, Any]:
        args[4](Client(), datetime(2026, 11, 2, tzinfo=UTC))
        return {"status": "success"}

    monkeypatch.setattr(ym_collect, "YM_BUSINESS_ID", "111")
    monkeypatch.setattr(ym_collect, "YM_CAMPAIGN_ID", "222")
    monkeypatch.setattr(ym_collect, "get_ch_client", lambda: object())
    monkeypatch.setattr(ym_collect, "get_watermark", get_watermark)
    monkeypatch.setattr(ym_collect, "_collect", collect)
    ym_collect._collect_report("ym_ads_recent", "shows-boost", 3, "raw_ym_ads", [], lambda x: x)
    assert watermarks == [("ym_ads", ym_collect.YM_ACCOUNT_ID)]
    assert bodies[0]["dateFrom"] == (date(2026, 10, 1) - timedelta(days=2)).isoformat()
    bodies.clear()
    watermarks.clear()
    monkeypatch.setattr(
        ym_collect,
        "get_watermark",
        lambda *_args: pytest.fail("backfill must not read recent watermark"),
    )
    ym_collect._collect_report(
        "ym_finance_backfill_days", "united-netting", 30, "raw_ym_finance", [], lambda x: x
    )
    assert bodies[0]["dateFrom"] == "2026-10-03"
    assert watermarks == []


def test_report_backfill_does_not_persist_recent_watermark(monkeypatch: pytest.MonkeyPatch) -> None:
    saved: list[tuple[str, str, datetime]] = []

    class FakeClient:
        def close(self) -> None:
            pass

    class FakeLock:
        def __enter__(self) -> FakeLock:
            return self

        def __exit__(self, *_: object) -> None:
            pass

        def ensure_held(self) -> None:
            pass

    monkeypatch.setattr(ym_collect, "_client", lambda: FakeClient())
    monkeypatch.setattr(ym_collect, "get_ch_client", lambda: object())
    monkeypatch.setattr(ym_collect, "get_redis_client", lambda: object())
    monkeypatch.setattr(ym_collect, "lock_scope", lambda *_args, **_kwargs: FakeLock())
    monkeypatch.setattr(ym_collect, "insert_rows", lambda *_: 0)
    monkeypatch.setattr(ym_collect, "set_watermark", lambda *args: saved.append(args[1:]))
    monkeypatch.setattr(ym_collect, "log_task_run", lambda *args, **kwargs: None)
    monkeypatch.setattr(ym_collect, "new_run_context", lambda: ("run", datetime.now(UTC)))
    monkeypatch.setattr(ym_collect, "normalize_report_row", lambda row: row)
    monkeypatch.setattr(ym_collect, "_with_product_ids", lambda _client, rows: rows)
    monkeypatch.setattr(ym_collect, "YM_BUSINESS_ID", "111")
    monkeypatch.setattr(ym_collect, "YM_CAMPAIGN_ID", "222")
    monkeypatch.setattr(ym_collect, "parse_shows_sales", lambda *args, **kwargs: [])

    class ReportClient:
        def generate_and_fetch_report(self, *_: Any, **__: Any) -> list[Any]:
            return []

        def campaigns(self) -> list[dict[str, Any]]:
            return [{"id": 222, "business": {"id": 111}}]

        def close(self) -> None:
            pass

    monkeypatch.setattr(ym_collect, "_client", lambda: ReportClient())
    ym_collect._collect_report(
        "ym_funnel_backfill_days", "shows-sales", 7, "raw_ym_funnel", [], lambda *_a, **_k: []
    )
    assert saved == []


def test_ym_backfill_pipeline_runs_all_stages_in_order(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, int]] = []
    monkeypatch.setattr(
        ym_collect,
        "ym_funnel_backfill_days",
        lambda days: calls.append(("collect", days)) or {"status": "success", "rows": 1},
    )
    monkeypatch.setattr(
        "app.tasks.transforms._run_transform",
        lambda days, task: calls.append(("transform", days)) or {"status": "success", "days": days},
    )
    monkeypatch.setattr(
        "app.tasks.marts._run_marts",
        lambda days, task: calls.append(("marts", days)) or {"status": "success", "days": days},
    )
    result = ym_collect.ym_backfill_pipeline("funnel", 30)
    assert result["status"] == "success"
    assert calls == [("collect", 30), ("transform", 30), ("marts", 30)]


def test_ym_backfill_pipeline_stops_on_collection_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ym_collect, "ym_finance_backfill_days", lambda _: {"status": "failed"})
    result = ym_collect.ym_backfill_pipeline("finance", 7)
    assert result == {"status": "failed", "stage": "collect", "collection": {"status": "failed"}}


def test_auto_review_replies_are_blocked_before_marketplace_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from collections import Counter

    monkeypatch.setattr(review_tasks, "_auto_reply_actions_enabled", lambda: False)
    monkeypatch.setattr(
        review_tasks, "load_settings", lambda *_: pytest.fail("must not read settings")
    )
    assert review_tasks.auto_reply(object(), "org", 10, Counter()) == 0


def test_fill_ym_names_enriches_offer_and_title_from_dim_product() -> None:
    class FakeResult:
        def __init__(self) -> None:
            self.result_rows = [("555", "OFFER-555", "Название из каталога")]

    class FakeCh:
        def query(self, _sql: str, parameters: dict[str, Any]) -> FakeResult:
            assert parameters["aid"] == "acct"
            return FakeResult()

    rows = [
        {"product_id": "555", "offer_id": "", "product_name": ""},
        {"product_id": "OFFER-555", "offer_id": "OFFER-555", "product_name": ""},
    ]
    review_tasks._fill_ym_names(FakeCh(), "acct", rows)
    assert rows[0] == {
        "product_id": "555",
        "offer_id": "OFFER-555",
        "product_name": "Название из каталога",
    }
    assert rows[1] == {
        "product_id": "555",
        "offer_id": "OFFER-555",
        "product_name": "Название из каталога",
    }


def test_two_shops_of_same_business_keep_isolated_watermarks_and_locks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    watermarks: dict[tuple[str, str], datetime] = {}
    locks_seen: list[tuple[str, str]] = []

    class FakeLock:
        def __enter__(self) -> FakeLock:
            return self

        def __exit__(self, *_: object) -> None:
            pass

        def ensure_held(self) -> None:
            pass

    def record_lock(_redis: Any, *, source: str, account_id: str, **_kwargs: Any) -> FakeLock:
        locks_seen.append((source, account_id))
        return FakeLock()

    class ReportClient:
        def generate_and_fetch_report(self, *_: Any, **__: Any) -> list[Any]:
            return []

        def campaigns(self) -> list[dict[str, Any]]:
            return [{"id": 222, "business": {"id": 111}}, {"id": 333, "business": {"id": 111}}]

        def close(self) -> None:
            pass

    monkeypatch.setattr(ym_collect, "_client", lambda: ReportClient())
    monkeypatch.setattr(ym_collect, "get_ch_client", lambda: object())
    monkeypatch.setattr(ym_collect, "get_redis_client", lambda: object())
    monkeypatch.setattr(ym_collect, "lock_scope", record_lock)
    monkeypatch.setattr(ym_collect, "insert_rows", lambda *_: 0)
    monkeypatch.setattr(ym_collect, "log_task_run", lambda *_a, **_kw: None)
    monkeypatch.setattr(ym_collect, "new_run_context", lambda: ("run", datetime.now(UTC)))
    monkeypatch.setattr(ym_collect, "normalize_report_row", lambda row: row)
    monkeypatch.setattr(ym_collect, "_with_product_ids", lambda _client, rows: rows)
    monkeypatch.setattr(ym_collect, "YM_BUSINESS_ID", "111")
    monkeypatch.setattr(
        ym_collect,
        "get_watermark",
        lambda _ch, source, account_id, **_kw: watermarks.get(
            (source, account_id), datetime(2026, 10, 29, tzinfo=UTC)
        ),
    )
    monkeypatch.setattr(
        ym_collect,
        "set_watermark",
        lambda _ch, source, account_id, ts: (
            watermarks.__setitem__((source, account_id), ts) or True
        ),
    )

    for shop_account, campaign_id in (("shop-101", "222"), ("shop-102", "333")):
        monkeypatch.setattr(ym_collect, "YM_ACCOUNT_ID", shop_account)
        monkeypatch.setattr(ym_collect, "YM_CAMPAIGN_ID", campaign_id)
        res = ym_collect._collect_report(
            "ym_finance_recent",
            "united-netting",
            2,
            "raw_ym_finance",
            [],
            lambda *_a, **_k: [],
        )
        assert res["status"] == "success"

    assert ("ym_finance", "shop-101") in locks_seen
    assert ("ym_finance", "shop-102") in locks_seen
    assert ("ym_finance", "shop-101") in watermarks
    assert ("ym_finance", "shop-102") in watermarks


def test_united_netting_and_services_write_all_three_tables(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defect 4: ym_finance_recent writes raw_ym_finance, raw_ym_netting_bonuses & services."""
    inserted: list[tuple[str, list[dict[str, Any]]]] = []

    class FullYmClient:
        def campaigns(self) -> list[dict[str, Any]]:
            return [{"id": 222, "business": {"id": 111}}]

        def generate_and_fetch_report(
            self, kind: str, body: dict[str, Any], **_kw: Any
        ) -> list[dict[str, Any]]:
            if kind == "united-netting":
                return [
                    {
                        "transactionDate": "2026-11-20",
                        "orderId": "12345",
                        "shopSku": "SKU1",
                        "transactionType": "Удержание",
                        "transactionSource": "Оплата услуг Маркета",
                        "paymentStatus": "Удержан",
                        "offerOrServiceName": "Размещение товарных предложений",
                        "amount": "-10.00",
                        "partnerId": "222",
                    },
                    {
                        "transactionDate": "2026-11-20",
                        "orderId": "12345",
                        "shopSku": "SKU1",
                        "transactionType": "Списание",
                        "transactionSource": "Скидка за участие в совместных акциях",
                        "paymentStatus": "Справочно: списан с баланса",
                        "bonusAccountYearMonth": "2026-11",
                        "offerOrServiceName": "Размещение",
                        "amount": "-100.00",
                        "partnerId": "222",
                    },
                ]
            return []

        def generate_and_fetch_multisheet_report(
            self, kind: str, body: dict[str, Any], **_kw: Any
        ) -> dict[str, list[dict[str, Any]]]:
            assert kind == "united-marketplace-services"
            return {
                "Размещение товаров и услуг": [
                    {
                        "Номер заказа или отгрузки": "12345",
                        "Ваш SKU": "SKU1",
                        "Дата и время оказания услуги": "2026-11-20",
                        "Стоимость услуги (AY = AK - AM + AS + AU - AV - AW - AX), ₽": "10.0",
                        "Скидка за участие в совместных акциях": "100.0",
                    }
                ]
            }

        def close(self) -> None:
            pass

    import contextlib

    @contextlib.contextmanager
    def noop_lock(*_a: Any, **_kw: Any) -> Any:
        yield type("Lock", (), {"ensure_held": staticmethod(lambda: None)})()

    monkeypatch.setattr(ym_collect, "_client", lambda: FullYmClient())
    monkeypatch.setattr(ym_collect, "get_ch_client", lambda: object())
    monkeypatch.setattr(ym_collect, "get_redis_client", lambda: object())
    monkeypatch.setattr(ym_collect, "lock_scope", noop_lock)
    monkeypatch.setattr(
        ym_collect,
        "insert_rows",
        lambda _ch, table, _cols, rows: inserted.append((table, list(rows))) or len(rows),
    )
    monkeypatch.setattr(ym_collect, "log_task_run", lambda *_a, **_kw: None)
    monkeypatch.setattr(ym_collect, "new_run_context", lambda: ("run", datetime.now(UTC)))
    monkeypatch.setattr(ym_collect, "ensure_ym_account_registered", lambda *_a: None)
    monkeypatch.setattr(ym_collect, "_with_product_ids", lambda _c, rows, **_k: rows)
    monkeypatch.setattr(
        ym_collect, "get_watermark", lambda *_a, **_kw: datetime(2026, 11, 18, tzinfo=UTC)
    )
    monkeypatch.setattr(ym_collect, "set_watermark", lambda *_a: True)
    monkeypatch.setattr(ym_collect, "YM_BUSINESS_ID", "111")
    monkeypatch.setattr(ym_collect, "YM_CAMPAIGN_ID", "222")
    monkeypatch.setattr(ym_collect, "YM_ACCOUNT_ID", "222")
    monkeypatch.setattr(
        ym_collect,
        "_get_ym_sync_settings",
        lambda *_a: {"enabled": True, "history_days": 3, "overlap_days": 1},
    )

    res = ym_collect.ym_finance_recent()
    assert res["status"] == "success"
    tables_written = {t for t, rows in inserted if rows}
    assert "raw_ym_finance" in tables_written
    assert "raw_ym_netting_bonuses" in tables_written
    assert "raw_ym_marketplace_services" in tables_written


def test_united_netting_windowed_flush_writes_bonuses_and_normalizes_shop_ids(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Windowed flush_window path writes raw_ym_netting_bonuses & normalizes .0 shop IDs."""
    inserted: list[tuple[str, list[dict[str, Any]]]] = []
    rebuilds: list[tuple[int, Any]] = []

    class WindowedYmClient:
        def campaigns(self) -> list[dict[str, Any]]:
            return [{"id": 217081369, "business": {"id": 111}}]

        def generate_and_fetch_report(
            self, kind: str, body: dict[str, Any], **_kw: Any
        ) -> list[dict[str, Any]]:
            if kind == "united-netting":
                return [
                    {
                        "Дата транзакции": "15.11.2026 00:00",
                        "Номер заказа или отгрузки": "64970429314",
                        "Ваш SKU": "TRE778",
                        "Тип транзакции": "Начисление",
                        "Источник транзакции": "Платёж покупателя",
                        "Статус": "Будет переведён по графику выплат",
                        "Сумма транзакции, ₽": "951.0",
                        "ID магазинов": "217081369.0",
                    },
                    {
                        "Дата транзакции": "15.11.2026 00:00",
                        "Номер заказа или отгрузки": "64970429314",
                        "Ваш SKU": "TRE778",
                        "Тип транзакции": "Начисление",
                        "Источник транзакции": "Баллы за скидку Маркета",
                        "Статус": "Справочно: пополнен баланс",
                        "Расчётный период": "2026-11",
                        "Сумма транзакции, ₽": "784.0",
                        "ID магазинов": "217081369, 217137327",
                    },
                ]
            return []

        def generate_and_fetch_multisheet_report(
            self, kind: str, body: dict[str, Any], **_kw: Any
        ) -> dict[str, list[dict[str, Any]]]:
            return {}

        def close(self) -> None:
            pass

    import contextlib

    @contextlib.contextmanager
    def noop_lock(*_a: Any, **_kw: Any) -> Any:
        yield type("Lock", (), {"ensure_held": staticmethod(lambda: None)})()

    monkeypatch.setattr(ym_collect, "_client", lambda: WindowedYmClient())
    monkeypatch.setattr(ym_collect, "get_ch_client", lambda: object())
    monkeypatch.setattr(ym_collect, "get_redis_client", lambda: object())
    monkeypatch.setattr(ym_collect, "lock_scope", noop_lock)
    monkeypatch.setattr(
        ym_collect,
        "insert_rows",
        lambda _ch, table, _cols, rows: inserted.append((table, list(rows))) or len(rows),
    )
    monkeypatch.setattr(ym_collect, "log_task_run", lambda *_a, **_kw: None)
    monkeypatch.setattr(ym_collect, "new_run_context", lambda: ("run", datetime.now(UTC)))
    monkeypatch.setattr(ym_collect, "ensure_ym_account_registered", lambda *_a: None)
    monkeypatch.setattr(ym_collect, "_with_product_ids", lambda _c, rows, **_k: rows)
    monkeypatch.setattr(
        ym_collect, "get_watermark", lambda *_a, **_kw: datetime(2026, 11, 10, tzinfo=UTC)
    )
    monkeypatch.setattr(ym_collect, "set_watermark", lambda *_a: True)
    monkeypatch.setattr(ym_collect, "REPORT_WINDOW_PAUSE_SECONDS", 0.0)
    monkeypatch.setattr(ym_collect, "YM_BUSINESS_ID", "111")
    monkeypatch.setattr(ym_collect, "YM_CAMPAIGN_ID", "217081369")
    monkeypatch.setattr(ym_collect, "YM_ACCOUNT_ID", "217081369")
    monkeypatch.setattr(
        ym_collect,
        "_get_ym_sync_settings",
        lambda *_a: {"enabled": True, "history_days": 30, "overlap_days": 2},
    )
    monkeypatch.setattr(
        ym_collect,
        "trigger_post_backfill_rebuild",
        lambda days, _r, *, start_day=None: rebuilds.append((days, start_day)),
    )

    res = ym_collect.ym_finance_recent()
    assert res["status"] == "success"
    assert res["bonus_rows"] > 0
    tables_written = {t for t, rows in inserted if rows}
    assert "raw_ym_finance" in tables_written
    assert "raw_ym_netting_bonuses" in tables_written
    assert rebuilds and rebuilds[0][1].isoformat() == "2026-11-15"


def test_ym_client_select_xlsx_sheet_for_united_netting() -> None:
    """XLSX united-netting must select Отчёт о платежах and skip Сводка."""
    from collectors.ym.client import YmClient

    sheets = {
        "Сводка": [{"ID магазинов": "217081369, 217137327"}],
        "Отчёт о платежах": [{"Тип транзакции": "Начисление", "Сумма транзакции, ₽": "100"}],
    }
    rows = YmClient._select_xlsx_sheet_rows(sheets, report_type="united-netting", sheet_name=None)
    assert len(rows) == 1
    assert rows[0]["Тип транзакции"] == "Начисление"

    # Fallback when sheet_name="netting_bonuses" is requested on an XLSX workbook
    bonus_rows = YmClient._select_xlsx_sheet_rows(
        sheets, report_type="united-netting", sheet_name="netting_bonuses"
    )
    assert len(bonus_rows) == 1
    assert bonus_rows[0]["Тип транзакции"] == "Начисление"


def test_ym_campaign_filter_handles_xlsx_scientific_notation() -> None:
    """XLSX scientific notation shop IDs (e.g. 2.17081369E8) must match target campaign."""
    assert ym_collect._normalize_campaign_id("2.17081369E8") == "217081369"
    assert ym_collect._normalize_campaign_id("217081369.0") == "217081369"
    assert ym_collect._normalize_campaign_id("217081369") == "217081369"
    assert ym_collect._row_matches_campaign({"ID магазинов": "2.17081369E8"}, "217081369") is True
    assert (
        ym_collect._row_matches_campaign(
            {"ID магазинов": "2.17081369E8, 2.17137327E8"}, "217081369"
        )
        is True
    )
    assert ym_collect._row_matches_campaign({"ID магазинов": "2.17137327E8"}, "217081369") is False


def test_ym_netting_bonuses_month_passes_campaign_and_filters_scientific_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ym_netting_bonuses_month omits campaignIds per TZ 3.0 and filters scientific IDs locally."""
    captured_bodies: list[dict[str, Any]] = []
    inserted: list[tuple[str, list[dict[str, Any]]]] = []

    class FakeClient:
        def __enter__(self) -> FakeClient:
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def generate_and_fetch_report(
            self, _report_type: str, body: dict[str, Any], *, sheet_name: str | None = None
        ) -> list[dict[str, Any]]:
            captured_bodies.append(dict(body))
            return [
                {
                    "ID магазинов": "2.17081369E8",
                    "Дата транзакции": "15.11.2026 10:00",
                    "Номер заказа или отгрузки": "6.4970429314E10",
                    "Ваш SKU": "TRE778",
                    "Сумма транзакции, ₽": "784.0",
                    "Тип транзакции": "Начисление",
                    "Источник транзакции": "Баллы за скидку Маркета",
                    "Статус": "Справочно: пополнен баланс",
                },
                {
                    "ID магазинов": "2.17137327E8",
                    "Дата транзакции": "15.11.2026 10:00",
                    "Номер заказа или отгрузки": "9.9999999999E10",
                    "Ваш SKU": "OTHER",
                    "Сумма транзакции, ₽": "500.0",
                    "Тип транзакции": "Начисление",
                    "Источник транзакции": "Баллы за скидку Маркета",
                    "Статус": "Справочно: пополнен баланс",
                },
            ]

        def close(self) -> None:
            return None

    import contextlib

    @contextlib.contextmanager
    def noop_lock(*_a: Any, **_kw: Any) -> Any:
        yield type("Lock", (), {"ensure_held": staticmethod(lambda: None)})()

    monkeypatch.setattr(ym_collect, "_client", lambda: FakeClient())
    monkeypatch.setattr(ym_collect, "YM_BUSINESS_ID", "111")
    monkeypatch.setattr(ym_collect, "YM_CAMPAIGN_ID", "217081369")
    monkeypatch.setattr(ym_collect, "YM_ACCOUNT_ID", "217081369")
    monkeypatch.setattr(ym_collect, "get_ch_client", lambda: object())
    monkeypatch.setattr(ym_collect, "get_redis_client", lambda: object())
    monkeypatch.setattr(ym_collect, "lock_scope", noop_lock)
    monkeypatch.setattr(ym_collect, "log_task_run", lambda *_a, **_kw: None)
    monkeypatch.setattr(ym_collect, "new_run_context", lambda: ("run", datetime.now(UTC)))
    monkeypatch.setattr(ym_collect, "ensure_ym_account_registered", lambda *_a: None)
    monkeypatch.setattr(ym_collect, "_with_product_ids", lambda _c, rows, **_k: rows)
    monkeypatch.setattr(
        ym_collect,
        "insert_rows",
        lambda _ch, table, _cols, rows: inserted.append((table, list(rows))) or len(rows),
    )

    res = ym_collect.ym_netting_bonuses_month(year=2026, month=11)
    assert res["status"] == "success"
    assert captured_bodies and "campaignIds" not in captured_bodies[0]
    assert captured_bodies[0]["businessId"] == 111
    assert captured_bodies[0]["monthOfYear"] == {"year": 2026, "month": 11}
    assert len(inserted) == 1
    assert inserted[0][0] == "raw_ym_netting_bonuses"
    assert len(inserted[0][1]) == 1
    assert inserted[0][1][0]["offer_id"] == "TRE778"
