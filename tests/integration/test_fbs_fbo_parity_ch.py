"""Real ClickHouse integration tests for WB FBW+FBS and Ozon FBO+FBS parity."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from app.services.metrics_service import MetricsService
from app.utils.collection import insert_rows
from app.utils.history_store import HistoryStore, Observation

from collectors.ozon.parsers import (
    parse_postings as parse_ozon_postings,
)
from collectors.ozon.parsers import (
    parse_stocks as parse_ozon_stocks,
)
from collectors.ozon.parsers import (
    parse_warehouses as parse_ozon_warehouses,
)
from collectors.wb.parsers import (
    parse_stocks as parse_wb_stocks,
)
from collectors.wb.parsers import (
    parse_warehouses as parse_wb_warehouses,
)


def _insert_dicts(
    ch: Any, table: str, rows: list[dict[str, Any]], cols: list[str] | None = None
) -> None:
    if not rows:
        return
    use_cols = cols or list(rows[0].keys())
    insert_rows(ch, table, use_cols, rows)


def test_wb_fbw_plus_fbs_and_ozon_per_sku_fbo_fbs_in_clickhouse(
    integration_runtime: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.tasks import marts, transforms, wb_collect

    ch = integration_runtime.ch_client()
    monkeypatch.setattr(transforms, "get_ch_client", lambda: ch)
    monkeypatch.setattr(marts, "get_ch_client", lambda: ch)

    now = datetime.now(UTC)
    run_id = str(uuid4())
    wb_aid = "wb-parity-test"
    oz_aid = "ozon-parity-test"

    # Register accounts in dim_account
    ch.insert(
        "dim_account",
        [["wb", wb_aid, "default", "WB Parity"], ["ozon", oz_aid, "default", "Ozon Parity"]],
        column_names=["marketplace", "account_id", "organization_id", "title"],
    )

    # 1. WB: 1 nmId/chrtId across FBW (-999999, 20) + FBS 1001 (5) + FBS 1002 (7) = 32
    wb_wh = parse_wb_warehouses(
        [
            {
                "id": 1001,
                "officeId": 507,
                "name": "Склад FBS 1",
                "deliveryType": 1,
                "isDeleting": False,
                "isProcessing": False,
            },
            {
                "id": 1002,
                "officeId": 508,
                "name": "Склад FBS 2",
                "deliveryType": 1,
                "isDeleting": False,
                "isProcessing": False,
            },
        ],
        run_id=run_id,
        account_id=wb_aid,
        snapshot_ts=now,
    )
    _insert_dicts(ch, "raw_wb_warehouses", wb_wh)

    wb_stocks = parse_wb_stocks(
        [
            {
                "nmId": 90001,
                "chrtId": 900010,
                "warehouseId": -999999,
                "warehouseName": "Склад WB",
                "quantity": 20,
                "fulfillment_model": "FBW",
            },
            {
                "nmId": 90001,
                "chrtId": 900010,
                "warehouseId": 1001,
                "warehouseName": "Склад FBS 1",
                "quantity": 5,
                "fulfillment_model": "FBS",
            },
            {
                "nmId": 90001,
                "chrtId": 900010,
                "warehouseId": 1002,
                "warehouseName": "Склад FBS 2",
                "quantity": 7,
                "fulfillment_model": "FBS",
            },
        ],
        run_id=run_id,
        account_id=wb_aid,
        snapshot_ts=now,
    )
    _insert_dicts(
        ch,
        "raw_wb_stocks",
        wb_stocks,
        [
            "run_id",
            "account_id",
            "snapshot_ts",
            "nm_id",
            "chrt_id",
            "sku",
            "warehouse_id",
            "amount",
            "payload",
            "fulfillment_model",
        ],
    )

    # 2. Ozon: 1 account_id with SKU-FBO (FBO 15) + SKU-FBS (FBS 9 on WH 2001) + different tariffs
    oz_wh = parse_ozon_warehouses(
        [{"warehouse_id": 2001, "name": "Ozon Seller FBS", "status": "created", "is_rfbs": False}],
        run_id=run_id,
        account_id=oz_aid,
        snapshot_ts=now,
    )
    _insert_dicts(ch, "raw_ozon_warehouses", oz_wh)

    oz_stocks = parse_ozon_stocks(
        [
            {
                "sku": 80001,
                "offer_id": "SKU-FBO",
                "warehouse_id": 900,
                "warehouse_name": "Хоругвино",
                "available_stock_count": 15,
            },
            {
                "sku": 80002,
                "offer_id": "SKU-FBS",
                "warehouse_id": 2001,
                "present": 9,
                "reserved": 0,
                "fulfillment_model": "FBS",
                "_source": "warehouse_stocks",
            },
            {
                "sku": 80003,
                "offer_id": "SKU-FBS-STOCK-ONLY",
                "warehouse_id": 2001,
                "free_stock": 5,
                "reserved": 0,
                "fulfillment_model": "FBS",
                "_source": "warehouse_stocks",
            },
        ],
        run_id=run_id,
        account_id=oz_aid,
        snapshot_ts=now,
    )
    _insert_dicts(
        ch,
        "raw_ozon_stocks",
        oz_stocks,
        [
            "run_id",
            "account_id",
            "snapshot_ts",
            "ozon_product_id",
            "offer_id",
            "warehouse_id",
            "present",
            "reserved",
            "payload",
            "fulfillment_model",
        ],
    )

    # Postings for SKU-FBO (FBO) and SKU-FBS (FBS)
    postings_rows, posting_items_rows = parse_ozon_postings(
        [
            {
                "posting_number": "P-FBO-1",
                "status": "delivered",
                "created_at": (now - timedelta(days=2)).isoformat(),
                "delivery_schema": "Fbo",
                "analytics_data": {"warehouse_id": 900},
                "products": [
                    {
                        "sku": 80001,
                        "offer_id": "SKU-FBO",
                        "name": "FBO Item",
                        "quantity": 1,
                        "price": "1000",
                    },
                ],
            },
            {
                "posting_number": "P-FBS-1",
                "status": "delivered",
                "created_at": (now - timedelta(days=2)).isoformat(),
                "delivery_schema": "Fbs",
                "delivery_method": {"warehouse_id": 2001},
                "products": [
                    {
                        "sku": 80002,
                        "offer_id": "SKU-FBS",
                        "name": "FBS Item",
                        "quantity": 1,
                        "price": "1000",
                    },
                ],
            },
        ],
        run_id=run_id,
        account_id=oz_aid,
    )
    _insert_dicts(ch, "raw_ozon_postings", postings_rows)
    _insert_dicts(ch, "raw_ozon_posting_items", posting_items_rows)

    # Catalog heads in HistoryStore for Ozon pricing with distinct FBO vs FBS tariffs
    store = HistoryStore(ch, run_id=run_id, source="ozon_catalog")
    store.record(
        marketplace="ozon",
        account_id=oz_aid,
        repo="product",
        observations=[
            Observation(
                entity_key="80001",
                document={
                    "info": {"id": 800010, "sku": 80001, "offer_id": "SKU-FBO", "name": "FBO Item"},
                    "price": {
                        "price": {
                            "price": 1000.0,
                            "old_price": 1200.0,
                            "min_price": 800.0,
                            "auto_action_enabled": False,
                        },
                        "price_indexes": {"color_index": "COLOR_INDEX_GREEN"},
                        "acquiring": 15.0,
                        "commissions": {
                            "sales_percent_fbo": 12.0,
                            "sales_percent_fbs": 22.0,
                            "fbo_direct_flow_trans_min_amount": 50.0,
                            "fbo_deliv_to_customer_amount": 20.0,
                            "fbs_direct_flow_trans_min_amount": 90.0,
                            "fbs_deliv_to_customer_amount": 40.0,
                        },
                    },
                },
                observed_at=now,
            ),
            Observation(
                entity_key="80002",
                document={
                    "info": {"id": 800020, "sku": 80002, "offer_id": "SKU-FBS", "name": "FBS Item"},
                    "price": {
                        "price": {
                            "price": 1000.0,
                            "old_price": 1200.0,
                            "min_price": 800.0,
                            "auto_action_enabled": False,
                        },
                        "price_indexes": {"color_index": "COLOR_INDEX_GREEN"},
                        "acquiring": 15.0,
                        "commissions": {
                            "sales_percent_fbo": 12.0,
                            "sales_percent_fbs": 22.0,
                            "fbo_direct_flow_trans_min_amount": 50.0,
                            "fbo_deliv_to_customer_amount": 20.0,
                            "fbs_direct_flow_trans_min_amount": 90.0,
                            "fbs_deliv_to_customer_amount": 40.0,
                        },
                    },
                },
                observed_at=now,
            ),
            Observation(
                entity_key="80003",
                document={
                    "info": {
                        "id": 800030,
                        "sku": 80003,
                        "offer_id": "SKU-FBS-STOCK-ONLY",
                        "name": "FBS Stock Only Item",
                    },
                    "price": {
                        "price": {
                            "price": 1000.0,
                            "old_price": 1200.0,
                            "min_price": 800.0,
                            "auto_action_enabled": False,
                        },
                        "price_indexes": {"color_index": "COLOR_INDEX_GREEN"},
                        "acquiring": 15.0,
                        "commissions": {
                            "sales_percent_fbo": 12.0,
                            "sales_percent_fbs": 22.0,
                            "fbo_direct_flow_trans_min_amount": 50.0,
                            "fbo_deliv_to_customer_amount": 20.0,
                            "fbs_direct_flow_trans_min_amount": 90.0,
                            "fbs_deliv_to_customer_amount": 40.0,
                        },
                    },
                },
                observed_at=now,
            ),
        ],
    )

    # Run transforms & marts
    assert transforms.transform_backfill_days(3)["status"] == "success"
    assert marts.build_marts_backfill_days(3)["status"] == "success"

    svc = MetricsService(ch, None)

    # Verify WB stocks: 3 warehouses, total = 32, fbo = 20, fbs = 12
    wb_all = svc.stocks_current(
        organization_id="default", marketplace="wb", account_id=wb_aid, limit=50, offset=0
    )
    assert len(wb_all) == 3
    assert sum(int(r["stock_end"]) for r in wb_all) == 32
    wb_fbo = svc.stocks_current(
        organization_id="default",
        marketplace="wb",
        account_id=wb_aid,
        limit=50,
        offset=0,
        fulfillment_model="fbo",
    )
    assert sum(int(r["stock_end"]) for r in wb_fbo) == 20
    wb_fbs = svc.stocks_current(
        organization_id="default",
        marketplace="wb",
        account_id=wb_aid,
        limit=50,
        offset=0,
        fulfillment_model="fbs",
    )
    assert sum(int(r["stock_end"]) for r in wb_fbs) == 12

    # Verify WB _load_wb_chrt_to_nm against real ClickHouse
    assert wb_collect._load_wb_chrt_to_nm(ch, wb_aid) == {900010: 90001}

    # Verify Ozon stocks: 3 rows (FBO 15 + FBS 9 + FBS 5), deterministic warehouse_name
    oz_all = svc.stocks_current(
        organization_id="default", marketplace="ozon", account_id=oz_aid, limit=50, offset=0
    )
    assert len(oz_all) == 3
    oz_fbo = svc.stocks_current(
        organization_id="default",
        marketplace="ozon",
        account_id=oz_aid,
        limit=50,
        offset=0,
        fulfillment_model="fbo",
    )
    assert [int(r["stock_end"]) for r in oz_fbo] == [15]
    oz_fbs = svc.stocks_current(
        organization_id="default",
        marketplace="ozon",
        account_id=oz_aid,
        limit=50,
        offset=0,
        fulfillment_model="fbs",
    )
    assert sorted(int(r["stock_end"]) for r in oz_fbs) == [5, 9]
    assert all(r["warehouse_name"] == "Ozon Seller FBS" for r in oz_fbs)

    # Verify mrt_price_current: SKU-FBO -> 12% + 70, SKU-FBS & STOCK-ONLY -> 22% + 130
    price_rows = ch.query(
        "SELECT offer_id, commission_pct, logistics_rub FROM mrt_price_current FINAL "
        "WHERE marketplace = 'ozon' AND account_id = {aid:String} ORDER BY offer_id",
        parameters={"aid": oz_aid},
    ).result_rows
    by_offer = {str(r[0]): (float(r[1]), float(r[2])) for r in price_rows}
    assert by_offer["SKU-FBO"] == (12.0, 70.0)
    assert by_offer["SKU-FBS"] == (22.0, 130.0)
    assert by_offer["SKU-FBS-STOCK-ONLY"] == (22.0, 130.0)
