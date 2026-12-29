"""End-to-end 3-marketplace parity matrix for Economics v2 (WB, Ozon, YM, All)."""

from __future__ import annotations

import json
import unittest
from datetime import date
from typing import Any

from backend.app.services.article_economics_service import ArticleEconomicsService

START = date(2026, 12, 1)
STOP = date(2026, 12, 10)


class _Result:
    def __init__(self, rows: list[tuple[Any, ...]] | None = None, cols: list[str] | None = None):
        self.result_rows = rows or []
        self._cols = cols or []

    def named_results(self) -> list[dict[str, Any]]:
        return [dict(zip(self._cols, r, strict=False)) for r in self.result_rows]


class _Stream:
    def __init__(self, blocks: list[list[tuple[Any, ...]]]):
        self._blocks = blocks

    def __enter__(self) -> _Stream:
        return self

    def __exit__(self, *args: Any) -> None:
        pass

    def __iter__(self):
        return iter(self._blocks)


class _ParityMockCH:
    """Configurable ClickHouse mock covering WB, Ozon, YM, and mixed scenarios."""

    def __init__(
        self,
        *,
        accounts: list[tuple[str, str]],
        offer_costs: list[tuple[str, float, int]] | None = None,
        cost_history: list[tuple[str, date, float, int]] | None = None,
        wb_unlinked_return: bool = False,
        ozon_unlinked_return: bool = False,
        ym_unlinked_return: bool = False,
        partial_ads: bool = False,
        zero_qty_return: bool = False,
    ) -> None:
        self.accounts = accounts
        self.offer_costs = offer_costs if offer_costs is not None else []
        self.cost_history = cost_history if cost_history is not None else []
        self.wb_unlinked_return = wb_unlinked_return
        self.ozon_unlinked_return = ozon_unlinked_return
        self.ym_unlinked_return = ym_unlinked_return
        self.partial_ads = partial_ads
        self.zero_qty_return = zero_qty_return

    def query(self, sql: str, parameters: dict[str, Any] | None = None, **kw: Any) -> _Result:
        if "FROM dim_account" in sql:
            mp_filter = (parameters or {}).get("mp") or ""
            rows = [(m, a) for m, a in self.accounts if not mp_filter or m == mp_filter]
            return _Result(rows)

        if "FROM dim_product FINAL" in sql:
            rows = [
                ("wb", "wb-1", "1001", "WB-SKU-1", "WB Item", ""),
                ("ozon", "oz-1", "2001", "OZ-SKU-1", "Ozon Item", ""),
                ("ym", "ym-1", "3001", "YM-SKU-1", "YM Item", ""),
            ]
            return _Result(
                rows,
                ["marketplace", "account_id", "product_id", "offer_id", "title", "image_url"],
            )

        if "FROM dim_offer_cost FINAL" in sql:
            return _Result(self.offer_costs)

        if "FROM dim_offer_cost_history FINAL" in sql:
            return _Result(self.cost_history)

        # YM raw_ym_ads (check before raw_ym_offer_mappings which is joined inside it)
        if "FROM raw_ym_ads AS a FINAL" in sql:
            if self.partial_ads:
                return _Result([("ym-1", "3001", 60.0)], ["account_id", "sku", "cost"])
            return _Result([("ym-1", "3001", 100.0)], ["account_id", "sku", "cost"])

        if "FROM raw_ym_offer_mappings FINAL" in sql:
            return _Result([("ym-1", "YM-SKU-1", 3001)], ["account_id", "offer_id", "market_sku"])

        # WB realization rows
        if "FROM raw_wb_sales_report FINAL" in sql:
            wb_rows: list[tuple[Any, ...]] = []
            if not self.wb_unlinked_return:
                wb_rows.append(
                    (
                        date(2026, 12, 2),
                        "wb-1",
                        json.dumps(
                            {
                                "nm_id": "1001",
                                "sa_name": "WB-SKU-1",
                                "srid": "wb-srid-1",
                                "rrd_id": 1,
                                "doc_type_name": "Продажа",
                                "supplier_oper_name": "Продажа",
                                "quantity": 2,
                                "retail_price_withdisc_rub": "500",
                                "retail_amount": "500",
                                "ppvz_for_pay": "450",
                            }
                        ),
                    )
                )
                wb_rows.append(
                    (
                        date(2026, 12, 6),
                        "wb-1",
                        json.dumps(
                            {
                                "nm_id": "1001",
                                "sa_name": "WB-SKU-1",
                                "srid": "wb-srid-2",
                                "rrd_id": 2,
                                "doc_type_name": "Продажа",
                                "supplier_oper_name": "Продажа",
                                "quantity": 1,
                                "retail_price_withdisc_rub": "500",
                                "retail_amount": "500",
                                "ppvz_for_pay": "450",
                            }
                        ),
                    )
                )
                if self.zero_qty_return:
                    # 2 returns on same srid -> net Q = 1? No, 3 returns -> Q = 0
                    wb_rows.append(
                        (
                            date(2026, 12, 7),
                            "wb-1",
                            json.dumps(
                                {
                                    "nm_id": "1001",
                                    "sa_name": "WB-SKU-1",
                                    "srid": "wb-srid-1",
                                    "rrd_id": 3,
                                    "doc_type_name": "Возврат",
                                    "supplier_oper_name": "Возврат",
                                    "quantity": 3,
                                    "retail_price_withdisc_rub": "500",
                                    "retail_amount": "500",
                                    "ppvz_for_pay": "450",
                                }
                            ),
                        )
                    )
                else:
                    wb_rows.append(
                        (
                            date(2026, 12, 7),
                            "wb-1",
                            json.dumps(
                                {
                                    "nm_id": "1001",
                                    "sa_name": "WB-SKU-1",
                                    "srid": "wb-srid-1",
                                    "rrd_id": 3,
                                    "doc_type_name": "Возврат",
                                    "supplier_oper_name": "Возврат",
                                    "quantity": 1,
                                    "retail_price_withdisc_rub": "500",
                                    "retail_amount": "500",
                                    "ppvz_for_pay": "450",
                                }
                            ),
                        )
                    )
            else:
                wb_rows.append(
                    (
                        date(2026, 12, 7),
                        "wb-1",
                        json.dumps(
                            {
                                "nm_id": "1001",
                                "sa_name": "WB-SKU-1",
                                "srid": "wb-srid-unknown",
                                "rrd_id": 9,
                                "doc_type_name": "Возврат",
                                "supplier_oper_name": "Возврат",
                                "quantity": 1,
                                "retail_price_withdisc_rub": "500",
                                "retail_amount": "500",
                                "ppvz_for_pay": "450",
                            }
                        ),
                    )
                )
            return _Result(wb_rows, ["day", "account_id", "payload"])

        # Ozon SKU ads
        if "FROM raw_ozon_sku_ad_reports FINAL" in sql:
            if self.partial_ads:
                return _Result([("oz-1", date(2026, 12, 3), "camp-oz", "2001", 60.0)])
            return _Result([("oz-1", date(2026, 12, 3), "camp-oz", "2001", 100.0)])

        # Ozon CIS buyouts
        if "FROM raw_ozon_cis_buyouts FINAL" in sql:
            if self.ozon_unlinked_return:
                return _Result([])
            return _Result(
                [
                    (
                        "oz-1",
                        date(2026, 12, 4),
                        "2001",
                        "OZ-SKU-1",
                        "Ozon Item",
                        200.0,
                        1,
                        100.0,
                        None,
                        "cis-actual-order-1",
                    )
                ]
            )

        # YM / WB mrt_ads_daily
        if "FROM mrt_ads_daily FINAL" in sql:
            if "marketplace = 'wb'" in sql:
                return _Result([("wb-1", 100.0)], ["account_id", "total_cost"])
            if "marketplace = 'ym'" in sql:
                return _Result([("ym-1", 100.0)], ["account_id", "total_cost"])

        # YM stg_sales
        if "WITH ym_os_rows AS" in sql:
            rows_ym: list[tuple[Any, ...]] = []
            if not self.ym_unlinked_return:
                rows_ym.append(
                    (
                        date(2026, 12, 2),
                        "ym-1",
                        "ym-ord-1",
                        "3001",
                        "YM-SKU-1",
                        2,
                        500.0,
                        500.0,
                        0,
                        2,
                        1.0,
                        ["[]"],
                    )
                )
                rows_ym.append(
                    (
                        date(2026, 12, 6),
                        "ym-1",
                        "ym-ord-2",
                        "3001",
                        "YM-SKU-1",
                        1,
                        500.0,
                        500.0,
                        0,
                        1,
                        1.0,
                        ["[]"],
                    )
                )
                ret_q = 3 if self.zero_qty_return else 1
                rows_ym.append(
                    (
                        date(2026, 12, 7),
                        "ym-1",
                        "ym-ord-1",
                        "3001",
                        "YM-SKU-1",
                        ret_q,
                        500.0,
                        500.0,
                        1,
                        0,
                        1.0,
                        ["[]"],
                    )
                )
            else:
                rows_ym.append(
                    (
                        date(2026, 12, 7),
                        "ym-1",
                        "ym-ord-unknown",
                        "3001",
                        "YM-SKU-1",
                        1,
                        500.0,
                        500.0,
                        1,
                        0,
                        1.0,
                        ["[]"],
                    )
                )
            return _Result(
                rows_ym,
                [
                    "day",
                    "account_id",
                    "order_id",
                    "product_id",
                    "offer_id",
                    "qty",
                    "price_gross",
                    "eff_buyer_price",
                    "is_return",
                    "os_qty",
                    "os_rev_share",
                    "os_comm_arr",
                ],
            )

        # mrt_finance_daily: return full 10 days coverage for each marketplace
        if "FROM mrt_finance_daily FINAL" in sql:
            if "marketplace = 'wb'" in sql:
                return _Result(
                    [("wb-1", 900.0, 10, STOP)],
                    ["account_id", "total_net_accrued", "fin_days", "last_day"],
                )
            if "marketplace = 'ozon'" in sql:
                return _Result(
                    [("oz-1", 800.0, 10, STOP)],
                    ["account_id", "total_net_accrued", "fin_days", "last_day"],
                )
            if "marketplace = 'ym'" in sql:
                return _Result(
                    [("ym-1", 0.0, 10, STOP)],
                    ["account_id", "total_net_accrued", "fin_days", "last_day"],
                )

        # Fallback empty
        return _Result([])

    def query_row_block_stream(
        self, sql: str, parameters: dict[str, Any] | None = None, **kw: Any
    ) -> _Stream:
        if "FROM raw_ozon_finance_ops" not in sql:
            return _Stream([])

        ops: list[tuple[Any, ...]] = []
        if not self.ozon_unlinked_return:
            ops.append(
                (
                    "oz-1",
                    json.dumps(
                        {
                            "date": "2026-12-02",
                            "accrual_id": "oz-acc-1",
                            "unit_number": "oz-post-1",
                            "total_amount": {"amount": "900.00"},
                            "posting": {
                                "products": [
                                    {
                                        "sku": 2001,
                                        "offer_id": "OZ-SKU-1",
                                        "quantity": 2,
                                        "commission": {
                                            "sale_amount": {"amount": "1000.00"},
                                            "sale_price": {"amount": "500.00"},
                                            "commission": {"amount": "-100.00"},
                                        },
                                    }
                                ]
                            },
                        }
                    ),
                )
            )
            ops.append(
                (
                    "oz-1",
                    json.dumps(
                        {
                            "date": "2026-12-06",
                            "accrual_id": "oz-acc-2",
                            "unit_number": "oz-post-2",
                            "total_amount": {"amount": "450.00"},
                            "posting": {
                                "products": [
                                    {
                                        "sku": 2001,
                                        "offer_id": "OZ-SKU-1",
                                        "quantity": 1,
                                        "commission": {
                                            "sale_amount": {"amount": "500.00"},
                                            "sale_price": {"amount": "500.00"},
                                            "commission": {"amount": "-50.00"},
                                        },
                                    }
                                ]
                            },
                        }
                    ),
                )
            )
            ret_q = 3 if self.zero_qty_return else 1
            ret_amt = -1350.0 if self.zero_qty_return else -450.0
            ret_sale = -1500.0 if self.zero_qty_return else -500.0
            ret_comm = 150.0 if self.zero_qty_return else 50.0
            ops.append(
                (
                    "oz-1",
                    json.dumps(
                        {
                            "date": "2026-12-07",
                            "accrual_id": "oz-acc-3",
                            "unit_number": "oz-post-1",
                            "total_amount": {"amount": str(ret_amt)},
                            "posting": {
                                "products": [
                                    {
                                        "sku": 2001,
                                        "offer_id": "OZ-SKU-1",
                                        "quantity": ret_q,
                                        "commission": {
                                            "sale_amount": {"amount": str(ret_sale)},
                                            "sale_price": {"amount": "500.00"},
                                            "commission": {"amount": str(ret_comm)},
                                        },
                                    }
                                ]
                            },
                        }
                    ),
                )
            )
        else:
            ops.append(
                (
                    "oz-1",
                    json.dumps(
                        {
                            "date": "2026-12-07",
                            "accrual_id": "oz-acc-9",
                            "unit_number": "oz-post-unknown",
                            "total_amount": {"amount": "-450.00"},
                            "posting": {
                                "products": [
                                    {
                                        "sku": 2001,
                                        "offer_id": "OZ-SKU-1",
                                        "quantity": 1,
                                        "commission": {
                                            "sale_amount": {"amount": "-500.00"},
                                            "sale_price": {"amount": "500.00"},
                                            "commission": {"amount": "50.00"},
                                        },
                                    }
                                ]
                            },
                        }
                    ),
                )
            )

        # Ad pool -100.00
        ops.append(
            (
                "oz-1",
                json.dumps(
                    {
                        "date": "2026-12-03",
                        "accrual_id": "oz-ad-1",
                        "unit_number": "camp-oz",
                        "total_amount": {"amount": "-100.00"},
                        "non_item_fee": {"type_id": 41, "accrued": {"amount": "-100.00"}},
                    }
                ),
            )
        )
        return _Stream([ops])


class EconomicsV2ParityTests(unittest.TestCase):
    def _history_for_all(self) -> list[tuple[str, date, float, int]]:
        return [
            ("WB-SKU-1", date(2026, 12, 1), 100.0, 0),
            ("WB-SKU-1", date(2026, 12, 5), 150.0, 0),
            ("OZ-SKU-1", date(2026, 12, 1), 100.0, 0),
            ("OZ-SKU-1", date(2026, 12, 5), 150.0, 0),
            ("YM-SKU-1", date(2026, 12, 1), 100.0, 0),
            ("YM-SKU-1", date(2026, 12, 5), 150.0, 0),
        ]

    def test_01_historical_cogs_and_unlinked_return_parity(self) -> None:
        # On 12-02: 2 * 100 = 200; on 12-06: 1 * 150 = 150; on 12-07 return of 12-02 sale: -1 * 100
        # Net COGS = 250 (Ozon also has +1 EAEU on 12-04 -> +100 = 350).
        for mp, acc in [("wb", "wb-1"), ("ozon", "oz-1"), ("ym", "ym-1")]:
            ch = _ParityMockCH(accounts=[(mp, acc)], cost_history=self._history_for_all())
            res = ArticleEconomicsService(ch, "org-1").build(START, STOP, marketplace=mp)
            sku_item = next(i for i in res["items"] if i["sku"] != "unallocated")
            expected_cogs = 350.0 if mp == "ozon" else 250.0
            self.assertEqual(sku_item["cogs"], expected_cogs, msg=f"COGS mismatch for {mp}")
            self.assertEqual(sku_item["cost_status"], "confirmed")

        # Unlinked return when rate changed in history -> unlinked_return & incomplete
        for mp, acc, kw in [
            ("wb", "wb-1", {"wb_unlinked_return": True}),
            ("ozon", "oz-1", {"ozon_unlinked_return": True}),
            ("ym", "ym-1", {"ym_unlinked_return": True}),
        ]:
            ch = _ParityMockCH(accounts=[(mp, acc)], cost_history=self._history_for_all(), **kw)
            res = ArticleEconomicsService(ch, "org-1").build(START, STOP, marketplace=mp)
            sku_item = next(i for i in res["items"] if i["sku"] != "unallocated")
            self.assertEqual(sku_item["cost_status"], "unlinked_return", msg=mp)
            self.assertEqual(sku_item["completeness_status"], "incomplete", msg=mp)
            self.assertIsNone(res["total"]["profit"], msg=mp)

    def test_02_confirmed_zero_vs_unconfirmed_zero_vs_missing_parity(self) -> None:
        for mp, acc, offer in [
            ("wb", "wb-1", "WB-SKU-1"),
            ("ozon", "oz-1", "OZ-SKU-1"),
            ("ym", "ym-1", "YM-SKU-1"),
        ]:
            # Missing cost -> incomplete, total.profit is None, preliminary_profit populated
            ch_miss = _ParityMockCH(accounts=[(mp, acc)], offer_costs=[])
            res_miss = ArticleEconomicsService(ch_miss, "org-1").build(START, STOP, marketplace=mp)
            self.assertEqual(res_miss["completeness_status"], "incomplete", msg=mp)
            self.assertIsNone(res_miss["total"]["profit"], msg=mp)
            self.assertIsNotNone(res_miss["total"]["preliminary_profit"], msg=mp)

            # Unconfirmed 0.0 -> incomplete
            ch_unconf = _ParityMockCH(accounts=[(mp, acc)], offer_costs=[(offer, 0.0, 0)])
            res_unconf = ArticleEconomicsService(ch_unconf, "org-1").build(
                START, STOP, marketplace=mp
            )
            self.assertEqual(res_unconf["completeness_status"], "incomplete", msg=mp)
            self.assertIsNone(res_unconf["total"]["profit"], msg=mp)

            # Confirmed 0.0 -> confirmed_zero, profit computed
            ch_conf = _ParityMockCH(accounts=[(mp, acc)], offer_costs=[(offer, 0.0, 1)])
            res_conf = ArticleEconomicsService(ch_conf, "org-1").build(START, STOP, marketplace=mp)
            sku_item = next(i for i in res_conf["items"] if i["sku"] != "unallocated")
            self.assertEqual(sku_item["cost_status"], "confirmed_zero", msg=mp)
            self.assertIsNotNone(sku_item["profit"], msg=mp)

    def test_03_ads_disabled_and_partial_parity(self) -> None:
        for mp, acc, offer in [
            ("wb", "wb-1", "WB-SKU-1"),
            ("ozon", "oz-1", "OZ-SKU-1"),
            ("ym", "ym-1", "YM-SKU-1"),
        ]:
            # Disabled ads -> unallocated holds all ads, status = disabled
            ch_dis = _ParityMockCH(accounts=[(mp, acc)], offer_costs=[(offer, 100.0, 0)])
            res_dis = ArticleEconomicsService(ch_dis, "org-1").build(
                START, STOP, marketplace=mp, ad_mode="disabled"
            )
            self.assertEqual(res_dis["ad_allocation_status"], "disabled", msg=mp)
            unalloc = next(i for i in res_dis["items"] if i["sku"] == "unallocated")
            self.assertEqual(unalloc["marketing"], 100.0, msg=mp)

            # Partial ads (only on Ozon & YM where SKU attribution exists; WB is unallocated)
            if mp in ("ozon", "ym"):
                ch_part = _ParityMockCH(
                    accounts=[(mp, acc)],
                    offer_costs=[(offer, 100.0, 0)],
                    partial_ads=True,
                )
                res_part = ArticleEconomicsService(ch_part, "org-1").build(
                    START, STOP, marketplace=mp, ad_mode="strict"
                )
                self.assertEqual(res_part["ad_allocation_status"], "partial", msg=mp)
                unalloc_p = next(i for i in res_part["items"] if i["sku"] == "unallocated")
                self.assertEqual(unalloc_p["marketing"], 40.0, msg=mp)
                item = next(i for i in res_part["items"] if i["sku"] != "unallocated")
                self.assertEqual(item["sku_profit_status"], "preliminary", msg=mp)
                self.assertIsNotNone(item["sku_profit_reason"], msg=mp)
                if mp == "ozon":
                    self.assertIn(f"ozon:{acc}", res_part["ad_reconciliation"])
                    self.assertEqual(
                        res_part["ad_reconciliation"][f"ozon:{acc}"]["unallocated_rub"], 40.0
                    )

    def test_04_operations_drilldown_parity(self) -> None:
        for mp, acc, offer in [
            ("wb", "wb-1", "WB-SKU-1"),
            ("ozon", "oz-1", "OZ-SKU-1"),
            ("ym", "ym-1", "YM-SKU-1"),
        ]:
            ch = _ParityMockCH(
                accounts=[(mp, acc)],
                offer_costs=[(offer, 100.0, 0)],
                partial_ads=(mp in ("ozon", "ym")),
            )
            svc = ArticleEconomicsService(ch, "org-1")
            ops_f = svc.operations(START, STOP, marketplace=mp, bucket="F")["operations"]
            ops_c = svc.operations(START, STOP, marketplace=mp, bucket="C")["operations"]
            ops_u = svc.operations(START, STOP, marketplace=mp, bucket="unallocated")["operations"]
            self.assertTrue(len(ops_f) > 0, msg=f"Missing F ops for {mp}")
            self.assertTrue(len(ops_c) > 0, msg=f"Missing C ops for {mp}")
            self.assertTrue(len(ops_u) > 0, msg=f"Missing unallocated ops for {mp}")
            if mp in ("ozon", "ym"):
                ops_a = svc.operations(START, STOP, marketplace=mp, bucket="A")["operations"]
                self.assertTrue(len(ops_a) > 0, msg=f"Missing A ops for {mp}")

    def test_05_identity_zero_q_legacy_and_mixed_all_parity(self) -> None:
        # 1. Identity P == F + E + A - C - ext - tax across WB, Ozon, YM, and All
        ch_all = _ParityMockCH(
            accounts=[("wb", "wb-1"), ("ozon", "oz-1"), ("ym", "ym-1")],
            offer_costs=[
                ("WB-SKU-1", 100.0, 0),
                ("OZ-SKU-1", 100.0, 0),
                ("YM-SKU-1", 100.0, 0),
            ],
        )
        res_all = ArticleEconomicsService(ch_all, "org-1").build(START, STOP, marketplace=None)
        for item in res_all["items"]:
            if item["profit"] is not None:
                rhs = (
                    item["direct_accruals_f"]
                    + item["eaeu_net"]
                    + item["ad_transferred"]
                    - item["cogs"]
                    - item["external"]
                    - item["tax"]
                )
                self.assertAlmostEqual(item["profit"], rhs, places=2, msg=item["offer_id"])

        # 2. Mixed worst-status aggregation: WB missing cost + Ozon/YM complete -> total incomplete
        ch_worst = _ParityMockCH(
            accounts=[("wb", "wb-1"), ("ozon", "oz-1"), ("ym", "ym-1")],
            offer_costs=[("OZ-SKU-1", 100.0, 0), ("YM-SKU-1", 100.0, 0)],
        )
        res_worst = ArticleEconomicsService(ch_worst, "org-1").build(START, STOP, marketplace=None)
        self.assertEqual(res_worst["completeness_status"], "incomplete")
        self.assertIsNone(res_worst["total"]["profit"])
        self.assertIsNotNone(res_worst["total"]["preliminary_profit"])

        # 3. Q <= 0 -> profit_unit is None for WB, Ozon (when EAEU excluded), and YM
        for mp, acc, offer in [
            ("wb", "wb-1", "WB-SKU-1"),
            ("ozon", "oz-1", "OZ-SKU-1"),
            ("ym", "ym-1", "YM-SKU-1"),
        ]:
            ch_zq = _ParityMockCH(
                accounts=[(mp, acc)],
                offer_costs=[(offer, 100.0, 0)],
                zero_qty_return=True,
            )
            res_zq = ArticleEconomicsService(ch_zq, "org-1").build(
                START, STOP, marketplace=mp, eaeu_mode="exclude"
            )
            sku_item = next(i for i in res_zq["items"] if i["sku"] != "unallocated")
            self.assertLessEqual(sku_item["qty"], 0, msg=mp)
            self.assertIsNone(sku_item["profit_unit"], msg=mp)

        # 4. calc_version="legacy" vs "v2" for Ozon EAEU
        ch_oz = _ParityMockCH(accounts=[("ozon", "oz-1")], offer_costs=[("OZ-SKU-1", 100.0, 0)])
        res_leg = ArticleEconomicsService(ch_oz, "org-1").build(
            START, STOP, marketplace="ozon", calc_version="legacy"
        )
        res_v2 = ArticleEconomicsService(ch_oz, "org-1").build(
            START, STOP, marketplace="ozon", calc_version="v2"
        )
        oz_leg = next(i for i in res_leg["items"] if i["sku"] == "2001")
        oz_v2 = next(i for i in res_v2["items"] if i["sku"] == "2001")
        self.assertEqual(oz_leg["revenue"], oz_v2["revenue"] + 200.0)
        self.assertEqual(oz_leg["profit"], oz_v2["profit"])


def test_ozon_independent_balance_control_reads_raw_api_and_exports_type_mapping():
    class _BalanceCH(_ParityMockCH):
        def query(self, sql, parameters=None):
            if "FROM raw_ozon_finance_balance FINAL" in sql:
                # In the mock, financial accruals are 900, -100, 450, -450.
                return _Result(
                    [
                        (
                            "oz-1",
                            date(2026, 12, 2),
                            json.dumps({"total": {"accrued": {"value": "890"}}}),
                        ),
                        (
                            "oz-1",
                            date(2026, 12, 3),
                            json.dumps({"total": {"accrued": {"value": "-90"}}}),
                        ),
                        (
                            "oz-1",
                            date(2026, 12, 6),
                            json.dumps({"total": {"accrued": {"value": "450"}}}),
                        ),
                        (
                            "oz-1",
                            date(2026, 12, 7),
                            json.dumps({"total": {"accrued": {"value": "-450"}}}),
                        ),
                    ]
                )
            return super().query(sql, parameters)

    mock = _BalanceCH(accounts=[("ozon", "oz-1")], offer_costs=[("OZ-SKU-1", 100.0, 0)])
    report = ArticleEconomicsService(mock, "org-1").build(START, STOP, marketplace="ozon")
    control = report["ozon_balance_reconciliation"]["oz-1"]
    assert control["status"] == "mismatch"
    assert control["compared_days"] == 4
    assert control["signed_delta_rub"] == 0
    assert control["absolute_delta_rub"] == 20
    assert report["source_coverage"]["ozon"]["balance"] == "partial"
    assert any(
        r["type_id"] == "41" and r["signed_rub"] == -100
        for r in report["ozon_fee_classification"]["oz-1"]
    )
    # The independent check is diagnostic, not another expense or revenue.
    baseline = ArticleEconomicsService(
        _ParityMockCH(accounts=[("ozon", "oz-1")], offer_costs=[("OZ-SKU-1", 100.0, 0)]), "org-1"
    ).build(START, STOP, marketplace="ozon")
    assert report["total"]["preliminary_profit"] == baseline["total"]["preliminary_profit"]


def test_ozon_cpo_snapshot_is_allocated_once_and_not_from_generic_cpc_report():
    class _CpoCH(_ParityMockCH):
        def query_row_block_stream(self, sql, parameters=None, **kw):
            original = super().query_row_block_stream(sql, parameters, **kw)
            if "FROM raw_ozon_finance_ops" not in sql:
                return original
            blocks = []
            with original as stream:
                for block in stream:
                    converted = []
                    for row in block:
                        payload = json.loads(row[1])
                        fee = payload.get("non_item_fee")
                        if fee:
                            fee["type_id"] = 54
                            fee["type_name"] = "Promotion"
                        converted.append((row[0], json.dumps(payload)))
                    blocks.append(converted)
            return _Stream(blocks)

        def query(self, sql, parameters=None):
            if "FROM raw_ozon_cpo_daily FINAL" in sql:
                p = {
                    "selected": {"rows": []},
                    "all": {
                        "rows": [
                            {
                                "date": "03.12.2026",
                                "order_id": "1",
                                "order_number": "post-cpo",
                                "sku": "2001",
                                "adv_sku": "999",
                                "adv_money_spent": "100,00",
                            }
                        ]
                    },
                }
                return _Result([("oz-1", date(2026, 12, 3), 1, 100, json.dumps(p))])
            return super().query(sql, parameters)

    mock = _CpoCH(accounts=[("ozon", "oz-1")], offer_costs=[("OZ-SKU-1", 100.0, 0)])
    r = ArticleEconomicsService(mock, "org-1").build(START, STOP, marketplace="ozon")
    assert r["ozon_cpo_reconciliation"]["oz-1"]["linked_rub"] == 100
    assert r["ozon_cpo_reconciliation"]["oz-1"]["matched_days"] == ["2026-12-03"]
    assert next(x for x in r["items"] if str(x["sku"]) == "2001")["marketing"] == 100
    assert r["ad_unallocated"] == 0
    assert all(str(x["sku"]) != "999" for x in r["items"])
