"""Unit tests for competitor crawl statistics, crawl logs, and review signals API."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from backend.app.api.v1.competitor_observability import (
    ReviewSignalsRequest,
    compute_review_signals,
    get_crawl_logs,
    get_crawl_stats,
)


class _FakeQueryResult:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self.result_rows = rows


class _FakeChClient:
    def __init__(self, query_results: list[list[tuple[Any, ...]]] | None = None) -> None:
        self._query_results = list(query_results or [])
        self.queries: list[tuple[str, dict[str, Any]]] = []

    def query(self, sql: str, parameters: dict[str, Any] | None = None) -> _FakeQueryResult:
        self.queries.append((sql, dict(parameters or {})))
        rows = self._query_results.pop(0) if self._query_results else []
        return _FakeQueryResult(rows)


@pytest.mark.parametrize("mp", ["all", "wb", "ozon", "ym"])
def test_crawl_stats_and_logs_api_parity(mp: str) -> None:
    fake_auth: Any = SimpleNamespace(organization_id="org-1")
    ch_stats: Any = _FakeChClient(
        query_results=[
            [("wb", "public_http", "success", 3, 30, 30, 0, 210.5, "2026-12-24 08:00:00")],
            [
                (
                    "run-1",
                    "wb",
                    "tasks.competitor_collect.wb_product_cards",
                    "public_http",
                    "2026-12-24 08:00:00",
                    "2026-12-24 08:00:01",
                    210,
                    10,
                    10,
                    0,
                    "success",
                    "{}",
                    "[]",
                )
            ],
        ]
    )
    stats_resp = get_crawl_stats(ch_stats, fake_auth, marketplace=mp, days=7, limit=20)
    assert stats_resp["marketplace"] == mp
    assert "settings" in stats_resp
    summary = stats_resp["summary"]
    recent_runs = stats_resp["recent_runs"]
    assert isinstance(summary, list) and len(summary) == 1
    assert isinstance(recent_runs, list) and len(recent_runs) == 1

    ch_logs: Any = _FakeChClient(
        query_results=[
            [
                (
                    "2026-12-24 08:00:00",
                    "run-1",
                    "ozon",
                    "public_curl_cffi",
                    "product",
                    "555001",
                    200,
                    "ok",
                    145,
                    1,
                    "",
                )
            ]
        ]
    )
    logs_resp = get_crawl_logs(
        ch_logs,
        fake_auth,
        marketplace=mp,
        run_id=None,
        outcome=None,
        target_id=None,
        limit=50,
        offset=0,
    )
    assert logs_resp["marketplace"] == mp
    items = logs_resp["items"]
    assert isinstance(items, list) and len(items) == 1

    sig_resp = compute_review_signals(
        ReviewSignalsRequest(
            reviews=[{"marketplace": "wb", "rating": 5, "text": "Ок", "created_at": "2026-12-24"}]
        ),
        fake_auth,
    )
    assert sig_resp["sample_size"] == 1


@pytest.mark.parametrize(
    ("mp", "wallet_kind"),
    [("wb", "wb_wallet"), ("ozon", "ozon_card"), ("ym", "yandex_pay")],
)
def test_extension_competitor_price_mirrors_and_logs_observability(
    monkeypatch: pytest.MonkeyPatch,
    mp: str,
    wallet_kind: str,
) -> None:
    from backend.app.api.v1 import extension as ext_api
    from backend.app.models.extension import CompetitorPrice

    inserted: list[tuple[str, list[str], list[list[Any]]]] = []

    class _InsertCh:
        def insert(
            self,
            table: str,
            data: list[list[Any]],
            column_names: list[str] | None = None,
        ) -> None:
            inserted.append((table, list(column_names or []), data))

    monkeypatch.setattr(ext_api, "_check_accounts", lambda *_a, **_kw: None)
    monkeypatch.setenv("COMPETITOR_CRAWL_LOGGING_ENABLED", "true")

    item = CompetitorPrice(
        account_id="default",
        marketplace=mp,
        competitor_product_id="123456",
        competitor_name="Термокружка",
        price_rub=1200.0,
        price_wallet_rub=1090.0,
        price_wallet_kind=wallet_kind,
        price_old_rub=1500.0,
    )
    res = ext_api.receive_competitor_price(
        [item], _InsertCh(), SimpleNamespace(organization_id="org-1")
    )  # type: ignore[arg-type]
    assert res.inserted == 1

    tables = [t for t, _, _ in inserted]
    assert tables == [
        "raw_competitor_price_tracker",
        "raw_competitor_prices",
        "raw_competitor_crawl_runs",
        "raw_competitor_crawl_logs",
    ]
    prices_cols = inserted[1][1]
    prices_row = inserted[1][2][0]
    assert prices_row[prices_cols.index("price_wallet_rub")] == 1090.0
    assert prices_row[prices_cols.index("price_wallet_kind")] == wallet_kind
    assert prices_row[prices_cols.index("source_tier")] == "browser_extension"
