"""TZ 1.3 Yandex Market unit-economics & official report reconciliation tests."""

from __future__ import annotations

import csv
import json
import os
import pathlib
import xml.etree.ElementTree as ET
import zipfile
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import pytest
from app.services.article_economics_service import ArticleEconomicsService

from collectors.ym.parsers import (
    parse_united_marketplace_services,
    parse_united_netting,
    parse_united_netting_bonuses,
)

_REPO_REF_DIR = (
    pathlib.Path(__file__).resolve().parents[2] / "BormoStats_—_ТЗ_1_3_и_официальные_отчёты"  # noqa: RUF001
)
_ENV_REF_DIR = os.getenv("YM_TZ13_REF_DIR", "").strip()
REF_DIR = pathlib.Path(_ENV_REF_DIR) if _ENV_REF_DIR else _REPO_REF_DIR


class _Result:
    def __init__(self, rows: list[Any], cols: list[str] | None = None) -> None:
        self.result_rows = rows
        self._cols = cols or []

    def named_results(self) -> list[dict[str, Any]]:
        if self._cols:
            return [dict(zip(self._cols, r, strict=False)) for r in self.result_rows]
        return list(self.result_rows)


class _MockYmCh:
    """Minimal ClickHouse mock routing ArticleEconomicsService YM queries."""

    def __init__(
        self,
        *,
        accounts: list[tuple[str, str]],
        catalogue: list[dict[str, Any]],
        costs: dict[str, float],
        ym_sales: list[dict[str, Any]],
        ym_services: list[dict[str, Any]] | None = None,
        ym_bonuses: list[dict[str, Any]] | None = None,
        ym_finance: list[dict[str, Any]] | None = None,
        ym_fin_daily: list[dict[str, Any]] | None = None,
    ) -> None:
        self.accounts = accounts
        self.catalogue = catalogue
        self.costs = costs
        self.ym_sales = ym_sales
        self.ym_services = ym_services or []
        self.ym_bonuses = ym_bonuses or []
        self.ym_finance = ym_finance or []
        self.ym_fin_daily = ym_fin_daily or []

    def query(self, sql: str, parameters: dict[str, Any] | None = None) -> _Result:
        s = " ".join(sql.split())
        if "FROM dim_account" in s:
            return _Result(self.accounts)
        if "FROM dim_product FINAL" in s:
            return _Result(self.catalogue)
        if "FROM dim_offer_cost FINAL" in s:
            return _Result([(k, v) for k, v in self.costs.items()])
        if (
            "FROM v_offer_cost" in s
            or "FROM dim_offer_cost_history" in s
            or "FROM dim_product_cost" in s
            or "FROM raw_ym_offer_mappings" in s
            or "FROM sys_task_runs" in s
            or "FROM raw_ym_ads" in s
            or "FROM mrt_ads_daily" in s
            or "FROM dim_additional_expenses" in s
        ):
            return _Result([])
        if "FROM raw_ym_marketplace_services" in s:
            return _Result(self.ym_services)
        if "FROM raw_ym_netting_bonuses" in s:
            return _Result(self.ym_bonuses)
        if "FROM raw_ym_finance" in s:
            return _Result(self.ym_finance)
        if "FROM stg_sales AS s FINAL" in s:
            return _Result(self.ym_sales)
        if "FROM mrt_finance_daily" in s:
            return _Result(self.ym_fin_daily)
        return _Result([])


def _read_xlsx_sheets(path: pathlib.Path) -> dict[str, list[dict[str, str]]]:
    ns = {
        "m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
        "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    }
    out: dict[str, list[dict[str, str]]] = {}
    with zipfile.ZipFile(path) as z:
        sst: list[str] = []
        if "xl/sharedStrings.xml" in z.namelist():
            for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall("m:si", ns):
                sst.append(
                    "".join(
                        t.text or ""
                        for t in si.iter(
                            "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}t"
                        )
                    )
                )
        wb = ET.fromstring(z.read("xl/workbook.xml"))
        rels = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
        rmap = {r.attrib["Id"]: r.attrib["Target"] for r in rels}
        for sh in wb.findall(".//m:sheet", ns):
            name = sh.attrib["name"]
            rid = sh.attrib[
                "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
            ]
            root = ET.fromstring(z.read("xl/" + rmap[rid].lstrip("/")))
            rows: list[dict[str, str]] = []
            for row in root.findall(".//m:sheetData/m:row", ns):
                vals: dict[str, str] = {}
                for c in row.findall("m:c", ns):
                    col = "".join(ch for ch in c.attrib["r"] if ch.isalpha())
                    t = c.attrib.get("t")
                    v = c.find("m:v", ns)
                    if v is not None and v.text is not None:
                        vals[col] = sst[int(v.text)] if t == "s" else v.text
                    else:
                        is_el = c.find("m:is", ns)
                        if is_el is not None:
                            vals[col] = "".join(
                                x.text or ""
                                for x in is_el.iter(
                                    "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}t"
                                )
                            )
                if vals:
                    rows.append(vals)
            out[name] = rows
    return out


def _sheet_to_dicts(raw_rows: list[dict[str, str]], anchor: str) -> list[dict[str, str]]:
    h_idx = next(i for i, r in enumerate(raw_rows) if any(anchor in str(v) for v in r.values()))
    headers = dict(raw_rows[h_idx])
    start = h_idx + 1
    if start < len(raw_rows) and "A" not in raw_rows[start]:
        for k, v in raw_rows[start].items():
            headers.setdefault(k, v)
        start += 1
    return [{headers[k]: v for k, v in r.items() if k in headers} for r in raw_rows[start:]]


def test_partial_coverage_does_not_zero_other_subtypes_or_orders() -> None:
    """Stage 2.2: 0.12 RUB payment_acceptance must NOT zero logistics/transfer/order 2."""
    ch = _MockYmCh(
        accounts=[("ym", "acc1")],
        catalogue=[
            {
                "marketplace": "ym",
                "account_id": "acc1",
                "product_id": "101",
                "offer_id": "SKU-1",
                "title": "SKU 1",
                "image_url": None,
            },
            {
                "marketplace": "ym",
                "account_id": "acc1",
                "product_id": "102",
                "offer_id": "SKU-2",
                "title": "SKU 2",
                "image_url": None,
            },
        ],
        costs={"SKU-1": 500.0, "SKU-2": 500.0},
        ym_sales=[
            {
                "day": date(2026, 11, 20),
                "account_id": "acc1",
                "order_id": "1001",
                "offer_id": "SKU-1",
                "product_id": "101",
                "is_return": 0,
                "qty": 1,
                "price_gross": 1000.0,
                "eff_buyer_price": 800.0,
                "os_qty": 1,
                "os_rev_share": 1.0,
                "os_fee": None,
                "os_acquiring": None,
                "os_logistics": None,
                "os_comm_arr": json.dumps(
                    [
                        {"type": "FEE", "predicted": 150.0},
                        {"type": "AGENCY", "actual": 0.12},
                        {"type": "PAYMENT_TRANSFER", "predicted": 16.0},
                        {"type": "DELIVERY_TO_CUSTOMER", "predicted": 90.0},
                    ]
                ),
                "commission_pct": 15.0,
                "acquiring_rub": 16.12,
                "logistics_rub": 90.0,
            },
            {
                "day": date(2026, 11, 20),
                "account_id": "acc1",
                "order_id": "1002",
                "offer_id": "SKU-2",
                "product_id": "102",
                "is_return": 0,
                "qty": 1,
                "price_gross": 2000.0,
                "eff_buyer_price": 1500.0,
                "os_qty": 1,
                "os_rev_share": 1.0,
                "os_fee": 300.0,
                "os_acquiring": 32.12,
                "os_logistics": 120.0,
                "os_comm_arr": "[]",
                "commission_pct": 15.0,
                "acquiring_rub": 32.12,
                "logistics_rub": 120.0,
            },
        ],
        ym_finance=[
            {
                "account_id": "acc1",
                "transaction_id": "tx-012",
                "event_date": date(2026, 11, 20),
                "order_id": 1001,
                "offer_id": "SKU-1",
                "transaction_type": "Удержание",
                "service_type": "Оплата услуг Маркета Приём платежа",
                "transaction_source": "Оплата услуг Маркета",
                "payment_status": "Удержан",
                "amount": -0.12,
                "payout": 0.0,
            }
        ],
    )
    res = ArticleEconomicsService(ch, "default").build(
        date(2026, 11, 20), date(2026, 11, 20), account_id="acc1", marketplace="ym"
    )
    by_offer = {r["offer_id"]: r for r in res["items"]}
    # Order 1: 0.12 confirmed + 16.0 predicted PAYMENT_TRANSFER = 16.12; FEE=150; logistics=90
    assert by_offer["SKU-1"]["acquiring"] == pytest.approx(16.12, abs=0.01)
    assert by_offer["SKU-1"]["commission"] == pytest.approx(150.0, abs=0.01)
    assert by_offer["SKU-1"]["logistics"] == pytest.approx(90.0, abs=0.01)
    assert by_offer["SKU-1"]["is_estimated"] is True
    # Order 2 on the same day is completely untouched!
    assert by_offer["SKU-2"]["commission"] == pytest.approx(300.0, abs=0.01)
    assert by_offer["SKU-2"]["acquiring"] == pytest.approx(32.12, abs=0.01)
    assert by_offer["SKU-2"]["logistics"] == pytest.approx(120.0, abs=0.01)


def test_united_netting_occurrence_hash_idempotency() -> None:
    """Stage 3.1: duplicate -25 RUB review lines keep multiplicity and are idempotent."""
    records = [
        {
            "transactionDate": "09.12.2026",
            "orderId": "65423539457",
            "shopSku": "LF911",
            "transactionType": "Удержание",
            "transactionSource": "Оплата услуг Маркета",
            "offerOrServiceName": "Программа лояльности и отзывы",
            "paymentStatus": "Удержан",
            "amount": "-25.00",
        },
        {
            "transactionDate": "09.12.2026",
            "orderId": "65423539457",
            "shopSku": "LF911",
            "transactionType": "Удержание",
            "transactionSource": "Оплата услуг Маркета",
            "offerOrServiceName": "Программа лояльности и отзывы",
            "paymentStatus": "Удержан",
            "amount": "-25.00",
        },
        {
            "transactionDate": "09.12.2026",
            "orderId": "65423539457",
            "shopSku": "LF911",
            "transactionType": "Удержание",
            "transactionSource": "Оплата услуг Маркета",
            "offerOrServiceName": "Программа лояльности и отзывы",
            "paymentStatus": "Удержан",
            "amount": "-50.00",
        },
    ]
    run1 = parse_united_netting(records, "r1", "acc1")
    run2 = parse_united_netting(records, "r2", "acc1")
    assert len(run1) == 3
    assert len({r["transaction_id"] for r in run1}) == 3
    assert [r["transaction_id"] for r in run1] == [r["transaction_id"] for r in run2]
    assert sum(r["amount"] for r in run1) == pytest.approx(-100.0, abs=0.01)


def test_tre778_return_and_as801_merge_and_premia_exclusion() -> None:
    """Stage 2.4, 3.3, 3.4: TRE778 cost=315.63, AS801 merged, Premia excluded."""
    ch = _MockYmCh(
        accounts=[("ym", "acc1")],
        catalogue=[
            {
                "marketplace": "ym",
                "account_id": "acc1",
                "product_id": "201",
                "offer_id": "TRE778",
                "title": "TRE778",
                "image_url": None,
            },
            {
                "marketplace": "ym",
                "account_id": "acc1",
                "product_id": "301",
                "offer_id": "AS801",
                "title": "AS801",
                "image_url": None,
            },
        ],
        costs={"TRE778": 500.0, "AS801": 382.90},
        ym_sales=[
            {
                "day": date(2026, 11, 28),
                "account_id": "acc1",
                "order_id": "64970429314",
                "offer_id": "TRE778",
                "product_id": "201",
                "is_return": 0,
                "qty": 1,
                "price_gross": 1735.0,
                "eff_buyer_price": 951.0,
            },
            {
                "day": date(2026, 12, 3),
                "account_id": "acc1",
                "order_id": "64970429314",
                "offer_id": "TRE778",
                "product_id": "201",
                "is_return": 1,
                "qty": -1,
                "price_gross": 1735.0,
                "eff_buyer_price": 951.0,
            },
            # AS801 with two different product_ids (301 vs cityHash64)
            {
                "day": date(2026, 11, 25),
                "account_id": "acc1",
                "order_id": "65304497921",
                "offer_id": "AS801",
                "product_id": "301",
                "is_return": 0,
                "qty": 1,
                "price_gross": 1360.0,
                "eff_buyer_price": 78.0,
            },
            {
                "day": date(2026, 11, 26),
                "account_id": "acc1",
                "order_id": "64280658754",
                "offer_id": "AS801",
                "product_id": "999999301",
                "is_return": 0,
                "qty": 1,
                "price_gross": 1360.0,
                "eff_buyer_price": 645.0,
            },
        ],
        ym_services=[
            {
                "account_id": "acc1",
                "service_sheet": "placement",
                "service_category": "commission",
                "event_date": date(2026, 11, 28),
                "order_id": 64970429314,
                "offer_id": "TRE778",
                "campaign_id": "",
                "cost_after_netting": 7.81,
                "netted_bonuses": 772.94,
                "promo_bonuses": 0.0,
                "cost_before_netting": 780.75,
                "record_type": "Начисление",
            },
            {
                "account_id": "acc1",
                "service_sheet": "placement",
                "service_category": "commission",
                "event_date": date(2026, 12, 3),
                "order_id": 64970429314,
                "offer_id": "TRE778",
                "campaign_id": "",
                "cost_after_netting": -7.81,
                "netted_bonuses": 0.0,
                "promo_bonuses": 0.0,
                "cost_before_netting": -7.81,
                "record_type": "Возврат",
            },
            {
                "account_id": "acc1",
                "service_sheet": "delivery_customer",
                "service_category": "logistics",
                "event_date": date(2026, 11, 28),
                "order_id": 64970429314,
                "offer_id": "TRE778",
                "campaign_id": "",
                "cost_after_netting": 86.75,
                "netted_bonuses": 0.0,
                "promo_bonuses": 0.0,
                "cost_before_netting": 86.75,
                "record_type": "Начисление",
            },
            {
                "account_id": "acc1",
                "service_sheet": "middle_mile",
                "service_category": "reverse_logistics",
                "event_date": date(2026, 11, 28),
                "order_id": 64970429314,
                "offer_id": "TRE778",
                "campaign_id": "",
                "cost_after_netting": 2.00,
                "netted_bonuses": 198.00,
                "promo_bonuses": 0.0,
                "cost_before_netting": 200.00,
                "record_type": "Начисление",
            },
            {
                "account_id": "acc1",
                "service_sheet": "payment_acceptance",
                "service_category": "acquiring",
                "event_date": date(2026, 11, 28),
                "order_id": 64970429314,
                "offer_id": "TRE778",
                "campaign_id": "",
                "cost_after_netting": 0.12,
                "netted_bonuses": 0.0,
                "promo_bonuses": 0.0,
                "cost_before_netting": 0.12,
                "record_type": "Начисление",
            },
            {
                "account_id": "acc1",
                "service_sheet": "payment_transfer",
                "service_category": "acquiring",
                "event_date": date(2026, 11, 28),
                "order_id": 64970429314,
                "offer_id": "TRE778",
                "campaign_id": "",
                "cost_after_netting": 27.76,
                "netted_bonuses": 0.0,
                "promo_bonuses": 0.0,
                "cost_before_netting": 27.76,
                "record_type": "Начисление",
            },
            {
                "account_id": "acc1",
                "service_sheet": "boost_sales",
                "service_category": "marketing",
                "event_date": date(2026, 11, 28),
                "order_id": 64970429314,
                "offer_id": "TRE778",
                "campaign_id": "",
                "cost_after_netting": 1.00,
                "netted_bonuses": 0.0,
                "promo_bonuses": 77.94,
                "cost_before_netting": 1.00,
                "record_type": "Начисление",
            },
        ],
        ym_bonuses=[
            {
                "account_id": "acc1",
                "event_date": date(2026, 12, 3),
                "order_id": 64970429314,
                "offer_id": "TRE778",
                "transaction_type": "Возврат списания",
                "transaction_source": "Скидка за участие в совместных акциях",
                "payment_status": "Справочно: пополнен баланс",
                "bonus_status": "confirmed_accrual",
                "amount": 772.94,
            }
        ],
        ym_finance=[
            {
                "account_id": "acc1",
                "transaction_id": "premia-2026-11",
                "event_date": date(2026, 11, 30),
                "order_id": None,
                "offer_id": "",
                "transaction_type": "Начисление",
                "service_type": "Премия",
                "transaction_source": "Премия",
                "payment_status": "Будет переведён по графику выплат",
                "amount": 6048.55,
                "payout": 0.0,
            }
        ],
    )
    res = ArticleEconomicsService(ch, "default").build(
        date(2026, 11, 13), date(2026, 12, 11), account_id="acc1", marketplace="ym"
    )
    items = res["items"]
    tre = [r for r in items if r["offer_id"] == "TRE778"]
    as801 = [r for r in items if r["offer_id"] == "AS801"]
    assert len(tre) == 1
    assert tre[0]["qty"] == 0
    assert tre[0]["revenue"] == pytest.approx(0.0, abs=0.01)
    assert tre[0]["commission"] == pytest.approx(0.0, abs=0.01)
    assert tre[0]["profit"] == pytest.approx(-315.63, abs=0.01)

    assert len(as801) == 1
    assert as801[0]["qty"] == 2
    assert as801[0]["revenue"] == pytest.approx(2720.0, abs=0.01)
    assert as801[0]["buyer_revenue"] == pytest.approx(723.0, abs=0.01)
    # Premia 6048.55 must NOT appear in unallocated or other_accruals
    assert all(r["other_accruals"] == pytest.approx(0.0, abs=0.01) for r in items)


@pytest.mark.skipif(not REF_DIR.is_dir(), reason="Customer TZ 1.3 reference directory not present")
def test_tz13_full_customer_reports_reconciliation() -> None:
    """Stage 4: 100% reconciliation against official customer XLSX & CSV reports."""
    raw_dir = REF_DIR / "01 Исходные выгрузки"
    check_dir = REF_DIR / "03 Новая сверка"

    # 1. Parse united_netting
    net_sheets = _read_xlsx_sheets(raw_dir / "united_netting_01_11_2026-11_12_2026.xlsx")
    net_dicts = _sheet_to_dicts(net_sheets["Отчёт о платежах"], "Тип транзакции")
    ym_finance = [
        {**r, "event_date": r["day"]} for r in parse_united_netting(net_dicts, "r1", "acc1")
    ]
    ym_bonuses = parse_united_netting_bonuses(net_dicts, "r1", "acc1")

    # Verify Nov bonus balance == Premia 6048.55
    nov_acc = sum(
        b["amount"]
        for b in ym_bonuses
        if b["bonus_account_year_month"] == "2026-11" and b["bonus_status"] == "confirmed_accrual"
    )
    nov_net = sum(
        b["amount"]
        for b in ym_bonuses
        if b["bonus_account_year_month"] == "2026-11" and b["bonus_status"] == "confirmed_netting"
    )
    premia = sum(m["amount"] for m in ym_finance if m["transaction_source"] == "Премия")
    assert round(nov_acc + nov_net, 2) == 6048.55
    assert round(premia, 2) == 6048.55

    # 2. Parse united_marketplace_services
    svc_sheets_raw = _read_xlsx_sheets(
        raw_dir / "united_marketplace_services_01_11_2026-11_12_2026.xlsx"
    )
    svc_sheets: dict[str, list[dict[str, Any]]] = {}
    for sname, srows in svc_sheets_raw.items():
        if sname == "Сводка":
            continue
        svc_sheets[sname] = _sheet_to_dicts(srows, "ID бизнес-аккаунта")
    ym_services = parse_united_marketplace_services(svc_sheets, "r1", "acc1")

    # 3. Parse united_orders (13.11 - 12.12)
    ord_sheets = _read_xlsx_sheets(raw_dir / "united_orders_149317079_01-11-2026_12-12-2026.xlsx")
    ord_dicts = _sheet_to_dicts(ord_sheets["Транзакции по заказам и товарам"], "ID бизнес-аккаунта")

    # Load COGS from 01 Сопоставимые SKU CSV
    cogs_by_sku: dict[str, float] = {}
    with (check_dir / "01 Сопоставимые SKU 13 ноября — 11 декабря.csv").open(
        "r", encoding="utf-8-sig"
    ) as f:
        for row in csv.DictReader(f, delimiter=";"):
            sku = row["SKU"].strip()
            qty = float(row["Шт"].replace(",", "."))
            zakup = float(
                row["Закуп сервиса"].replace("\xa0", "").replace(" ", "").replace(",", ".")
            )
            if qty > 0:
                cogs_by_sku[sku] = zakup / qty

    def _pdate(s: str) -> date | None:
        s = s.strip()[:10]
        if not s:
            return None
        for fmt in ("%d.%m.%Y", "%Y-%m-%d"):
            try:
                return datetime.strptime(s, fmt).date()
            except ValueError:
                continue
        return None

    def _f(s: str) -> float:
        return float((s or "0").replace("\xa0", "").replace(" ", "").replace(",", "."))

    catalogue_map: dict[str, dict[str, Any]] = {}
    sales_11_12: list[dict[str, Any]] = []
    for od in ord_dicts:
        if "Номер заказа" not in od or "Ваш SKU" not in od:
            continue
        deliv_str = od.get("Дата доставки заказа", "").strip()
        if not deliv_str:
            continue
        deliv_d = _pdate(deliv_str)
        if deliv_d is None or not (date(2026, 11, 13) <= deliv_d <= date(2026, 12, 12)):
            continue
        oid = str(int(Decimal(od["Номер заказа"])))
        sku = od["Ваш SKU"].strip()
        qty_raw = od.get("Доставлено или возвращено") or "0"
        qty = int(Decimal(qty_raw))
        if qty <= 0:
            continue
        sp = _f(od.get("Ваша цена (за шт.), ₽") or "0")
        bp_raw = od.get("Сумма платежа") or ""
        bp = (_f(bp_raw) / qty) if bp_raw.strip() else None
        pid = f"pid-{sku}"
        catalogue_map[sku] = {
            "marketplace": "ym",
            "account_id": "acc1",
            "product_id": pid,
            "offer_id": sku,
            "title": sku,
            "image_url": None,
        }
        sales_11_12.append(
            {
                "day": deliv_d,
                "account_id": "acc1",
                "order_id": oid,
                "offer_id": sku,
                "product_id": pid,
                "is_return": 0,
                "qty": qty,
                "price_gross": sp,
                "eff_buyer_price": bp,
            }
        )
        # TRE778 (order 64970429314) has a return in Dec
        if oid == "64970429314" and sku == "TRE778":
            sales_11_12.append(
                {
                    "day": date(2026, 12, 3),
                    "account_id": "acc1",
                    "order_id": oid,
                    "offer_id": sku,
                    "product_id": pid,
                    "is_return": 1,
                    "qty": -1,
                    "price_gross": sp,
                    "eff_buyer_price": bp,
                }
            )

    # Filter 13.11-11.12 comparable 75 SKUs (exclude TRE778 & 12.12 deliveries)
    sales_11_11 = [
        r
        for r in sales_11_12
        if date(2026, 11, 13) <= r["day"] <= date(2026, 12, 11)
        and r["is_return"] == 0
        and r["offer_id"] != "TRE778"
    ]

    ch_75 = _MockYmCh(
        accounts=[("ym", "acc1")],
        catalogue=list(catalogue_map.values()),
        costs=cogs_by_sku,
        ym_sales=sales_11_11,
        ym_services=ym_services,
        ym_bonuses=ym_bonuses,
        ym_finance=ym_finance,
    )
    res_75 = ArticleEconomicsService(ch_75, "default").build(
        date(2026, 11, 13), date(2026, 12, 11), account_id="acc1", marketplace="ym"
    )
    by_sku_75 = {r["offer_id"]: r for r in res_75["items"] if r["sku"] != "unallocated"}
    unalloc_75 = next((r for r in res_75["items"] if r["sku"] == "unallocated"), None)

    assert len(by_sku_75) == 75
    assert sum(r["qty"] for r in by_sku_75.values()) == 115
    assert sum(r["revenue"] for r in by_sku_75.values()) == pytest.approx(317852.00, abs=0.01)
    assert sum(r["buyer_revenue"] for r in by_sku_75.values()) == pytest.approx(164279.00, abs=0.01)
    assert sum(r["bonus_accrued_rub"] for r in by_sku_75.values()) == pytest.approx(
        153573.00, abs=0.01
    )
    assert sum(r["cogs"] for r in by_sku_75.values()) == pytest.approx(107353.40, abs=0.01)
    assert sum(r["bonus_netted_rub"] for r in by_sku_75.values()) == pytest.approx(
        138803.66, abs=0.01
    )
    total_services_75 = sum(
        r["commission"] + r["mp_cost"] + r["marketing"] for r in by_sku_75.values()
    )
    assert total_services_75 == pytest.approx(182524.16, abs=0.01)
    assert sum(r["profit"] for r in by_sku_75.values()) == pytest.approx(27974.44, abs=0.01)
    if unalloc_75 is not None:
        assert unalloc_75["marketing"] == pytest.approx(1032.84, abs=0.01)

    # Control Table #2 per-SKU assertions
    assert by_sku_75["13003HR"]["qty"] == 8
    assert by_sku_75["13003HR"]["profit"] == pytest.approx(2485.24, abs=0.01)
    assert by_sku_75["25128GU"]["profit"] == pytest.approx(1288.06, abs=0.01)
    assert by_sku_75["13145GR"]["commission"] == pytest.approx(5206.50, abs=0.01)
    assert by_sku_75["13145GR"]["bonus_netted_rub"] == pytest.approx(3107.85, abs=0.01)
    assert by_sku_75["13145GR"]["profit"] == pytest.approx(765.66, abs=0.01)
    assert by_sku_75["13146GL"]["commission"] == pytest.approx(5206.50, abs=0.01)
    assert by_sku_75["13146GL"]["bonus_netted_rub"] == pytest.approx(3146.25, abs=0.01)
    assert by_sku_75["13146GL"]["profit"] == pytest.approx(814.66, abs=0.01)
    assert by_sku_75["25059GU"]["profit"] == pytest.approx(138.85, abs=0.01)
    assert by_sku_75["AS801"]["qty"] == 2
    assert by_sku_75["AS801"]["buyer_revenue"] == pytest.approx(723.00, abs=0.01)
    assert by_sku_75["AS801"]["profit"] == pytest.approx(191.33, abs=0.01)
    assert by_sku_75["LF911"]["marketing"] >= 150.00
    assert by_sku_75["LF911"]["profit"] == pytest.approx(148.88, abs=0.01)
    assert by_sku_75["SL633"]["marketing"] >= 100.00
    assert by_sku_75["SL633"]["profit"] == pytest.approx(97.60, abs=0.01)

    # Full slice 13.11 - 12.12.2026 (80 SKUs, 122 buyouts, 1 return TRE778, 121 net)
    ch_full = _MockYmCh(
        accounts=[("ym", "acc1")],
        catalogue=list(catalogue_map.values()),
        costs=cogs_by_sku,
        ym_sales=sales_11_12,
        ym_services=ym_services,
        ym_bonuses=ym_bonuses,
        ym_finance=ym_finance,
    )
    res_full = ArticleEconomicsService(ch_full, "default").build(
        date(2026, 11, 13), date(2026, 12, 12), account_id="acc1", marketplace="ym"
    )
    by_sku_full = {r["offer_id"]: r for r in res_full["items"] if r["sku"] != "unallocated"}
    assert len(by_sku_full) == 81
    assert sum(1 for r in by_sku_full.values() if r["qty"] > 0) == 80
    assert sum(r["sales_qty"] for r in by_sku_full.values()) == 122
    assert sum(r["returns_qty"] for r in by_sku_full.values()) == -1
    assert sum(r["qty"] for r in by_sku_full.values()) == 121
    assert sum(r["revenue"] for r in by_sku_full.values()) == pytest.approx(328350.00, abs=0.01)
    assert by_sku_full["TRE778"]["profit"] == pytest.approx(-315.63, abs=0.01)


def test_v1072_v1116_partial_services_not_added_to_tariff_estimate() -> None:
    """Stage 2.5: 65492303041 (V1072/V1116) 222.55 logistics must NOT be summed with 576.24."""
    ch = _MockYmCh(
        accounts=[("ym", "acc1")],
        catalogue=[
            {
                "marketplace": "ym",
                "account_id": "acc1",
                "product_id": "p1",
                "offer_id": "V1072",
                "title": "V1072",
                "image_url": None,
            },
            {
                "marketplace": "ym",
                "account_id": "acc1",
                "product_id": "p2",
                "offer_id": "V1116",
                "title": "V1116",
                "image_url": None,
            },
        ],
        costs={"V1072": 800.0, "V1116": 700.0},
        ym_sales=[
            {
                "day": date(2026, 12, 12),
                "account_id": "acc1",
                "order_id": "65492303041",
                "offer_id": "V1072",
                "product_id": "p1",
                "is_return": 0,
                "qty": 1,
                "price_gross": 2377.0,
                "eff_buyer_price": None,
                "os_qty": 1,
                "os_rev_share": 1.0,
                "os_fee": None,
                "os_acquiring": None,
                "os_logistics": None,
                "os_comm_arr": "[]",
                "commission_pct": 15.0,
                "acquiring_rub": 20.0,
                "logistics_rub": 576.24,
            },
            {
                "day": date(2026, 12, 12),
                "account_id": "acc1",
                "order_id": "65492303041",
                "offer_id": "V1116",
                "product_id": "p2",
                "is_return": 0,
                "qty": 1,
                "price_gross": 2034.0,
                "eff_buyer_price": None,
                "os_qty": 1,
                "os_rev_share": 1.0,
                "os_fee": None,
                "os_acquiring": None,
                "os_logistics": None,
                "os_comm_arr": "[]",
                "commission_pct": 15.0,
                "acquiring_rub": 20.0,
                "logistics_rub": 576.24,
            },
        ],
        ym_services=[
            {
                "account_id": "acc1",
                "service_sheet": "delivery_customer",
                "service_category": "logistics",
                "event_date": date(2026, 12, 12),
                "order_id": 65492303041,
                "offer_id": "",
                "campaign_id": "",
                "cost_after_netting": 220.55,
                "netted_bonuses": 0.0,
                "promo_bonuses": 0.0,
                "cost_before_netting": 220.55,
                "record_type": "Начисление",
            },
            {
                "account_id": "acc1",
                "service_sheet": "middle_mile",
                "service_category": "logistics",
                "event_date": date(2026, 12, 12),
                "order_id": 65492303041,
                "offer_id": "",
                "campaign_id": "",
                "cost_after_netting": 2.00,
                "netted_bonuses": 0.0,
                "promo_bonuses": 0.0,
                "cost_before_netting": 2.00,
                "record_type": "Начисление",
            },
        ],
    )
    res = ArticleEconomicsService(ch, "default").build(
        date(2026, 12, 12), date(2026, 12, 12), account_id="acc1", marketplace="ym"
    )
    by_sku = {r["offer_id"]: r for r in res["items"]}
    assert by_sku["V1072"]["logistics"] + by_sku["V1116"]["logistics"] == pytest.approx(
        222.55, abs=0.01
    )
    assert by_sku["V1072"]["is_estimated"] is True
    assert by_sku["V1116"]["is_estimated"] is True
    assert by_sku["V1072"]["data_status_reason"] == "Незавершённые начисления по заказу"


def test_unconfirmed_points_netting_returns_none_profit_and_total() -> None:
    """Defect 1: points discount without netting data sets profit/operating/roi/abc_profit=None."""
    ch = _MockYmCh(
        accounts=[("ym", "acc1")],
        catalogue=[
            {
                "marketplace": "ym",
                "account_id": "acc1",
                "product_id": "p1",
                "offer_id": "SKU-NO-NET",
                "title": "SKU NO NET",
                "image_url": None,
            }
        ],
        costs={"SKU-NO-NET": 1000.0},
        ym_sales=[
            {
                "day": date(2026, 11, 20),
                "account_id": "acc1",
                "order_id": "777001",
                "offer_id": "SKU-NO-NET",
                "product_id": "p1",
                "is_return": 0,
                "qty": 1,
                "price_gross": 3500.0,
                "eff_buyer_price": 1900.0,
            }
        ],
        ym_finance=[
            {
                "account_id": "acc1",
                "transaction_id": "tx-after-net",
                "event_date": date(2026, 11, 20),
                "order_id": 777001,
                "offer_id": "SKU-NO-NET",
                "transaction_type": "Удержание",
                "service_type": "Оплата услуг Маркета",
                "service_name": "Размещение товарных предложений",
                "transaction_source": "Оплата услуг Маркета",
                "payment_status": "Удержан",
                "amount": -50.0,
                "payout": 0.0,
            }
        ],
    )
    res = ArticleEconomicsService(ch, "default").build(
        date(2026, 11, 20), date(2026, 11, 20), account_id="acc1", marketplace="ym"
    )
    row = next(r for r in res["items"] if r["offer_id"] == "SKU-NO-NET")
    assert row["operating"] is None
    assert row["profit"] is None
    assert row["profit_unit"] is None
    assert row["profit_pct"] is None
    assert row["roi"] is None
    assert row["abc_profit"] is None
    assert row["profit_abc"] == "—"
    assert row["data_status_reason"] == "Не подтверждён зачёт баллов по услугам"
    assert res["total"]["profit"] is None
    assert res["total"]["operating"] is None
    assert res["total"]["roi"] is None


def test_united_netting_only_mode_uses_confirmed_netting_bonuses() -> None:
    """Defect 2: without marketplace_services, confirmed_netting restores service base."""
    ch = _MockYmCh(
        accounts=[("ym", "acc1")],
        catalogue=[
            {
                "marketplace": "ym",
                "account_id": "acc1",
                "product_id": "p1",
                "offer_id": "SKU-NET-ONLY",
                "title": "SKU NET ONLY",
                "image_url": None,
            }
        ],
        costs={"SKU-NET-ONLY": 500.0},
        ym_sales=[
            {
                "day": date(2026, 11, 20),
                "account_id": "acc1",
                "order_id": "888001",
                "offer_id": "SKU-NET-ONLY",
                "product_id": "p1",
                "is_return": 0,
                "qty": 1,
                "price_gross": 1735.0,
                "eff_buyer_price": 951.0,
            }
        ],
        ym_finance=[
            {
                "account_id": "acc1",
                "transaction_id": "tx-fee",
                "event_date": date(2026, 11, 20),
                "order_id": 888001,
                "offer_id": "SKU-NET-ONLY",
                "transaction_type": "Удержание",
                "service_type": "Оплата услуг Маркета",
                "service_name": "Размещение товарных предложений",
                "transaction_source": "Оплата услуг Маркета",
                "payment_status": "Удержан",
                "amount": -7.81,
                "payout": 0.0,
            },
            {
                "account_id": "acc1",
                "transaction_id": "tx-deliv",
                "event_date": date(2026, 11, 20),
                "order_id": 888001,
                "offer_id": "SKU-NET-ONLY",
                "transaction_type": "Удержание",
                "service_type": "Оплата услуг Маркета",
                "service_name": "Доставка покупателю",
                "transaction_source": "Оплата услуг Маркета",
                "payment_status": "Удержан",
                "amount": -86.75,
                "payout": 0.0,
            },
        ],
        ym_bonuses=[
            {
                "account_id": "acc1",
                "event_date": date(2026, 11, 20),
                "order_id": 888001,
                "offer_id": "SKU-NET-ONLY",
                "transaction_type": "Начисление",
                "transaction_source": "Баллы за скидку Маркета",
                "payment_status": "Справочно: пополнен баланс",
                "bonus_status": "confirmed_accrual",
                "service_name": "Товар",
                "amount": 784.0,
            },
            {
                "account_id": "acc1",
                "event_date": date(2026, 11, 20),
                "order_id": 888001,
                "offer_id": "SKU-NET-ONLY",
                "transaction_type": "Списание",
                "transaction_source": "Скидка за участие в совместных акциях",
                "payment_status": "Справочно: списан с баланса",
                "bonus_status": "confirmed_netting",
                "service_name": "Размещение товаров на витрине",
                "amount": -772.94,
            },
        ],
    )
    res = ArticleEconomicsService(ch, "default").build(
        date(2026, 11, 20), date(2026, 11, 20), account_id="acc1", marketplace="ym"
    )
    row = next(r for r in res["items"] if r["offer_id"] == "SKU-NET-ONLY")
    assert row["commission"] == pytest.approx(780.75, abs=0.01)
    assert row["logistics"] == pytest.approx(86.75, abs=0.01)
    assert row["bonus_accrued_rub"] == pytest.approx(784.0, abs=0.01)
    assert row["bonus_netted_rub"] == pytest.approx(772.94, abs=0.01)
    assert row["profit"] == pytest.approx(1735.0 - 780.75 - 86.75 - 500.0, abs=0.01)


def test_netting_status_change_keeps_stable_tx_id_and_preserves_multiplicity() -> None:
    """TZ 1.3 §5.3: status transitions must not double rows; identical rows keep #0/#1."""
    base_rec_pending = {
        "Дата транзакции": "09.12.2026 00:00",
        "Номер заказа или отгрузки": "6.5423539457E10",
        "Ваш SKU": "LF911",
        "Тип транзакции": "Удержание",
        "Источник транзакции": "Оплата услуг Маркета",
        "Название товара (к начислению) или услуги (к удержанию)\n": "Отзывы за баллы",
        "Сумма транзакции, ₽": "-25.0",
        "Статус": "Будет удержан из платежей покупателей",
    }
    base_rec_paid = {**base_rec_pending, "Статус": "Удержан"}
    rows_pending = parse_united_netting([base_rec_pending, dict(base_rec_pending)], "r1", "acc1")
    rows_paid = parse_united_netting([base_rec_paid, dict(base_rec_paid)], "r2", "acc1")
    assert len(rows_pending) == 2
    assert len(rows_paid) == 2
    assert rows_pending[0]["transaction_id"] != rows_pending[1]["transaction_id"]
    assert rows_pending[0]["transaction_id"] == rows_paid[0]["transaction_id"]
    assert rows_pending[1]["transaction_id"] == rows_paid[1]["transaction_id"]


def test_boost_impressions_not_double_counted_when_service_name_has_pokazy() -> None:
    """TZ 1.3 §5.2: boost impressions in raw_ym_finance (service_name) must dedup with services."""
    ch = _MockYmCh(
        accounts=[("ym", "acc1")],
        catalogue=[
            {
                "marketplace": "ym",
                "account_id": "acc1",
                "product_id": "p1",
                "offer_id": "SKU-IMP",
                "title": "SKU IMP",
                "image_url": None,
            }
        ],
        costs={"SKU-IMP": 100.0},
        ym_sales=[
            {
                "day": date(2026, 11, 18),
                "account_id": "acc1",
                "order_id": "555001",
                "offer_id": "SKU-IMP",
                "product_id": "p1",
                "is_return": 0,
                "qty": 1,
                "price_gross": 1000.0,
                "eff_buyer_price": 1000.0,
            }
        ],
        ym_services=[
            {
                "account_id": "acc1",
                "service_sheet": "boost_impressions",
                "service_category": "marketing",
                "event_date": date(2026, 11, 18),
                "order_id": None,
                "offer_id": "",
                "campaign_id": "11263831",
                "cost_after_netting": 11.50,
                "netted_bonuses": 1021.34,
                "promo_bonuses": 0.0,
                "cost_before_netting": 1032.84,
                "record_type": "Начисление",
            }
        ],
        ym_finance=[
            {
                "account_id": "acc1",
                "transaction_id": "tx-imp-cash",
                "event_date": date(2026, 11, 18),
                "order_id": None,
                "offer_id": "",
                "transaction_type": "Удержание",
                "service_type": "Оплата услуг Маркета",
                "service_name": "Буст продаж, оплата за показы",
                "transaction_source": "Оплата услуг Маркета",
                "payment_status": "Удержан",
                "amount": -11.50,
                "payout": 0.0,
            }
        ],
    )
    res = ArticleEconomicsService(ch, "default").build(
        date(2026, 11, 18), date(2026, 11, 20), account_id="acc1", marketplace="ym"
    )
    unalloc = next(r for r in res["items"] if r["sku"] == "unallocated")
    assert unalloc["marketing"] == pytest.approx(1032.84, abs=0.01)


def test_empty_finance_day_does_not_mark_complete_services_partial() -> None:
    """TZ 1.3 §2.3: a legitimate empty day must not force partial/estimated when orders covered."""
    ch = _MockYmCh(
        accounts=[("ym", "acc1")],
        catalogue=[
            {
                "marketplace": "ym",
                "account_id": "acc1",
                "product_id": "p1",
                "offer_id": "SKU-COV",
                "title": "SKU COV",
                "image_url": None,
            }
        ],
        costs={"SKU-COV": 100.0},
        ym_sales=[
            {
                "day": date(2026, 11, 18),
                "account_id": "acc1",
                "order_id": "555002",
                "offer_id": "SKU-COV",
                "product_id": "p1",
                "is_return": 0,
                "qty": 1,
                "price_gross": 1000.0,
                "eff_buyer_price": 1000.0,
            }
        ],
        ym_services=[
            {
                "account_id": "acc1",
                "service_sheet": "placement",
                "service_category": "commission",
                "event_date": date(2026, 11, 18),
                "order_id": 555002,
                "offer_id": "SKU-COV",
                "campaign_id": "",
                "cost_after_netting": 100.0,
                "netted_bonuses": 0.0,
                "promo_bonuses": 0.0,
                "cost_before_netting": 100.0,
                "record_type": "Начисление",
            },
            {
                "account_id": "acc1",
                "service_sheet": "payment_acceptance",
                "service_category": "acquiring",
                "event_date": date(2026, 11, 18),
                "order_id": 555002,
                "offer_id": "SKU-COV",
                "campaign_id": "",
                "cost_after_netting": 0.12,
                "netted_bonuses": 0.0,
                "promo_bonuses": 0.0,
                "cost_before_netting": 0.12,
                "record_type": "Начисление",
            },
            {
                "account_id": "acc1",
                "service_sheet": "payment_transfer",
                "service_category": "acquiring",
                "event_date": date(2026, 11, 18),
                "order_id": 555002,
                "offer_id": "SKU-COV",
                "campaign_id": "",
                "cost_after_netting": 15.0,
                "netted_bonuses": 0.0,
                "promo_bonuses": 0.0,
                "cost_before_netting": 15.0,
                "record_type": "Начисление",
            },
            {
                "account_id": "acc1",
                "service_sheet": "delivery_customer",
                "service_category": "logistics",
                "event_date": date(2026, 11, 18),
                "order_id": 555002,
                "offer_id": "SKU-COV",
                "campaign_id": "",
                "cost_after_netting": 50.0,
                "netted_bonuses": 0.0,
                "promo_bonuses": 0.0,
                "cost_before_netting": 50.0,
                "record_type": "Начисление",
            },
            {
                "account_id": "acc1",
                "service_sheet": "middle_mile",
                "service_category": "logistics",
                "event_date": date(2026, 11, 18),
                "order_id": 555002,
                "offer_id": "SKU-COV",
                "campaign_id": "",
                "cost_after_netting": 20.0,
                "netted_bonuses": 0.0,
                "promo_bonuses": 0.0,
                "cost_before_netting": 20.0,
                "record_type": "Начисление",
            },
        ],
    )
    res = ArticleEconomicsService(ch, "default").build(
        date(2026, 11, 18), date(2026, 11, 20), account_id="acc1", marketplace="ym"
    )
    row = next(r for r in res["items"] if r["offer_id"] == "SKU-COV")
    assert res["finance_status"] == "complete"
    assert row["is_estimated"] is False


def test_classify_ym_netting_contour_return_and_restoration() -> None:
    """Row 454 (points return) -> confirmed_accrual; Row 943 -> confirmed_netting."""
    from common.finance import classify_ym_netting_contour

    assert classify_ym_netting_contour(
        "Возврат баллов за скидку Маркета", "Справочно: списан с баланса"
    ) == ("bonus", "confirmed_accrual")
    assert classify_ym_netting_contour(
        "Возврат баллов за скидку Яндекс Плюс", "Справочно: списан с баланса"
    ) == ("bonus", "confirmed_accrual")
    assert classify_ym_netting_contour(
        "Возврат скидки за участие в совместных акциях", "Справочно: пополнен баланс"
    ) == ("bonus", "confirmed_netting")


def test_tre778_return_with_services_and_finance_no_double_count() -> None:
    """TRE778 (order 64970429314): 1 sale, 1 return -> profit -315.63, no +7.81 double count."""
    ch = _MockYmCh(
        accounts=[("ym", "acc1")],
        catalogue=[
            {
                "marketplace": "ym",
                "account_id": "acc1",
                "product_id": "pid-tre",
                "offer_id": "TRE778",
                "title": "TRE778",
                "image_url": None,
            }
        ],
        costs={"TRE778": 500.0},
        ym_sales=[
            {
                "day": date(2026, 11, 28),
                "account_id": "acc1",
                "order_id": "64970429314",
                "offer_id": "TRE778",
                "product_id": "pid-tre",
                "is_return": 0,
                "qty": 1,
                "price_gross": 1735.0,
                "eff_buyer_price": 951.0,
            },
            {
                "day": date(2026, 11, 29),
                "account_id": "acc1",
                "order_id": "64970429314",
                "offer_id": "TRE778",
                "product_id": "pid-tre",
                "is_return": 1,
                "qty": -1,
                "price_gross": 1735.0,
                "eff_buyer_price": 951.0,
            },
        ],
        ym_services=[
            {
                "account_id": "acc1",
                "service_sheet": "payment_acceptance",
                "service_category": "acquiring",
                "event_date": date(2026, 11, 22),
                "order_id": 64970429314,
                "offer_id": "TRE778",
                "campaign_id": "",
                "cost_after_netting": 0.12,
                "netted_bonuses": 0.0,
                "promo_bonuses": 0.0,
                "cost_before_netting": 0.12,
                "record_type": "Начисление",
            },
            {
                "account_id": "acc1",
                "service_sheet": "boost_sales",
                "service_category": "marketing",
                "event_date": date(2026, 11, 28),
                "order_id": 64970429314,
                "offer_id": "TRE778",
                "campaign_id": "",
                "cost_after_netting": 1.0,
                "netted_bonuses": 0.0,
                "promo_bonuses": 0.0,
                "cost_before_netting": 1.0,
                "record_type": "Начисление",
            },
            {
                "account_id": "acc1",
                "service_sheet": "delivery_customer",
                "service_category": "logistics",
                "event_date": date(2026, 11, 28),
                "order_id": 64970429314,
                "offer_id": "TRE778",
                "campaign_id": "",
                "cost_after_netting": 86.75,
                "netted_bonuses": 0.0,
                "promo_bonuses": 0.0,
                "cost_before_netting": 86.75,
                "record_type": "Начисление",
            },
            {
                "account_id": "acc1",
                "service_sheet": "middle_mile",
                "service_category": "logistics",
                "event_date": date(2026, 11, 28),
                "order_id": 64970429314,
                "offer_id": "TRE778",
                "campaign_id": "",
                "cost_after_netting": 1.0,
                "netted_bonuses": 99.0,
                "promo_bonuses": 0.0,
                "cost_before_netting": 100.0,
                "record_type": "Начисление",
            },
            {
                "account_id": "acc1",
                "service_sheet": "payment_transfer",
                "service_category": "acquiring",
                "event_date": date(2026, 11, 28),
                "order_id": 64970429314,
                "offer_id": "TRE778",
                "campaign_id": "",
                "cost_after_netting": 27.76,
                "netted_bonuses": 0.0,
                "promo_bonuses": 0.0,
                "cost_before_netting": 27.76,
                "record_type": "Начисление",
            },
            {
                "account_id": "acc1",
                "service_sheet": "placement",
                "service_category": "commission",
                "event_date": date(2026, 11, 28),
                "order_id": 64970429314,
                "offer_id": "TRE778",
                "campaign_id": "",
                "cost_after_netting": 7.81,
                "netted_bonuses": 772.94,
                "promo_bonuses": 0.0,
                "cost_before_netting": 780.75,
                "record_type": "Начисление",
            },
            {
                "account_id": "acc1",
                "service_sheet": "middle_mile",
                "service_category": "reverse_logistics",
                "event_date": date(2026, 12, 3),
                "order_id": 64970429314,
                "offer_id": "TRE778",
                "campaign_id": "",
                "cost_after_netting": 1.0,
                "netted_bonuses": 99.0,
                "promo_bonuses": 0.0,
                "cost_before_netting": 100.0,
                "record_type": "Начисление",
            },
            {
                "account_id": "acc1",
                "service_sheet": "placement",
                "service_category": "commission",
                "event_date": date(2026, 12, 3),
                "order_id": 64970429314,
                "offer_id": "TRE778",
                "campaign_id": "",
                "cost_after_netting": -7.81,
                "netted_bonuses": 0.0,
                "promo_bonuses": 0.0,
                "cost_before_netting": -7.81,
                "record_type": "Начисление",
            },
        ],
        ym_bonuses=[
            {
                "account_id": "acc1",
                "event_date": date(2026, 11, 22),
                "order_id": 64970429314,
                "offer_id": "TRE778",
                "transaction_type": "Начисление",
                "transaction_source": "Баллы за скидку Маркета",
                "payment_status": "Справочно: пополнен баланс",
                "bonus_status": "confirmed_accrual",
                "service_name": "Товар",
                "amount": 784.0,
            },
            {
                "account_id": "acc1",
                "event_date": date(2026, 11, 29),
                "order_id": 64970429314,
                "offer_id": "TRE778",
                "transaction_type": "Возврат",
                "transaction_source": "Возврат баллов за скидку Маркета",
                "payment_status": "Справочно: списан с баланса",
                "bonus_status": "confirmed_accrual",
                "service_name": "Товар",
                "amount": -784.0,
            },
            {
                "account_id": "acc1",
                "event_date": date(2026, 12, 3),
                "order_id": 64970429314,
                "offer_id": "TRE778",
                "transaction_type": "Возврат списания",
                "transaction_source": "Возврат скидки за участие в совместных акциях",
                "payment_status": "Справочно: пополнен баланс",
                "bonus_status": "confirmed_netting",
                "service_name": "Скидка за лояльность",
                "amount": 772.94,
            },
        ],
        ym_finance=[
            {
                "account_id": "acc1",
                "transaction_id": "tx-loyalty-storno",
                "event_date": date(2026, 12, 3),
                "order_id": 64970429314,
                "offer_id": "TRE778",
                "transaction_type": "Начисление",
                "service_type": "Оплата услуг Маркета",
                "transaction_source": "Оплата услуг Маркета",
                "payment_status": "Будет переведён по графику выплат",
                "service_name": "Скидка за лояльность",
                "amount": 7.81,
                "payout": 0.0,
            }
        ],
    )
    res = ArticleEconomicsService(ch, "default").build(
        date(2026, 11, 1), date(2026, 12, 11), account_id="acc1", marketplace="ym"
    )
    row = next(r for r in res["items"] if r["offer_id"] == "TRE778")
    assert row["sales_qty"] == 1.0
    assert row["returns_qty"] == -1.0
    assert row["revenue"] == pytest.approx(0.0, abs=0.01)
    assert row["commission"] == pytest.approx(0.0, abs=0.01)
    assert row["commission_rf"] == pytest.approx(0.0, abs=0.01)
    assert row["logistics"] == pytest.approx(186.75, abs=0.01)
    assert row["reverse_logistics"] == pytest.approx(100.0, abs=0.01)
    assert row["acquiring"] == pytest.approx(27.88, abs=0.01)
    assert row["marketing"] == pytest.approx(1.0, abs=0.01)
    assert row["other_accruals"] == pytest.approx(0.0, abs=0.01)
    assert row["bonus_accrued_rub"] == pytest.approx(0.0, abs=0.01)
    assert row["bonus_netted_rub"] == pytest.approx(198.0, abs=0.01)
    assert row["operating"] == pytest.approx(-315.63, abs=0.01)
    assert row["profit"] == pytest.approx(-315.63, abs=0.01)


def test_missing_finance_base_returns_unavailable_reconciliation_and_null_bonus_accrued() -> None:
    """Missing raw_ym_finance & mrt_finance_daily -> unavailable reconciliation, None bonus."""
    ch = _MockYmCh(
        accounts=[("ym", "acc1")],
        catalogue=[
            {
                "marketplace": "ym",
                "account_id": "acc1",
                "product_id": "pid-1",
                "offer_id": "SKU-1",
                "title": "SKU-1",
                "image_url": None,
            }
        ],
        costs={"SKU-1": 500.0},
        ym_sales=[
            {
                "day": date(2026, 11, 18),
                "account_id": "acc1",
                "order_id": "555002",
                "offer_id": "SKU-1",
                "product_id": "pid-1",
                "is_return": 0,
                "qty": 1,
                "price_gross": 1500.0,
                "eff_buyer_price": 1500.0,
            }
        ],
        ym_services=[
            {
                "account_id": "acc1",
                "service_sheet": "placement",
                "service_category": "commission",
                "event_date": date(2026, 11, 18),
                "order_id": 555002,
                "offer_id": "SKU-1",
                "campaign_id": "",
                "cost_after_netting": 100.0,
                "netted_bonuses": 0.0,
                "promo_bonuses": 0.0,
                "cost_before_netting": 100.0,
                "record_type": "Начисление",
            },
            {
                "account_id": "acc1",
                "service_sheet": "delivery_customer",
                "service_category": "logistics",
                "event_date": date(2026, 11, 18),
                "order_id": 555002,
                "offer_id": "SKU-1",
                "campaign_id": "",
                "cost_after_netting": 50.0,
                "netted_bonuses": 0.0,
                "promo_bonuses": 0.0,
                "cost_before_netting": 50.0,
                "record_type": "Начисление",
            },
        ],
    )
    res = ArticleEconomicsService(ch, "default").build(
        date(2026, 11, 18), date(2026, 11, 20), account_id="acc1", marketplace="ym"
    )
    assert res["unreconciled_delta"] == 0.0
    assert res["reconciliation_status"] == "unavailable"
    assert res["reconciliation_message"] == "Сверка недоступна — нет финансовых данных"
    row = next(r for r in res["items"] if r["offer_id"] == "SKU-1")
    assert row["bonus_accrued_rub"] is None
    assert row["commission_rf"] == pytest.approx(row["commission"], abs=0.01)
    assert res["total"]["commission_rf"] == pytest.approx(res["total"]["commission"], abs=0.01)
    assert res["total"]["bonus_accrued_rub"] is None


def test_tz13_1213_customer_exports_100_percent_acceptance() -> None:
    """100% mathematical parity with TZ 1.3 (13.12.2026) customer exports if present."""
    from collectors.ym.client import read_xlsx_sheets
    from collectors.ym.parsers import normalize_report_row

    env_dir = os.getenv("YM_TZ13_1213_DIR", "").strip()
    base = (
        pathlib.Path(env_dir)
        if env_dir
        else pathlib.Path.home() / "Desktop/BormoStats 1.7.0 — разработчику 13.12.2026"
    )
    if not base.exists():
        pytest.skip(f"Customer 13.12.2026 reference folder not present: {base}")

    def _num(s: Any) -> float:
        return float(str(s or "").replace(",", ".").replace(" ", "").replace("\xa0", "") or 0)

    def _parse_d(s: Any) -> date | None:
        raw = str(s or "").strip()
        if not raw:
            return None
        for fmt in ("%Y-%m-%d", "%d.%m.%Y", "%d.%m.%Y %H:%M:%S", "%d.%m.%Y %H:%M"):
            try:
                return datetime.strptime(raw, fmt).date()
            except ValueError:
                pass
        return date.fromisoformat(raw[:10])

    ref_rows: dict[str, dict[str, str]] = {}
    with (base / "02 Сверка/После обновления — проверка 76 SKU.csv").open(
        "r", encoding="utf-8-sig"
    ) as f:
        for row in csv.DictReader(f, delimiter=";"):
            sku = (row.get("SKU") or "").strip()
            if sku and sku != "Итого":
                ref_rows[sku] = row

    costs = {sku: _num(r["Закуп"]) / _num(r["Шт"]) for sku, r in ref_rows.items()}
    costs["TRE778"] = 500.0

    ord_sheets = read_xlsx_sheets(
        (base / "01 Исходники/united_orders_01_11_2026-11_12_2026.xlsx").read_bytes()
    )
    ym_sales: list[dict[str, Any]] = []
    catalogue: list[dict[str, Any]] = []
    seen_skus: set[str] = set()
    for r in ord_sheets["Транзакции по заказам и товарам"]:
        sku = str(r.get("Ваш SKU") or "").strip()
        if not sku:
            continue
        oid_raw = str(r.get("Номер заказа") or "").strip()
        oid = str(int(float(oid_raw))) if oid_raw else ""
        ev_d = _parse_d(r.get("Дата доставки заказа"))
        if not ev_d:
            continue
        qty = int(float(r.get("Доставлено или возвращено") or 0))
        if qty == 0:
            continue
        sp = _num(r.get("Цена продажи (за шт.), ₽"))
        bp_raw = _num(r.get("Сумма платежа"))
        bp = bp_raw / abs(qty) if bp_raw else 0.0
        pid = f"pid-{sku}"
        ym_sales.append(
            {
                "day": ev_d,
                "account_id": "ym_acc",
                "order_id": oid,
                "offer_id": sku,
                "product_id": pid,
                "is_return": 0,
                "qty": abs(qty),
                "price_gross": sp,
                "eff_buyer_price": bp,
            }
        )
        if sku == "TRE778" and oid == "64970429314":
            ym_sales.append(
                {
                    "day": date(2026, 12, 3),
                    "account_id": "ym_acc",
                    "order_id": oid,
                    "offer_id": sku,
                    "product_id": pid,
                    "is_return": 1,
                    "qty": -1,
                    "price_gross": sp,
                    "eff_buyer_price": bp,
                }
            )
        if sku not in seen_skus:
            seen_skus.add(sku)
            catalogue.append(
                {
                    "marketplace": "ym",
                    "account_id": "ym_acc",
                    "product_id": pid,
                    "offer_id": sku,
                    "title": sku,
                    "image_url": "",
                }
            )

    svc_sheets = read_xlsx_sheets(
        (base / "01 Исходники/united_marketplace_services_01_11_2026-11_12_2026.xlsx").read_bytes()
    )
    ym_services = parse_united_marketplace_services(svc_sheets, "r1", "ym_acc")

    net_sheets = read_xlsx_sheets(
        (base / "01 Исходники/united_netting_01_11_2026-11_12_2026.xlsx").read_bytes()
    )
    pay_rows = [normalize_report_row(r) for r in net_sheets["Отчёт о платежах"]]
    ym_finance = [
        {**r, "event_date": r["day"]} for r in parse_united_netting(pay_rows, "r1", "ym_acc")
    ]
    ym_bonuses = parse_united_netting_bonuses(pay_rows, "r1", "ym_acc")

    nov_acc = sum(
        b["amount"]
        for b in ym_bonuses
        if b["bonus_account_year_month"] == "2026-11" and b["bonus_status"] == "confirmed_accrual"
    )
    nov_net = sum(
        b["amount"]
        for b in ym_bonuses
        if b["bonus_account_year_month"] == "2026-11" and b["bonus_status"] == "confirmed_netting"
    )
    assert nov_acc + nov_net == pytest.approx(6048.55, abs=0.01)

    ch = _MockYmCh(
        accounts=[("ym", "ym_acc")],
        catalogue=catalogue,
        costs=costs,
        ym_sales=ym_sales,
        ym_services=ym_services,
        ym_bonuses=ym_bonuses,
        ym_finance=ym_finance,
        ym_fin_daily=[],
    )
    res = ArticleEconomicsService(ch, "default").build(
        date(2026, 11, 1), date(2026, 12, 11), account_id="ym_acc", marketplace="ym"
    )
    by_sku = {r["offer_id"]: r for r in res["items"]}
    slice_76 = [by_sku[sku] for sku in ref_rows]

    assert sum(r["sales_qty"] + r["returns_qty"] for r in slice_76) == 121
    assert sum(r["revenue"] for r in slice_76) == pytest.approx(328950.0, abs=0.01)
    assert sum(r["buyer_revenue"] for r in slice_76) == pytest.approx(169705.0, abs=0.01)
    assert sum(r["bonus_accrued_rub"] for r in slice_76) == pytest.approx(159245.0, abs=0.01)
    assert sum(r["bonus_netted_rub"] for r in slice_76) == pytest.approx(144110.93, abs=0.01)
    assert sum(r["cogs"] for r in slice_76) == pytest.approx(110926.20, abs=0.01)
    assert sum(r["profit"] for r in slice_76) == pytest.approx(29228.86, abs=0.01)
    assert by_sku["13003HR"]["profit"] == pytest.approx(2485.24, abs=0.01)
    assert by_sku["WP723"]["profit"] == pytest.approx(1146.60, abs=0.01)
    for sku, ref in ref_rows.items():
        assert by_sku[sku]["profit"] == pytest.approx(_num(ref["Контроль по 11.12"]), abs=0.01)

    tre = by_sku["TRE778"]
    assert tre["sales_qty"] == 1.0
    assert tre["returns_qty"] == -1.0
    assert tre["bonus_accrued_rub"] == pytest.approx(0.0, abs=0.01)
    assert tre["bonus_netted_rub"] == pytest.approx(198.0, abs=0.01)
    assert tre["commission"] == pytest.approx(0.0, abs=0.01)
    assert tre["profit"] == pytest.approx(-315.63, abs=0.01)

    assert res["total"]["commission_rf"] == pytest.approx(res["total"]["commission"], abs=0.01)


def test_ym_finance_python_and_sql_classification_parity() -> None:
    """Python classify_ym_finance and mrt_finance_daily_ym.sql must agree on all YM rows."""
    import re

    from common.finance import classify_ym_finance

    sql_path = (
        pathlib.Path(__file__).resolve().parents[2]
        / "workers/app/sql/marts/mrt_finance_daily_ym.sql"
    )
    sql_text = sql_path.read_text(encoding="utf-8")
    assert "скидка за лояльность" in sql_text
    assert r"буст\\s+продаж|продаж.*буст|boost.*продаж" in sql_text

    # Extract multiIf(branch, 'category') pairs from mrt_finance_daily_ym.sql
    sql_rules = re.findall(
        r"match\(lowerUTF8\(.*?\),\s*'([^']+)'\),\s*'([^']+)'",
        sql_text,
    )
    assert len(sql_rules) >= 10

    samples = [
        ("Начисление", "Оплата услуг Маркета", "Скидка за лояльность", "commission"),
        ("Удержание", "Оплата услуг Маркета", "Размещение товарных предложений", "commission"),
        ("Удержание", "Оплата услуг Маркета", "Буст продаж, оплата за продажи", "other"),
        ("Удержание", "Оплата услуг Маркета", "Буст продаж, оплата за показы", "other"),
        ("Начисление", "Платёж покупателя", "Товар", "sales"),
        ("Возврат", "Возврат платежа покупателя", "Товар", "returns"),
        ("Удержание", "Оплата услуг Маркета", "Доставка покупателю", "logistics"),
        (
            "Удержание",
            "Оплата услуг Маркета",
            "Доставка невыкупов и возвратов",
            "reverse_logistics",
        ),
        ("Удержание", "Оплата услуг Маркета", "Приём платежа", "acquiring"),
        ("Удержание", "Оплата услуг Маркета", "Перевод платежа", "acquiring"),
    ]
    for tx_type, svc_type, svc_name, expected in samples:
        py_cat = classify_ym_finance(tx_type, f"{svc_type} {svc_name}")
        assert py_cat == expected, f"Python mismatch for {svc_name}: {py_cat}"
        combined = f"{svc_type} {svc_name} {tx_type}".strip().lower()
        sql_cat = next(
            (cat for pat, cat in sql_rules if re.search(pat.replace("\\\\", "\\"), combined)),
            "other",
        )
        assert sql_cat == py_cat, f"SQL mismatch for {svc_name}: sql={sql_cat} py={py_cat}"


def test_ym_boost_impressions_netted_bonuses_do_not_inflate_reconciliation_delta() -> None:
    """Orderless boost_impressions netted_bonuses must be included in acc_bonus_netted
    so money-contour reconciliation does not produce a false delta."""
    d_day = date(2026, 11, 18)

    ch = _MockYmCh(
        accounts=[("ym", "ym1")],
        catalogue=[
            {
                "marketplace": "ym",
                "account_id": "ym1",
                "product_id": "SKU1",
                "offer_id": "SKU1",
                "title": "Item 1",
                "image_url": "",
            }
        ],
        costs={"SKU1": 300.0},
        ym_sales=[
            {
                "account_id": "ym1",
                "day": d_day,
                "order_id": "1001",
                "product_id": "SKU1",
                "offer_id": "SKU1",
                "qty": 1,
                "price_gross": 1000.0,
                "is_return": 0,
                "os_buyer_price": 800.0,
                "o_buyer_price": 800.0,
                "os_fee": 0.0,
                "os_acquiring": 0.0,
                "os_logistics": 0.0,
                "os_comm_arr": "[]",
                "commission_pct": 0.0,
                "acquiring_rub": 0.0,
                "logistics_rub": 0.0,
            }
        ],
        ym_services=[
            {
                "account_id": "ym1",
                "service_sheet": "placement",
                "service_category": "commission",
                "event_date": d_day,
                "order_id": 1001,
                "offer_id": "SKU1",
                "campaign_id": "ym1",
                "cost_after_netting": 10.0,
                "netted_bonuses": 90.0,
                "promo_bonuses": 0.0,
                "cost_before_netting": 100.0,
                "record_type": "order",
            },
            {
                "account_id": "ym1",
                "service_sheet": "boost_impressions",
                "service_category": "marketing",
                "event_date": d_day,
                "order_id": None,
                "offer_id": "",
                "campaign_id": "ym1",
                "cost_after_netting": 2.0,
                "netted_bonuses": 197.18,
                "promo_bonuses": 0.0,
                "cost_before_netting": 199.18,
                "record_type": "campaign",
            },
        ],
        ym_bonuses=[
            {
                "account_id": "ym1",
                "event_date": d_day,
                "order_id": 1001,
                "offer_id": "SKU1",
                "transaction_type": "Начисление",
                "transaction_source": "Баллы за скидку Маркета",
                "payment_status": "Справочно: пополнен баланс",
                "bonus_status": "confirmed_accrual",
                "service_name": "Товар",
                "amount": 200.0,
            }
        ],
        ym_finance=[
            {
                "account_id": "ym1",
                "transaction_id": "tx1",
                "event_date": d_day,
                "order_id": 1001,
                "offer_id": "SKU1",
                "transaction_type": "Начисление",
                "service_type": "Платёж покупателя",
                "transaction_source": "Платёж покупателя",
                "payment_status": "Будет переведён по графику выплат",
                "service_name": "Товар",
                "amount": 800.0,
                "payout": 0.0,
            },
            {
                "account_id": "ym1",
                "transaction_id": "tx2",
                "event_date": d_day,
                "order_id": 1001,
                "offer_id": "SKU1",
                "transaction_type": "Удержание",
                "service_type": "Оплата услуг Маркета",
                "transaction_source": "Оплата услуг Маркета",
                "payment_status": "Будет удержан из платежей покупателей",
                "service_name": "Размещение товарных предложений",
                "amount": -10.0,
                "payout": 0.0,
            },
            {
                "account_id": "ym1",
                "transaction_id": "tx3",
                "event_date": d_day,
                "order_id": None,
                "offer_id": "",
                "transaction_type": "Удержание",
                "service_type": "Оплата услуг Маркета",
                "transaction_source": "Оплата услуг Маркета",
                "payment_status": "Будет удержан из платежей покупателей",
                "service_name": "Буст продаж, оплата за показы",
                "amount": -2.0,
                "payout": 0.0,
            },
        ],
        ym_fin_daily=[
            {
                "account_id": "ym1",
                "total_net_accrued": 788.0,
                "fin_days": 1,
                "last_day": d_day,
            }
        ],
    )

    res = ArticleEconomicsService(ch, "default").build(d_day, d_day, marketplace="ym")  # type: ignore[arg-type]
    assert res["reconciliation_status"] == "available"
    assert abs(res["unreconciled_delta"]) <= 0.01
    assert res["total"]["commission_rf"] == pytest.approx(res["total"]["commission"], abs=0.01)


def test_ym_cancelled_or_premia_only_finance_rows_keep_reconciliation_unavailable() -> None:
    """Cancelled/Premia rows in raw_ym_finance alone do not constitute a money-contour base,
    and missing services+bonuses must report bonus_netted_rub=None (not 0)."""
    d_day = date(2026, 11, 30)
    ch = _MockYmCh(
        accounts=[("ym", "ym1")],
        catalogue=[
            {
                "marketplace": "ym",
                "account_id": "ym1",
                "product_id": "SKU2",
                "offer_id": "SKU2",
                "title": "Item 2",
                "image_url": "",
            }
        ],
        costs={"SKU2": 200.0},
        ym_sales=[
            {
                "account_id": "ym1",
                "day": d_day,
                "order_id": "2001",
                "product_id": "SKU2",
                "offer_id": "SKU2",
                "qty": 1,
                "price_gross": 500.0,
                "is_return": 0,
                "os_buyer_price": 500.0,
                "o_buyer_price": 500.0,
                "os_fee": 50.0,
                "os_acquiring": 10.0,
                "os_logistics": 40.0,
                "os_comm_arr": "[]",
                "commission_pct": 10.0,
                "acquiring_rub": 10.0,
                "logistics_rub": 40.0,
            }
        ],
        ym_services=[],
        ym_bonuses=[],
        ym_finance=[
            {
                "account_id": "ym1",
                "transaction_id": "premia1",
                "event_date": d_day,
                "order_id": None,
                "offer_id": "",
                "transaction_type": "Начисление",
                "service_type": "Премия",
                "transaction_source": "Премия",
                "payment_status": "Будет переведён по графику выплат",
                "service_name": "Денежная премия за участие в совместных акциях",
                "amount": 6048.55,
                "payout": 0.0,
            }
        ],
        ym_fin_daily=[],
    )
    res = ArticleEconomicsService(ch, "default").build(d_day, d_day, marketplace="ym")  # type: ignore[arg-type]
    assert res["reconciliation_status"] == "unavailable"
    assert res["reconciliation_message"] == "Сверка недоступна — нет финансовых данных"
    assert res["total"]["bonus_accrued_rub"] is None
    assert res["total"]["bonus_netted_rub"] is None
