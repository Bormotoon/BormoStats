"""Worker tests for WB and Ozon FBO/FBW + FBS/rFBS stock snapshot tasks."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from app.tasks import ozon_collect, wb_collect


class _FakeWorkerCH:
    def __init__(self, query_rows: list[tuple[Any, ...]] | None = None) -> None:
        self.inserted: list[tuple[str, list[str], list[list[Any]]]] = []
        self.query_rows = query_rows or []

    def insert(
        self, table: str, data: list[list[Any]], column_names: list[str] | None = None
    ) -> None:
        self.inserted.append((table, list(column_names or []), data))

    def query(self, sql: str, parameters: dict[str, Any] | None = None) -> Any:
        class _Res:
            def __init__(self, rows: list[tuple[Any, ...]]) -> None:
                self.result_rows = rows

        if "dim_product" in sql:
            return _Res(self.query_rows)
        return _Res([])

    def command(self, sql: str, parameters: dict[str, Any] | None = None) -> None:
        pass


def _patch_runtime(monkeypatch: pytest.MonkeyPatch, ch: _FakeWorkerCH) -> None:
    from types import SimpleNamespace

    fake_snap = {
        "wb": SimpleNamespace(
            available=True,
            source="env",
            account_ids=("wb-acc-1",),
            values={"WB_TOKEN_ANALYTICS": "t"},
            permits=lambda *_a: True,
        ),
        "ozon": SimpleNamespace(
            available=True,
            source="env",
            account_ids=("ozon-acc-1",),
            values={"OZON_CLIENT_ID": "1", "OZON_API_KEY": "k"},
            permits=lambda *_a: True,
        ),
    }
    monkeypatch.setattr(wb_collect.credentials, "snapshot", lambda *_a, **_kw: fake_snap)
    monkeypatch.setattr(wb_collect, "get_ch_client", lambda: ch)
    monkeypatch.setattr(
        wb_collect, "get_dataset_sync_settings", lambda *_a, **_kw: {"enabled": True}
    )
    monkeypatch.setattr(
        wb_collect, "ensure_marketplace_account_registered", lambda *_a, **_kw: None
    )
    monkeypatch.setattr(ozon_collect, "get_ch_client", lambda: ch)
    monkeypatch.setattr(
        ozon_collect, "get_dataset_sync_settings", lambda *_a, **_kw: {"enabled": True}
    )
    monkeypatch.setattr(
        ozon_collect, "ensure_marketplace_account_registered", lambda *_a, **_kw: None
    )

    def _fake_collect_snapshot(
        *,
        task_name: str,
        source: str,
        account_id: str,
        fetch_fn: Any,
        parse_fn: Any,
        columns: list[str],
        table: str,
    ) -> dict[str, Any]:
        from datetime import UTC, datetime

        raw = fetch_fn()
        parsed = parse_fn(raw, "run-1", account_id, datetime(2026, 12, 15, 10, 0, tzinfo=UTC))
        ch.insert(table, [[r.get(c) for c in columns] for r in parsed], column_names=columns)
        return {"status": "success", "rows": len(parsed)}

    monkeypatch.setattr(wb_collect, "collect_snapshot", _fake_collect_snapshot)
    monkeypatch.setattr(ozon_collect, "collect_snapshot", _fake_collect_snapshot)


def _http_403(url: str) -> httpx.HTTPStatusError:
    req = httpx.Request("POST", url)
    resp = httpx.Response(403, request=req)
    return httpx.HTTPStatusError("403 Forbidden", request=req, response=resp)


# -- WB tests --


def test_wb_stocks_snapshot_happy_path_fbw_and_fbs(monkeypatch: pytest.MonkeyPatch) -> None:
    ch = _FakeWorkerCH()
    _patch_runtime(monkeypatch, ch)

    class _FakeWbClient:
        marketplace_token = "mkt-token"

        def marketplace_warehouses(self) -> list[dict[str, Any]]:
            return [
                {
                    "id": 1001,
                    "officeId": 507,
                    "name": "Мой FBS",
                    "deliveryType": 1,
                    "isDeleting": False,
                    "isProcessing": False,
                }
            ]

        def stocks(self) -> list[dict[str, Any]]:
            return [{"nmId": 10, "chrtId": 100, "warehouseId": -999999, "quantity": 20}]

        def seller_warehouses_stocks(self) -> list[dict[str, Any]]:
            return [
                {
                    "nmId": 10,
                    "chrtId": 100,
                    "warehouseId": 1001,
                    "warehouseName": "Мой FBS",
                    "quantity": 5,
                }
            ]

    monkeypatch.setattr(wb_collect, "_wb_client", lambda _cap: _FakeWbClient())
    res = wb_collect.wb_stocks_snapshot("wb-acc-1")
    assert res["status"] == "success"
    assert res["rows"] == 2

    tables = {t: (cols, rows) for t, cols, rows in ch.inserted}
    assert "raw_wb_warehouses" in tables
    assert "raw_wb_stocks" in tables
    cols, stock_rows = tables["raw_wb_stocks"]
    wh_idx = cols.index("warehouse_id")
    fm_idx = cols.index("fulfillment_model")
    assert {(r[wh_idx], r[fm_idx]) for r in stock_rows} == {(-999999, "FBW"), (1001, "FBS")}


def test_wb_stocks_snapshot_handles_204_no_content_from_seller_warehouses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ch = _FakeWorkerCH()
    _patch_runtime(monkeypatch, ch)

    class _FakeWbClient:
        marketplace_token = ""

        def stocks(self) -> list[dict[str, Any]]:
            return [{"nmId": 10, "chrtId": 100, "warehouseId": -999999, "quantity": 12}]

        def seller_warehouses_stocks(self) -> list[dict[str, Any]]:
            return []  # 204 No Content

    monkeypatch.setattr(wb_collect, "_wb_client", lambda _cap: _FakeWbClient())
    res = wb_collect.wb_stocks_snapshot("wb-acc-1")
    assert res == {"status": "success", "rows": 1}


def test_wb_stocks_snapshot_base_token_403_falls_back_to_marketplace_v3_stocks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ch = _FakeWorkerCH(query_rows=[(100, 10), (101, 10)])
    _patch_runtime(monkeypatch, ch)

    class _FakeWbClient:
        marketplace_token = "mkt-token"

        def marketplace_warehouses(self) -> list[dict[str, Any]]:
            return [
                {
                    "id": 1001,
                    "officeId": 507,
                    "name": "Fallback FBS",
                    "deliveryType": 1,
                    "isDeleting": False,
                    "isProcessing": False,
                }
            ]

        def stocks(self) -> list[dict[str, Any]]:
            return [{"nmId": 10, "chrtId": 100, "warehouseId": -999999, "quantity": 20}]

        def seller_warehouses_stocks(self) -> list[dict[str, Any]]:
            raise _http_403(
                "https://seller-analytics-api.wildberries.ru/api/analytics/v1/stocks-report/seller-warehouses"
            )

        def marketplace_warehouse_stocks(
            self, warehouse_id: int, chrt_ids: list[int]
        ) -> list[dict[str, Any]]:
            assert warehouse_id == 1001
            assert set(chrt_ids) == {100, 101}
            return [{"chrtId": 100, "amount": 6}]

    monkeypatch.setattr(wb_collect, "_wb_client", lambda _cap: _FakeWbClient())
    res = wb_collect.wb_stocks_snapshot("wb-acc-1")
    assert res == {"status": "success", "rows": 2}
    _, _, stock_rows = next(x for x in ch.inserted if x[0] == "raw_wb_stocks")
    assert len(stock_rows) == 2


def test_wb_stocks_snapshot_403_without_marketplace_token_keeps_fbw(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ch = _FakeWorkerCH()
    _patch_runtime(monkeypatch, ch)

    class _FakeWbClient:
        marketplace_token = ""

        def stocks(self) -> list[dict[str, Any]]:
            return [{"nmId": 10, "chrtId": 100, "warehouseId": -999999, "quantity": 8}]

        def seller_warehouses_stocks(self) -> list[dict[str, Any]]:
            raise _http_403(
                "https://seller-analytics-api.wildberries.ru/api/analytics/v1/stocks-report/seller-warehouses"
            )

    monkeypatch.setattr(wb_collect, "_wb_client", lambda _cap: _FakeWbClient())
    res = wb_collect.wb_stocks_snapshot("wb-acc-1")
    assert res == {"status": "success", "rows": 1}


# -- Ozon tests --


@pytest.mark.parametrize("failure", [None, 429, 500])
def test_ozon_stocks_snapshot_per_warehouse_no_v4_fbs_duplicates(
    monkeypatch: pytest.MonkeyPatch,
    failure: int | None,
) -> None:
    ch = _FakeWorkerCH(query_rows=[(555,)])
    _patch_runtime(monkeypatch, ch)
    v4_called = False

    class _FakeOzonClient:
        last_warehouses_unavailable = False

        def warehouses(self) -> list[dict[str, Any]]:
            return [
                {"warehouse_id": 101, "name": "Ozon FBS", "status": "created", "is_rfbs": False},
                {"warehouse_id": 202, "name": "Ozon rFBS", "status": "created", "is_rfbs": True},
            ]

        def warehouse_stocks(self, warehouse_id: int) -> list[dict[str, Any]]:
            if warehouse_id == 101:
                return [
                    {
                        "sku": 555,
                        "offer_id": "SKU-1",
                        "present": 9,
                        "reserved": 1,
                        "warehouse_id": 101,
                        "_source": "warehouse_stocks",
                    }
                ]
            return [
                {
                    "sku": 555,
                    "offer_id": "SKU-1",
                    "present": 4,
                    "reserved": 0,
                    "warehouse_id": 202,
                    "_source": "warehouse_stocks",
                }
            ]

        def fbo_stocks(self, skus: list[int]) -> list[dict[str, Any]]:
            assert skus == [555]
            if failure:
                req = httpx.Request("POST", "https://example.test/stocks")
                httpx.Response(failure, request=req).raise_for_status()
            return [
                {"sku": 555, "offer_id": "SKU-1", "warehouse_id": 900, "available_stock_count": 15}
            ]

        def stocks(self) -> list[dict[str, Any]]:
            nonlocal v4_called
            v4_called = True
            return [
                {
                    "stocks": [
                        {"type": "fbs", "sku": 555, "present": 99},
                        {"type": "fbo", "sku": 555, "warehouse_ids": [900], "present": 15},
                    ]
                }
            ]

    monkeypatch.setattr(ozon_collect, "_ozon_client", lambda: _FakeOzonClient())
    res = ozon_collect.ozon_stocks_snapshot("ozon-acc-1")
    assert res == {"status": "success", "rows": 3}
    assert v4_called is (failure is not None)
    tables = {t: (cols, rows) for t, cols, rows in ch.inserted}
    assert "raw_ozon_warehouses" in tables
    cols, stock_rows = tables["raw_ozon_stocks"]
    assert sum(r[cols.index("present")] for r in stock_rows) == 28
    wh_idx = cols.index("warehouse_id")
    fm_idx = cols.index("fulfillment_model")
    assert {(r[wh_idx], r[fm_idx]) for r in stock_rows} == {
        (101, "FBS"),
        (202, "RFBS"),
        (900, "FBO"),
    }


def test_ozon_stocks_snapshot_falls_back_to_v4_on_403(monkeypatch: pytest.MonkeyPatch) -> None:
    ch = _FakeWorkerCH(query_rows=[(555,)])
    _patch_runtime(monkeypatch, ch)

    class _FakeOzonClient:
        last_warehouses_unavailable = False

        def warehouses(self) -> list[dict[str, Any]]:
            return [
                {"warehouse_id": 101, "name": "Ozon FBS", "status": "created", "is_rfbs": False}
            ]

        def warehouse_stocks(self, warehouse_id: int) -> list[dict[str, Any]]:
            raise _http_403("https://api-seller.ozon.ru/v1/product/info/warehouse/stocks")

        def stocks(self) -> list[dict[str, Any]]:
            return [
                {
                    "product_id": 1,
                    "offer_id": "SKU-1",
                    "stocks": [
                        {"sku": 555, "type": "fbo", "warehouse_ids": [], "present": 99},
                        {
                            "sku": 555,
                            "type": "fbs",
                            "warehouse_ids": [101],
                            "present": 7,
                            "reserved": 1,
                        },
                    ],
                }
            ]

        def fbo_stocks(self, skus: list[int]) -> list[dict[str, Any]]:
            return [
                {"sku": 555, "offer_id": "SKU-1", "warehouse_id": 900, "available_stock_count": 15}
            ]

    monkeypatch.setattr(ozon_collect, "_ozon_client", lambda: _FakeOzonClient())
    res = ozon_collect.ozon_stocks_snapshot("ozon-acc-1")
    assert res == {"status": "success", "rows": 2}
    _, _, stock_rows = next(x for x in ch.inserted if x[0] == "raw_ozon_stocks")
    assert len(stock_rows) == 2


def test_ozon_stocks_snapshot_fbo_only_seller(monkeypatch: pytest.MonkeyPatch) -> None:
    ch = _FakeWorkerCH(query_rows=[(555,)])
    _patch_runtime(monkeypatch, ch)

    class _FakeOzonClient:
        last_warehouses_unavailable = False

        def warehouses(self) -> list[dict[str, Any]]:
            return []

        def fbo_stocks(self, skus: list[int]) -> list[dict[str, Any]]:
            return [
                {"sku": 555, "offer_id": "SKU-1", "warehouse_id": 900, "available_stock_count": 15}
            ]

        def stocks(self) -> list[dict[str, Any]]:
            raise AssertionError("v4 stocks should not be called for FBO-only seller")

    monkeypatch.setattr(ozon_collect, "_ozon_client", lambda: _FakeOzonClient())
    res = ozon_collect.ozon_stocks_snapshot("ozon-acc-1")
    assert res == {"status": "success", "rows": 1}


def test_ozon_stocks_snapshot_empty_dim_product_discovers_fbo_only_skus_without_fbs_dupes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ch = _FakeWorkerCH(query_rows=[])
    _patch_runtime(monkeypatch, ch)

    class _FakeOzonClient:
        last_warehouses_unavailable = False

        def warehouses(self) -> list[dict[str, Any]]:
            return [
                {"warehouse_id": 101, "name": "Ozon FBS", "status": "created", "is_rfbs": False}
            ]

        def warehouse_stocks(self, warehouse_id: int) -> list[dict[str, Any]]:
            assert warehouse_id == 101
            return [
                {
                    "sku": 555,
                    "offer_id": "SKU-FBS",
                    "free_stock": 9,
                    "reserved": 1,
                    "warehouse_id": 101,
                    "_source": "warehouse_stocks",
                }
            ]

        def stocks(self) -> list[dict[str, Any]]:
            return [
                {
                    "product_id": 1,
                    "offer_id": "SKU-FBS",
                    "stocks": [
                        {"sku": 555, "type": "fbs", "warehouse_ids": [101], "present": 999},
                    ],
                },
                {
                    "product_id": 2,
                    "offer_id": "SKU-FBO-ONLY",
                    "stocks": [
                        {"sku": 777, "type": "fbo", "warehouse_ids": [], "present": 12},
                    ],
                },
            ]

        def fbo_stocks(self, skus: list[int]) -> list[dict[str, Any]]:
            assert skus == [555, 777]
            return [
                {
                    "sku": 777,
                    "offer_id": "SKU-FBO-ONLY",
                    "warehouse_id": 900,
                    "available_stock_count": 12,
                }
            ]

    monkeypatch.setattr(ozon_collect, "_ozon_client", lambda: _FakeOzonClient())
    res = ozon_collect.ozon_stocks_snapshot("ozon-acc-1")
    assert res == {"status": "success", "rows": 2}
    cols, stock_rows = next((c, r) for t, c, r in ch.inserted if t == "raw_ozon_stocks")
    sku_idx = cols.index("ozon_product_id")
    wh_idx = cols.index("warehouse_id")
    pres_idx = cols.index("present")
    fm_idx = cols.index("fulfillment_model")
    assert {(r[sku_idx], r[wh_idx], r[pres_idx], r[fm_idx]) for r in stock_rows} == {
        (555, 101, 9, "FBS"),
        (777, 900, 12, "FBO"),
    }
