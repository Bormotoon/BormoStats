"""Real ClickHouse E2E test for end-to-end fulfillment_model parity across WB, Ozon, and YM."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from app.services.article_economics_service import ArticleEconomicsService
from app.services.daily_pnl_service import DailyPnlService
from app.services.metrics_service import MetricsService
from app.services.pnl_service import PnlService
from app.utils.collection import insert_rows


def _insert_dicts(ch: Any, table: str, rows: list[dict[str, Any]]) -> None:
    if not rows:
        return
    insert_rows(ch, table, list(rows[0].keys()), rows)


def test_fulfillment_model_e2e_clickhouse(
    integration_runtime: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.tasks import marts, transforms

    ch = integration_runtime.ch_client()
    monkeypatch.setattr(transforms, "get_ch_client", lambda: ch)
    monkeypatch.setattr(marts, "get_ch_client", lambda: ch)

    now_utc = datetime.now(UTC).replace(microsecond=0)
    today_msk = datetime.now(ZoneInfo("Europe/Moscow")).date()
    day_val = today_msk - timedelta(days=1)
    day_str = day_val.isoformat()
    event_ts = datetime(day_val.year, day_val.month, day_val.day, 12, 0, 0)
    run_id = str(uuid4())

    wb_aid = f"wb-fm-{uuid4().hex[:6]}"
    oz_aid = f"oz-fm-{uuid4().hex[:6]}"
    ym_fby_aid = "11111"
    ym_fbs_aid = "22222"

    ch.insert(
        "dim_account",
        [
            ["wb", wb_aid, "default", "WB FM"],
            ["ozon", oz_aid, "default", "Ozon FM"],
            ["ym", ym_fby_aid, "default", "YM FBY"],
            ["ym", ym_fbs_aid, "default", "YM FBS"],
        ],
        column_names=["marketplace", "account_id", "organization_id", "title"],
    )

    # WB: same nm_id sold via FBW (1000) and FBS (1200)
    # + report row without warehouseType attributed via srid + cabinet deduction (-100)
    wb_nm = 555001
    _insert_dicts(
        ch,
        "raw_wb_orders",
        [
            {
                "run_id": run_id,
                "account_id": wb_aid,
                "event_ts": event_ts,
                "srid": "s-fbw",
                "nm_id": wb_nm,
                "quantity": 1,
                "price_rub": 1000.0,
                "payload": json.dumps(
                    {
                        "date": f"{day_str}T12:00:00",
                        "srid": "s-fbw",
                        "nmId": wb_nm,
                        "warehouseType": "Склад WB",
                        "isCancel": False,
                    }
                ),
            },
            {
                "run_id": run_id,
                "account_id": wb_aid,
                "event_ts": event_ts,
                "srid": "s-fbs",
                "nm_id": wb_nm,
                "quantity": 1,
                "price_rub": 1200.0,
                "payload": json.dumps(
                    {
                        "date": f"{day_str}T12:05:00",
                        "srid": "s-fbs",
                        "nmId": wb_nm,
                        "warehouseType": "Склад продавца",
                        "isCancel": False,
                    }
                ),
            },
        ],
    )
    _insert_dicts(
        ch,
        "raw_wb_sales",
        [
            {
                "run_id": run_id,
                "account_id": wb_aid,
                "event_ts": event_ts,
                "sale_id": "sale-fbw",
                "srid": "s-fbw",
                "nm_id": wb_nm,
                "quantity": 1,
                "price_rub": 1000.0,
                "payout_rub": 850.0,
                "is_return": 0,
                "payload": json.dumps(
                    {
                        "date": f"{day_str}T12:00:00",
                        "srid": "s-fbw",
                        "nmId": wb_nm,
                        "warehouseType": "Склад WB",
                        "finishedPrice": 1000,
                    }
                ),
            },
            {
                "run_id": run_id,
                "account_id": wb_aid,
                "event_ts": event_ts,
                "sale_id": "sale-fbs",
                "srid": "s-fbs",
                "nm_id": wb_nm,
                "quantity": 1,
                "price_rub": 1200.0,
                "payout_rub": 1000.0,
                "is_return": 0,
                "payload": json.dumps(
                    {
                        "date": f"{day_str}T12:05:00",
                        "srid": "s-fbs",
                        "nmId": wb_nm,
                        "warehouseType": "Склад продавца",
                        "finishedPrice": 1200,
                    }
                ),
            },
        ],
    )
    _insert_dicts(
        ch,
        "raw_wb_sales_report",
        [
            {
                "run_id": run_id,
                "account_id": wb_aid,
                "rrd_id": 900001,
                "report_id": 1,
                "report_type": 1,
                "day": day_val,
                "nm_id": wb_nm,
                "oper_name": "Продажа",
                "doc_type": "Продажа",
                "quantity": 1,
                "sales": 1000.0,
                "returns": 0.0,
                "commission": -150.0,
                "acquiring": 0.0,
                "logistics": 0.0,
                "reverse_logistics": 0.0,
                "storage": 0.0,
                "acceptance": 0.0,
                "penalties": 0.0,
                "other": 0.0,
                "net_accrued": 850.0,
                "payload": json.dumps(
                    {
                        "rrd_id": 900001,
                        "srid": "s-fbw",
                        "nm_id": wb_nm,
                        "quantity": 1,
                        "doc_type_name": "Продажа",
                        "supplier_oper_name": "Продажа",
                        "warehouseType": "Склад WB",
                        "retail_price_withdisc_rub": 1000,
                        "ppvz_for_pay": 850,
                    }
                ),
            },
            {
                "run_id": run_id,
                "account_id": wb_aid,
                "rrd_id": 900002,
                "report_id": 1,
                "report_type": 1,
                "day": day_val,
                "nm_id": wb_nm,
                "oper_name": "Продажа",
                "doc_type": "Продажа",
                "quantity": 1,
                "sales": 1200.0,
                "returns": 0.0,
                "commission": -200.0,
                "acquiring": 0.0,
                "logistics": 0.0,
                "reverse_logistics": 0.0,
                "storage": 0.0,
                "acceptance": 0.0,
                "penalties": 0.0,
                "other": 0.0,
                "net_accrued": 1000.0,
                "payload": json.dumps(
                    {
                        "rrd_id": 900002,
                        "srid": "s-fbs",
                        "nm_id": wb_nm,
                        "quantity": 1,
                        "doc_type_name": "Продажа",
                        "supplier_oper_name": "Продажа",
                        # Intentionally omit warehouseType to verify srid attribution!
                        "retail_price_withdisc_rub": 1200,
                        "ppvz_for_pay": 1000,
                    }
                ),
            },
            {
                "run_id": run_id,
                "account_id": wb_aid,
                "rrd_id": 900003,
                "report_id": 1,
                "report_type": 1,
                "day": day_val,
                "nm_id": 0,
                "oper_name": "Удержание",
                "doc_type": "Удержание",
                "quantity": 0,
                "sales": 0.0,
                "returns": 0.0,
                "commission": 0.0,
                "acquiring": 0.0,
                "logistics": 0.0,
                "reverse_logistics": 0.0,
                "storage": 0.0,
                "acceptance": 0.0,
                "penalties": 0.0,
                "other": -100.0,
                "net_accrued": -100.0,
                "payload": json.dumps(
                    {
                        "rrd_id": 900003,
                        "nm_id": 0,
                        "doc_type_name": "Удержание",
                        "supplier_oper_name": "Прочее удержание",
                        "deduction": 100,
                    }
                ),
            },
        ],
    )

    # Ozon: same SKU sold via FBO (2000), FBS (1500), rFBS (800) + cabinet service (-200)
    oz_sku = 777001
    _insert_dicts(
        ch,
        "raw_ozon_postings",
        [
            {
                "run_id": run_id,
                "account_id": oz_aid,
                "posting_number": "oz-p-fbo",
                "status": "delivered",
                "created_at": event_ts,
                "payload": json.dumps(
                    {
                        "posting_number": "oz-p-fbo",
                        "delivery_schema": "Fbo",
                        "created_at": f"{day_str}T10:00:00Z",
                    }
                ),
            },
            {
                "run_id": run_id,
                "account_id": oz_aid,
                "posting_number": "oz-p-fbs",
                "status": "delivered",
                "created_at": event_ts,
                "payload": json.dumps(
                    {
                        "posting_number": "oz-p-fbs",
                        "delivery_schema": "Fbs",
                        "created_at": f"{day_str}T10:05:00Z",
                    }
                ),
            },
            {
                "run_id": run_id,
                "account_id": oz_aid,
                "posting_number": "oz-p-rfbs",
                "status": "delivered",
                "created_at": event_ts,
                "payload": json.dumps(
                    {
                        "posting_number": "oz-p-rfbs",
                        "delivery_schema": "rFbs",
                        "created_at": f"{day_str}T10:10:00Z",
                    }
                ),
            },
        ],
    )
    _insert_dicts(
        ch,
        "raw_ozon_finance_ops",
        [
            {
                "run_id": run_id,
                "account_id": oz_aid,
                "operation_id": "oz-op-fbo",
                "operation_ts": event_ts,
                "type": "OperationAgentDeliveredToCustomer",
                "source": "accrual_by_day",
                "amount": 1770.0,
                "currency": "RUB",
                "payload": json.dumps(
                    {
                        "date": day_str,
                        "accrued_category": "POSTING",
                        "unit_number": "oz-p-fbo",
                        "total_amount": {"amount": "1770", "currency": "RUB"},
                        "posting": {
                            "delivery_schema": "Fbo",
                            "products": [
                                {
                                    "sku": oz_sku,
                                    "quantity": 1,
                                    "commission": {
                                        "sale_amount": {"amount": "2000"},
                                        "commission": {"amount": "-200"},
                                    },
                                    "delivery": {
                                        "total_accrued": -30.0,
                                        "services": [
                                            {
                                                "type_id": 2,
                                                "type_name": "Доставка покупателю",
                                                "accrued": -30.0,
                                            }
                                        ],
                                    },
                                }
                            ],
                        },
                    }
                ),
            },
            {
                "run_id": run_id,
                "account_id": oz_aid,
                "operation_id": "oz-op-fbs",
                "operation_ts": event_ts,
                "type": "OperationAgentDeliveredToCustomer",
                "source": "accrual_by_day",
                "amount": 1350.0,
                "currency": "RUB",
                "payload": json.dumps(
                    {
                        "date": day_str,
                        "accrued_category": "POSTING",
                        "unit_number": "oz-p-fbs",
                        "total_amount": {"amount": "1350", "currency": "RUB"},
                        "posting": {
                            "delivery_schema": "Fbs",
                            "products": [
                                {
                                    "sku": oz_sku,
                                    "quantity": 1,
                                    "commission": {
                                        "sale_amount": {"amount": "1500"},
                                        "commission": {"amount": "-150"},
                                    },
                                }
                            ],
                        },
                    }
                ),
            },
            {
                "run_id": run_id,
                "account_id": oz_aid,
                "operation_id": "oz-op-rfbs",
                "operation_ts": event_ts,
                "type": "OperationAgentDeliveredToCustomer",
                "source": "accrual_by_day",
                "amount": 720.0,
                "currency": "RUB",
                "payload": json.dumps(
                    {
                        "date": day_str,
                        "accrued_category": "POSTING",
                        "unit_number": "oz-p-rfbs",
                        "total_amount": {"amount": "720", "currency": "RUB"},
                        "posting": {
                            "delivery_schema": "rFbs",
                            "products": [
                                {
                                    "sku": oz_sku,
                                    "quantity": 1,
                                    "commission": {
                                        "sale_amount": {"amount": "800"},
                                        "commission": {"amount": "-80"},
                                    },
                                }
                            ],
                        },
                    }
                ),
            },
            {
                "run_id": run_id,
                "account_id": oz_aid,
                "operation_id": "oz-op-sub",
                "operation_ts": event_ts,
                "type": "OperationSubscriptionPremium",
                "source": "accrual_by_day",
                "amount": -200.0,
                "currency": "RUB",
                "payload": json.dumps(
                    {
                        "date": day_str,
                        "accrued_category": "SERVICE",
                        "operation_type_name": "Подписка Premium",
                        "total_amount": {"amount": "-200", "currency": "RUB"},
                        "posting": {},
                    }
                ),
            },
        ],
    )
    _insert_dicts(
        ch,
        "raw_ozon_finance_balance",
        [
            {
                "run_id": run_id,
                "account_id": oz_aid,
                "day": day_val,
                "sales": 4300.0,
                "returns": 0.0,
                "commission": -430.0,
                "acquiring": 0.0,
                "logistics": -30.0,
                "reverse_logistics": 0.0,
                "storage": 0.0,
                "acceptance": 0.0,
                "penalties": 0.0,
                "other": -200.0,
                "net_accrued": 3640.0,
                "payouts": 0.0,
                "opening_balance": 0.0,
                "closing_balance": 3640.0,
                "services": {"Подписка Premium": -200.0},
                "payload": "{}",
            }
        ],
    )

    # YM: FBY (11111, 900) + FBS (22222, 700)
    _insert_dicts(
        ch,
        "raw_ym_campaigns",
        [
            {
                "run_id": run_id,
                "account_id": ym_fby_aid,
                "business_id": "biz-1",
                "campaign_id": ym_fby_aid,
                "campaign_name": "YM FBY",
                "business_name": "Biz",
                "campaign_type": "FBY",
                "payload": "{}",
                "snapshot_ts": now_utc,
            },
            {
                "run_id": run_id,
                "account_id": ym_fbs_aid,
                "business_id": "biz-1",
                "campaign_id": ym_fbs_aid,
                "campaign_name": "YM FBS",
                "business_name": "Biz",
                "campaign_type": "FBS",
                "payload": "{}",
                "snapshot_ts": now_utc,
            },
        ],
    )
    _insert_dicts(
        ch,
        "raw_ym_orders",
        [
            {
                "run_id": run_id,
                "account_id": ym_fby_aid,
                "order_id": 1111101,
                "status": "DELIVERED",
                "product_id": 333001,
                "offer_id": "YM-FBY-1",
                "qty": 1,
                "seller_price": 900.0,
                "buyer_price": 900.0,
                "created_at": event_ts,
                "updated_at": event_ts,
                "payload": "{}",
            },
            {
                "run_id": run_id,
                "account_id": ym_fbs_aid,
                "order_id": 2222201,
                "status": "DELIVERED",
                "product_id": 333002,
                "offer_id": "YM-FBS-1",
                "qty": 1,
                "seller_price": 700.0,
                "buyer_price": 700.0,
                "created_at": event_ts,
                "updated_at": event_ts,
                "payload": "{}",
            },
        ],
    )
    _insert_dicts(
        ch,
        "raw_ym_finance",
        [
            {
                "run_id": run_id,
                "account_id": ym_fby_aid,
                "transaction_id": "ym-tx-1",
                "event_date": day_val,
                "order_id": 1111101,
                "offer_id": "YM-FBY-1",
                "transaction_type": "PAYMENT",
                "service_type": "Платёж покупателя",
                "service_name": "Платёж покупателя",
                "transaction_source": "",
                "payment_status": "Пополнен баланс",
                "amount": 900.0,
                "payout": 0.0,
                "payload": "{}",
            },
            {
                "run_id": run_id,
                "account_id": ym_fbs_aid,
                "transaction_id": "ym-tx-2",
                "event_date": day_val,
                "order_id": 2222201,
                "offer_id": "YM-FBS-1",
                "transaction_type": "PAYMENT",
                "service_type": "Платёж покупателя",
                "service_name": "Платёж покупателя",
                "transaction_source": "",
                "payment_status": "Пополнен баланс",
                "amount": 700.0,
                "payout": 0.0,
                "payload": "{}",
            },
        ],
    )

    # Seed stale pre-0067 rows (fulfillment_model='') to verify zero 2x duplication on rebuild
    ch.insert(
        "mrt_sales_daily",
        [[day_val, "wb", wb_aid, str(wb_nm), "", 2, 2200.0, 2200.0, 1850.0, 0, 0, now_utc]],
        column_names=[
            "day",
            "marketplace",
            "account_id",
            "product_id",
            "fulfillment_model",
            "qty",
            "revenue",
            "buyer_revenue",
            "payout",
            "has_unconfirmed_payout",
            "returns_qty",
            "updated_at",
        ],
    )
    ch.insert(
        "mrt_profit_daily",
        [
            [
                day_val,
                "wb",
                wb_aid,
                str(wb_nm),
                "",
                wb_nm,
                None,
                "WB",
                2200.0,
                1850.0,
                0.0,
                0.0,
                1850.0,
                84.0,
                2,
                0,
            ]
        ],
        column_names=[
            "day",
            "marketplace",
            "account_id",
            "product_id",
            "fulfillment_model",
            "nm_id",
            "ozon_product_id",
            "product_name",
            "revenue_rub",
            "payout_rub",
            "cost_price_rub",
            "total_cost_rub",
            "profit_rub",
            "margin_pct",
            "quantity",
            "return_qty",
        ],
    )
    ch.insert(
        "mrt_finance_daily",
        [
            [
                day_val,
                "ym",
                ym_fby_aid,
                "",
                900.0,
                0.0,
                0.0,
                0.0,
                0.0,
                0.0,
                0.0,
                0.0,
                0.0,
                0.0,
                900.0,
                None,
                None,
                None,
                None,
                {},
                now_utc,
            ]
        ],
        column_names=[
            "day",
            "marketplace",
            "account_id",
            "fulfillment_model",
            "sales",
            "returns",
            "commission",
            "acquiring",
            "logistics",
            "reverse_logistics",
            "storage",
            "acceptance",
            "penalties",
            "other",
            "net_accrued",
            "payouts",
            "opening_balance",
            "closing_balance",
            "for_withdraw",
            "details",
            "updated_at",
        ],
    )

    transforms.transform_backfill_days(3)
    marts.build_marts_backfill_days(3)

    # Verify stale '' rows were removed and total WB sales == 2200 and YM == 900
    assert ch.query(
        "SELECT sum(revenue) FROM mrt_sales_daily FINAL"
        " WHERE marketplace = 'wb' AND account_id = {aid:String} AND day = {d:Date}",
        parameters={"aid": wb_aid, "d": day_val},
    ).first_row[0] == pytest.approx(2200.0)
    assert ch.query(
        "SELECT sum(net_accrued) FROM mrt_finance_daily FINAL"
        " WHERE marketplace = 'ym' AND account_id = {aid:String} AND day = {d:Date}",
        parameters={"aid": ym_fby_aid, "d": day_val},
    ).first_row[0] == pytest.approx(900.0)

    # Verify mrt_sales_daily preserves both WB rows and all 3 Ozon rows (0 PK collisions)
    wb_sales_rows = ch.query(
        "SELECT fulfillment_model, revenue FROM mrt_sales_daily FINAL"
        " WHERE marketplace = 'wb' AND account_id = {aid:String} AND day = {d:Date}"
        " ORDER BY fulfillment_model",
        parameters={"aid": wb_aid, "d": day_val},
    ).result_rows
    assert wb_sales_rows == [("FBS", 1200.0), ("FBW", 1000.0)]

    oz_sales_rows = ch.query(
        "SELECT fulfillment_model, revenue FROM mrt_sales_daily FINAL"
        " WHERE marketplace = 'ozon' AND account_id = {aid:String} AND day = {d:Date}"
        " ORDER BY fulfillment_model",
        parameters={"aid": oz_aid, "d": day_val},
    ).result_rows
    assert oz_sales_rows == [("FBO", 2000.0), ("FBS", 1500.0), ("RFBS", 800.0)]

    # Verify mrt_finance_daily splits FBO/FBS/RFBS/unattributed and preserves logistics
    oz_fin_rows = ch.query(
        "SELECT fulfillment_model, logistics, other, net_accrued FROM mrt_finance_daily FINAL"
        " WHERE marketplace = 'ozon' AND account_id = {aid:String} AND day = {d:Date}"
        " ORDER BY fulfillment_model",
        parameters={"aid": oz_aid, "d": day_val},
    ).result_rows
    assert oz_fin_rows == [
        ("", 0.0, -200.0, -200.0),
        ("FBO", -30.0, 0.0, 1770.0),
        ("FBS", 0.0, 0.0, 1350.0),
        ("RFBS", 0.0, 0.0, 720.0),
    ]

    # Verify MetricsService.sales_daily
    ms = MetricsService(ch)
    assert sum(
        r["revenue"]
        for r in ms.sales_daily(
            organization_id="default",
            date_from=day_val,
            date_to=day_val,
            marketplace="",
            account_id="",
            limit=200,
            offset=0,
            fulfillment_model="",
        )
    ) == pytest.approx(8100.0)
    assert sum(
        r["revenue"]
        for r in ms.sales_daily(
            organization_id="default",
            date_from=day_val,
            date_to=day_val,
            marketplace="",
            account_id="",
            limit=200,
            offset=0,
            fulfillment_model="fbo",
        )
    ) == pytest.approx(3900.0)
    assert sum(
        r["revenue"]
        for r in ms.sales_daily(
            organization_id="default",
            date_from=day_val,
            date_to=day_val,
            marketplace="",
            account_id="",
            limit=200,
            offset=0,
            fulfillment_model="fbs",
        )
    ) == pytest.approx(3400.0)
    assert sum(
        r["revenue"]
        for r in ms.sales_daily(
            organization_id="default",
            date_from=day_val,
            date_to=day_val,
            marketplace="",
            account_id="",
            limit=200,
            offset=0,
            fulfillment_model="dbs",
        )
    ) == pytest.approx(800.0)

    # Verify ArticleEconomicsService
    aes = ArticleEconomicsService(ch, "default")
    econ_all = aes.build(day_val, day_val, fulfillment_model="")
    econ_fbo = aes.build(day_val, day_val, fulfillment_model="fbo")
    econ_fbs = aes.build(day_val, day_val, fulfillment_model="fbs")
    econ_dbs = aes.build(day_val, day_val, fulfillment_model="dbs")
    assert econ_all["errors"] == []
    assert econ_fbo["errors"] == []
    assert econ_fbs["errors"] == []
    assert econ_dbs["errors"] == []
    assert econ_all["finance_status"] == "complete"
    assert econ_fbo["total"]["revenue"] == pytest.approx(3900.0)
    assert econ_fbs["total"]["revenue"] == pytest.approx(3400.0)
    assert econ_dbs["total"]["revenue"] == pytest.approx(800.0)
    assert econ_fbo["excluded_unattributed_rub"] == pytest.approx(-300.0)
    assert econ_all["total"]["revenue"] == pytest.approx(
        econ_fbo["total"]["revenue"] + econ_fbs["total"]["revenue"] + econ_dbs["total"]["revenue"]
    )
    ops_wb_fbs = aes.operations(
        day_val,
        day_val,
        marketplace="wb",
        account_id=wb_aid,
        sku=str(wb_nm),
        fulfillment_model="fbs",
    )
    assert ops_wb_fbs["operations"]
    ops_oz_fbs = aes.operations(
        day_val,
        day_val,
        marketplace="ozon",
        account_id=oz_aid,
        sku=str(oz_sku),
        fulfillment_model="fbs",
    )
    assert len(ops_oz_fbs["operations"]) == 2
    assert sum(op["amount"] for op in ops_oz_fbs["operations"]) == pytest.approx(1350.0)
    ops_ym_fbs = aes.operations(
        day_val,
        day_val,
        marketplace="ym",
        account_id=ym_fbs_aid,
        sku="333002",
        fulfillment_model="fbs",
    )
    assert ops_ym_fbs["operations"]
    ops_ym_fby_under_fbs = aes.operations(
        day_val,
        day_val,
        marketplace="ym",
        account_id=ym_fby_aid,
        sku="333001",
        fulfillment_model="fbs",
    )
    assert ops_ym_fby_under_fbs["operations"] == []

    # Verify DailyPnlService & PnlService
    dpnl = DailyPnlService(ch, "default")
    d_all = dpnl.build(day_val, day_val, fulfillment_model="")
    d_fbo = dpnl.build(day_val, day_val, fulfillment_model="fbo")
    d_fbs = dpnl.build(day_val, day_val, fulfillment_model="fbs")
    d_dbs = dpnl.build(day_val, day_val, fulfillment_model="dbs")
    assert next(x for x in d_all["items"] if x["day"] == day_str)["revenue"] == pytest.approx(
        8100.0
    )
    assert next(x for x in d_fbo["items"] if x["day"] == day_str)["revenue"] == pytest.approx(
        3900.0
    )
    assert next(x for x in d_fbs["items"] if x["day"] == day_str)["revenue"] == pytest.approx(
        3400.0
    )
    assert next(x for x in d_dbs["items"] if x["day"] == day_str)["revenue"] == pytest.approx(800.0)

    ps = PnlService(ch, "default")
    m_start = date(day_val.year, day_val.month, 1)
    assert sum(
        r.revenue_rub
        for r in ps.get_pnl(m_start, day_val, fulfillment_model="fbo")
        if r.marketplace
    ) == pytest.approx(3900.0)
    assert sum(
        r.revenue_rub
        for r in ps.get_pnl(m_start, day_val, fulfillment_model="fbs")
        if r.marketplace
    ) == pytest.approx(3400.0)
    assert sum(
        r.revenue_rub
        for r in ps.get_pnl(m_start, day_val, fulfillment_model="dbs")
        if r.marketplace
    ) == pytest.approx(800.0)
