"""Unit tests for JsonHttpClient CircuitBreaker on 4xx and YM catalog caching."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest

_WORKERS_DIR = str(Path(__file__).resolve().parents[2] / "workers")
if _WORKERS_DIR not in sys.path:
    sys.path.insert(0, _WORKERS_DIR)

from app.tasks import ym_collect  # noqa: E402

from collectors.common.http_client import JsonHttpClient  # noqa: E402


def _make_client(
    status_code: int, *, marketplace: str = "wb", threshold: int = 2
) -> JsonHttpClient:
    client = JsonHttpClient(
        "https://example.test",
        marketplace=marketplace,
        max_attempts=1,
        circuit_failure_threshold=threshold,
    )
    req = httpx.Request("GET", "https://example.test/v1/test")
    resp = httpx.Response(status_code, request=req, json={"error": "err"})
    client._client.request = MagicMock(return_value=resp)  # type: ignore[method-assign]
    return client


def test_circuit_breaker_ignores_client_4xx_except_429_and_ym_420() -> None:
    c_404 = _make_client(404, marketplace="wb", threshold=1)
    with pytest.raises(httpx.HTTPStatusError):
        c_404.get("/v1/test")
    assert c_404._failure_count == 0
    assert c_404._open_until is None

    c_420_wb = _make_client(420, marketplace="wb", threshold=1)
    with pytest.raises(httpx.HTTPStatusError):
        c_420_wb.get("/v1/test")
    assert c_420_wb._failure_count == 0

    c_420_ym = _make_client(420, marketplace="ym", threshold=1)
    with pytest.raises(httpx.HTTPStatusError):
        c_420_ym.get("/v1/test")
    assert c_420_ym._failure_count == 1
    assert c_420_ym._open_until is not None

    c_429 = _make_client(429, marketplace="wb", threshold=1)
    with pytest.raises(httpx.HTTPStatusError):
        c_429.get("/v1/test")
    assert c_429._failure_count == 1
    assert c_429._open_until is not None


def test_ym_with_product_ids_uses_ch_cache_before_api(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ym_collect, "_business_id", lambda: "biz1")
    ch = MagicMock()
    ch.query.return_value = SimpleNamespace(result_rows=[("OFF-1", 555001, 250.0)])
    client = MagicMock()

    out = ym_collect._with_product_ids(
        client,
        [{"offerId": "OFF-1", "count": 2}],
        ch_client=ch,
        account_id="acc1",
    )

    client.offer_mappings.assert_not_called()
    assert out[0]["marketSku"] == 555001
    assert out[0]["purchasePrice"] == {"value": 250.0}


def test_ym_with_product_ids_falls_back_to_api_when_ch_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ym_collect, "_business_id", lambda: "biz1")
    ch = MagicMock()
    ch.query.return_value = SimpleNamespace(result_rows=[])
    client = MagicMock()
    client.offer_mappings.return_value = [
        {
            "offer": {"offerId": "OFF-2", "purchasePrice": {"value": 300}},
            "mapping": {"marketSku": 777},
        }
    ]

    out = ym_collect._with_product_ids(
        client,
        [{"offerId": "OFF-2"}],
        ch_client=ch,
        account_id="acc1",
    )

    client.offer_mappings.assert_called_once_with("biz1")
    assert out[0]["marketSku"] == 777
