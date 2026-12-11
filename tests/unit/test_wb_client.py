from __future__ import annotations

import sys
import time
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest

from collectors.wb import endpoints
from collectors.wb.client import WbApiClient

_WORKERS_DIR = str(Path(__file__).resolve().parents[2] / "workers")
if _WORKERS_DIR not in sys.path:
    sys.path.insert(0, _WORKERS_DIR)

from app.utils import watermarks  # noqa: E402


class _FakeAnalytics:
    def __init__(self, pages: dict[tuple[str, int], list[dict[str, Any]]]) -> None:
        self.pages = pages
        self.calls: list[dict[str, Any]] = []

    def post(self, path: str, headers: dict[str, str], json: dict[str, Any]) -> Any:
        assert path == endpoints.FUNNEL_PATH
        self.calls.append(json)
        period = json["selectedPeriod"]
        assert period["start"] == period["end"]
        products = self.pages.get((period["start"], json["offset"]), [])
        return {"data": {"products": products, "currency": "RUB"}}

    def close(self) -> None:
        pass


def test_funnel_daily_requests_each_day_and_paginates(monkeypatch: Any) -> None:
    monkeypatch.setattr(endpoints, "FUNNEL_PAGE_LIMIT", 2)
    fake = _FakeAnalytics(
        {
            ("2026-09-27", 0): [{"product": {"nmId": 1}}, {"product": {"nmId": 2}}],
            ("2026-09-27", 2): [{"product": {"nmId": 3}}],
            ("2026-09-28", 0): [{"product": {"nmId": 1}}],
        }
    )
    client = WbApiClient(statistics_token="s", analytics_token="a")
    client.analytics.close()
    client.analytics = fake  # type: ignore[assignment]

    records = client.funnel_daily(date(2026, 9, 27), date(2026, 9, 28))

    assert [r["product"]["nmId"] for r in records] == [1, 2, 3, 1]
    assert all(r["currency"] == "RUB" for r in records)
    assert [(c["selectedPeriod"]["start"], c["offset"]) for c in fake.calls] == [
        ("2026-09-27", 0),
        ("2026-09-27", 2),
        ("2026-09-28", 0),
    ]


class _FakeStocksAnalytics:
    def __init__(self, total: int) -> None:
        self.total = total
        self.calls: list[dict[str, Any]] = []

    def post(self, path: str, headers: dict[str, str], json: dict[str, Any]) -> Any:
        assert path == endpoints.STOCKS_PATH
        assert headers == {"Authorization": "a"}
        self.calls.append(json)
        end = min(json["offset"] + json["limit"], self.total)
        items = [{"chrtId": i} for i in range(json["offset"], end)]
        return {"data": {"items": items}}

    def close(self) -> None:
        pass


def test_stocks_use_analytics_report_and_paginate(monkeypatch: Any) -> None:
    monkeypatch.setattr(endpoints, "STOCKS_PAGE_LIMIT", 2)
    fake = _FakeStocksAnalytics(total=3)
    client = WbApiClient(statistics_token="s", analytics_token="a")
    client.analytics.close()
    client.analytics = fake  # type: ignore[assignment]

    records = client.stocks()

    assert [r["chrtId"] for r in records] == [0, 1, 2]
    assert [c["offset"] for c in fake.calls] == [0, 2]


def test_wb_format_date_from_uses_moscow_tz_regardless_of_local_tz(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TZ", "Europe/Warsaw")
    if hasattr(time, "tzset"):
        time.tzset()
    try:
        client = WbApiClient(statistics_token="s", analytics_token="a")
        dt_utc = datetime(2026, 10, 5, 22, 30, 0, tzinfo=UTC)
        # 22:30 UTC == 01:30 MSK on 2026-10-06
        assert client._format_date_from(dt_utc, flag=0) == "2026-10-06T01:30:00"
        assert client._format_date_from(dt_utc, flag=1) == "2026-10-06"
        client.close()
    finally:
        monkeypatch.delenv("TZ", raising=False)
        if hasattr(time, "tzset"):
            time.tzset()


def test_set_watermark_passes_utc_aware_datetime(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TZ", "Europe/Warsaw")
    if hasattr(time, "tzset"):
        time.tzset()
    try:
        ch = MagicMock()
        ch.query.return_value.result_rows = [(datetime(2026, 10, 1, 0, 0, tzinfo=UTC),)]
        monkeypatch.setattr(watermarks, "observe_watermark", lambda **_kw: None)

        warsaw_dt = datetime(2026, 10, 5, 12, 0, tzinfo=ZoneInfo("Europe/Warsaw"))
        ok = watermarks.set_watermark(ch, "wb_sales", "acc1", warsaw_dt)

        assert ok is True
        ch.command.assert_called_once()
        written_ts = ch.command.call_args.kwargs["parameters"]["watermark_ts"]
        assert written_ts.tzinfo == UTC
        assert written_ts == warsaw_dt.astimezone(UTC)
    finally:
        monkeypatch.delenv("TZ", raising=False)
        if hasattr(time, "tzset"):
            time.tzset()


class _FakeAdvertV3:
    def __init__(self, pages: dict[str, dict[str, Any]]) -> None:
        self.pages = pages
        self.calls: list[dict[str, Any]] = []

    def get(
        self, path: str, headers: dict[str, str], params: dict[str, Any] | None = None
    ) -> Any:
        assert path == endpoints.ADVERT_LIST_PATH
        assert headers == {"Authorization": "p"}
        params = params or {}
        self.calls.append(dict(params))
        return self.pages.get(str(params.get("next") or ""), {"adverts": [], "next": ""})

    def close(self) -> None:
        pass


def test_promotion_campaigns_uses_v3_pagination(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(endpoints, "ADVERT_LIST_PAGE_LIMIT", 2)
    fake = _FakeAdvertV3(
        {
            "": {
                "adverts": [{"advertId": 101}, {"advertId": 102}],
                "next": "cursor-2",
            },
            "cursor-2": {
                "adverts": [{"advertId": 103}],
                "next": "",
            },
        }
    )
    client = WbApiClient(statistics_token="s", analytics_token="a", promotion_token="p")
    client.advert.close()
    client.advert = fake  # type: ignore[assignment]

    campaigns = client.promotion_campaigns()

    assert [c["advertId"] for c in campaigns] == [101, 102, 103]
    assert fake.calls == [{"limit": 2}, {"limit": 2, "next": "cursor-2"}]
    client.close()
