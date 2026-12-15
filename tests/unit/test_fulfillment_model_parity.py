"""Unit tests for end-to-end fulfillment_model parity across WB, Ozon, and YM."""

from __future__ import annotations

import json
from datetime import date
from typing import Any

import pytest
from app.services.article_economics_service import ArticleEconomicsService
from app.services.daily_pnl_service import DailyPnlService
from app.services.metrics_service import MetricsService
from app.services.pnl_service import PnlService
from app.services.query_cache import QueryCache

from common.fulfillment import (
    FULFILLMENT_FILTER_GROUPS,
    expand_fulfillment_filter,
    matches_fulfillment_filter,
    normalize_fulfillment_model,
)


class _Result:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows
        self.result_rows = [tuple(r.values()) for r in rows]
        self.column_names = tuple(rows[0].keys()) if rows else ()

    def named_results(self) -> list[dict[str, Any]]:
        return self._rows


class _FakeRedis:
    def __init__(self) -> None:
        self.store: dict[str, Any] = {}
        self.gen = 1

    def get(self, key: str) -> Any:
        if key.endswith(":generation"):
            return str(self.gen).encode()
        return self.store.get(key)

    def mget(self, keys: list[str]) -> list[Any]:
        return [self.get(k) for k in keys]

    def setex(self, key: str, ttl: int, val: bytes) -> None:
        self.store[key] = val

    def set(self, key: str, val: bytes, ex: int | None = None) -> None:
        self.store[key] = val


class _MockChClient:
    def __init__(self, handler: Any) -> None:
        self._handler = handler
        self.queries: list[tuple[str, dict[str, Any]]] = []

    def query(self, sql: str, parameters: dict[str, Any] | None = None, **_kw: Any) -> _Result:
        params = parameters or {}
        self.queries.append((sql, params))
        return _Result(self._handler(sql, params))

    def query_row_block_stream(
        self, sql: str, parameters: dict[str, Any] | None = None, **_kw: Any
    ) -> Any:
        params = parameters or {}
        self.queries.append((sql, params))
        rows = self._handler(sql, params)

        class _Stream:
            def __enter__(self) -> _Stream:
                return self

            def __iter__(self) -> Any:
                return iter([[tuple(r.values()) for r in rows]] if rows else [])

            def __exit__(self, *_args: Any) -> None:
                return None

        return _Stream()


def test_common_fulfillment_contract() -> None:
    assert FULFILLMENT_FILTER_GROUPS["fbo"] == ("FBO", "FBW", "FBY")
    assert FULFILLMENT_FILTER_GROUPS["fbs"] == ("FBS",)
    assert "RFBS" in FULFILLMENT_FILTER_GROUPS["dbs"]
    assert "DBS" in FULFILLMENT_FILTER_GROUPS["dbs"]

    assert expand_fulfillment_filter("") == ()
    assert expand_fulfillment_filter(None) == ()
    assert expand_fulfillment_filter("fbo") == ("FBO", "FBW", "FBY")
    assert expand_fulfillment_filter("FBS") == ("FBS",)
    assert expand_fulfillment_filter("dbs") == ("DBS", "RFBS", "DBW", "EXPRESS", "PICKUP", "EDBS")
    with pytest.raises(ValueError):
        expand_fulfillment_filter("unknown")

    assert normalize_fulfillment_model("Склад WB", marketplace="wb") == "FBW"
    assert normalize_fulfillment_model("Склад продавца", marketplace="wb") == "FBS"
    assert normalize_fulfillment_model("Fbo", marketplace="ozon") == "FBO"
    assert normalize_fulfillment_model("Fbs", marketplace="ozon") == "FBS"
    assert normalize_fulfillment_model("rFbs", marketplace="ozon") == "RFBS"
    assert normalize_fulfillment_model("Fby", marketplace="ym") == "FBY"
    assert normalize_fulfillment_model("Express", marketplace="ym") == "EXPRESS"
    assert normalize_fulfillment_model("Курьером", marketplace="wb") == ""
    assert normalize_fulfillment_model("Неизвестно", marketplace="ozon") == ""
    assert normalize_fulfillment_model("", marketplace="wb") == ""

    assert matches_fulfillment_filter("FBW", "fbo") is True
    assert matches_fulfillment_filter("FBO", "fbo") is True
    assert matches_fulfillment_filter("FBY", "fbo") is True
    assert matches_fulfillment_filter("FBS", "fbo") is False
    assert matches_fulfillment_filter("RFBS", "dbs") is True
    assert matches_fulfillment_filter("", "fbo") is False
    assert matches_fulfillment_filter("", "") is True


def test_query_cache_isolates_fulfillment_model_for_stocks_and_sales() -> None:
    redis = _FakeRedis()
    cache = QueryCache(redis, ttl_seconds=60, max_entry_bytes=65536)  # type: ignore[arg-type]

    def _handler(sql: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        fm = params.get("fulfillment_model", "")
        if "mrt_sales_daily" in sql:
            return [{"fulfillment_model": fm or "ALL", "revenue": 100 if fm == "fbo" else 200}]
        return [{"fulfillment_model": fm or "ALL", "stock_end": 10 if fm == "fbo" else 20}]

    ch = _MockChClient(_handler)
    svc = MetricsService(ch, cache)  # type: ignore[arg-type]

    s_all = svc.stocks_current(
        organization_id="default",
        marketplace="",
        account_id="",
        limit=50,
        offset=0,
        fulfillment_model="",
    )
    s_fbo = svc.stocks_current(
        organization_id="default",
        marketplace="",
        account_id="",
        limit=50,
        offset=0,
        fulfillment_model="fbo",
    )
    s_fbs = svc.stocks_current(
        organization_id="default",
        marketplace="",
        account_id="",
        limit=50,
        offset=0,
        fulfillment_model="fbs",
    )
    assert s_all[0]["fulfillment_model"] == "ALL"
    assert s_fbo[0]["fulfillment_model"] == "fbo"
    assert s_fbs[0]["fulfillment_model"] == "fbs"

    d_from = date(2026, 12, 1)
    d_to = date(2026, 12, 10)
    sd_all = svc.sales_daily(
        organization_id="default",
        date_from=d_from,
        date_to=d_to,
        marketplace="",
        account_id="",
        limit=50,
        offset=0,
        fulfillment_model="",
    )
    sd_fbo = svc.sales_daily(
        organization_id="default",
        date_from=d_from,
        date_to=d_to,
        marketplace="",
        account_id="",
        limit=50,
        offset=0,
        fulfillment_model="fbo",
    )
    sd_fbs = svc.sales_daily(
        organization_id="default",
        date_from=d_from,
        date_to=d_to,
        marketplace="",
        account_id="",
        limit=50,
        offset=0,
        fulfillment_model="fbs",
    )
    assert sd_all[0]["fulfillment_model"] == "ALL"
    assert sd_fbo[0]["fulfillment_model"] == "fbo"
    assert sd_fbs[0]["fulfillment_model"] == "fbs"
    assert len(redis.store) == 6


def test_article_economics_fulfillment_model_parity_and_conservation() -> None:
    day_str = "2026-12-10"
    d = date(2026, 12, 10)

    def _handler(sql: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        if "FROM mrt_stock_daily" in sql:
            return []
        if "FROM dim_account" in sql:
            return [
                {"marketplace": "ozon", "account_id": "oz-1"},
                {"marketplace": "wb", "account_id": "wb-1"},
                {"marketplace": "ym", "account_id": "ym-fby"},
                {"marketplace": "ym", "account_id": "ym-fbs"},
            ]
        if "FROM dim_product " in sql:
            return [
                {
                    "marketplace": "ozon",
                    "account_id": "oz-1",
                    "product_id": "101",
                    "offer_id": "OZ-1",
                    "title": "Ozon SKU",
                    "image_url": None,
                },
                {
                    "marketplace": "wb",
                    "account_id": "wb-1",
                    "product_id": "202",
                    "offer_id": "WB-1",
                    "title": "WB SKU",
                    "image_url": None,
                },
                {
                    "marketplace": "ym",
                    "account_id": "ym-fby",
                    "product_id": "303",
                    "offer_id": "YM-1",
                    "title": "YM FBY",
                    "image_url": None,
                },
                {
                    "marketplace": "ym",
                    "account_id": "ym-fbs",
                    "product_id": "304",
                    "offer_id": "YM-2",
                    "title": "YM FBS",
                    "image_url": None,
                },
            ]
        if "FROM raw_ozon_finance_ops" in sql:
            return [
                {
                    "account_id": "oz-1",
                    "payload": json.dumps(
                        {
                            "date": day_str,
                            "accrued_category": "POSTING",
                            "unit_number": "p-fbo",
                            "total_amount": {"amount": "1800", "currency": "RUB"},
                            "posting": {
                                "delivery_schema": "Fbo",
                                "products": [
                                    {
                                        "sku": 101,
                                        "quantity": 1,
                                        "commission": {
                                            "sale_amount": {"amount": "2000"},
                                            "commission": {"amount": "-200"},
                                        },
                                    }
                                ],
                            },
                        }
                    ),
                },
                {
                    "account_id": "oz-1",
                    "payload": json.dumps(
                        {
                            "date": day_str,
                            "accrued_category": "POSTING",
                            "unit_number": "p-fbs",
                            "total_amount": {"amount": "1350", "currency": "RUB"},
                            "posting": {
                                "delivery_schema": "Fbs",
                                "products": [
                                    {
                                        "sku": 101,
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
                    "account_id": "oz-1",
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
            ]
        if "FROM raw_wb_sales_report" in sql:
            return [
                {
                    "day": d,
                    "account_id": "wb-1",
                    "payload": json.dumps(
                        {
                            "rrd_id": 1,
                            "srid": "s-fbw",
                            "nm_id": 202,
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
                    "day": d,
                    "account_id": "wb-1",
                    "payload": json.dumps(
                        {
                            "rrd_id": 2,
                            "srid": "s-fbs",
                            "nm_id": 202,
                            "quantity": 1,
                            "doc_type_name": "Продажа",
                            "supplier_oper_name": "Продажа",
                            "warehouseType": "Склад продавца",
                            "delivery_method": "Курьером",
                            "retail_price_withdisc_rub": 1200,
                            "ppvz_for_pay": 1000,
                        }
                    ),
                },
                {
                    "day": d,
                    "account_id": "wb-1",
                    "payload": json.dumps(
                        {
                            "rrd_id": 3,
                            "nm_id": 0,
                            "doc_type_name": "Удержание",
                            "supplier_oper_name": "Прочее удержание",
                            "deduction": 100,
                        }
                    ),
                },
            ]
        if "FROM raw_ym_campaigns" in sql:
            return [
                {"account_id": "ym-fby", "campaign_type": "FBY"},
                {"account_id": "ym-fbs", "campaign_type": "FBS"},
            ]
        if "FROM stg_sales" in sql and "ym_accounts" in params:
            aids = set(params.get("ym_accounts") or [])
            out = []
            if "ym-fby" in aids:
                out.append(
                    {
                        "day": d,
                        "account_id": "ym-fby",
                        "order_id": "1",
                        "product_id": "303",
                        "offer_id": "YM-1",
                        "qty": 1,
                        "price_gross": 900.0,
                        "buyer_price": 900.0,
                        "payout": 900.0,
                        "is_return": 0,
                        "has_estimated_payout": 0,
                        "fee": 0.0,
                        "acquiring": 0.0,
                        "logistics": 0.0,
                    }
                )
            if "ym-fbs" in aids:
                out.append(
                    {
                        "day": d,
                        "account_id": "ym-fbs",
                        "order_id": "2",
                        "product_id": "304",
                        "offer_id": "YM-2",
                        "qty": 1,
                        "price_gross": 700.0,
                        "buyer_price": 700.0,
                        "payout": 700.0,
                        "is_return": 0,
                        "has_estimated_payout": 0,
                        "fee": 0.0,
                        "acquiring": 0.0,
                        "logistics": 0.0,
                    }
                )
            return out
        if "FROM raw_ym_order_stats" in sql or "FROM raw_ym_orders" in sql:
            return []
        if "FROM raw_ym_finance" in sql:
            aids = set(params.get("ym_accounts") or [])
            out = []
            if "ym-fby" in aids:
                out.append(
                    {
                        "account_id": "ym-fby",
                        "event_date": d,
                        "order_id": 1,
                        "offer_id": "YM-1",
                        "transaction_type": "PAYMENT",
                        "service_type": "Платёж покупателя",
                        "amount": 900,
                        "payout": 0,
                        "transaction_source": "",
                        "payment_status": "",
                    }
                )
            if "ym-fbs" in aids:
                out.append(
                    {
                        "account_id": "ym-fbs",
                        "event_date": d,
                        "order_id": 2,
                        "offer_id": "YM-2",
                        "transaction_type": "PAYMENT",
                        "service_type": "Платёж покупателя",
                        "amount": 700,
                        "payout": 0,
                        "transaction_source": "",
                        "payment_status": "",
                    }
                )
            return out
        if "FROM mrt_finance_daily" in sql:
            allowed = set(params.get("allowed_models") or [])
            if "ozon_accounts" in params:
                net = 0.0
                if not allowed or "FBO" in allowed:
                    net += 1800.0
                if not allowed or "FBS" in allowed:
                    net += 1350.0
                if not allowed:
                    net -= 200.0
                return [
                    {
                        "account_id": "oz-1",
                        "total_net_accrued": net,
                        "fin_days": 1 if net else 0,
                        "last_day": d,
                    }
                ]
            if "wb_accounts" in params:
                net = 0.0
                if not allowed or "FBW" in allowed:
                    net += 850.0
                if not allowed or "FBS" in allowed:
                    net += 1000.0
                if not allowed:
                    net -= 100.0
                return [
                    {
                        "account_id": "wb-1",
                        "total_net_accrued": net,
                        "fin_days": 1 if net else 0,
                        "last_day": d,
                    }
                ]
            if "ym_accounts" in params:
                out = []
                for aid in params["ym_accounts"]:
                    if aid == "ym-fby":
                        out.append(
                            {
                                "account_id": "ym-fby",
                                "total_net_accrued": 900.0,
                                "fin_days": 1,
                                "last_day": d,
                            }
                        )
                    elif aid == "ym-fbs":
                        out.append(
                            {
                                "account_id": "ym-fbs",
                                "total_net_accrued": 700.0,
                                "fin_days": 1,
                                "last_day": d,
                            }
                        )
                return out
        return []

    ch = _MockChClient(_handler)
    svc = ArticleEconomicsService(ch, "default")  # type: ignore[arg-type]

    res_all = svc.build(d, d, fulfillment_model="")
    res_fbo = svc.build(d, d, fulfillment_model="fbo")
    res_fbs = svc.build(d, d, fulfillment_model="fbs")
    res_dbs = svc.build(d, d, fulfillment_model="dbs")

    assert res_all["errors"] == []
    assert res_all["finance_status"] == "complete"
    assert res_fbo["errors"] == []
    assert res_fbo["finance_status"] == "complete"
    assert res_fbs["errors"] == []
    assert res_fbs["finance_status"] == "complete"
    assert res_dbs["errors"] == []
    assert res_dbs["finance_status"] == "complete"

    # Conservation: FBO + FBS + DBS + unattributed == All
    # Ozon: 2000 (FBO) + 1500 (FBS), WB: 1000 (FBW) + 1200 (FBS), YM: 900 (FBY) + 700 (FBS)
    assert res_fbo["total"]["revenue"] == pytest.approx(2000 + 1000 + 900, abs=0.01)
    assert res_fbs["total"]["revenue"] == pytest.approx(1500 + 1200 + 700, abs=0.01)
    assert (res_dbs["total"] or {}).get("revenue", 0) == pytest.approx(0.0, abs=0.01)
    assert res_all["total"]["revenue"] == pytest.approx(
        res_fbo["total"]["revenue"]
        + res_fbs["total"]["revenue"]
        + ((res_dbs["total"] or {}).get("revenue") or 0),
        abs=0.01,
    )
    assert res_fbo["excluded_unattributed_rub"] == pytest.approx(-300.0, abs=0.01)
    assert res_fbo["unreconciled_delta"] == pytest.approx(0.0, abs=0.01)
    assert res_fbs["unreconciled_delta"] == pytest.approx(0.0, abs=0.01)

    # Drilldown operations respect fulfillment_model for WB, Ozon, and YM
    ops_wb_fbs = svc.operations(
        d, d, marketplace="wb", account_id="wb-1", sku="202", fulfillment_model="fbs"
    )
    assert len(ops_wb_fbs["operations"]) == 2
    assert sum(op["amount"] for op in ops_wb_fbs["operations"]) == pytest.approx(1000.0, abs=0.01)

    ops_oz_fbs = svc.operations(
        d, d, marketplace="ozon", account_id="oz-1", sku="101", fulfillment_model="fbs"
    )
    assert len(ops_oz_fbs["operations"]) == 2
    assert sum(op["amount"] for op in ops_oz_fbs["operations"]) == pytest.approx(1350.0, abs=0.01)

    ops_ym_fbs = svc.operations(
        d, d, marketplace="ym", account_id="ym-fbs", sku="304", fulfillment_model="fbs"
    )
    assert ops_ym_fbs["operations"]
    ops_ym_fby_under_fbs = svc.operations(
        d, d, marketplace="ym", account_id="ym-fby", sku="303", fulfillment_model="fbs"
    )
    assert ops_ym_fby_under_fbs["operations"] == []


def test_daily_pnl_and_pnl_service_fulfillment_filter() -> None:
    d = date(2026, 12, 10)

    def _handler(sql: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        if "FROM stg_sales" in sql:
            allowed = set(params.get("allowed_models") or [])
            if not allowed:
                return [
                    {
                        "day": d,
                        "marketplace": "wb",
                        "account_id": "wb-1",
                        "qty": 2,
                        "sales_revenue": 2200.0,
                        "returns_amount": 0.0,
                        "net_buyer_revenue": 2200.0,
                        "missing_buyer": 0,
                        "payout_after_commission": 1850.0,
                        "cogs": 500.0,
                        "missing_costs": 0,
                    }
                ]
            if "FBW" in allowed:
                return [
                    {
                        "day": d,
                        "marketplace": "wb",
                        "account_id": "wb-1",
                        "qty": 1,
                        "sales_revenue": 1000.0,
                        "returns_amount": 0.0,
                        "net_buyer_revenue": 1000.0,
                        "missing_buyer": 0,
                        "payout_after_commission": 850.0,
                        "cogs": 200.0,
                        "missing_costs": 0,
                    }
                ]
            return []
        if "FROM mrt_stock_daily" in sql:
            return []
        if "FROM dim_account" in sql:
            return [{"marketplace": "wb", "account_id": "wb-1"}]
        if "FROM mrt_pnl_monthly" in sql:
            allowed = set(params.get("allowed_models") or [])
            if not allowed:
                return [
                    {
                        "month": date(2026, 12, 1),
                        "organization_id": "default",
                        "marketplace": "wb",
                        "account_id": "wb-1",
                        "revenue_rub": 2200.0,
                        "commission_rub": 350.0,
                        "logistics_rub": 0.0,
                        "returns_cost_rub": 0.0,
                        "storage_rub": 0.0,
                        "other_costs_rub": 100.0,
                        "net_accrued_rub": 1750.0,
                        "cogs_rub": 500.0,
                        "gross_profit_rub": 1250.0,
                        "ad_cost_rub": 0.0,
                        "additional_expenses_rub": 0.0,
                        "operating_profit_rub": 1250.0,
                        "ebitda_rub": 1250.0,
                        "net_profit_rub": 1250.0,
                        "margin_pct": 56.82,
                    }
                ]
            if "FBW" in allowed:
                return [
                    {
                        "month": date(2026, 12, 1),
                        "organization_id": "default",
                        "marketplace": "wb",
                        "account_id": "wb-1",
                        "revenue_rub": 1000.0,
                        "commission_rub": 150.0,
                        "logistics_rub": 0.0,
                        "returns_cost_rub": 0.0,
                        "storage_rub": 0.0,
                        "other_costs_rub": 0.0,
                        "net_accrued_rub": 850.0,
                        "cogs_rub": 200.0,
                        "gross_profit_rub": 650.0,
                        "ad_cost_rub": 0.0,
                        "additional_expenses_rub": 0.0,
                        "operating_profit_rub": 650.0,
                        "ebitda_rub": 650.0,
                        "net_profit_rub": 650.0,
                        "margin_pct": 65.0,
                    }
                ]
            return []
        if "FROM mrt_finance_daily" in sql:
            if "fulfillment_model = ''" in sql:
                return [{"net_accrued": -100.0, "financing": 0.0}]
            allowed = set(params.get("allowed_models") or [])
            if not allowed:
                return [
                    {
                        "day": d,
                        "marketplace": "wb",
                        "account_id": "wb-1",
                        "revenue": 2200.0,
                        "net_accrued": 1750.0,
                        "financing": 0.0,
                        "ads": 0.0,
                    }
                ]
            if "FBW" in allowed:
                return [
                    {
                        "day": d,
                        "marketplace": "wb",
                        "account_id": "wb-1",
                        "revenue": 1000.0,
                        "net_accrued": 850.0,
                        "financing": 0.0,
                        "ads": 0.0,
                    }
                ]
            return []
        if "FROM mrt_ads_daily" in sql:
            if "wb_ym_accounts" in params or "wb_accounts" in params:
                return [{"account_id": "wb-1", "total_cost": 300.0, "ads_cost": 300.0}]
            return []
        if "FROM dim_additional_expense" in sql:
            return [{"month": date(2026, 12, 1), "expense_date": d, "amount_rub": 50.0}]
        return []

    ch = _MockChClient(_handler)
    pnl_rows = PnlService(ch, "default").get_pnl(d, d, fulfillment_model="fbo")  # type: ignore[arg-type]
    assert len(pnl_rows) == 1
    assert pnl_rows[0].revenue_rub == pytest.approx(1000.0)

    daily = DailyPnlService(ch, "default").build(d, d, fulfillment_model="fbo")  # type: ignore[arg-type]
    assert daily["fulfillment_model"] == "fbo"
    assert daily["finance_status"] == "complete"
    assert daily["excluded_unattributed_rub"] == pytest.approx(-450.0)
    day_item = next(x for x in daily["items"] if x["day"] == d.isoformat())
    assert day_item["revenue"] == pytest.approx(1000.0)
    assert day_item["external"] == pytest.approx(0.0)


def test_excluded_ads_included_in_article_economics_unattributed() -> None:
    d = date(2026, 12, 10)

    def _handler(sql: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        if "FROM dim_account" in sql:
            return [{"marketplace": "wb", "account_id": "wb-1"}]
        if "FROM raw_wb_sales_report" in sql:
            return [
                {
                    "day": d,
                    "account_id": "wb-1",
                    "payload": json.dumps(
                        {
                            "rrd_id": 1,
                            "srid": "s-fbw",
                            "nm_id": 202,
                            "quantity": 1,
                            "doc_type_name": "Продажа",
                            "supplier_oper_name": "Продажа",
                            "warehouseType": "Склад WB",
                            "retail_price_withdisc_rub": 1000,
                            "ppvz_for_pay": 850,
                        }
                    ),
                }
            ]
        if "FROM mrt_ads_daily" in sql:
            return [{"account_id": "wb-1", "total_cost": 300.0}]
        if "FROM mrt_finance_daily" in sql:
            return [
                {"account_id": "wb-1", "total_net_accrued": 850.0, "fin_days": 1, "last_day": d}
            ]
        return []

    ch = _MockChClient(_handler)
    res = ArticleEconomicsService(ch, "default").build(d, d, fulfillment_model="fbo")  # type: ignore[arg-type]
    assert res["excluded_unattributed_rub"] == pytest.approx(-300.0)
