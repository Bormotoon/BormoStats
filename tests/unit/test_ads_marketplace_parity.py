"""Marketplace parity tests for WB, Ozon, YM, and Mixed mode on ads endpoints."""

from __future__ import annotations

import io
import zipfile
from datetime import date
from decimal import Decimal
from typing import Any
from xml.etree import ElementTree as ET

import pytest
from app.services.ads_service import (
    NON_YM_SERVICES_NA_REASON,
    WB_OFFERS_NA_REASON,
    AdsService,
)


class _FakeResult:
    def __init__(self, column_names: list[str], result_rows: list[tuple[Any, ...]]) -> None:
        self.column_names = column_names
        self.result_rows = result_rows


class _FakeParityCh:
    """In-memory ClickHouse double with WB, Ozon, and YM campaigns."""

    def __init__(
        self,
        *,
        accounts: list[tuple[str, str]],
        wb_ozon_rows: list[dict[str, Any]],
        ym_rows: list[dict[str, Any]],
    ) -> None:
        self.accounts = accounts
        self.wb_ozon_rows = wb_ozon_rows
        self.ym_rows = ym_rows

    def query(
        self, sql: str, parameters: dict[str, Any] | None = None, settings: Any = None
    ) -> _FakeResult:
        params = parameters or {}
        if "FROM system.columns" in sql:
            tbl = params.get("tbl", "")
            cols_map = {
                "raw_ym_ads": [
                    "account_id",
                    "business_id",
                    "shop_id",
                    "attribution_level",
                    "attribution_type",
                    "day",
                    "campaign_id",
                    "promo_type",
                    "impressions",
                    "clicks",
                    "cart_additions",
                    "orders",
                    "revenue",
                    "cost",
                    "cost_cash_rub",
                    "calculated_cost",
                    "cost_bonuses",
                ],
                "mrt_ads_daily": [
                    "marketplace",
                    "account_id",
                    "day",
                    "campaign_id",
                    "business_id",
                    "shop_id",
                    "attribution_level",
                    "attribution_type",
                    "promo_type",
                    "impressions",
                    "clicks",
                    "cart_additions",
                    "orders",
                    "revenue",
                    "cost",
                    "cost_cash_rub",
                    "calculated_cost",
                    "cost_bonuses",
                ],
                "raw_ym_ads_offers": [],
                "raw_ozon_sku_ad_reports": [],
                "raw_ym_marketplace_services": [],
            }
            return _FakeResult(["name"], [(c,) for c in cols_map.get(tbl, [])])

        if "FROM raw_ym_ads FINAL" in sql:
            accts = set(params.get("accounts") or [])
            cols = [
                "account_id",
                "day",
                "campaign_id",
                "business_id",
                "shop_id",
                "attribution_level",
                "attribution_type",
                "promo_type",
                "shows",
                "clicks",
                "cart_additions",
                "orders",
                "ordered_amount",
                "real_cost",
                "calculated_cost",
                "cost_bonuses",
            ]
            out = [
                (
                    r["account_id"],
                    r["day"],
                    r["campaign_id"],
                    r.get("business_id", ""),
                    r.get("shop_id", ""),
                    r.get("attribution_level", "business"),
                    r.get("attribution_type", "CLICKS"),
                    r.get("promo_type", "shows-boost"),
                    r["impressions"],
                    r["clicks"],
                    r.get("cart_additions", 0),
                    r["orders"],
                    r["revenue"],
                    r["cost_cash_rub"],
                    r.get("calculated_cost", 0),
                    r.get("cost_bonuses", 0),
                )
                for r in self.ym_rows
                if r["account_id"] in accts
            ]
            return _FakeResult(cols, out)

        if "FROM mrt_ads_daily" in sql:
            mps = set(params.get("mps") or [])
            aid = params.get("aid", "")
            cols = [
                "marketplace",
                "account_id",
                "day",
                "campaign_id",
                "business_id",
                "shop_id",
                "attribution_level",
                "attribution_type",
                "promo_type",
                "shows",
                "clicks",
                "cart_additions",
                "orders",
                "ordered_amount",
                "real_cost",
                "calculated_cost",
                "cost_bonuses",
            ]
            out = [
                (
                    r["marketplace"],
                    r["account_id"],
                    r["day"],
                    r["campaign_id"],
                    r.get("business_id", ""),
                    r.get("shop_id", ""),
                    r.get("attribution_level", "shop"),
                    r.get("attribution_type", ""),
                    r.get("promo_type", ""),
                    r["impressions"],
                    r["clicks"],
                    r.get("cart_additions", 0),
                    r["orders"],
                    r["revenue"],
                    r["cost_cash_rub"],
                    r.get("calculated_cost", 0),
                    r.get("cost_bonuses", 0),
                )
                for r in self.wb_ozon_rows
                if r["marketplace"] in mps and (not aid or r["account_id"] == aid)
            ]
            return _FakeResult(cols, out)

        if "FROM dim_account" in sql:
            mp = params.get("mp", "")
            aid = params.get("aid", "")
            rows = [
                (m, a) for m, a in self.accounts if (not mp or m == mp) and (not aid or a == aid)
            ]
            return _FakeResult(["marketplace", "account_id"], rows)

        if "FROM sys_task_runs" in sql:
            return _FakeResult(
                ["task_name", "status", "started_at", "finished_at", "rows_ingested", "message"],
                [],
            )

        if "FROM sys_watermarks" in sql:
            return _FakeResult(["source", "account_id", "wm"], [])

        return _FakeResult([], [])


def _read_xlsx_sheet_names(payload: bytes) -> list[str]:
    ns_main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    with zipfile.ZipFile(io.BytesIO(payload), "r") as zf:
        wb_xml = ET.fromstring(zf.read("xl/workbook.xml"))
        return [el.attrib["name"] for el in wb_xml.findall(f".//{{{ns_main}}}sheet")]


@pytest.mark.parametrize("marketplace", ["wb", "ozon", "ym", ""])
def test_zero_revenue_gives_none_drr_on_all_marketplaces_and_mixed(marketplace: str) -> None:
    ch = _FakeParityCh(
        accounts=[("wb", "wb-1"), ("ozon", "oz-1"), ("ym", "ym-1")],
        wb_ozon_rows=[
            {
                "marketplace": "wb",
                "account_id": "wb-1",
                "day": date(2026, 11, 20),
                "campaign_id": "wb-camp-1",
                "impressions": 100,
                "clicks": 10,
                "orders": 0,
                "revenue": Decimal("0"),
                "cost_cash_rub": Decimal("150.00"),
            },
            {
                "marketplace": "ozon",
                "account_id": "oz-1",
                "day": date(2026, 11, 20),
                "campaign_id": "oz-camp-1",
                "impressions": 200,
                "clicks": 20,
                "orders": 0,
                "revenue": Decimal("0"),
                "cost_cash_rub": Decimal("250.00"),
            },
        ],
        ym_rows=[
            {
                "account_id": "ym-1",
                "day": date(2026, 11, 20),
                "campaign_id": "11263831",
                "impressions": 300,
                "clicks": 30,
                "orders": 0,
                "revenue": Decimal("0"),
                "cost_cash_rub": Decimal("350.00"),
            }
        ],
    )
    svc = AdsService(ch)  # type: ignore[arg-type]
    ov = svc.overview(
        organization_id="org-1",
        date_from=date(2026, 11, 19),
        date_to=date(2026, 11, 25),
        marketplace=marketplace,
    )
    assert ov["summary"]["ordered_amount"] == 0.0
    assert ov["summary"]["drr_orders_pct"] is None
    assert ov["summary"]["drr_reason"]
    for camp in ov["campaigns"]:
        assert camp["drr_orders_pct"] is None


def test_wb_and_ozon_do_not_leak_ym_specific_data_and_mixed_sums_cleanly() -> None:
    ch = _FakeParityCh(
        accounts=[("wb", "wb-1"), ("ozon", "oz-1"), ("ym", "ym-1")],
        wb_ozon_rows=[
            {
                "marketplace": "wb",
                "account_id": "wb-1",
                "day": date(2026, 11, 20),
                "campaign_id": "wb-camp-1",
                "impressions": 100,
                "clicks": 10,
                "orders": 2,
                "revenue": Decimal("1000.00"),
                "cost_cash_rub": Decimal("100.00"),
            },
            {
                "marketplace": "ozon",
                "account_id": "oz-1",
                "day": date(2026, 11, 20),
                "campaign_id": "oz-camp-1",
                "impressions": 200,
                "clicks": 20,
                "orders": 3,
                "revenue": Decimal("2000.00"),
                "cost_cash_rub": Decimal("200.00"),
            },
        ],
        ym_rows=[
            {
                "account_id": "ym-1",
                "day": date(2026, 11, 20),
                "campaign_id": "11263831",
                "impressions": 300,
                "clicks": 30,
                "orders": 4,
                "revenue": Decimal("3000.00"),
                "cost_cash_rub": Decimal("300.00"),
            }
        ],
    )
    svc = AdsService(ch)  # type: ignore[arg-type]

    wb_ov = svc.overview(
        organization_id="org-1",
        date_from=date(2026, 11, 19),
        date_to=date(2026, 11, 25),
        marketplace="wb",
    )
    assert wb_ov["services"]["applicable"] is False
    assert wb_ov["services"]["reason"] == NON_YM_SERVICES_NA_REASON
    assert wb_ov["offers"]["applicable"] is False
    assert wb_ov["offers"]["reason"] == WB_OFFERS_NA_REASON
    assert wb_ov["summary"]["services_after_discounts_rub"] is None
    assert wb_ov["summary"]["services_joint_promo_discount_rub"] is None
    assert wb_ov["summary"]["services_promo_bonuses_rub"] is None
    assert wb_ov["summary"]["services_before_discount_net_bonuses_rub"] is None
    assert wb_ov["summary"]["payable_cash_cost_rub"] == 100.0
    assert {s["marketplace"] for s in wb_ov["sources_status"]} == {"wb"}

    oz_ov = svc.overview(
        organization_id="org-1",
        date_from=date(2026, 11, 19),
        date_to=date(2026, 11, 25),
        marketplace="ozon",
    )
    assert oz_ov["services"]["applicable"] is False
    assert oz_ov["services"]["reason"] == NON_YM_SERVICES_NA_REASON
    assert oz_ov["summary"]["services_after_discounts_rub"] is None
    assert oz_ov["summary"]["services_joint_promo_discount_rub"] is None
    assert oz_ov["summary"]["services_promo_bonuses_rub"] is None
    assert oz_ov["summary"]["services_before_discount_net_bonuses_rub"] is None
    assert oz_ov["summary"]["payable_cash_cost_rub"] == 200.0
    assert {s["marketplace"] for s in oz_ov["sources_status"]} == {"ozon"}

    ym_ov = svc.overview(
        organization_id="org-1",
        date_from=date(2026, 11, 19),
        date_to=date(2026, 11, 25),
        marketplace="ym",
    )
    assert ym_ov["services"]["applicable"] is True
    assert ym_ov["summary"]["payable_cash_cost_rub"] == 300.0
    assert {s["marketplace"] for s in ym_ov["sources_status"]} == {"ym"}

    mixed_ov = svc.overview(
        organization_id="org-1",
        date_from=date(2026, 11, 19),
        date_to=date(2026, 11, 25),
        marketplace="",
    )
    assert len(mixed_ov["campaigns"]) == 3
    assert {c["marketplace"] for c in mixed_ov["campaigns"]} == {"wb", "ozon", "ym"}
    assert mixed_ov["summary"]["shows"] == 600
    assert mixed_ov["summary"]["clicks"] == 60
    assert mixed_ov["summary"]["orders"] == 9
    assert mixed_ov["summary"]["ordered_amount"] == 6000.0
    assert mixed_ov["summary"]["real_cost"] == 600.0
    assert mixed_ov["summary"]["payable_cash_cost_rub"] == 600.0
    assert mixed_ov["summary"]["drr_orders_pct"] == 10.0

    for ov in (wb_ov, oz_ov, ym_ov, mixed_ov):
        assert "payable_cash_cost_rub" in ov["summary"]
        assert "sources_status" in ov
        assert "shows" in ov["services"]
        assert "sales" in ov["services"]
        assert "items" in ov["offers"]
        assert "rows" in ov["date_discrepancies"]

    # XLSX export works identically across WB, Ozon, YM, and Mixed modes
    for mp in ("wb", "ozon", "ym", ""):
        xlsx_bytes = svc.export_xlsx(
            organization_id="org-1",
            date_from=date(2026, 11, 19),
            date_to=date(2026, 11, 25),
            marketplace=mp,
        )
        assert _read_xlsx_sheet_names(xlsx_bytes) == [
            "Сводка",
            "Кампании",
            "Товары",
            "Услуги",
            "Без привязки",
            "Расхождения",
        ]
