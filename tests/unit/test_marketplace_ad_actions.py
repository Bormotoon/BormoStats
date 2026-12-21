"""Unit tests for Track 2B marketplace ad action & cluster adapters (WB, Ozon, YM)."""

from __future__ import annotations

from datetime import date
from typing import Any

import httpx
import pytest

from collectors.marketplace_actions import (
    ActionResult,
    OzonAdsActionsClient,
    WbActionsClient,
    YmActionsClient,
)
from collectors.ozon import endpoints as ozon_endpoints
from collectors.ozon.performance_actions import (
    OzonAdsActionsClient as DirectOzonAdsActionsClient,
)
from collectors.ozon.performance_actions import (
    micro_rub_to_rub,
    rub_to_micro_rub,
)
from collectors.wb import endpoints as wb_endpoints
from collectors.wb.client import WbApiClient
from collectors.wb.parsers import parse_wb_ad_clusters


class _FakeHttp:
    def __init__(self, handler: Any) -> None:
        self.handler = handler
        self.calls: list[tuple[str, str, dict[str, Any] | None, dict[str, Any] | None, Any]] = []

    def get(
        self,
        path: str,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
    ) -> Any:
        self.calls.append(("GET", path, headers, params, None))
        return self.handler("GET", path, headers, params, None)

    def post(
        self,
        path: str,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        json: Any = None,
    ) -> Any:
        self.calls.append(("POST", path, headers, params, json))
        return self.handler("POST", path, headers, params, json)

    def put(
        self,
        path: str,
        headers: dict[str, str] | None = None,
        json: Any = None,
    ) -> Any:
        self.calls.append(("PUT", path, headers, None, json))
        return self.handler("PUT", path, headers, None, json)

    def patch(
        self,
        path: str,
        headers: dict[str, str] | None = None,
        json: Any = None,
    ) -> Any:
        self.calls.append(("PATCH", path, headers, None, json))
        return self.handler("PATCH", path, headers, None, json)

    def close(self) -> None:
        pass


def _status_error(method: str, url: str, status: int, text: str = "") -> httpx.HTTPStatusError:
    req = httpx.Request(method, url)
    resp = httpx.Response(status_code=status, request=req, text=text)
    return httpx.HTTPStatusError(f"HTTP {status}", request=req, response=resp)


# ---------------------------------------------------------------------------
# Wildberries
# ---------------------------------------------------------------------------


def test_wb_ad_endpoints_defined() -> None:
    assert wb_endpoints.ADVERT_PAUSE_PATH == "/adv/v0/pause"
    assert wb_endpoints.ADVERT_START_PATH == "/adv/v0/start"
    assert wb_endpoints.ADVERT_AUTO_SET_EXCLUDED_PATH == "/adv/v1/auto/set-excluded"
    assert wb_endpoints.ADVERT_SEARCH_SET_EXCLUDED_PATH == "/adv/v1/search/set-excluded"
    assert wb_endpoints.ADVERT_AUTO_STAT_WORDS_PATH == "/adv/v2/auto/stat-words"
    assert wb_endpoints.ADVERT_NORMQUERY_STATS_PATH == "/adv/v0/normquery/stats"
    assert wb_endpoints.ADVERT_NORMQUERY_LIST_PATH == "/adv/v0/normquery/list"


def test_wb_promotion_cluster_stats_chunks_windows_and_items() -> None:
    def handler(
        method: str, path: str, headers: Any, params: Any, body: dict[str, Any] | None
    ) -> Any:
        assert method == "POST"
        assert path == wb_endpoints.ADVERT_NORMQUERY_STATS_PATH
        assert headers == {"Authorization": "promo-tok"}
        assert body is not None
        return {
            "stats": [
                {
                    "advert_id": item["advert_id"],
                    "nm_id": item.get("nm_id", 0),
                    "stats": [{"norm_query": "test", "views": 100, "clicks": 5}],
                }
                for item in body["items"]
            ]
        }

    client = WbApiClient(statistics_token="s", analytics_token="a", promotion_token="promo-tok")
    client.advert.close()
    fake = _FakeHttp(handler)
    client.advert = fake  # type: ignore[assignment]

    # 105 unique items + duplicate, over 35 days -> 2 date windows x 2 item batches = 4 calls
    items: list[tuple[int, int]] = [(100 + i, 5000 + i) for i in range(105)]
    items.append((100, 5000))  # duplicate must be deduplicated
    rows = client.promotion_cluster_stats(items, date(2026, 10, 1), date(2026, 11, 4))

    assert len(fake.calls) == 4
    assert len(rows) == 210
    assert fake.calls[0][4]["from"] == "2026-10-01"
    assert fake.calls[0][4]["to"] == "2026-10-31"
    assert fake.calls[2][4]["from"] == "2026-11-01"
    assert fake.calls[2][4]["to"] == "2026-11-04"
    assert len(fake.calls[0][4]["items"]) == 100
    assert len(fake.calls[1][4]["items"]) == 5

    # Empty or invalid date range returns [] without HTTP calls
    assert client.promotion_cluster_stats([], date(2026, 10, 1), date(2026, 10, 2)) == []
    assert client.promotion_cluster_stats([(1, 2)], date(2026, 10, 5), date(2026, 10, 1)) == []
    assert len(fake.calls) == 4
    client.close()


def test_parse_wb_ad_clusters_nested_flat_and_partial_payloads() -> None:
    records: list[dict[str, Any]] = [
        {
            "advert_id": 777,
            "nm_id": 888,
            "stats": [
                {
                    "norm_query": "кроссовки беговые",
                    "cluster_id": "cl-1",
                    "date": "2026-10-12",
                    "views": 1200,
                    "clicks": 36,
                    "atbs": 6,
                    "orders": 3,
                    "sum": 420.5,
                    "revenue": 6900.0,
                    "avg_pos": 3.4,
                    "bid": 240.0,
                    "excluded": False,
                },
                {
                    "norm_query": "дешевые тапки",
                    "views": 600,
                    "clicks": 2,
                    "sum": 310.0,
                    "bid_kopecks": 15000,
                    "excluded": True,
                },
            ],
        },
        {
            "advertId": 778,
            "nmId": 999,
            "day": "2026-10-13",
            "normQuery": "кеды мужские",
            "impressions": 400,
            "clicks": 10,
            "addsToCart": 1,
            "ordersCount": 0,
            "cost": float("nan"),
            "revenue": -5.0,
            "avgPos": 8.5,
            "currentBid": 185.5,
            "status": "active",
        },
        {
            "advert_id": 779,
            "excluded": ["минус фраза"],
        },
        # Invalid/partial records that must be safely skipped
        {},
        {"advert_id": 780},
    ]

    rows = parse_wb_ad_clusters(
        records,
        run_id="run-1",
        account_id="wb-acc-1",
        default_day=date(2026, 10, 11),
    )

    assert len(rows) == 4
    first, second, third, fourth = rows

    assert first["campaign_id"] == "777"
    assert first["product_id"] == "888"
    assert first["cluster_id"] == "cl-1"
    assert first["norm_query"] == "кроссовки беговые"
    assert first["day"] == date(2026, 10, 12)
    assert first["impressions"] == 1200
    assert first["clicks"] == 36
    assert first["adds_to_cart"] == 6
    assert first["orders"] == 3
    assert first["cost"] == 420.5
    assert first["revenue"] == 6900.0
    assert first["avg_pos"] == 3.4
    assert first["current_bid"] == 240.0
    assert first["status"] == "active"

    assert second["cluster_id"] == "дешевые тапки"
    assert second["day"] == date(2026, 10, 11)
    assert second["current_bid"] == 150.0
    assert second["status"] == "excluded"

    assert third["campaign_id"] == "778"
    assert third["cost"] == 0.0
    assert third["revenue"] == 0.0
    assert third["current_bid"] == 185.5

    assert fourth["campaign_id"] == "779"
    assert fourth["norm_query"] == "минус фраза"
    assert fourth["status"] == "excluded"

    assert parse_wb_ad_clusters([], run_id="r", account_id="a") == []


def test_wb_actions_client_cpm_minus_phrases_pause_and_start() -> None:
    def handler(method: str, path: str, headers: Any, params: Any, body: Any) -> Any:
        assert headers == {"Authorization": "promo"}
        if path == wb_endpoints.ADVERT_PAUSE_PATH:
            assert method == "GET"
            assert params == {"id": 42}
            return None
        if path == wb_endpoints.ADVERT_START_PATH:
            assert method == "GET"
            assert params == {"id": 42}
            return {"status": "started"}
        if path in {
            wb_endpoints.ADVERT_AUTO_SET_EXCLUDED_PATH,
            wb_endpoints.ADVERT_SEARCH_SET_EXCLUDED_PATH,
        }:
            assert method == "POST"
            assert params == {"id": 42}
            return {"excluded": body["excluded"]}
        if path == wb_endpoints.BIDS_PATH:
            assert method == "PATCH"
            return {"ok": True}
        raise AssertionError(f"unexpected call {method} {path}")

    with WbActionsClient(promotion_token="promo") as wb:
        wb._advert.close()
        fake = _FakeHttp(handler)
        wb._advert = fake  # type: ignore[assignment]

        bid_res = wb.set_bid(advert_id=42, nm_id=1001, bid_kopecks=25000, placement="combined")
        assert bid_res.ok

        auto_res = wb.set_minus_phrases(42, ["  плохая фраза ", "плохая фраза", "другая"])
        assert auto_res.ok
        assert fake.calls[1][1] == wb_endpoints.ADVERT_AUTO_SET_EXCLUDED_PATH
        assert fake.calls[1][4] == {"excluded": ["плохая фраза", "другая"]}

        search_res = wb.set_minus_phrases(42, ["слово"], campaign_type="search")
        assert search_res.ok
        assert fake.calls[2][1] == wb_endpoints.ADVERT_SEARCH_SET_EXCLUDED_PATH

        bad_type = wb.set_minus_phrases(42, ["слово"], campaign_type="unknown")
        assert not bad_type.ok
        assert bad_type.status_code == 400
        assert "unsupported" in bad_type.body

        pause_res = wb.pause_campaign(42)
        assert pause_res.ok
        assert pause_res.status_code == 200

        start_res = wb.start_campaign(42)
        assert start_res.ok


# ---------------------------------------------------------------------------
# Ozon Performance
# ---------------------------------------------------------------------------


def test_ozon_performance_reexport_and_micro_rub_conversion() -> None:
    assert OzonAdsActionsClient is DirectOzonAdsActionsClient
    assert ozon_endpoints.PERFORMANCE_CAMPAIGN_ACTIVATE_PATH == (
        "/api/client/campaign/{campaign_id}/activate"
    )
    assert ozon_endpoints.PERFORMANCE_CAMPAIGN_DEACTIVATE_PATH == (
        "/api/client/campaign/{campaign_id}/deactivate"
    )
    assert ozon_endpoints.PERFORMANCE_CAMPAIGN_PRODUCTS_PATH == (
        "/api/client/campaign/{campaign_id}/products"
    )
    assert "stop_words" in ozon_endpoints.PERFORMANCE_CAMPAIGN_SEARCH_STOP_WORDS_PATH

    assert rub_to_micro_rub(15.25) == 15_250_000
    assert rub_to_micro_rub(0.01) == 10_000
    assert micro_rub_to_rub(15_250_000) == pytest.approx(15.25)


def test_ozon_ads_actions_oauth_caching_401_refresh_bids_budget_and_status() -> None:
    tokens = iter(["tok-1", "tok-2"])
    rejected_once = {"done": False}

    def handler(method: str, path: str, headers: Any, params: Any, body: Any) -> Any:
        if path == ozon_endpoints.PERFORMANCE_TOKEN_PATH:
            assert method == "POST"
            assert body == {
                "client_id": "perf-id",
                "client_secret": "perf-sec",
                "grant_type": "client_credentials",
            }
            return {"access_token": next(tokens), "expires_in": 1800}

        if (
            path.endswith("/products")
            and headers["Authorization"] == "Bearer tok-1"
            and not rejected_once["done"]
        ):
            rejected_once["done"] = True
            raise _status_error(method, f"https://api-performance.ozon.ru{path}", 401, "expired")

        assert headers["Authorization"] in {"Bearer tok-1", "Bearer tok-2"}
        return {"ok": True}

    with OzonAdsActionsClient(client_id="perf-id", client_secret="perf-sec") as ozon:
        ozon._http.close()
        fake = _FakeHttp(handler)
        ozon._http = fake  # type: ignore[assignment]

        # 1) CPC bid (first call triggers 401 -> refresh -> retry succeeds)
        cpc_res = ozon.set_product_bids(
            "9001",
            [{"sku": "123456", "bid": 15.25, "bid_mode": "cpc"}],
        )
        assert cpc_res.ok
        assert [c[1] for c in fake.calls].count(ozon_endpoints.PERFORMANCE_TOKEN_PATH) == 2
        put_calls = [c for c in fake.calls if c[0] == "PUT"]
        assert put_calls[-1][1] == "/api/client/campaign/9001/products"
        assert put_calls[-1][4] == {"bids": [{"sku": "123456", "bid": 15_250_000}]}

        # 2) CPM bid reuses cached tok-2 (still only 2 token calls total)
        cpm_res = ozon.set_product_bids("9002", [("654321", 249.9)], bid_mode="cpm")
        assert cpm_res.ok
        assert [c[1] for c in fake.calls].count(ozon_endpoints.PERFORMANCE_TOKEN_PATH) == 2
        put_calls = [c for c in fake.calls if c[0] == "PUT"]
        assert put_calls[-1][4] == {"bids": [{"sku": "654321", "bid": 249_900_000}]}

        # 3) Unsupported bid_mode rejected explicitly
        bad_mode = ozon.set_product_bids("9002", [("654321", 10.0)], bid_mode="cpa")
        assert not bad_mode.ok
        assert bad_mode.status_code == 400
        assert bad_mode.body.startswith("unsupported:")

        # 4) Daily budget in micro-RUB
        budget_res = ozon.set_daily_budget("9001", 1500.50)
        assert budget_res.ok
        patch_calls = [c for c in fake.calls if c[0] == "PATCH"]
        assert patch_calls[-1][1] == "/api/client/campaign/9001"
        assert patch_calls[-1][4] == {"dailyBudget": 1_500_500_000}

        # 5) Activate / Deactivate
        assert ozon.activate_campaign("9001").ok
        assert ozon.deactivate_campaign("9001").ok
        post_paths = [c[1] for c in fake.calls if c[0] == "POST"]
        assert "/api/client/campaign/9001/activate" in post_paths
        assert "/api/client/campaign/9001/deactivate" in post_paths


def test_ozon_ads_actions_stop_words_explicit_unsupported() -> None:
    def handler(method: str, path: str, headers: Any, params: Any, body: Any) -> Any:
        if path == ozon_endpoints.PERFORMANCE_TOKEN_PATH:
            return {"access_token": "tok", "expires_in": 1800}
        if path.endswith("/search_promo/stop_words"):
            raise _status_error(
                "POST",
                f"https://api-performance.ozon.ru{path}",
                400,
                "stopWords deprecated for campaign",
            )
        return {}

    with OzonAdsActionsClient(client_id="cid", client_secret="sec") as ozon:
        ozon._http.close()
        fake = _FakeHttp(handler)
        ozon._http = fake  # type: ignore[assignment]

        # Incompatible campaign type returns explicit unsupported without HTTP call
        res_type = ozon.set_search_stop_words("9001", "123", ["минус"], adv_object_type="SKU")
        assert not res_type.ok
        assert res_type.status_code == 400
        assert res_type.body.startswith("unsupported:")
        assert len(fake.calls) == 0

        # API 400/404/405 for unspecified type also converts to explicit unsupported
        res_api = ozon.set_search_stop_words("9001", "123", ["минус"])
        assert not res_api.ok
        assert res_api.status_code == 400
        assert res_api.body.startswith("unsupported:")


def test_ozon_ads_actions_unconfigured_returns_failure() -> None:
    with OzonAdsActionsClient() as ozon:
        assert not ozon.configured
        res = ozon.set_product_bids("1", [("123", 10.0)])
        assert isinstance(res, ActionResult)
        assert not res.ok


# ---------------------------------------------------------------------------
# Yandex Market parity
# ---------------------------------------------------------------------------


def test_ym_actions_bids_and_explicit_unsupported_parity() -> None:
    def handler(method: str, path: str, headers: Any, params: Any, body: Any) -> Any:
        assert method == "PUT"
        assert path == "/v2/businesses/biz-1/bids"
        assert body == {"bids": [{"sku": "offer-1", "bid": 1250}]}
        return {"status": "OK"}

    with YmActionsClient(api_key="ym-key", business_id="biz-1") as ym:
        ym._http.close()
        fake = _FakeHttp(handler)
        ym._http = fake  # type: ignore[assignment]

        ok_res = ym.set_bids([("offer-1", 12.5)])
        assert ok_res.ok

        bad_low = ym.set_bids([("offer-1", 0.49)])
        assert not bad_low.ok

        pause_res = ym.pause_campaign("camp-1")
        assert not pause_res.ok
        assert pause_res.status_code == 0
        assert pause_res.body.startswith("unsupported:")

        start_res = ym.start_campaign("camp-1")
        assert not start_res.ok
        assert start_res.status_code == 0
        assert start_res.body.startswith("unsupported:")

        minus_res = ym.set_minus_phrases("camp-1", ["слово"])
        assert not minus_res.ok
        assert minus_res.status_code == 0
        assert minus_res.body.startswith("unsupported:")

        # Unsupported methods must never trigger HTTP requests
        assert len(fake.calls) == 1
