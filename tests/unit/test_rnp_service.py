"""Tests for RNP service, API endpoints, 4-mode parity, RBAC, and multi-sheet XLSX export."""

from __future__ import annotations

import io
import zipfile
from collections.abc import Iterator
from datetime import date
from typing import Any
from xml.etree import ElementTree as ET

import pytest
from app.api.v1 import rnp as rnp_router
from app.core.auth import ROLE_SCOPES, AuthContext, AuthMethod
from app.core.deps import get_ch_client, get_query_cache
from app.models.organization import OrgMemberRole
from app.services.rnp_service import RnpService
from fastapi import FastAPI
from fastapi.testclient import TestClient

FORBIDDEN_WB_TERMS = ("СПП WB", "склад WB", "штрафы ВБ", "nmID")


class _FakeResult:
    def __init__(self, column_names: list[str], result_rows: list[tuple[Any, ...]]) -> None:
        self.column_names = column_names
        self.result_rows = result_rows

    def named_results(self) -> Iterator[dict[str, Any]]:
        for row in self.result_rows:
            yield dict(zip(self.column_names, row, strict=True))


class _FakeRnpClickHouse:
    """In-memory ClickHouse test double supporting WB, Ozon, and YM datasets."""

    def __init__(self) -> None:
        self.accounts: dict[tuple[str, str, str], str] = {
            ("org-a", "wb", "wb-1"): "WB Test",
            ("org-a", "ozon", "oz-1"): "Ozon Test",
            ("org-a", "ym", "ym-1"): "YM Test",
            ("org-b", "ozon", "oz-other"): "Other Org Ozon",
        }
        self.catalog: list[dict[str, Any]] = [
            {
                "marketplace": "wb",
                "account_id": "wb-1",
                "product_id": "1001",
                "offer_id": "ART-WB-1",
                "title": "Товар WB 1",
                "image_url": "https://example.com/wb1.jpg",
            },
            {
                "marketplace": "ozon",
                "account_id": "oz-1",
                "product_id": "2001",
                "offer_id": "ART-OZ-1",
                "title": "Товар Ozon 1",
                "image_url": "https://example.com/oz1.jpg",
            },
            {
                "marketplace": "ym",
                "account_id": "ym-1",
                "product_id": "3001",
                "offer_id": "ART-YM-1",
                "title": "Товар YM 1",
                "image_url": "https://example.com/ym1.jpg",
            },
        ]
        # Synthetic orders / sales / profit / finance / ads / funnel / stocks / adjustments / notes
        self.stg_orders: list[dict[str, Any]] = [
            {
                "day": date(2026, 10, 10),
                "marketplace": "wb",
                "account_id": "wb-1",
                "product_id": "1001",
                "orders_qty": 10,
                "orders_rub": 10_000.0,
                "cancellations_qty": 1,
            },
            {
                "day": date(2026, 10, 10),
                "marketplace": "ym",
                "account_id": "ym-1",
                "product_id": "3001",
                "orders_qty": 5,
                "orders_rub": 7_500.0,
                "cancellations_qty": 0,
            },
        ]
        self.ozon_orders: list[dict[str, Any]] = [
            {
                "day": date(2026, 10, 10),
                "account_id": "oz-1",
                "product_id": "2001",
                "orders_qty": 8,
                "orders_rub": 12_000.0,
                "cancellations_qty": 1,
            }
        ]
        self.sales: list[dict[str, Any]] = [
            {
                "day": date(2026, 10, 10),
                "marketplace": "wb",
                "account_id": "wb-1",
                "product_id": "1001",
                "buyouts_qty": 8,
                "revenue_rub": 8_000.0,
                "buyer_sum": 6_400.0,
                "missing_buyer": 0,
                "returns_qty": 1,
            },
            {
                "day": date(2026, 10, 10),
                "marketplace": "ozon",
                "account_id": "oz-1",
                "product_id": "2001",
                "buyouts_qty": 6,
                "revenue_rub": 9_000.0,
                "buyer_sum": None,
                "missing_buyer": 1,
                "returns_qty": 0,
            },
            {
                "day": date(2026, 10, 10),
                "marketplace": "ym",
                "account_id": "ym-1",
                "product_id": "3001",
                "buyouts_qty": 4,
                "revenue_rub": 6_000.0,
                "buyer_sum": 5_400.0,
                "missing_buyer": 0,
                "returns_qty": 0,
            },
        ]
        self.profit: list[dict[str, Any]] = [
            {
                "day": date(2026, 10, 10),
                "marketplace": "wb",
                "account_id": "wb-1",
                "product_id": "1001",
                "profit_rub": 3_200.0,
                "total_cost_rub": 2_400.0,
                "missing_qty": 0,
            },
            {
                "day": date(2026, 10, 10),
                "marketplace": "ozon",
                "account_id": "oz-1",
                "product_id": "2001",
                "profit_rub": 3_800.0,
                "total_cost_rub": 2_700.0,
                "missing_qty": 0,
            },
            {
                "day": date(2026, 10, 10),
                "marketplace": "ym",
                "account_id": "ym-1",
                "product_id": "3001",
                "profit_rub": 2_500.0,
                "total_cost_rub": 1_800.0,
                "missing_qty": 0,
            },
        ]
        self.finance: list[dict[str, Any]] = [
            {
                "day": date(2026, 10, 10),
                "marketplace": "wb",
                "account_id": "wb-1",
                "fin_revenue": 8_000.0,
                "net_accrued": 6_100.0,
                "financing": 0.0,
            },
            {
                "day": date(2026, 10, 10),
                "marketplace": "ozon",
                "account_id": "oz-1",
                "fin_revenue": 9_000.0,
                "net_accrued": 7_100.0,
                "financing": 0.0,
            },
            {
                "day": date(2026, 10, 10),
                "marketplace": "ym",
                "account_id": "ym-1",
                "fin_revenue": 6_000.0,
                "net_accrued": 4_700.0,
                "financing": 0.0,
            },
        ]
        self.task_runs: list[dict[str, Any]] = []
        self.mrt_ads: list[dict[str, Any]] = [
            {
                "day": date(2026, 10, 10),
                "marketplace": "wb",
                "account_id": "wb-1",
                "cost_rub": 500.0,
                "impressions": 2_000,
                "clicks": 100,
                "carts": 12,
                "orders": 4,
            },
            {
                "day": date(2026, 10, 10),
                "marketplace": "ozon",
                "account_id": "oz-1",
                "cost_rub": 600.0,
                "impressions": 3_000,
                "clicks": 150,
                "carts": 20,
                "orders": 5,
            },
        ]
        self.ozon_sku_ads: list[dict[str, Any]] = [
            {
                "day": date(2026, 10, 10),
                "account_id": "oz-1",
                "product_id": "2001",
                "cost_rub": 600.0,
                "impressions": 3_000,
                "clicks": 150,
                "orders": 5,
            }
        ]
        self.ym_ads: list[dict[str, Any]] = [
            {
                "day": date(2026, 10, 10),
                "account_id": "ym-1",
                "product_id": "3001",
                "cost_rub": 300.0,
                "impressions": 1_500,
                "clicks": 80,
                "carts": 10,
                "orders": 3,
            }
        ]
        self.wb_funnel: list[dict[str, Any]] = [
            {
                "day": date(2026, 10, 10),
                "account_id": "wb-1",
                "product_id": "1001",
                "views": 400,
                "favorites": 35,
                "carts": 45,
                "orders": 10,
            }
        ]
        self.ozon_funnel: list[dict[str, Any]] = [
            {
                "day": date(2026, 10, 10),
                "marketplace": "ozon",
                "account_id": "oz-1",
                "product_id": "2001",
                "impressions": 5_000,
                "clicks": 250,
                "carts": 30,
            }
        ]
        self.ym_funnel: list[dict[str, Any]] = [
            {
                "day": date(2026, 10, 10),
                "account_id": "ym-1",
                "product_id": "3001",
                "impressions": 2_500,
                "clicks": 120,
                "carts": 15,
                "orders": 5,
            }
        ]
        self.stocks: list[dict[str, Any]] = [
            {
                "day": date(2026, 10, 10),
                "marketplace": "wb",
                "account_id": "wb-1",
                "product_id": "1001",
                "stock_qty": 80.0,
                "unit_cost": 300.0,
            },
            {
                "day": date(2026, 10, 10),
                "marketplace": "ozon",
                "account_id": "oz-1",
                "product_id": "2001",
                "stock_qty": 60.0,
                "unit_cost": 450.0,
            },
            {
                "day": date(2026, 10, 10),
                "marketplace": "ym",
                "account_id": "ym-1",
                "product_id": "3001",
                "stock_qty": 40.0,
                "unit_cost": 450.0,
            },
        ]
        self.adjustments: list[dict[str, Any]] = [
            {
                "organization_id": "org-a",
                "event_date": date(2026, 10, 10),
                "marketplace": "ozon",
                "account_id": "oz-1",
                "product_id": "2001",
                "offer_id": "ART-OZ-1",
                "kind": "external_ad",
                "qty": 0,
                "unit_buyout_rub": 0.0,
                "extra_cost_rub": 0.0,
                "total_amount_rub": 400.0,
                "is_deleted": 0,
            },
            {
                "organization_id": "org-a",
                "event_date": date(2026, 10, 10),
                "marketplace": "ozon",
                "account_id": "oz-1",
                "product_id": "2001",
                "offer_id": "ART-OZ-1",
                "kind": "self_buyout",
                "qty": 1,
                "unit_buyout_rub": 1_500.0,
                "extra_cost_rub": 120.0,
                "total_amount_rub": 1_620.0,
                "is_deleted": 0,
            },
        ]
        self.notes: list[dict[str, Any]] = [
            {
                "note_id": "n-1",
                "organization_id": "org-a",
                "marketplace": "ozon",
                "account_id": "oz-1",
                "product_id": "2001",
                "offer_id": "ART-OZ-1",
                "note_date": date(2026, 10, 10),
                "note_type": "price_change",
                "title": "Снижение цены на 5%",
                "hypothesis_text": "Рост CR в корзину",
                "result_text": "CR вырос",
                "status": "confirmed",
                "ab_hold_enabled": 0,
                "ab_start_date": None,
                "ab_end_date": None,
                "is_deleted": 0,
            }
        ]
        self.plans: dict[tuple[str, date, str, str, str], dict[str, Any]] = {}

    def insert(self, table: str, data: list[list[Any]], column_names: list[str]) -> None:
        if table != "dim_sales_plan":
            raise AssertionError(f"Unexpected insert into {table}")
        for row in data:
            rec = dict(zip(column_names, row, strict=True))
            key = (
                str(rec["organization_id"]),
                rec["plan_month"],
                str(rec["marketplace"]),
                str(rec["account_id"]),
                str(rec["product_id"]),
            )
            self.plans[key] = rec

    tax_queries = 0

    def query(
        self, sql: str, parameters: dict[str, Any] | None = None, settings: Any = None
    ) -> _FakeResult:
        if "FROM dim_tax_settings" in sql:
            self.tax_queries += 1
            return _FakeResult([], [])
        params = parameters or {}
        if "FROM system.columns" in sql:
            tbl = params.get("tbl", "")
            cols_map = {
                "mrt_ads_daily": [
                    "marketplace",
                    "account_id",
                    "day",
                    "cost",
                    "cost_cash_rub",
                    "cost_bonuses",
                    "impressions",
                    "clicks",
                    "cart_additions",
                    "orders",
                ],
                "raw_ym_ads": [
                    "account_id",
                    "day",
                    "product_id",
                    "offer_id",
                    "attribution_type",
                    "impressions",
                    "clicks",
                    "cart_additions",
                    "orders",
                    "cost",
                    "cost_cash_rub",
                    "cost_bonuses",
                ],
            }
            return _FakeResult(["name"], [(c,) for c in cols_map.get(tbl, [])])

        if "SELECT count() FROM dim_account" in sql:
            oid = params["oid"]
            mp = params["mp"]
            aid = params["aid"]
            cnt = 1 if (oid, mp, aid) in self.accounts else 0
            return _FakeResult(["count()"], [(cnt,)])

        if "SELECT marketplace, account_id FROM dim_account" in sql:
            oid = params["oid"]
            mp = params.get("mp", "")
            aid = params.get("aid", "")
            rows = [
                (m, a)
                for (o, m, a) in sorted(self.accounts)
                if o == oid and (not mp or m == mp) and (not aid or a == aid)
            ]
            return _FakeResult(["marketplace", "account_id"], rows)

        if "FROM dim_sales_plan" in sql:
            oid = params["oid"]
            if "SELECT plan_month, marketplace, account_id, product_id, plan_id" in sql:
                months = set(params.get("months") or [])
                out = [
                    (
                        v["plan_month"],
                        v["marketplace"],
                        v["account_id"],
                        v["product_id"],
                        v["plan_id"],
                    )
                    for k, v in self.plans.items()
                    if k[0] == oid and v["plan_month"] in months
                ]
                return _FakeResult(
                    ["plan_month", "marketplace", "account_id", "product_id", "plan_id"], out
                )

            cols = [
                "plan_id",
                "organization_id",
                "marketplace",
                "account_id",
                "plan_month",
                "product_id",
                "offer_id",
                "group_sku",
                "plan_margin_rub",
                "plan_avg_check_rub",
                "plan_buyout_pct",
                "plan_margin_pct",
                "plan_drr_pct",
                "plan_orders_qty",
                "plan_orders_rub",
                "plan_revenue_rub",
                "plan_ad_spend_rub",
                "competitor_ref_url",
                "competitor_monthly_qty",
                "competitor_avg_check_rub",
                "is_deleted",
                "updated_at",
            ]
            pid_filter = params.get("pid")
            pm_filter = params.get("pm")
            months_filter = set(params.get("months") or [])
            mp_filter = params.get("mp")
            aid_filter = params.get("aid")
            out_rows: list[tuple[Any, ...]] = []
            for k, v in sorted(self.plans.items()):
                if k[0] != oid or v.get("is_deleted", 0) != 0:
                    continue
                if pid_filter and v["plan_id"] != pid_filter:
                    continue
                if pm_filter and v["plan_month"] != pm_filter:
                    continue
                if months_filter and v["plan_month"] not in months_filter:
                    continue
                if mp_filter and v["marketplace"] != mp_filter:
                    continue
                if aid_filter and v["account_id"] != aid_filter:
                    continue
                out_rows.append(tuple(v[c] for c in cols))
            return _FakeResult(cols, out_rows)

        if "FROM dim_product FINAL" in sql:
            accts = set(params.get("accounts") or [])
            return _FakeResult(
                ["marketplace", "account_id", "product_id", "offer_id", "title"],
                [
                    (r["marketplace"], r["account_id"], r["product_id"], r["offer_id"], r["title"])
                    for r in self.catalog
                    if (r["marketplace"], r["account_id"]) in accts
                ],
            )

        if "FROM mrt_price_current FINAL" in sql:
            accts = set(params.get("accounts") or [])
            return _FakeResult(
                ["marketplace", "account_id", "product_id", "offer_id", "title", "image_url"],
                [
                    (
                        r["marketplace"],
                        r["account_id"],
                        r["product_id"],
                        r["offer_id"],
                        r["title"],
                        r["image_url"],
                    )
                    for r in self.catalog
                    if (r["marketplace"], r["account_id"]) in accts
                ],
            )

        if "FROM stg_orders FINAL" in sql:
            accts = set(params.get("accts") or [])
            df, dt = params["dfrom"], params["dto"]
            return _FakeResult(
                [
                    "day",
                    "marketplace",
                    "account_id",
                    "product_id",
                    "orders_qty",
                    "orders_rub",
                    "cancellations_qty",
                ],
                [
                    (
                        r["day"],
                        r["marketplace"],
                        r["account_id"],
                        r["product_id"],
                        r["orders_qty"],
                        r["orders_rub"],
                        r["cancellations_qty"],
                    )
                    for r in self.stg_orders
                    if (r["marketplace"], r["account_id"]) in accts and df <= r["day"] <= dt
                ],
            )

        if "FROM raw_ozon_postings" in sql:
            aids = set(params.get("aids") or [])
            df, dt = params["dfrom"], params["dto"]
            return _FakeResult(
                [
                    "day",
                    "account_id",
                    "product_id",
                    "orders_qty",
                    "orders_rub",
                    "cancellations_qty",
                ],
                [
                    (
                        r["day"],
                        r["account_id"],
                        r["product_id"],
                        r["orders_qty"],
                        r["orders_rub"],
                        r["cancellations_qty"],
                    )
                    for r in self.ozon_orders
                    if r["account_id"] in aids and df <= r["day"] <= dt
                ],
            )

        if "FROM mrt_sales_daily FINAL" in sql:
            accts = set(params.get("accounts") or [])
            df = params.get("dfrom") or params.get("vstart")
            dt = params.get("dto") or params.get("vend")
            if "qty_30d" in sql:
                return _FakeResult(
                    ["marketplace", "account_id", "product_id", "qty_30d"],
                    [
                        (r["marketplace"], r["account_id"], r["product_id"], r["buyouts_qty"])
                        for r in self.sales
                        if (r["marketplace"], r["account_id"]) in accts and df <= r["day"] <= dt
                    ],
                )
            return _FakeResult(
                [
                    "day",
                    "marketplace",
                    "account_id",
                    "product_id",
                    "buyouts_qty",
                    "revenue_rub",
                    "buyer_sum",
                    "missing_buyer",
                    "returns_qty",
                ],
                [
                    (
                        r["day"],
                        r["marketplace"],
                        r["account_id"],
                        r["product_id"],
                        r["buyouts_qty"],
                        r["revenue_rub"],
                        r["buyer_sum"],
                        r["missing_buyer"],
                        r["returns_qty"],
                    )
                    for r in self.sales
                    if (r["marketplace"], r["account_id"]) in accts and df <= r["day"] <= dt
                ],
            )

        if "FROM mrt_profit_daily FINAL" in sql:
            accts = set(params.get("accounts") or [])
            df, dt = params["dfrom"], params["dto"]
            return _FakeResult(
                [
                    "day",
                    "marketplace",
                    "account_id",
                    "product_id",
                    "profit_rub",
                    "total_cost_rub",
                    "missing_qty",
                ],
                [
                    (
                        r["day"],
                        r["marketplace"],
                        r["account_id"],
                        r["product_id"],
                        r["profit_rub"],
                        r["total_cost_rub"],
                        r["missing_qty"],
                    )
                    for r in self.profit
                    if (r["marketplace"], r["account_id"]) in accts and df <= r["day"] <= dt
                ],
            )

        if "FROM mrt_finance_daily FINAL" in sql:
            accts = set(params.get("accounts") or [])
            df, dt = params["dfrom"], params["dto"]
            return _FakeResult(
                ["day", "marketplace", "account_id", "fin_revenue", "net_accrued", "financing"],
                [
                    (
                        r["day"],
                        r["marketplace"],
                        r["account_id"],
                        r["fin_revenue"],
                        r["net_accrued"],
                        r["financing"],
                    )
                    for r in self.finance
                    if (r["marketplace"], r["account_id"]) in accts and df <= r["day"] <= dt
                ],
            )

        if "FROM sys_task_runs" in sql:
            return _FakeResult(
                ["task_name", "status"],
                [(r["task_name"], r["status"]) for r in self.task_runs],
            )

        if "FROM mrt_ads_daily FINAL" in sql:
            accts = set(params.get("accts") or [])
            df, dt = params["dfrom"], params["dto"]
            return _FakeResult(
                [
                    "day",
                    "marketplace",
                    "account_id",
                    "cost_rub",
                    "impressions",
                    "clicks",
                    "carts",
                    "orders",
                ],
                [
                    (
                        r["day"],
                        r["marketplace"],
                        r["account_id"],
                        r["cost_rub"],
                        r["impressions"],
                        r["clicks"],
                        r["carts"],
                        r["orders"],
                    )
                    for r in self.mrt_ads
                    if (r["marketplace"], r["account_id"]) in accts and df <= r["day"] <= dt
                ],
            )

        if "FROM raw_ozon_sku_ad_reports FINAL" in sql:
            aids = set(params.get("aids") or [])
            df, dt = params["dfrom"], params["dto"]
            return _FakeResult(
                ["day", "account_id", "product_id", "cost_rub", "impressions", "clicks", "orders"],
                [
                    (
                        r["day"],
                        r["account_id"],
                        r["product_id"],
                        r["cost_rub"],
                        r["impressions"],
                        r["clicks"],
                        r["orders"],
                    )
                    for r in self.ozon_sku_ads
                    if r["account_id"] in aids and df <= r["day"] <= dt
                ],
            )

        if "FROM raw_ym_ads AS a FINAL" in sql:
            # ClickHouse substitutes a conflicting aggregate alias into WHERE (code 184).
            assert "max(market_sku) AS market_sku" not in sql
            assert "max(market_sku) AS mapped_sku" in sql
            assert "if(m.mapped_sku > 0, m.mapped_sku, a.product_id)" in sql
            aids = set(params.get("aids") or [])
            df, dt = params["dfrom"], params["dto"]
            return _FakeResult(
                [
                    "day",
                    "account_id",
                    "product_id",
                    "cost_rub",
                    "impressions",
                    "clicks",
                    "carts",
                    "orders",
                ],
                [
                    (
                        r["day"],
                        r["account_id"],
                        r["product_id"],
                        r["cost_rub"],
                        r["impressions"],
                        r["clicks"],
                        r["carts"],
                        r["orders"],
                    )
                    for r in self.ym_ads
                    if r["account_id"] in aids and df <= r["day"] <= dt
                ],
            )

        if "FROM dim_sku_adjustment FINAL" in sql:
            oid = params["oid"]
            accts = set(params.get("accounts") or [])
            df, dt = params["dfrom"], params["dto"]
            return _FakeResult(
                [
                    "event_date",
                    "marketplace",
                    "account_id",
                    "product_id",
                    "offer_id",
                    "kind",
                    "qty",
                    "unit_buyout_rub",
                    "extra_cost_rub",
                    "total_amount_rub",
                ],
                [
                    (
                        r["event_date"],
                        r["marketplace"],
                        r["account_id"],
                        r["product_id"],
                        r["offer_id"],
                        r["kind"],
                        r["qty"],
                        r["unit_buyout_rub"],
                        r["extra_cost_rub"],
                        r["total_amount_rub"],
                    )
                    for r in self.adjustments
                    if r["organization_id"] == oid
                    and r.get("is_deleted", 0) == 0
                    and (r["marketplace"], r["account_id"]) in accts
                    and df <= r["event_date"] <= dt
                ],
            )

        if "FROM raw_wb_funnel_daily FINAL" in sql:
            aids = set(params.get("aids") or [])
            df, dt = params["dfrom"], params["dto"]
            return _FakeResult(
                ["day", "account_id", "product_id", "views", "favorites", "carts", "orders"],
                [
                    (
                        r["day"],
                        r["account_id"],
                        r["product_id"],
                        r["views"],
                        r["favorites"],
                        r["carts"],
                        r["orders"],
                    )
                    for r in self.wb_funnel
                    if r["account_id"] in aids and df <= r["day"] <= dt
                ],
            )

        if "FROM raw_ozon_funnel_import FINAL" in sql:
            aids = set(params.get("aids") or [])
            df, dt = params["dfrom"], params["dto"]
            target_mp = "wb" if "marketplace = 'wb'" in sql else "ozon"
            return _FakeResult(
                ["day", "account_id", "product_id", "impressions", "clicks", "carts"],
                [
                    (
                        r["day"],
                        r["account_id"],
                        r["product_id"],
                        r["impressions"],
                        r["clicks"],
                        r["carts"],
                    )
                    for r in self.ozon_funnel
                    if r["marketplace"] == target_mp
                    and r["account_id"] in aids
                    and df <= r["day"] <= dt
                ],
            )

        if "FROM raw_ym_funnel AS f FINAL" in sql:
            aids = set(params.get("aids") or [])
            df, dt = params["dfrom"], params["dto"]
            return _FakeResult(
                ["day", "account_id", "product_id", "impressions", "clicks", "carts", "orders"],
                [
                    (
                        r["day"],
                        r["account_id"],
                        r["product_id"],
                        r["impressions"],
                        r["clicks"],
                        r["carts"],
                        r["orders"],
                    )
                    for r in self.ym_funnel
                    if r["account_id"] in aids and df <= r["day"] <= dt
                ],
            )

        if "FROM mrt_stock_daily" in sql:
            accts = set(params.get("accounts") or [])
            if "AS unit_cost" in sql:
                as_of = params["as_of"]
                return _FakeResult(
                    ["marketplace", "account_id", "product_id", "stock_qty", "unit_cost"],
                    [
                        (
                            r["marketplace"],
                            r["account_id"],
                            r["product_id"],
                            r["stock_qty"],
                            r["unit_cost"],
                        )
                        for r in self.stocks
                        if (r["marketplace"], r["account_id"]) in accts and r["day"] <= as_of
                    ],
                )
            df, dt = params["dfrom"], params["dto"]
            return _FakeResult(
                ["day", "marketplace", "account_id", "product_id", "stock_qty"],
                [
                    (
                        r["day"],
                        r["marketplace"],
                        r["account_id"],
                        r["product_id"],
                        r["stock_qty"],
                    )
                    for r in self.stocks
                    if (r["marketplace"], r["account_id"]) in accts and df <= r["day"] <= dt
                ],
            )

        if "FROM dim_product_notes FINAL" in sql:
            oid = params["oid"]
            df, dt = params["dfrom"], params["dto"]
            mps = set(params.get("mps") or [])
            aids = set(params.get("aids") or [])
            cols = [
                "note_id",
                "marketplace",
                "account_id",
                "product_id",
                "offer_id",
                "note_date",
                "note_type",
                "title",
                "hypothesis_text",
                "result_text",
                "status",
                "ab_hold_enabled",
                "ab_start_date",
                "ab_end_date",
            ]
            return _FakeResult(
                cols,
                [
                    tuple(r[c] for c in cols)
                    for r in self.notes
                    if r["organization_id"] == oid
                    and r.get("is_deleted", 0) == 0
                    and df <= r["note_date"] <= dt
                    and (r["marketplace"] == "all" or r["marketplace"] in mps)
                    and (r["account_id"] == "" or r["account_id"] in aids)
                ],
            )

        return _FakeResult([], [])


def _make_app(ch: _FakeRnpClickHouse) -> FastAPI:
    app = FastAPI()
    app.include_router(rnp_router.router, prefix="/api/v1")
    app.dependency_overrides[get_ch_client] = lambda: ch
    app.dependency_overrides[get_query_cache] = lambda: None
    return app


def _ctx(role: OrgMemberRole, org: str = "org-a") -> AuthContext:
    return AuthContext(
        principal_id=f"user-{role.name}",
        organization_id=org,
        role=role,
        auth_method=AuthMethod.user_key,
        scopes=ROLE_SCOPES[role],
    )


def _read_xlsx_sheets(payload: bytes) -> dict[str, list[list[str]]]:
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    rel_ns = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
    with zipfile.ZipFile(io.BytesIO(payload)) as zf:
        wb_xml = ET.fromstring(zf.read("xl/workbook.xml"))
        rels_xml = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
        rel_map = {r.attrib["Id"]: r.attrib["Target"] for r in rels_xml}
        sheets: dict[str, list[list[str]]] = {}
        for sheet_el in wb_xml.findall(f".//{ns}sheet"):
            name = sheet_el.attrib["name"]
            rid = sheet_el.attrib[f"{rel_ns}id"]
            target = rel_map[rid].lstrip("/")
            if not target.startswith("xl/"):
                target = f"xl/{target}"
            ws_xml = ET.fromstring(zf.read(target))
            rows: list[list[str]] = []
            for row_el in ws_xml.findall(f".//{ns}row"):
                row_vals: list[str] = []
                for c_el in row_el.findall(f"{ns}c"):
                    t_attr = c_el.attrib.get("t", "n")
                    if t_attr == "inlineStr":
                        t_el = c_el.find(f"{ns}is/{ns}t")
                        row_vals.append(t_el.text if t_el is not None and t_el.text else "")
                    else:
                        v_el = c_el.find(f"{ns}v")
                        row_vals.append(v_el.text if v_el is not None and v_el.text else "")
                rows.append(row_vals)
            sheets[name] = rows
        return sheets


def _seed_october_plans(svc: RnpService) -> None:
    from app.models.rnp import SalesPlanUpsert

    svc.upsert_plans(
        [
            SalesPlanUpsert(
                marketplace="wb",
                account_id="wb-1",
                plan_month=date(2026, 10, 1),
                product_id="1001",
                offer_id="ART-WB-1",
                plan_margin_rub=50_000.0,
                plan_avg_check_rub=1_000.0,
                plan_buyout_pct=80.0,
                plan_margin_pct=25.0,
                plan_drr_pct=10.0,
            ),
            SalesPlanUpsert(
                marketplace="ozon",
                account_id="oz-1",
                plan_month=date(2026, 10, 1),
                product_id="2001",
                offer_id="ART-OZ-1",
                plan_margin_rub=60_000.0,
                plan_avg_check_rub=1_500.0,
                plan_buyout_pct=75.0,
                plan_margin_pct=30.0,
                plan_drr_pct=12.0,
            ),
            SalesPlanUpsert(
                marketplace="ym",
                account_id="ym-1",
                plan_month=date(2026, 10, 1),
                product_id="3001",
                offer_id="ART-YM-1",
                plan_margin_rub=40_000.0,
                plan_avg_check_rub=1_500.0,
                plan_buyout_pct=80.0,
                plan_margin_pct=20.0,
                plan_drr_pct=8.0,
            ),
        ]
    )


@pytest.mark.parametrize("mode", ["wb", "ozon", "ym", "all"])
def test_monitoring_and_pulse_four_mode_parity(mode: str) -> None:
    ch = _FakeRnpClickHouse()
    svc = RnpService(ch, "org-a")
    _seed_october_plans(svc)

    mon = svc.get_monitoring(as_of_date=date(2026, 10, 10), marketplace=mode)
    assert ch.tax_queries == 1
    assert mon["marketplace"] == mode
    assert mon["finance_status"] == "complete"
    assert mon["tax_status"] == "disabled"
    assert "yesterday" in mon["windows"]
    assert "week" in mon["windows"]
    assert "month" in mon["windows"]
    assert mon["pacing"]["month_plan"] > 0.0
    assert mon["inventory"]["stock_qty"] > 0.0
    assert len(mon["by_sku"]) >= 1

    pulse_sku = svc.get_pulse(
        date_from=date(2026, 10, 10),
        date_to=date(2026, 10, 10),
        marketplace=mode,
        group_by="sku",
    )
    assert pulse_sku["marketplace"] == mode
    assert pulse_sku["days"] == ["2026-10-10"]
    assert len(pulse_sku["rows"]) >= 1
    tot = pulse_sku["totals_by_day"]["2026-10-10"]

    # Check zero WB terminology leakage on Ozon, YM, and all
    if mode != "wb":
        serialized = str(mon) + str(pulse_sku)
        for term in FORBIDDEN_WB_TERMS:
            assert term not in serialized

    if mode == "wb":
        assert tot["orders_qty"] == 10
        assert tot["buyouts_qty"] == 8
        assert tot["revenue_rub"] == 8_000.0
        assert tot["buyer_revenue_rub"] == 6_400.0
        assert tot["internal_ad_rub"] == 500.0
        assert tot["funnel_favorites"] == 35
        assert tot["funnel_impressions"] is None
    elif mode == "ozon":
        assert tot["orders_qty"] == 8
        assert tot["buyouts_qty"] == 6
        assert tot["revenue_rub"] == 9_000.0
        # Missing buyer_price returns None, not 0
        assert tot["buyer_revenue_rub"] is None
        # Self-buyout split: 1 unit * 1500 = 1500 => organic = 9000 - 1500 = 7500
        assert tot["self_buyout_revenue_rub"] == 1_500.0
        assert tot["organic_revenue_rub"] == 7_500.0
        assert tot["internal_ad_rub"] == 600.0
        assert tot["external_ad_rub"] == 400.0
        assert tot["total_ad_spend_rub"] == 1_000.0
        # DRR by orders = 1000 / 12000 * 100 = 8.33
        assert tot["drr_orders_pct"] == 8.33
        # DRR by buyouts (organic) = 1000 / 7500 * 100 = 13.33
        assert tot["drr_buyouts_pct"] == 13.33
        # Platform-specific WB wishlist must be None on Ozon
        assert tot["funnel_favorites"] is None
        assert pulse_sku["rows"][0]["cells"]["2026-10-10"]["funnel_favorites"] is None
        assert len(tot["notes"]) == 1
    elif mode == "ym":
        assert tot["orders_qty"] == 5
        assert tot["buyouts_qty"] == 4
        assert tot["revenue_rub"] == 6_000.0
        assert tot["buyer_revenue_rub"] == 5_400.0
        assert tot["internal_ad_rub"] == 300.0
        assert tot["funnel_favorites"] is None
        assert tot["funnel_impressions"] == 2_500
    else:  # all
        assert tot["orders_qty"] == 23
        assert tot["buyouts_qty"] == 18
        assert tot["revenue_rub"] == 23_000.0
        assert tot["self_buyout_revenue_rub"] == 1_500.0
        assert tot["organic_revenue_rub"] == 21_500.0
        assert tot["internal_ad_rub"] == 1_400.0
        assert tot["external_ad_rub"] == 400.0
        assert tot["total_ad_spend_rub"] == 1_800.0
        assert tot["funnel_favorites"] == 35
        assert set(pulse_sku["source_coverage"]) == {"wb", "ozon", "ym"}

    pulse_acct = svc.get_pulse(
        date_from=date(2026, 10, 10),
        date_to=date(2026, 10, 10),
        marketplace=mode,
        group_by="account",
    )
    assert pulse_acct["group_by"] == "account"
    assert len(pulse_acct["rows"]) == (3 if mode == "all" else 1)


def test_missing_and_rate_limited_finance_nullifies_margin() -> None:
    ch = _FakeRnpClickHouse()
    ch.finance.clear()
    ch.task_runs.append({"task_name": "tasks.ozon_collect.ozon_finance", "status": "rate_limited"})
    svc = RnpService(ch, "org-a")

    mon = svc.get_monitoring(as_of_date=date(2026, 10, 10), marketplace="ozon")
    assert mon["finance_status"] == "rate_limited"
    assert mon["windows"]["yesterday"]["margin_after_tax_rub"] is None
    assert mon["is_estimated"] is True


def test_plans_crud_copy_previous_and_autofill() -> None:
    ch = _FakeRnpClickHouse()
    svc = RnpService(ch, "org-a")

    # Upsert September plan then copy to October
    from app.models.rnp import AutofillPlanRequest, CopyPreviousPlanRequest, SalesPlanUpsert

    created = svc.upsert_plans(
        [
            SalesPlanUpsert(
                marketplace="ozon",
                account_id="oz-1",
                plan_month=date(2026, 9, 15),
                product_id="2001",
                offer_id="ART-OZ-1",
                plan_margin_rub=30_000.0,
                plan_avg_check_rub=1_500.0,
                plan_buyout_pct=75.0,
                plan_margin_pct=30.0,
                plan_drr_pct=10.0,
                competitor_ref_url="https://example.com/comp",
                competitor_monthly_qty=500,
                competitor_avg_check_rub=1_450.0,
            )
        ]
    )
    assert len(created) == 1
    assert created[0].plan_month == date(2026, 9, 1)
    assert created[0].plan_revenue_rub == 100_000.0
    assert created[0].plan_orders_rub == 133_333.33
    assert created[0].plan_orders_qty == 89
    assert created[0].plan_ad_spend_rub == 10_000.0

    copied = svc.copy_previous_plans(
        CopyPreviousPlanRequest(
            target_month=date(2026, 10, 20), marketplace="ozon", account_id="oz-1"
        )
    )
    assert copied["copied"] == 1
    oct_plans = svc.list_plans(plan_month=date(2026, 10, 1), marketplace="ozon")
    assert len(oct_plans) == 1
    assert oct_plans[0].competitor_monthly_qty == 500

    # Delete October plan
    assert svc.delete_plan(oct_plans[0].plan_id) is True
    assert svc.list_plans(plan_month=date(2026, 10, 1), marketplace="ozon") == []
    assert svc.delete_plan("missing-id") is False

    # Autofill November from trailing 30d ending 2026-10-10
    auto = svc.autofill_plans(
        AutofillPlanRequest(
            target_month=date(2026, 11, 1),
            marketplace="all",
            lookback_days=30,
            as_of_date=date(2026, 10, 10),
        )
    )
    assert auto["created"] == 3
    nov_plans = svc.list_plans(plan_month=date(2026, 11, 1))
    assert len(nov_plans) == 3


@pytest.mark.parametrize("mode", ["wb", "ozon", "ym", "all"])
def test_multisheet_xlsx_export_four_sheets_and_inapplicable_markers(mode: str) -> None:
    ch = _FakeRnpClickHouse()
    svc = RnpService(ch, "org-a")
    _seed_october_plans(svc)

    payload = svc.export_xlsx(
        date_from=date(2026, 10, 10),
        date_to=date(2026, 10, 10),
        marketplace=mode,
    )
    sheets = _read_xlsx_sheets(payload)
    assert list(sheets.keys()) == ["Мониторинг", "План", "РНП", "Гипотезы"]

    # Check zero WB terminology leakage in non-WB sheets
    if mode != "wb":
        all_text = " ".join(cell for rows in sheets.values() for row in rows for cell in row)
        for term in FORBIDDEN_WB_TERMS:
            assert term not in all_text

    rnp_sheet = sheets["РНП"]
    headers = rnp_sheet[0]
    fav_idx = headers.index("В избранное")
    if mode in ("ozon", "ym"):
        assert rnp_sheet[1][fav_idx] == "Не применимо"
    elif mode == "wb":
        assert rnp_sheet[1][fav_idx] == "35"

    assert len(sheets["План"]) >= 2
    expected_hyp_rows = 2 if mode in ("ozon", "all") else 1
    assert len(sheets["Гипотезы"]) == expected_hyp_rows  # header + Ozon note when in scope


def test_api_rbac_tenancy_and_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    import app.core.auth as auth_module

    ch = _FakeRnpClickHouse()
    app = _make_app(ch)
    current_ctx = _ctx(OrgMemberRole.viewer, org="org-a")
    monkeypatch.setattr(auth_module, "resolve_auth_context", lambda *a, **k: current_ctx)

    with TestClient(app) as client:
        # Viewer can read all GET endpoints including XLSX
        assert client.get("/api/v1/rnp/plans").status_code == 200
        assert (
            client.get("/api/v1/rnp/monitoring", params={"as_of_date": "2026-10-10"}).status_code
            == 200
        )
        assert (
            client.get(
                "/api/v1/rnp/pulse",
                params={"date_from": "2026-10-10", "date_to": "2026-10-10", "marketplace": "all"},
            ).status_code
            == 200
        )
        exp = client.get(
            "/api/v1/rnp/export.xlsx",
            params={"date_from": "2026-10-10", "date_to": "2026-10-10", "marketplace": "all"},
        )
        assert exp.status_code == 200
        assert list(_read_xlsx_sheets(exp.content).keys()) == [
            "Мониторинг",
            "План",
            "РНП",
            "Гипотезы",
        ]

        # Viewer is forbidden on write endpoints
        plan_body = {
            "marketplace": "ozon",
            "account_id": "oz-1",
            "plan_month": "2026-10-01",
            "product_id": "2001",
            "plan_margin_rub": 50000,
            "plan_avg_check_rub": 1500,
            "plan_buyout_pct": 80,
            "plan_margin_pct": 25,
            "plan_drr_pct": 10,
        }
        assert client.put("/api/v1/rnp/plans", json=plan_body).status_code == 403
        assert client.post("/api/v1/rnp/plans", json=plan_body).status_code == 403
        assert client.delete("/api/v1/rnp/plans/p1").status_code == 403
        assert (
            client.post(
                "/api/v1/rnp/plans/copy-previous",
                json={"target_month": "2026-10-01"},
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/api/v1/rnp/plans/autofill",
                json={"target_month": "2026-10-01"},
            ).status_code
            == 403
        )

        # Switch to Manager -> writes succeed on owned accounts
        current_ctx = _ctx(OrgMemberRole.manager, org="org-a")
        put_resp = client.put("/api/v1/rnp/plans", json=plan_body)
        assert put_resp.status_code == 200
        saved_id = put_resp.json()[0]["plan_id"]

        # Cross-tenant / foreign account must be rejected with 403
        foreign_body = {**plan_body, "account_id": "oz-other"}
        assert client.put("/api/v1/rnp/plans", json=foreign_body).status_code == 403

        # Delete works
        assert client.delete(f"/api/v1/rnp/plans/{saved_id}").status_code == 200

        # Validation bounds -> 422
        assert (
            client.put(
                "/api/v1/rnp/plans",
                json={**plan_body, "plan_buyout_pct": 120},
            ).status_code
            == 422
        )
        assert (
            client.put(
                "/api/v1/rnp/plans",
                json={**plan_body, "plan_margin_pct": -5},
            ).status_code
            == 422
        )
        assert (
            client.put(
                "/api/v1/rnp/plans",
                json={**plan_body, "plan_margin_rub": -1},
            ).status_code
            == 422
        )
        assert (
            client.put(
                "/api/v1/rnp/plans",
                json={**plan_body, "marketplace": "all", "account_id": "oz-1"},
            ).status_code
            == 422
        )
        assert (
            client.get(
                "/api/v1/rnp/pulse",
                params={
                    "date_from": "2026-10-10",
                    "date_to": "2026-10-10",
                    "marketplace": "amazon",
                },
            ).status_code
            == 422
        )
        assert (
            client.get(
                "/api/v1/rnp/pulse",
                params={"date_from": "2026-10-15", "date_to": "2026-10-10"},
            ).status_code
            == 422
        )


def test_api_rejects_unauthenticated_callers() -> None:
    ch = _FakeRnpClickHouse()
    app = _make_app(ch)
    with TestClient(app) as client:
        assert client.get("/api/v1/rnp/plans").status_code == 401
        assert client.get("/api/v1/rnp/monitoring").status_code == 401
        assert client.get("/api/v1/rnp/pulse").status_code == 401
        assert client.get("/api/v1/rnp/export.xlsx").status_code == 401
