"""Real ClickHouse end-to-end test for multi-Campaign YM (FBY + FBS with shared offer_id)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from app.services.article_economics_service import ArticleEconomicsService
from app.services.pnl_service import PnlService
from app.services.pricing_service import PricingService
from app.tasks import ym_collect

from collectors.ym.parsers import (
    parse_offer_mappings,
    parse_orders,
    parse_prices,
    parse_shows_sales,
    parse_stocks,
    parse_united_netting,
)


def _insert_dicts(
    ch: Any, table: str, rows: list[dict[str, Any]], cols: list[str] | None = None
) -> None:
    if not rows:
        return
    use_cols = cols or list(rows[0].keys())
    ch.insert(table, [[r.get(c) for c in use_cols] for r in rows], column_names=use_cols)


def test_ym_fby_and_fbs_shared_offer_pipeline_and_analytics(
    integration_runtime: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.tasks import marts, transforms

    clickhouse_client = integration_runtime.ch_client()
    monkeypatch.setattr(transforms, "get_ch_client", lambda: clickhouse_client)
    monkeypatch.setattr(marts, "get_ch_client", lambda: clickhouse_client)

    now = datetime.now(UTC)
    day = now.date()
    run = str(uuid4())

    for aid, title, ctype in (
        ("11111", "Яндекс Маркет FBY (11111)", "FBY"),
        ("22222", "Яндекс Маркет FBS (22222)", "FBS"),
    ):
        clickhouse_client.command(
            "INSERT INTO dim_account (account_id, marketplace, title, organization_id) VALUES"
            f" ('{aid}', 'ym', '{title}', 'default')"
        )
        _insert_dicts(
            clickhouse_client,
            "raw_ym_campaigns",
            [
                {
                    "run_id": run,
                    "account_id": aid,
                    "business_id": "500",
                    "campaign_id": aid,
                    "campaign_name": f"shop-{aid}",
                    "business_name": "Biz",
                    "campaign_type": ctype,
                    "snapshot_ts": now.replace(tzinfo=None),
                    "payload": "{}",
                }
            ],
        )

    mapping_raw = [
        {"offer": {"offerId": "SKU-SHARED", "name": "Shared Item"}, "mapping": {"marketSku": 555}}
    ]
    for aid, cid, price, stock_cnt, order_id, payout in (
        ("11111", 11111, 1000.0, 20, 9001, 900.0),
        ("22222", 22222, 1200.0, 8, 9002, 1080.0),
    ):
        _insert_dicts(
            clickhouse_client,
            "raw_ym_offer_mappings",
            parse_offer_mappings(mapping_raw, run, aid),
            ym_collect.OFFER_MAPPING_COLUMNS,
        )
        _insert_dicts(
            clickhouse_client,
            "raw_ym_prices",
            parse_prices(
                [{"offerId": "SKU-SHARED", "price": {"value": price}}], run, aid, snapshot_ts=now
            ),
            ym_collect.PRICE_COLUMNS,
        )
        _insert_dicts(
            clickhouse_client,
            "raw_ym_stocks",
            parse_stocks(
                [
                    {
                        "warehouseId": 1 if aid == "11111" else 777,
                        "offers": [
                            {
                                "offerId": "SKU-SHARED",
                                "stocks": [{"type": "FIT", "count": stock_cnt}],
                            }
                        ],
                    }
                ],
                run,
                aid,
                snapshot_ts=now,
            ),
            ym_collect.STOCK_COLUMNS,
        )
        _insert_dicts(
            clickhouse_client,
            "raw_ym_orders",
            parse_orders(
                [
                    {
                        "orderId": order_id,
                        "campaignId": cid,
                        "status": "DELIVERED",
                        "creationDate": now.isoformat(),
                        "items": [
                            {
                                "offerId": "SKU-SHARED",
                                "count": 1,
                                "prices": {"payment": {"value": price}},
                            }
                        ],
                    }
                ],
                run,
                aid,
            ),
            ym_collect.ORDER_COLUMNS,
        )
        _insert_dicts(
            clickhouse_client,
            "raw_ym_funnel",
            parse_shows_sales(
                [
                    {
                        "DATE": day.isoformat(),
                        "SHOP_SKU": "SKU-SHARED",
                        "SHOWS": 100 if aid == "11111" else 50,
                        "CLICKS": 10,
                        "ORDERS": 1,
                        "ORDERS_SUM": price,
                    }
                ],
                run,
                aid,
            ),
            ym_collect.FUNNEL_COLUMNS,
        )
        fin_raw_items: list[dict[str, Any]] = [
            {
                "partnerId": str(cid),
                "transactionId": f"tx-{order_id}",
                "transactionDate": day.isoformat(),
                "orderId": order_id,
                "shopSku": "SKU-SHARED",
                "amount": payout,
            }
        ]
        if aid == "11111":
            fin_raw_items.append(
                {
                    "transactionId": "tx-biz-boost",
                    "transactionDate": day.isoformat(),
                    "transactionType": "service",
                    "serviceName": "boost_impressions",
                    "amount": -100.0,
                }
            )
        fin_parsed = parse_united_netting(
            fin_raw_items,
            run,
            aid,
        )
        _insert_dicts(
            clickhouse_client,
            "raw_ym_finance",
            ym_collect._format_finance_rows(fin_parsed, run_id=run, account_id=aid),
            ym_collect.FINANCE_COLUMNS,
        )

    assert transforms.transform_backfill_days(3)["status"] == "success"
    assert marts.build_marts_backfill_days(3)["status"] == "success"

    sales_rows = clickhouse_client.query(
        "SELECT account_id, sum(qty), sum(revenue) FROM mrt_sales_daily FINAL"
        " WHERE marketplace = 'ym' AND day = {d:Date} GROUP BY account_id ORDER BY account_id",
        parameters={"d": day},
    ).result_rows
    assert [(r[0], int(r[1]), float(r[2])) for r in sales_rows] == [
        ("11111", 1, 1000.0),
        ("22222", 1, 1200.0),
    ]

    stock_rows = clickhouse_client.query(
        "SELECT account_id, sum(stock_end) FROM mrt_stock_daily FINAL"
        " WHERE marketplace = 'ym' AND day = {d:Date} GROUP BY account_id ORDER BY account_id",
        parameters={"d": day},
    ).result_rows
    assert [(r[0], int(r[1])) for r in stock_rows] == [("11111", 20), ("22222", 8)]

    price_rows = PricingService(clickhouse_client, "default").breakdown("ym")
    assert sorted((r.account_id, r.seller_price) for r in price_rows) == [
        ("11111", 1000.0),
        ("22222", 1200.0),
    ]

    econ_all = ArticleEconomicsService(clickhouse_client, "default").build(
        day - timedelta(days=1), day, marketplace="ym"
    )
    econ_fby = ArticleEconomicsService(clickhouse_client, "default").build(
        day - timedelta(days=1), day, marketplace="ym", account_id="11111"
    )
    econ_fbs = ArticleEconomicsService(clickhouse_client, "default").build(
        day - timedelta(days=1), day, marketplace="ym", account_id="22222"
    )
    assert float(econ_fby["total"]["revenue"]) == 1000.0
    assert float(econ_fbs["total"]["revenue"]) == 1200.0
    assert float(econ_all["total"]["revenue"]) == 2200.0

    funnel_rows = clickhouse_client.query(
        "SELECT account_id, sum(views) FROM mrt_funnel_daily FINAL"
        " WHERE marketplace = 'ym' AND day = {d:Date} GROUP BY account_id ORDER BY account_id",
        parameters={"d": day},
    ).result_rows
    assert [(r[0], int(r[1])) for r in funnel_rows] == [("11111", 100), ("22222", 50)]

    fin_rows = clickhouse_client.query(
        "SELECT account_id, sum(net_accrued) FROM mrt_finance_daily FINAL"
        " WHERE marketplace = 'ym' AND day = {d:Date} GROUP BY account_id ORDER BY account_id",
        parameters={"d": day},
    ).result_rows
    assert len(fin_rows) == 2
    fin_by_acc = {r[0]: float(r[1]) for r in fin_rows}
    assert set(fin_by_acc) == {"11111", "22222"}

    biz_rows = clickhouse_client.query(
        "SELECT account_id, count() FROM raw_ym_finance FINAL"
        " WHERE transaction_id = 'tx-biz-boost' GROUP BY account_id",
    ).result_rows
    assert [(r[0], int(r[1])) for r in biz_rows] == [("11111", 1)]

    month_start = day.replace(day=1)
    pnl_mart_rows = clickhouse_client.query(
        "SELECT account_id, sum(net_profit_rub) FROM mrt_pnl_monthly FINAL"
        " WHERE marketplace = 'ym' AND month = {m:Date} GROUP BY account_id ORDER BY account_id",
        parameters={"m": month_start},
    ).result_rows
    assert {r[0] for r in pnl_mart_rows} == {"11111", "22222"}

    pnl_all = PnlService(clickhouse_client, "default").get_pnl(month_start, day, marketplace="ym")
    pnl_fby = PnlService(clickhouse_client, "default").get_pnl(
        month_start, day, marketplace="ym", account_id="11111"
    )
    pnl_fbs = PnlService(clickhouse_client, "default").get_pnl(
        month_start, day, marketplace="ym", account_id="22222"
    )
    assert sum(r.net_profit_rub for r in pnl_all) == pytest.approx(
        sum(r.net_profit_rub for r in pnl_fby) + sum(r.net_profit_rub for r in pnl_fbs), abs=0.01
    )
