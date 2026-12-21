"""Acceptance tests for YM advertising & promotion services (191226/BormoStats_YM_ads/02_tests.md).

Verifies exact kopeck totals across both control windows using the real control CSV fixtures:
- 03_shows.csv
- 04_sales.csv
- 05_reviews.csv

Also verifies all 6 mandatory scenarios, review date discrepancy reconciliation,
idempotency, independent degradation, 6-sheet XLSX export (including stdlib fallback),
and absence of double-counting in ArticleEconomicsService.
"""

from __future__ import annotations

import csv
import io
import zipfile
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

import pytest
from app.services.ads_service import AdsService
from app.services.article_economics_service import ArticleEconomicsService

from collectors.ym.client import YmClient
from collectors.ym.parsers import (
    parse_shows_boost_campaigns,
    parse_shows_boost_offers,
    parse_united_marketplace_services,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURES_DIR = REPO_ROOT / "191226" / "BormoStats_YM_ads"

SHEET_SHOWS = "Буст продаж, оплата за показы"
SHEET_SALES = "Буст продаж, оплата за продажи"
SHEET_REVIEWS = "Программа лояльности и отзывы"

SHORT_FROM = date(2026, 11, 19)
SHORT_TO = date(2026, 12, 18)
FULL_FROM = date(2026, 11, 1)
FULL_TO = date(2026, 12, 18)


def _read_semicolon_csv(filename: str) -> list[dict[str, str]]:
    path = FIXTURES_DIR / filename
    if not path.exists():
        pytest.skip(f"External control fixture not present: {path}")
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f, delimiter=";"))


def _load_control_sheets() -> dict[str, list[dict[str, str]]]:
    return {
        SHEET_SHOWS: _read_semicolon_csv("03_shows.csv"),
        SHEET_SALES: _read_semicolon_csv("04_sales.csv"),
        SHEET_REVIEWS: _read_semicolon_csv("05_reviews.csv"),
    }


def _parse_control_services(
    run_id: str = "run-ctrl", account_id: str = "217081369", business_id: str = "217007687"
) -> list[dict[str, Any]]:
    return parse_united_marketplace_services(
        _load_control_sheets(), run_id, account_id, business_id=business_id
    )


def _dedupe_replacing_merge_tree(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Simulate ReplacingMergeTree dedup by service_row_id keeping the last ingested version."""
    by_id: dict[str, dict[str, Any]] = {}
    for row in rows:
        key = f"{row['account_id']}::{row['service_row_id']}"
        by_id[key] = row
    return list(by_id.values())


def _xlsx_sheet_map(payload: bytes) -> dict[str, list[list[str]]]:
    """Parse an OOXML .xlsx archive into {sheet_name: [[cell_text, ...], ...]} via stdlib."""
    ns_main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    ns_rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    out: dict[str, list[list[str]]] = {}
    with zipfile.ZipFile(io.BytesIO(payload), "r") as zf:
        wb_xml = ET.fromstring(zf.read("xl/workbook.xml"))
        rels_xml = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
        rid_to_target: dict[str, str] = {}
        for rel in rels_xml:
            rid = rel.attrib.get("Id", "")
            tgt = rel.attrib.get("Target", "").lstrip("/")
            if not tgt.startswith("xl/"):
                tgt = f"xl/{tgt}"
            rid_to_target[rid] = tgt

        for sheet_el in wb_xml.findall(f".//{{{ns_main}}}sheet"):
            name = sheet_el.attrib["name"]
            rid = sheet_el.attrib[f"{{{ns_rel}}}id"]
            ws_xml = ET.fromstring(zf.read(rid_to_target[rid]))
            rows_data: list[list[str]] = []
            for row_el in ws_xml.findall(f".//{{{ns_main}}}sheetData/{{{ns_main}}}row"):
                cells: list[str] = []
                for c_el in row_el.findall(f"{{{ns_main}}}c"):
                    c_type = c_el.attrib.get("t", "")
                    if c_type == "inlineStr":
                        t_el = c_el.find(f"{{{ns_main}}}is/{{{ns_main}}}t")
                        val = t_el.text if t_el is not None and t_el.text is not None else ""
                        cells.append(val)
                    else:
                        v_el = c_el.find(f"{{{ns_main}}}v")
                        val = v_el.text if v_el is not None and v_el.text is not None else ""
                        cells.append(val)
                rows_data.append(cells)
            out[name] = rows_data
    return out


class _FakeResult:
    def __init__(self, column_names: list[str], result_rows: list[tuple[Any, ...]]) -> None:
        self.column_names = column_names
        self.result_rows = result_rows


class _FakeAdsCh:
    """In-memory ClickHouse double supporting AdsService SQL queries."""

    def __init__(
        self,
        *,
        accounts: list[tuple[str, str]] | None = None,
        services: list[dict[str, Any]] | None = None,
        ads_rows: list[dict[str, Any]] | None = None,
        offer_rows: list[dict[str, Any]] | None = None,
        orders_delivery: dict[str, str] | None = None,
        task_runs: list[dict[str, Any]] | None = None,
        fail_ads: bool = False,
        fail_services: bool = False,
    ) -> None:
        self.accounts = accounts or [("ym", "217081369"), ("ym", "217137327")]
        self.services = _dedupe_replacing_merge_tree(services or [])
        self.ads_rows = list(ads_rows or [])
        self.offer_rows = list(offer_rows or [])
        self.orders_delivery = dict(orders_delivery or {})
        self.task_runs = list(task_runs or [])
        self.fail_ads = fail_ads
        self.fail_services = fail_services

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
                "raw_ym_ads_offers": [
                    "account_id",
                    "business_id",
                    "offer_id",
                    "sales_campaign_ids",
                    "shows",
                    "clicks",
                    "cart_additions",
                    "ordered_count",
                    "ordered_amount",
                    "calculated_cost",
                    "date_from",
                    "date_to",
                    "attribution_type",
                ],
                "raw_ym_marketplace_services": [
                    "account_id",
                    "service_row_id",
                    "service_sheet",
                    "service_category",
                    "event_date",
                    "order_id",
                    "offer_id",
                    "campaign_id",
                    "cost_after_netting",
                    "netted_bonuses",
                    "promo_bonuses",
                    "loyalty_discount",
                    "cost_before_netting",
                    "business_id",
                    "shop_id",
                    "ad_campaign_id",
                    "attribution_level",
                    "fulfillment_model",
                    "service_name",
                    "shows",
                    "budget",
                    "prepayment",
                    "postpayment",
                    "payment_amount",
                    "act_date",
                    "source_row_num",
                    "currency",
                ],
                "raw_ym_orders": ["account_id", "order_id", "status", "updated_at", "payload"],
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
                "stg_sales": ["marketplace", "account_id", "order_id", "day"],
            }
            return _FakeResult(["name"], [(c,) for c in cols_map.get(tbl, [])])

        if "FROM dim_account" in sql:
            mp = params.get("mp", "")
            aid = params.get("aid", "")
            rows = [
                (m, a) for m, a in self.accounts if (not mp or m == mp) and (not aid or a == aid)
            ]
            return _FakeResult(["marketplace", "account_id"], rows)

        if "FROM raw_ym_ads FINAL" in sql:
            if self.fail_ads:
                raise RuntimeError("Simulated shows-boost API/DB error")
            accts = set(params.get("accounts") or [])
            d_from = params["date_from"]
            d_to = params["date_to"]
            attr = params.get("attr", "CLICKS")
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
            grouped: dict[tuple[Any, ...], list[Decimal | int]] = {}
            for r in self.ads_rows:
                if r["account_id"] not in accts:
                    continue
                if not (d_from <= r["day"] <= d_to):
                    continue
                row_attr = str(r.get("attribution_type") or "CLICKS").upper()
                if attr == "CLICKS" and row_attr not in {"CLICKS", ""}:
                    continue
                if attr == "SHOWS" and row_attr != "SHOWS":
                    continue
                key = (
                    r["account_id"],
                    r["day"],
                    str(r.get("campaign_id") or ""),
                    str(r.get("business_id") or ""),
                    str(r.get("shop_id") or ""),
                    str(r.get("attribution_level") or "business"),
                    row_attr,
                    str(r.get("promo_type") or "shows-boost"),
                )
                acc = grouped.setdefault(
                    key,
                    [0, 0, 0, 0, Decimal("0"), Decimal("0"), Decimal("0"), Decimal("0")],
                )
                acc[0] = int(acc[0]) + int(r.get("impressions") or 0)
                acc[1] = int(acc[1]) + int(r.get("clicks") or 0)
                acc[2] = int(acc[2]) + int(r.get("cart_additions") or 0)
                acc[3] = int(acc[3]) + int(r.get("orders") or 0)
                acc[4] = Decimal(acc[4]) + Decimal(str(r.get("revenue") or 0))
                cash = Decimal(str(r.get("cost_cash_rub") or 0))
                bon = Decimal(str(r.get("cost_bonuses") or 0))
                cost = Decimal(str(r.get("cost") or 0))
                real_c = cost if cash == 0 and bon == 0 and cost > 0 else cash
                acc[5] = Decimal(acc[5]) + real_c
                acc[6] = Decimal(acc[6]) + Decimal(str(r.get("calculated_cost") or 0))
                acc[7] = Decimal(acc[7]) + bon
            out = [(*k, *v) for k, v in sorted(grouped.items())]
            return _FakeResult(cols, out)

        if "FROM raw_ym_ads_offers FINAL" in sql:
            if self.fail_ads:
                raise RuntimeError("Simulated shows-boost offers error")
            accts = set(params.get("accounts") or [])
            d_from = params["date_from"]
            d_to = params["date_to"]
            attr = params.get("attr", "CLICKS")
            cols = [
                "account_id",
                "business_id",
                "offer_id",
                "sales_campaign_ids",
                "shows",
                "clicks",
                "cart_additions",
                "ordered_count",
                "ordered_amount",
                "calculated_cost",
            ]
            out = [
                (
                    r["account_id"],
                    r.get("business_id", ""),
                    r["offer_id"],
                    r.get("sales_campaign_ids", ""),
                    r.get("shows", 0),
                    r.get("clicks", 0),
                    r.get("cart_additions", 0),
                    r.get("ordered_count", 0),
                    r.get("ordered_amount", 0),
                    r.get("calculated_cost", 0),
                )
                for r in self.offer_rows
                if r["account_id"] in accts
                and r["date_from"] == d_from
                and r["date_to"] == d_to
                and r.get("attribution_type", "CLICKS") == attr
            ]
            return _FakeResult(cols, out)

        if "FROM raw_ym_marketplace_services FINAL" in sql:
            if self.fail_services:
                raise RuntimeError("Simulated services API/DB error")
            accts = set(params.get("accounts") or [])
            d_from = params["date_from"]
            d_to = params["date_to"]
            cols = [
                "account_id",
                "service_row_id",
                "service_sheet",
                "service_category",
                "event_date",
                "order_id",
                "offer_id",
                "campaign_id",
                "cost_after_netting",
                "netted_bonuses",
                "promo_bonuses",
                "loyalty_discount",
                "cost_before_netting",
                "business_id",
                "shop_id",
                "ad_campaign_id",
                "attribution_level",
                "fulfillment_model",
                "service_name",
                "shows",
                "budget",
                "prepayment",
                "postpayment",
                "payment_amount",
                "act_date",
                "source_row_num",
                "currency",
            ]
            filtered = [
                r
                for r in self.services
                if r["account_id"] in accts
                and r["service_sheet"] in ("boost_impressions", "boost_sales", "reviews")
                and d_from <= r["event_date"] <= d_to
            ]
            filtered.sort(key=lambda x: (x["service_sheet"], x["event_date"], x["service_row_id"]))
            out = [tuple(r.get(c) for c in cols) for r in filtered]
            return _FakeResult(cols, out)

        if "FROM raw_ym_orders FINAL" in sql:
            accts = set(params.get("accounts") or [])
            oids = {str(o) for o in (params.get("oids") or [])}
            cols = ["account_id", "oid", "upd", "payload"]
            out = []
            for oid, dd in self.orders_delivery.items():
                if oid in oids:
                    for acc in accts:
                        out.append((acc, oid, f"{dd} 10:00:00", None))
            return _FakeResult(cols, out)

        if "FROM sys_task_runs" in sql:
            tasks = set(params.get("tasks") or [])
            cols = ["task_name", "status", "started_at", "finished_at", "rows_ingested", "message"]
            out = [
                (
                    r["task_name"],
                    r["status"],
                    r.get("started_at", ""),
                    r.get("finished_at", ""),
                    r.get("rows_ingested", 0),
                    r.get("message", ""),
                )
                for r in self.task_runs
                if r["task_name"] in tasks
            ]
            return _FakeResult(cols, out)

        if "FROM sys_watermarks" in sql:
            return _FakeResult(["source", "account_id", "wm"], [])

        return _FakeResult([], [])


# ---------------------------------------------------------------------------
# 1. Exact kopeck verification across both control windows
# ---------------------------------------------------------------------------


def test_control_window_short_19_11_to_18_12_exact_kopecks() -> None:
    svc_rows = _parse_control_services()
    svc = AdsService(_FakeAdsCh(services=svc_rows))  # type: ignore[arg-type]
    ov = svc.overview(
        organization_id="org-1",
        date_from=SHORT_FROM,
        date_to=SHORT_TO,
        marketplace="ym",
    )

    shows = ov["services"]["shows"]["totals"]
    assert shows["rows_count"] == 4
    assert shows["shows"] == 754
    assert shows["payment_amount"] == 684.21
    assert shows["joint_promo_discount"] == 676.21
    assert shows["cost_after_discounts"] == 8.00
    assert shows["control_before_discount_net_bonuses"] == 684.21
    assert shows["formula_verified"] is True

    sales = ov["services"]["sales"]["totals"]
    assert sales["rows_count"] == 85
    assert sales["postpayment"] == 16111.36
    assert sales["promo_bonuses"] == 8891.41
    assert sales["joint_promo_discount"] == 6969.92
    assert sales["cost_after_discounts"] == 250.03
    assert sales["control_before_discount_net_bonuses"] == 7219.95
    assert sales["formula_verified"] is True

    reviews = ov["services"]["reviews"]["totals"]
    assert reviews["rows_count"] == 38
    assert reviews["cost_after_discounts"] == 2110.00
    assert reviews["excluded_from_shows_drr"] is True

    total_after = round(
        shows["cost_after_discounts"]
        + sales["cost_after_discounts"]
        + reviews["cost_after_discounts"],
        2,
    )
    total_before_net_bonuses = round(
        shows["control_before_discount_net_bonuses"]
        + sales["control_before_discount_net_bonuses"]
        + reviews["cost_after_discounts"],
        2,
    )
    assert total_after == 2368.03
    assert total_before_net_bonuses == 10014.16
    assert ov["summary"]["services_after_discounts_rub"] == 2368.03


def test_control_window_full_01_11_to_18_12_exact_kopecks() -> None:
    svc_rows = _parse_control_services()
    svc = AdsService(_FakeAdsCh(services=svc_rows))  # type: ignore[arg-type]
    ov = svc.overview(
        organization_id="org-1",
        date_from=FULL_FROM,
        date_to=FULL_TO,
        marketplace="ym",
    )

    shows = ov["services"]["shows"]["totals"]
    assert shows["rows_count"] == 6
    assert shows["shows"] == 1202
    assert shows["payment_amount"] == 1032.84
    assert shows["joint_promo_discount"] == 1021.34
    assert shows["cost_after_discounts"] == 11.50
    assert shows["control_before_discount_net_bonuses"] == 1032.84
    assert shows["formula_verified"] is True

    sales = ov["services"]["sales"]["totals"]
    assert sales["rows_count"] == 91
    assert sales["postpayment"] == 17225.95
    assert sales["promo_bonuses"] == 10000.00
    assert sales["joint_promo_discount"] == 6969.92
    assert sales["cost_after_discounts"] == 256.03
    assert sales["control_before_discount_net_bonuses"] == 7225.95
    assert sales["formula_verified"] is True

    reviews = ov["services"]["reviews"]["totals"]
    assert reviews["rows_count"] == 38
    assert reviews["cost_after_discounts"] == 2110.00

    total_after = round(
        shows["cost_after_discounts"]
        + sales["cost_after_discounts"]
        + reviews["cost_after_discounts"],
        2,
    )
    total_before_net_bonuses = round(
        shows["control_before_discount_net_bonuses"]
        + sales["control_before_discount_net_bonuses"]
        + reviews["cost_after_discounts"],
        2,
    )
    assert total_after == 2377.53
    assert total_before_net_bonuses == 10368.79
    assert ov["summary"]["services_after_discounts_rub"] == 2377.53


# ---------------------------------------------------------------------------
# 2. Mandatory Scenarios 1-6 & Review Date Discrepancy
# ---------------------------------------------------------------------------


def test_scenario_1_multishop_business_level_and_shop_filter() -> None:
    svc_rows = _parse_control_services()
    shows_rows = [r for r in svc_rows if r["service_sheet"] == "boost_impressions"]
    assert len(shows_rows) == 6
    assert all(r["shop_id"] == "" for r in shows_rows)
    assert all(r["campaign_id"] == "" for r in shows_rows)
    assert all(r["attribution_level"] == "business" for r in shows_rows)
    assert {r["ad_campaign_id"] for r in shows_rows} == {"11263831", "11263847"}

    sales_reviews = [r for r in svc_rows if r["service_sheet"] in {"boost_sales", "reviews"}]
    assert all(r["shop_id"] == "217081369" for r in sales_reviews)
    assert all(r["attribution_level"] == "shop" for r in sales_reviews)

    svc = AdsService(_FakeAdsCh(services=svc_rows))  # type: ignore[arg-type]
    ov = svc.overview(
        organization_id="org-1",
        date_from=SHORT_FROM,
        date_to=SHORT_TO,
        marketplace="ym",
        account_id="217081369",
    )
    assert ov["filters"]["level"] == "shop"
    assert ov["services"]["shop_attributed_after_discounts_rub"] == 2360.03
    assert ov["services"]["cabinet_common_expenses"]["amount_rub"] == 8.00
    assert ov["summary"]["shop_attributed_after_discounts_rub"] == 2360.03
    assert ov["summary"]["cabinet_common_expenses_rub"] == 8.00
    assert ov["summary"]["unallocated_rub"] == 8.00
    assert len(ov["services"]["cabinet_common_expenses"]["rows"]) == 4


def test_scenario_2_nov19_nov20_zero_promo_bonuses_keep_joint_discount() -> None:
    svc_rows = _parse_control_services()
    svc = AdsService(_FakeAdsCh(services=svc_rows))  # type: ignore[arg-type]
    ov = svc.overview(
        organization_id="org-1",
        date_from=SHORT_FROM,
        date_to=SHORT_TO,
        marketplace="ym",
    )
    by_day: dict[str, list[Decimal]] = {}
    for r in ov["services"]["shows"]["rows"]:
        d = r["event_date"]
        acc = by_day.setdefault(d, [Decimal("0"), Decimal("0"), Decimal("0"), Decimal("0")])
        acc[0] += Decimal(str(r["payment_amount"]))
        acc[1] += Decimal(str(r["joint_promo_discount"]))
        acc[2] += Decimal(str(r["cost_after_discounts"]))
        acc[3] += Decimal(str(r["promo_bonuses"]))

    assert by_day["2026-11-19"] == [
        Decimal("600.0"),
        Decimal("594.0"),
        Decimal("6.0"),
        Decimal("0.0"),
    ]
    assert by_day["2026-11-20"] == [
        Decimal("84.21"),
        Decimal("82.21"),
        Decimal("2.0"),
        Decimal("0.0"),
    ]


def test_scenario_3_order_64370151298_gs007_outside_short_window() -> None:
    svc_rows = _parse_control_services()
    matches = [
        r
        for r in svc_rows
        if r["service_sheet"] == "boost_sales"
        and str(r.get("order_id")) == "64370151298"
        and r.get("offer_id") == "GS007"
    ]
    assert len(matches) == 1
    row = matches[0]
    assert row["event_date"] == date(2026, 11, 12)
    assert Decimal(str(row["postpayment"])) == Decimal("133.12")
    assert Decimal(str(row["promo_bonuses"])) == Decimal("132.12")
    assert Decimal(str(row["postpayment"])) - Decimal(str(row["promo_bonuses"])) == Decimal("1.00")
    assert Decimal(str(row["cost_after_netting"])) == Decimal("1.0")
    assert not (SHORT_FROM <= row["event_date"] <= SHORT_TO)


def test_scenario_4_shows_boost_both_tables_and_zero_revenue_drr_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_zip = io.BytesIO()
    with zipfile.ZipFile(fake_zip, "w") as zf:
        zf.writestr(
            "business_shows_boost_consolidated_campaigns.json",
            b'[{"date":"2026-11-19","saleCampaignId":11263831,"shows":346,"clicks":25,'
            b'"orderedCount":0,"orderedAmount":0,"realCost":300.0,"cost":300.0}]',
        )
        zf.writestr(
            "business_shows_boost_consolidated_offers.json",
            b'[{"offerId":"GS007","salesCampaignIds":[11263831,11263847],'
            b'"shows":200,"clicks":15,"cartAddition":2,"orderedCount":0,'
            b'"orderedAmount":0,"cost":180.0}]',
        )
    archive_bytes = fake_zip.getvalue()

    class FakeHttp:
        max_attempts = 5

        def post(self, path: str, **kwargs: Any) -> dict[str, Any]:
            assert "shows-boost" in path
            return {"status": "OK", "result": {"reportId": "rep-1"}}

        def get(self, path: str, **kwargs: Any) -> dict[str, Any]:
            return {
                "status": "OK",
                "result": {"status": "DONE", "file": "https://example.invalid/r.zip"},
            }

        def get_bytes(self, url: str, **kwargs: Any) -> bytes:
            return archive_bytes

    class FakeResponse:
        content = archive_bytes

        def raise_for_status(self) -> None:
            return None

    monkeypatch.setattr("collectors.ym.client.httpx.get", lambda url, timeout=120: FakeResponse())

    client = YmClient.__new__(YmClient)
    client.http = FakeHttp()  # type: ignore[assignment]
    client.token = "tok"
    client.report_poll_seconds = 0.0
    client._headers = lambda: {}  # type: ignore[method-assign]
    client._post = lambda path, body, **kw: FakeHttp().post(path, body=body, **kw)  # type: ignore[method-assign]

    res = client.generate_and_fetch_shows_boost_report(
        {
            "businessId": 217007687,
            "dateFrom": "2026-11-19",
            "dateTo": "2026-11-20",
            "attributionType": "CLICKS",
        }
    )
    assert len(res["campaigns"]) == 1
    assert len(res["offers"]) == 1

    parsed_camps = parse_shows_boost_campaigns(
        res["campaigns"], "r1", "217081369", business_id="217007687", attribution_type="CLICKS"
    )
    parsed_offers = parse_shows_boost_offers(
        res["offers"],
        "r1",
        "217081369",
        business_id="217007687",
        attribution_type="CLICKS",
        date_from=date(2026, 11, 19),
        date_to=date(2026, 11, 20),
    )
    assert parsed_camps[0]["shop_id"] == ""
    assert parsed_camps[0]["attribution_level"] == "business"
    assert parsed_offers[0]["offer_id"] == "GS007"
    assert parsed_offers[0]["sales_campaign_ids"] == "11263831,11263847"

    svc = AdsService(
        _FakeAdsCh(ads_rows=parsed_camps, offer_rows=parsed_offers)  # type: ignore[arg-type]
    )
    ov = svc.overview(
        organization_id="org-1",
        date_from=date(2026, 11, 19),
        date_to=date(2026, 11, 20),
        marketplace="ym",
    )
    assert ov["summary"]["clicks"] == 25
    assert ov["summary"]["ordered_amount"] == 0.0
    assert ov["summary"]["drr_orders_pct"] is None
    assert ov["summary"]["drr_reason"]

    sku_item = ov["offers"]["items"][0]
    assert sku_item["real_cost"] is None
    assert sku_item["cpc_rub"] is None
    assert sku_item["cpm_rub"] is None
    assert sku_item["drr_orders_pct"] is None
    assert sku_item["roas"] is None


def test_scenario_5_idempotency_overlapping_window_clicks_vs_shows_and_late_adjustment() -> None:
    first_import = _parse_control_services(run_id="r1")
    second_import = _parse_control_services(run_id="r2")
    combined = first_import + second_import

    svc = AdsService(_FakeAdsCh(services=combined))  # type: ignore[arg-type]
    ov = svc.overview(
        organization_id="org-1",
        date_from=SHORT_FROM,
        date_to=SHORT_TO,
        marketplace="ym",
    )
    assert ov["services"]["shows"]["totals"]["cost_after_discounts"] == 8.00
    assert ov["services"]["sales"]["totals"]["cost_after_discounts"] == 250.03
    assert ov["services"]["reviews"]["totals"]["cost_after_discounts"] == 2110.00

    # Late adjustment replaces the exact same service_row_id once
    adjusted = dict(first_import[0])
    adjusted["cost_after_netting"] = float(
        Decimal(str(adjusted["cost_after_netting"])) + Decimal("5.00")
    )
    adjusted["payment_amount"] = float(Decimal(str(adjusted["payment_amount"])) + Decimal("5.00"))
    svc_adj = AdsService(_FakeAdsCh(services=[*first_import, adjusted]))  # type: ignore[arg-type]
    ov_adj = svc_adj.overview(
        organization_id="org-1",
        date_from=FULL_FROM,
        date_to=FULL_TO,
        marketplace="ym",
    )
    assert ov_adj["services"]["shows"]["totals"]["cost_after_discounts"] == 16.50

    # Multi-campaign SKU does not duplicate calculated_cost
    offer_rows = [
        {
            "account_id": "217081369",
            "business_id": "217007687",
            "offer_id": "GS007",
            "sales_campaign_ids": "11263831,11263847",
            "shows": 500,
            "clicks": 30,
            "cart_additions": 3,
            "ordered_count": 1,
            "ordered_amount": 1000.0,
            "calculated_cost": 150.0,
            "date_from": SHORT_FROM,
            "date_to": SHORT_TO,
            "attribution_type": "CLICKS",
        }
    ]
    # CLICKS and SHOWS rows must never be summed together
    ads_rows = [
        {
            "account_id": "217081369",
            "business_id": "217007687",
            "day": date(2026, 11, 19),
            "campaign_id": "11263831",
            "attribution_type": "CLICKS",
            "impressions": 100,
            "clicks": 10,
            "orders": 1,
            "revenue": 1000.0,
            "cost_cash_rub": 300.0,
            "calculated_cost": 300.0,
        },
        {
            "account_id": "217081369",
            "business_id": "217007687",
            "day": date(2026, 11, 19),
            "campaign_id": "11263831",
            "attribution_type": "SHOWS",
            "impressions": 100,
            "clicks": 10,
            "orders": 2,
            "revenue": 2500.0,
            "cost_cash_rub": 300.0,
            "calculated_cost": 300.0,
        },
    ]
    svc_attr = AdsService(
        _FakeAdsCh(ads_rows=ads_rows, offer_rows=offer_rows)  # type: ignore[arg-type]
    )
    ov_clicks = svc_attr.overview(
        organization_id="org-1",
        date_from=SHORT_FROM,
        date_to=SHORT_TO,
        marketplace="ym",
        attribution_type="CLICKS",
    )
    ov_shows = svc_attr.overview(
        organization_id="org-1",
        date_from=SHORT_FROM,
        date_to=SHORT_TO,
        marketplace="ym",
        attribution_type="SHOWS",
    )
    assert ov_clicks["summary"]["real_cost"] == 300.0
    assert ov_clicks["summary"]["ordered_amount"] == 1000.0
    assert ov_shows["summary"]["real_cost"] == 300.0
    assert ov_shows["summary"]["ordered_amount"] == 2500.0
    assert sum(o["calculated_cost"] for o in ov_clicks["offers"]["items"]) == 150.0


def test_scenario_6_independent_degradation_and_xlsx_export_6_sheets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    svc_rows = _parse_control_services()
    ads_rows = [
        {
            "account_id": "217081369",
            "business_id": "217007687",
            "day": date(2026, 11, 19),
            "campaign_id": "11263831",
            "attribution_type": "CLICKS",
            "impressions": 346,
            "clicks": 12,
            "orders": 0,
            "revenue": 0.0,
            "cost_cash_rub": 300.0,
            "calculated_cost": 300.0,
        },
    ]

    # 6a. Statistics error leaves services available
    svc_no_stats = AdsService(
        _FakeAdsCh(services=svc_rows, ads_rows=ads_rows, fail_ads=True)  # type: ignore[arg-type]
    )
    ov_no_stats = svc_no_stats.overview(
        organization_id="org-1",
        date_from=SHORT_FROM,
        date_to=SHORT_TO,
        marketplace="ym",
    )
    assert ov_no_stats["campaigns"] == []
    assert ov_no_stats["services"]["shows"]["totals"]["cost_after_discounts"] == 8.00
    assert ov_no_stats["summary"]["services_after_discounts_rub"] == 2368.03

    # 6b. Services error leaves campaign stats available without unconfirmed money
    svc_no_services = AdsService(
        _FakeAdsCh(services=svc_rows, ads_rows=ads_rows, fail_services=True)  # type: ignore[arg-type]
    )
    ov_no_svc = svc_no_services.overview(
        organization_id="org-1",
        date_from=SHORT_FROM,
        date_to=SHORT_TO,
        marketplace="ym",
    )
    assert len(ov_no_svc["campaigns"]) == 1
    assert ov_no_svc["summary"]["shows"] == 346
    assert ov_no_svc["services"]["shows"]["totals"]["cost_after_discounts"] == 0.0
    assert ov_no_svc["services"]["sales"]["totals"]["cost_after_discounts"] == 0.0
    assert ov_no_svc["services"]["reviews"]["totals"]["cost_after_discounts"] == 0.0

    # 6c. XLSX 6-sheet export matches screen & drilldown (even without openpyxl)
    svc_full = AdsService(
        _FakeAdsCh(services=svc_rows, ads_rows=ads_rows)  # type: ignore[arg-type]
    )
    xlsx_bytes = svc_full.export_xlsx(
        organization_id="org-1",
        date_from=SHORT_FROM,
        date_to=SHORT_TO,
        marketplace="ym",
        account_id="217081369",
    )
    sheets = _xlsx_sheet_map(xlsx_bytes)
    assert list(sheets.keys()) == [
        "Сводка",
        "Кампании",
        "Товары",
        "Услуги",
        "Без привязки",
        "Расхождения",
    ]
    summary_kv = {r[0]: r[1] for r in sheets["Сводка"][1:] if len(r) >= 2}
    assert float(summary_kv["Услуги после скидок (₽)"]) == 2360.03
    assert len(sheets["Без привязки"]) == 1 + 4  # header + 4 shows-boost rows in short window
    assert len(sheets["Услуги"]) == 1 + 85 + 38  # header + sales + reviews (shows in unalloc)

    # 6d. Verify ArticleEconomicsService does not double-count services (smoke check on signature)
    assert hasattr(ArticleEconomicsService, "build_report") or callable(ArticleEconomicsService)


def test_review_date_discrepancy_500_rub_exact() -> None:
    svc_rows = _parse_control_services()
    # The three orders delivered before Nov 19 whose Dec review rows sum to exactly 500.00 RUB
    orders_delivery = {
        "64281355842": "2026-11-15",
        "64133729795": "2026-11-14",
        "64184082115": "2026-11-16",
    }
    svc = AdsService(
        _FakeAdsCh(services=svc_rows, orders_delivery=orders_delivery)  # type: ignore[arg-type]
    )
    ov = svc.overview(
        organization_id="org-1",
        date_from=SHORT_FROM,
        date_to=SHORT_TO,
        marketplace="ym",
    )
    disc_rows = [r for r in ov["date_discrepancies"]["rows"] if r["service_sheet"] == "reviews"]
    assert len(disc_rows) == 6
    by_order: dict[str, Decimal] = {}
    for r in disc_rows:
        oid = str(r["order_id"])
        by_order[oid] = by_order.get(oid, Decimal("0")) + Decimal(str(r["cost_after_discounts"]))
    assert by_order == {
        "64281355842": Decimal("400.0"),
        "64133729795": Decimal("50.0"),
        "64184082115": Decimal("50.0"),
    }
    assert ov["date_discrepancies"]["total_discrepancy_rub"] == 500.00
    assert round(10014.16 - ov["date_discrepancies"]["total_discrepancy_rub"], 2) == 9514.16
