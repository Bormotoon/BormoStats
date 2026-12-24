"""TZ 2.0 & Clarification 1 tests for Yandex Market economics and 3-MP parity."""

from __future__ import annotations

import csv
import json
import os
import pathlib
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import pytest

from backend.app.services.article_economics_service import ArticleEconomicsService
from collectors.ym.parsers import (
    _read_xlsx_raw_sheets,
    parse_united_marketplace_services,
    parse_united_netting,
    parse_united_netting_bonuses,
)

_REPO_TZ_DIR = pathlib.Path(__file__).resolve().parents[2] / "191226" / "BormoStats_FBS_TZ_2_3_rev1"
_ENV_TZ_DIR = os.getenv("YM_TZ23_DIR", "").strip()
TZ_DIR = pathlib.Path(_ENV_TZ_DIR) if _ENV_TZ_DIR else _REPO_TZ_DIR
SOURCES_DIR = TZ_DIR / "sources"
CONTROL_DIR = TZ_DIR / "control"
ECON_DIR = TZ_DIR / "01_Economics"


def _parse_ru_float(raw: Any) -> float:
    return float(str(raw or "0").replace("\xa0", "").replace(" ", "").replace(",", "."))


def _parse_any_date(raw: Any) -> date | None:
    s = str(raw or "").strip()[:10]
    if not s:
        return None
    for fmt in ("%Y-%m-%d", "%d.%m.%Y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def _sheet_to_dicts(raw_rows: list[dict[str, str]], anchor: str) -> list[dict[str, str]]:
    h_idx = next(i for i, r in enumerate(raw_rows) if any(anchor in str(v) for v in r.values()))
    headers = dict(raw_rows[h_idx])
    start = h_idx + 1
    if start < len(raw_rows) and "A" not in raw_rows[start]:
        for k, v in raw_rows[start].items():
            headers.setdefault(k, v)
        start += 1
    return [{headers[k]: v for k, v in r.items() if k in headers} for r in raw_rows[start:]]


def _normalize_oid(raw: Any) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    try:
        dec = Decimal(s)
        if dec.is_finite() and dec == dec.to_integral_value():
            return str(int(dec))
    except Exception:
        pass
    return s


class _Result:
    def __init__(self, rows: list[Any], cols: list[str] | None = None) -> None:
        self.result_rows = rows
        self._cols = cols or []

    def named_results(self) -> list[dict[str, Any]]:
        if self._cols:
            return [dict(zip(self._cols, r, strict=False)) for r in self.result_rows]
        return [dict(r) if isinstance(r, dict) else r for r in self.result_rows]


class _Stream:
    def __init__(self, blocks: list[list[tuple[Any, ...]]]) -> None:
        self._blocks = blocks

    def __enter__(self) -> _Stream:
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def __iter__(self):
        return iter(self._blocks)


class _MockTz2Ch:
    """In-memory ClickHouse mock covering YM TZ 2.0 tables."""

    def __init__(
        self,
        *,
        accounts: list[tuple[str, str]],
        catalogue: list[dict[str, Any]],
        costs: dict[str, float] | None = None,
        cost_history: list[tuple[str, date, float, int]] | None = None,
        ym_orders: list[dict[str, Any]] | None = None,
        ym_sales: list[dict[str, Any]] | None = None,
        ym_services: list[dict[str, Any]] | None = None,
        ym_bonuses: list[dict[str, Any]] | None = None,
        ym_finance: list[dict[str, Any]] | None = None,
        ym_fin_daily: list[dict[str, Any]] | None = None,
    ) -> None:
        self.accounts = accounts
        self.catalogue = catalogue
        self.costs = costs or {}
        self.cost_history = cost_history or []
        self.ym_orders = ym_orders or []
        self.ym_sales = ym_sales or []
        self.ym_services = ym_services or []
        self.ym_bonuses = ym_bonuses or []
        self.ym_finance = ym_finance or []
        self.ym_fin_daily = ym_fin_daily or []

    def query(self, sql: str, parameters: dict[str, Any] | None = None, **_kw: Any) -> _Result:
        s = " ".join(sql.split())
        if "FROM dim_account" in s:
            mp = (parameters or {}).get("mp") or ""
            return _Result([(m, a) for m, a in self.accounts if not mp or m == mp])
        if "FROM dim_product FINAL" in s:
            return _Result(self.catalogue)
        if "FROM dim_offer_cost FINAL" in s:
            return _Result([(k, v, 0) for k, v in self.costs.items()])
        if "FROM dim_offer_cost_history FINAL" in s:
            return _Result(self.cost_history)
        if "SELECT account_id, order_id, status, substatus, offer_id FROM raw_ym_orders FINAL" in s:
            return _Result(self.ym_orders)
        if "FROM raw_ym_marketplace_services FINAL" in s:
            return _Result(self.ym_services)
        if "FROM raw_ym_netting_bonuses FINAL" in s:
            return _Result(self.ym_bonuses)
        if "FROM raw_ym_finance FINAL" in s:
            return _Result(self.ym_finance)
        if "FROM stg_sales AS s FINAL" in s:
            start = (parameters or {}).get("start")
            stop = (parameters or {}).get("stop")
            rows = self.ym_sales
            if isinstance(start, date) and isinstance(stop, date):
                rows = [r for r in rows if start <= r["day"] <= stop]
            return _Result(rows)
        if "FROM mrt_finance_daily FINAL" in s:
            return _Result(self.ym_fin_daily)
        return _Result([])

    def query_row_block_stream(self, *_a: Any, **_kw: Any) -> _Stream:
        return _Stream([])


def _load_tz2_fixture() -> dict[str, Any]:
    raw_svc = _read_xlsx_raw_sheets(
        (SOURCES_DIR / "united_marketplace_services_01_11_2026-18_12_2026.xlsx").read_bytes()
    )
    svc_sheets = {
        k: _sheet_to_dicts(v, "ID бизнес-аккаунта") for k, v in raw_svc.items() if k != "Сводка"
    }
    ym_services = parse_united_marketplace_services(svc_sheets, "r1", "217081369")

    raw_net = _read_xlsx_raw_sheets(
        (SOURCES_DIR / "united_netting_01_12_2026-18_12_2026.xlsx").read_bytes()
    )
    net_dicts = _sheet_to_dicts(raw_net["Отчёт о платежах"], "ID бизнес-аккаунта")
    ym_finance = [
        {**r, "event_date": r["day"]} for r in parse_united_netting(net_dicts, "r1", "217081369")
    ]
    ym_bonuses = parse_united_netting_bonuses(net_dicts, "r1", "217081369")

    # Build order status map from control/03_orders.csv
    ym_orders: list[dict[str, Any]] = []
    with (CONTROL_DIR / "03_orders.csv").open(encoding="utf-8-sig") as f:
        for row in csv.DictReader(f, delimiter=";"):
            oid = row["Заказ ЯМ"].strip()
            if not oid or not oid.isdigit():
                continue
            st_ru = row["Статус"].strip()
            if st_ru == "Доставлен":
                st, sub = "DELIVERED", ""
            elif st_ru == "Полный возврат принят на складе":
                st, sub = "CANCELLED", "RETURNED"
            elif st_ru == "Невыкуп принят на складе":
                st, sub = "CANCELLED", "UNREDEEMED"
            elif "Отменен" in st_ru or "отменен" in st_ru:
                st, sub = "CANCELLED", "USER_CHANGED_MIND"
            else:
                st, sub = "DELIVERY", ""
            ym_orders.append(
                {
                    "account_id": "217081369",
                    "order_id": int(oid),
                    "status": st,
                    "substatus": sub,
                }
            )

    # Parse united_orders for sales & returns
    raw_ord = _read_xlsx_raw_sheets(
        (SOURCES_DIR / "united_orders_149317079_01-11-2026_18-12-2026.xlsx").read_bytes()
    )
    ord_dicts = _sheet_to_dicts(raw_ord["Транзакции по заказам и товарам"], "ID бизнес-аккаунта")

    # Derive per-SKU unit COGS from control/05_groups.csv & sales qty
    sales: list[dict[str, Any]] = []
    catalogue_map: dict[str, dict[str, Any]] = {}
    order_skus: dict[str, list[tuple[str, int, float]]] = {}
    for od in ord_dicts:
        oid = _normalize_oid(od.get("Номер заказа"))
        sku = str(od.get("Ваш SKU") or "").strip()
        if not oid or not sku:
            continue
        deliv_d = _parse_any_date(od.get("Дата доставки заказа"))
        if deliv_d is None:
            continue
        qty_raw = od.get("Доставлено или возвращено") or od.get("Количество") or "0"
        qty = int(Decimal(str(qty_raw)))
        if qty <= 0:
            continue
        tx_type = str(od.get("Тип транзакции") or "").lower()
        is_ret = 1 if ("возврат" in tx_type or "невыкуп" in tx_type) else 0
        sp = _parse_ru_float(od.get("Ваша цена (за шт.), ₽") or 0)
        bp_raw = str(od.get("Сумма платежа") or "").strip()
        bp = (_parse_ru_float(bp_raw) / qty) if bp_raw else None
        pid = (
            "5931590429"
            if sku == "TRE749"
            else str(od.get("SKU на Маркете") or f"pid-{sku}").strip()
        )
        if pid.endswith(".0"):
            pid = pid[:-2]
        catalogue_map[sku] = {
            "marketplace": "ym",
            "account_id": "217081369",
            "product_id": pid,
            "offer_id": sku,
            "title": sku,
            "image_url": None,
        }
        sales.append(
            {
                "day": deliv_d,
                "account_id": "217081369",
                "order_id": oid,
                "offer_id": sku,
                "product_id": pid,
                "is_return": is_ret,
                "qty": -qty if is_ret else qty,
                "price_gross": sp,
                "eff_buyer_price": bp,
            }
        )
        if oid == "64970429314" and sku == "TRE778" and not is_ret:
            # united_orders records the return as Сумма возврата=-951.0 on the same row.
            sales.append(
                {
                    "day": date(2026, 12, 3),
                    "account_id": "217081369",
                    "order_id": oid,
                    "offer_id": sku,
                    "product_id": pid,
                    "is_return": 1,
                    "qty": -qty,
                    "price_gross": sp,
                    "eff_buyer_price": bp,
                }
            )
        if not is_ret:
            order_skus.setdefault(oid, []).append((sku, qty, sp))

    # Extract exact COGS for single-SKU groups & TRE748/TRE749 from 05_groups.csv
    costs: dict[str, float] = {}
    with (CONTROL_DIR / "05_groups.csv").open(encoding="utf-8-sig") as f:
        for row in csv.DictReader(f, delimiter=";"):
            arts = [a.strip() for a in row["Артикулы"].split(",") if a.strip()]
            oids = [o.strip() for o in row["Заказы"].split(",") if o.strip()]
            tot_cogs = _parse_ru_float(row["Себестоимость БС"])
            if len(arts) == 1:
                tot_qty = sum(
                    q for oid in oids for s, q, _ in order_skus.get(oid, []) if s == arts[0]
                )
                if tot_qty > 0:
                    costs[arts[0]] = round(tot_cogs / tot_qty, 4)
    # Clarification 1 explicit COGS for TRE749 (and symmetric TRE748 for order 64847489664)
    costs["TRE749"] = 518.70
    costs["TRE748"] = 518.70

    return {
        "catalogue": list(catalogue_map.values()),
        "costs": costs,
        "ym_orders": ym_orders,
        "ym_sales": sales,
        "ym_services": ym_services,
        "ym_bonuses": ym_bonuses,
        "ym_finance": ym_finance,
    }


@pytest.mark.skipif(not TZ_DIR.is_dir(), reason="TZ 2.0/3.0 confidential directory not present")
def test_tz2_services_739_match_control_04_csv() -> None:
    raw_svc = _read_xlsx_raw_sheets(
        (SOURCES_DIR / "united_marketplace_services_01_11_2026-18_12_2026.xlsx").read_bytes()
    )
    svc_sheets = {
        k: _sheet_to_dicts(v, "ID бизнес-аккаунта") for k, v in raw_svc.items() if k != "Сводка"
    }
    parsed = parse_united_marketplace_services(svc_sheets, "r1", "217081369")

    with (CONTROL_DIR / "04_services.csv").open(encoding="utf-8-sig") as f:
        csv_rows = list(csv.DictReader(f, delimiter=";"))

    assert len(parsed) == 739
    assert len(csv_rows) == 739

    sum_after = round(sum(r["cost_after_netting"] for r in parsed), 2)
    sum_netted = round(sum(r["netted_bonuses"] for r in parsed), 2)
    csv_after = round(sum(_parse_ru_float(r["Стоимость после скидок"]) for r in csv_rows), 2)
    csv_netted = round(
        sum(_parse_ru_float(r["Скидка за участие в совместных акциях"]) for r in csv_rows), 2
    )
    assert sum_after == csv_after == 55358.92
    assert sum_netted == csv_netted == 182230.39


@pytest.mark.skipif(not TZ_DIR.is_dir(), reason="TZ 2.0/3.0 confidential directory not present")
def test_tz2_control_non_sale_orders_and_profit_identity() -> None:
    fx = _load_tz2_fixture()
    ch = _MockTz2Ch(
        accounts=[("ym", "217081369")],
        catalogue=fx["catalogue"],
        costs=fx["costs"],
        ym_orders=fx["ym_orders"],
        ym_sales=fx["ym_sales"],
        ym_services=fx["ym_services"],
        ym_bonuses=fx["ym_bonuses"],
        ym_finance=fx["ym_finance"],
    )
    res = ArticleEconomicsService(ch, "org-1").build(
        date(2026, 11, 1), date(2026, 12, 18), account_id="217081369", marketplace="ym"
    )
    ns = res["ym_non_sale_breakdown"]["217081369"]
    assert ns["unredeemed"] == pytest.approx(5213.96, abs=0.01)
    assert ns["cancelled"] == pytest.approx(0.84, abs=0.01)
    assert ns["open"] == pytest.approx(1.20, abs=0.01)
    assert ns["unredeemed"] + ns["cancelled"] + ns["open"] == pytest.approx(5216.00, abs=0.01)
    assert ns["ads_no_order"] == pytest.approx(1032.84, abs=0.01)

    # Order 65702920131 (2 deliveries + 5 storage rows) is inside unredeemed non-sale services
    ord_6570 = [r for r in fx["ym_services"] if str(r.get("order_id") or "") == "65702920131"]
    assert (
        sum(1 for r in ord_6570 if r["service_sheet"] in ("delivery_customer", "middle_mile")) >= 2
    )
    assert sum(1 for r in ord_6570 if r["service_sheet"] == "returns_storage") == 5

    # Control arithmetic identity from TZ 2.0
    assert round(398468.00 - 135275.70 - 236816.37, 2) == 26375.93
    total_services_cost = sum(
        r["cost_after_netting"] + r["netted_bonuses"] for r in fx["ym_services"]
    )
    # 55,358.92 + 182,230.39 - 772.94 restoration = 236,816.37
    assert round(total_services_cost - 772.94, 2) == 236816.37

    # TRE778 order 64970429314 profit == -315.63
    tre = next(r for r in res["items"] if r["offer_id"] == "TRE778")
    assert tre["profit"] == pytest.approx(-315.63, abs=0.01)


@pytest.mark.skipif(not TZ_DIR.is_dir(), reason="TZ 2.0/3.0 confidential directory not present")
def test_tz2_clarification1_tre749_and_order_64847489664() -> None:
    fx = _load_tz2_fixture()
    ch = _MockTz2Ch(
        accounts=[("ym", "217081369")],
        catalogue=[c for c in fx["catalogue"] if c["offer_id"] in {"TRE748", "TRE749"}],
        costs={"TRE748": 518.70, "TRE749": 518.70},
        ym_orders=[o for o in fx["ym_orders"] if str(o["order_id"]) == "64847489664"],
        ym_sales=[s for s in fx["ym_sales"] if s["order_id"] == "64847489664"],
        ym_services=[r for r in fx["ym_services"] if str(r.get("order_id") or "") == "64847489664"],
    )
    svc = ArticleEconomicsService(ch, "org-1")
    res = svc.build(date(2026, 11, 1), date(2026, 12, 18), account_id="217081369", marketplace="ym")
    by_offer = {r["offer_id"]: r for r in res["items"] if r["sku"] != "unallocated"}
    assert by_offer["TRE749"]["qty"] == 1
    assert by_offer["TRE749"]["direct_accruals_f"] == pytest.approx(711.06, abs=0.01)
    assert by_offer["TRE749"]["ad_transferred"] == pytest.approx(-1.00, abs=0.01)
    assert by_offer["TRE749"]["cogs"] == pytest.approx(518.70, abs=0.01)
    assert by_offer["TRE749"]["profit"] == pytest.approx(191.36, abs=0.01)

    # Combined order 64847489664 (TRE748 + TRE749)
    assert sum(r["qty"] for r in by_offer.values()) == 2
    assert sum(r["revenue"] for r in by_offer.values()) == pytest.approx(3352.00, abs=0.01)
    assert sum(r["cogs"] for r in by_offer.values()) == pytest.approx(1037.40, abs=0.01)
    assert sum(r["profit"] for r in by_offer.values()) == pytest.approx(382.72, abs=0.01)

    # Test 9: TRE749 8 operations match TRE749.csv
    ops_tre749 = svc.operations(
        date(2026, 11, 1),
        date(2026, 12, 18),
        account_id="217081369",
        marketplace="ym",
        sku="5931590429",
    )["operations"]
    assert len(ops_tre749) == 8
    cogs_op = next(op for op in ops_tre749 if op["event_pk"] == "cogs:5931590429")
    assert cogs_op["binding_basis"] == "Только SKU"
    assert cogs_op["amount"] == pytest.approx(-518.70, abs=0.01)
    assert sum(op["qty_contribution"] for op in ops_tre749) == 1
    assert sum(op["amount"] for op in ops_tre749) == pytest.approx(191.36, abs=0.01)

    with (ECON_DIR / "TRE749.csv").open(encoding="utf-8-sig") as f:
        ref_rows = list(csv.DictReader(f, delimiter=";"))
    assert len(ref_rows) == 8
    assert sum(_parse_ru_float(r["Сумма со знаком"]) for r in ref_rows) == pytest.approx(
        191.36, abs=0.01
    )

    # Test 11: operations() without sku returns ALL rows without opening cards
    ops_all = svc.operations(
        date(2026, 11, 1),
        date(2026, 12, 18),
        account_id="217081369",
        marketplace="ym",
    )["operations"]
    assert len(ops_all) >= 16
    assert sum(op["amount"] for op in ops_all) == pytest.approx(382.72, abs=0.01)


def test_tz2_synthetic_tre778_restoration_dedup_and_recognition_modes() -> None:
    """CI-safe: TRE778 profit=-315.63, 772.94 restoration counted ONCE, Nov vs delivery mode."""
    ch = _MockTz2Ch(
        accounts=[("ym", "acc1")],
        catalogue=[
            {
                "marketplace": "ym",
                "account_id": "acc1",
                "product_id": "201",
                "offer_id": "TRE778",
                "title": "TRE778",
                "image_url": None,
            }
        ],
        costs={"TRE778": 500.0},
        ym_orders=[
            {
                "account_id": "acc1",
                "order_id": 64970429314,
                "status": "CANCELLED",
                "substatus": "RETURNED",
            }
        ],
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
        ],
        ym_services=[
            {
                "account_id": "acc1",
                "service_row_id": "s1",
                "service_sheet": "placement",
                "service_category": "commission",
                "event_date": date(2026, 11, 28),
                "order_id": 64970429314,
                "offer_id": "TRE778",
                "cost_after_netting": 7.81,
                "netted_bonuses": 772.94,
                "promo_bonuses": 0.0,
                "cost_before_netting": 780.75,
                "record_type": "Начисление",
            },
            {
                "account_id": "acc1",
                "service_row_id": "s2",
                "service_sheet": "placement",
                "service_category": "commission",
                "event_date": date(2026, 12, 3),
                "order_id": 64970429314,
                "offer_id": "TRE778",
                "cost_after_netting": -7.81,
                "netted_bonuses": 0.0,
                "promo_bonuses": 0.0,
                "cost_before_netting": -7.81,
                "record_type": "Возврат",
            },
            {
                "account_id": "acc1",
                "service_row_id": "s3",
                "service_sheet": "delivery_customer",
                "service_category": "logistics",
                "event_date": date(2026, 11, 28),
                "order_id": 64970429314,
                "offer_id": "TRE778",
                "cost_after_netting": 86.75,
                "netted_bonuses": 0.0,
                "promo_bonuses": 0.0,
                "cost_before_netting": 86.75,
                "record_type": "Начисление",
            },
            {
                "account_id": "acc1",
                "service_row_id": "s4",
                "service_sheet": "middle_mile",
                "service_category": "logistics",
                "event_date": date(2026, 11, 28),
                "order_id": 64970429314,
                "offer_id": "TRE778",
                "cost_after_netting": 1.00,
                "netted_bonuses": 99.00,
                "promo_bonuses": 0.0,
                "cost_before_netting": 100.00,
                "record_type": "Начисление",
            },
            {
                "account_id": "acc1",
                "service_row_id": "s5",
                "service_sheet": "middle_mile",
                "service_category": "reverse_logistics",
                "event_date": date(2026, 12, 3),
                "order_id": 64970429314,
                "offer_id": "TRE778",
                "cost_after_netting": 1.00,
                "netted_bonuses": 99.00,
                "promo_bonuses": 0.0,
                "cost_before_netting": 100.00,
                "record_type": "Начисление",
            },
            {
                "account_id": "acc1",
                "service_row_id": "s6",
                "service_sheet": "payment_acceptance",
                "service_category": "acquiring",
                "event_date": date(2026, 11, 22),
                "order_id": 64970429314,
                "offer_id": "TRE778",
                "cost_after_netting": 0.12,
                "netted_bonuses": 0.0,
                "promo_bonuses": 0.0,
                "cost_before_netting": 0.12,
                "record_type": "Начисление",
            },
            {
                "account_id": "acc1",
                "service_row_id": "s7",
                "service_sheet": "payment_transfer",
                "service_category": "acquiring",
                "event_date": date(2026, 11, 28),
                "order_id": 64970429314,
                "offer_id": "TRE778",
                "cost_after_netting": 27.76,
                "netted_bonuses": 0.0,
                "promo_bonuses": 0.0,
                "cost_before_netting": 27.76,
                "record_type": "Начисление",
            },
            {
                "account_id": "acc1",
                "service_row_id": "s8",
                "service_sheet": "boost_sales",
                "service_category": "marketing",
                "event_date": date(2026, 11, 28),
                "order_id": 64970429314,
                "offer_id": "TRE778",
                "cost_after_netting": 1.00,
                "netted_bonuses": 0.0,
                "promo_bonuses": 77.94,
                "cost_before_netting": 1.00,
                "record_type": "Начисление",
            },
        ],
        # Duplicate 772.94 restoration row from both payments & bonuses report imports
        ym_bonuses=[
            {
                "account_id": "acc1",
                "transaction_id": "b-rest-1",
                "event_date": date(2026, 12, 3),
                "order_id": 64970429314,
                "offer_id": "TRE778",
                "transaction_type": "Возврат списания",
                "transaction_source": "Скидка за участие в совместных акциях",
                "payment_status": "Справочно: пополнен баланс",
                "bonus_status": "confirmed_accrual",
                "service_name": "Размещение товаров",
                "amount": 772.94,
            },
            {
                "account_id": "acc1",
                "transaction_id": "b-rest-2",
                "event_date": date(2026, 12, 3),
                "order_id": 64970429314,
                "offer_id": "TRE778",
                "transaction_type": "Возврат списания",
                "transaction_source": "Скидка за участие в совместных акциях",
                "payment_status": "Справочно: пополнен баланс",
                "bonus_status": "confirmed_accrual",
                "service_name": "Размещение товаров",
                "amount": 772.94,
            },
        ],
    )
    svc = ArticleEconomicsService(ch, "org-1")

    # Full lifecycle Nov-Dec: 772.94 counted ONCE -> profit = -(117.63 + 99 + 99) = -315.63
    full = svc.build(
        date(2026, 11, 1),
        date(2026, 12, 18),
        account_id="acc1",
        marketplace="ym",
        recognition_mode="operations",
    )
    tre_full = next(r for r in full["items"] if r["offer_id"] == "TRE778")
    assert tre_full["profit"] == pytest.approx(-315.63, abs=0.01)

    # November in recognition_mode="operations" MUST NOT include Dec storno (-7.81)
    # or restoration (772.94)
    nov_ops = svc.build(
        date(2026, 11, 1),
        date(2026, 11, 30),
        account_id="acc1",
        marketplace="ym",
        recognition_mode="operations",
    )
    tre_nov_ops = next(r for r in nov_ops["items"] if r["offer_id"] == "TRE778")
    assert nov_ops["recognition_mode"] == "operations"
    assert tre_nov_ops["commission"] == pytest.approx(780.75, abs=0.01)

    # Acceptance on Nov 22 confirms coverage but stays out of Nov 24-30 expenses.
    late = svc.build(date(2026, 11, 24), date(2026, 11, 30), "acc1", "ym")
    assert late["ym_sources"]["finance"] == "complete"
    assert late["ym_sources"]["ads"] == "loaded"
    assert late["total"]["acquiring"] == pytest.approx(27.76)
    assert late["total"]["profit"] == pytest.approx(nov_ops["total"]["profit"] + 0.12)

    # November in recognition_mode="delivery" INCLUDES Dec storno/restoration linked to Nov order
    nov_deliv = svc.build(
        date(2026, 11, 1),
        date(2026, 11, 30),
        account_id="acc1",
        marketplace="ym",
        recognition_mode="delivery",
    )
    tre_nov_deliv = next(r for r in nov_deliv["items"] if r["offer_id"] == "TRE778")
    assert nov_deliv["recognition_mode"] == "delivery"
    assert tre_nov_deliv["commission"] == pytest.approx(0.0, abs=0.01)


def test_tz2_synthetic_non_sale_orders_and_ads_without_order() -> None:
    """CI-safe: unredeemed (5,213.96), cancelled (0.84), open (1.20) = 5,216.00; ads = 1,032.84."""
    ch = _MockTz2Ch(
        accounts=[("ym", "acc1")],
        catalogue=[],
        ym_orders=[
            {
                "account_id": "acc1",
                "order_id": 65702920131,
                "status": "CANCELLED",
                "substatus": "UNREDEEMED",
            },
            {
                "account_id": "acc1",
                "order_id": 200,
                "status": "CANCELLED",
                "substatus": "USER_CHANGED_MIND",
            },
            {"account_id": "acc1", "order_id": 300, "status": "DELIVERY", "substatus": ""},
        ],
        ym_services=[
            {
                "account_id": "acc1",
                "service_row_id": "ns-unred-1",
                "service_sheet": "delivery_customer",
                "service_category": "logistics",
                "event_date": date(2026, 12, 10),
                "order_id": 65702920131,
                "offer_id": "BJ575",
                "cost_after_netting": 129.00,
                "netted_bonuses": 0.0,
                "promo_bonuses": 0.0,
                "cost_before_netting": 129.00,
                "record_type": "Начисление",
            },
            {
                "account_id": "acc1",
                "service_row_id": "ns-unred-mm",
                "service_sheet": "middle_mile",
                "service_category": "logistics",
                "event_date": date(2026, 12, 10),
                "order_id": 65702920131,
                "offer_id": "BJ575",
                "cost_after_netting": 0.0,
                "netted_bonuses": 364.00,
                "promo_bonuses": 0.0,
                "cost_before_netting": 364.00,
                "record_type": "Начисление",
            },
            {
                "account_id": "acc1",
                "service_row_id": "ns-unred-2",
                "service_sheet": "returns_storage",
                "service_category": "reverse_logistics",
                "event_date": date(2026, 12, 11),
                "order_id": 65702920131,
                "offer_id": "BJ575",
                "cost_after_netting": 4720.96,
                "netted_bonuses": 0.0,
                "promo_bonuses": 0.0,
                "cost_before_netting": 4720.96,
                "record_type": "Начисление",
            },
            {
                "account_id": "acc1",
                "service_row_id": "ns-canc",
                "service_sheet": "payment_acceptance",
                "service_category": "acquiring",
                "event_date": date(2026, 12, 11),
                "order_id": 200,
                "offer_id": "",
                "cost_after_netting": 0.84,
                "netted_bonuses": 0.0,
                "promo_bonuses": 0.0,
                "cost_before_netting": 0.84,
                "record_type": "Начисление",
            },
            {
                "account_id": "acc1",
                "service_row_id": "ns-open",
                "service_sheet": "payment_acceptance",
                "service_category": "acquiring",
                "event_date": date(2026, 12, 12),
                "order_id": 300,
                "offer_id": "",
                "cost_after_netting": 1.20,
                "netted_bonuses": 0.0,
                "promo_bonuses": 0.0,
                "cost_before_netting": 1.20,
                "record_type": "Начисление",
            },
            {
                "account_id": "acc1",
                "service_row_id": "ads-no-ord",
                "service_sheet": "boost_impressions",
                "service_category": "marketing",
                "event_date": date(2026, 12, 12),
                "order_id": None,
                "offer_id": "",
                "cost_after_netting": 11.50,
                "netted_bonuses": 1021.34,
                "promo_bonuses": 0.0,
                "cost_before_netting": 1032.84,
                "record_type": "Начисление",
            },
        ],
    )
    res = ArticleEconomicsService(ch, "org-1").build(
        date(2026, 11, 1), date(2026, 12, 18), account_id="acc1", marketplace="ym"
    )
    ns = res["ym_non_sale_breakdown"]["acc1"]
    assert ns["unredeemed"] == pytest.approx(5213.96, abs=0.01)
    assert ns["cancelled"] == pytest.approx(0.84, abs=0.01)
    assert ns["open"] == pytest.approx(1.20, abs=0.01)
    assert ns["unredeemed"] + ns["cancelled"] + ns["open"] == pytest.approx(5216.00, abs=0.01)
    assert ns["ads_no_order"] == pytest.approx(1032.84, abs=0.01)
    unalloc = next(r for r in res["items"] if r["sku"] == "unallocated")
    assert unalloc["marketing"] == pytest.approx(1032.84, abs=0.01)


def test_tz2_partial_return_synthetic_month2_and_lifecycle() -> None:
    """TZ 2.0 test #7: 2 x 1,000 (COGS 400 each), 1 returned next month."""
    ch = _MockTz2Ch(
        accounts=[("ym", "acc1")],
        catalogue=[
            {
                "marketplace": "ym",
                "account_id": "acc1",
                "product_id": "p-ret",
                "offer_id": "PART-RET",
                "title": "Partial Return Item",
                "image_url": None,
            }
        ],
        cost_history=[("PART-RET", date(2026, 10, 1), 400.0, 0)],
        ym_sales=[
            {
                "day": date(2026, 11, 15),
                "account_id": "acc1",
                "order_id": "ORD-PART-1",
                "offer_id": "PART-RET",
                "product_id": "p-ret",
                "is_return": 0,
                "qty": 2,
                "price_gross": 1000.0,
                "eff_buyer_price": 1000.0,
            },
            {
                "day": date(2026, 12, 5),
                "account_id": "acc1",
                "order_id": "ORD-PART-1",
                "offer_id": "PART-RET",
                "product_id": "p-ret",
                "is_return": 1,
                "qty": -1,
                "price_gross": 1000.0,
                "eff_buyer_price": 1000.0,
            },
        ],
    )
    svc = ArticleEconomicsService(ch, "org-1")

    # Month 2 (December): -1,000 revenue, -400 COGS
    dec = svc.build(date(2026, 12, 1), date(2026, 12, 31), account_id="acc1", marketplace="ym")
    dec_item = next(r for r in dec["items"] if r["offer_id"] == "PART-RET")
    assert dec_item["qty"] == -1
    assert dec_item["revenue"] == pytest.approx(-1000.0, abs=0.01)
    assert dec_item["cogs"] == pytest.approx(-400.0, abs=0.01)

    # Full lifecycle (Nov + Dec): +1,000 revenue, +400 COGS
    life = svc.build(date(2026, 11, 1), date(2026, 12, 31), account_id="acc1", marketplace="ym")
    life_item = next(r for r in life["items"] if r["offer_id"] == "PART-RET")
    assert life_item["qty"] == 1
    assert life_item["revenue"] == pytest.approx(1000.0, abs=0.01)
    assert life_item["cogs"] == pytest.approx(400.0, abs=0.01)


def test_tz2_synthetic_clarification1_tre749_and_operations_without_sku() -> None:
    """CI-safe equivalent of Clarification 1 tests 9-11."""
    ch = _MockTz2Ch(
        accounts=[("ym", "acc1")],
        catalogue=[
            {
                "marketplace": "ym",
                "account_id": "acc1",
                "product_id": "5931590428",
                "offer_id": "TRE748",
                "title": "TRE748",
                "image_url": None,
            },
            {
                "marketplace": "ym",
                "account_id": "acc1",
                "product_id": "5931590429",
                "offer_id": "TRE749",
                "title": "TRE749",
                "image_url": None,
            },
        ],
        costs={"TRE748": 518.70, "TRE749": 518.70},
        ym_orders=[
            {"account_id": "acc1", "order_id": 64847489664, "status": "DELIVERED", "substatus": ""}
        ],
        ym_sales=[
            {
                "day": date(2026, 11, 27),
                "account_id": "acc1",
                "order_id": "64847489664",
                "offer_id": "TRE748",
                "product_id": "5931590428",
                "is_return": 0,
                "qty": 1,
                "price_gross": 1676.00,
                "eff_buyer_price": 1676.00,
            },
            {
                "day": date(2026, 11, 27),
                "account_id": "acc1",
                "order_id": "64847489664",
                "offer_id": "TRE749",
                "product_id": "5931590429",
                "is_return": 0,
                "qty": 1,
                "price_gross": 1676.00,
                "eff_buyer_price": 1676.00,
            },
        ],
        ym_services=[
            {
                "account_id": "acc1",
                "service_row_id": f"{off}-{i}",
                "service_sheet": sheet,
                "service_category": cat,
                "event_date": ev_d,
                "order_id": 64847489664,
                "offer_id": off,
                "cost_after_netting": amt,
                "netted_bonuses": 0.0,
                "promo_bonuses": 0.0,
                "cost_before_netting": amt,
                "record_type": "Начисление",
            }
            for off in ("TRE748", "TRE749")
            for i, (sheet, cat, ev_d, amt) in enumerate(
                [
                    ("boost_sales", "marketing", date(2026, 11, 27), 1.00),
                    ("delivery_customer", "logistics", date(2026, 11, 27), 83.80),
                    ("middle_mile", "logistics", date(2026, 11, 27), 100.00),
                    ("payment_acceptance", "acquiring", date(2026, 11, 20), 0.12),
                    ("payment_transfer", "acquiring", date(2026, 11, 27), 26.82),
                    ("placement", "commission", date(2026, 11, 27), 754.20),
                ]
            )
        ],
    )
    svc = ArticleEconomicsService(ch, "org-1")
    res = svc.build(date(2026, 11, 1), date(2026, 12, 18), account_id="acc1", marketplace="ym")
    by_offer = {r["offer_id"]: r for r in res["items"] if r["sku"] != "unallocated"}
    assert by_offer["TRE749"]["direct_accruals_f"] == pytest.approx(711.06, abs=0.01)
    assert by_offer["TRE749"]["ad_transferred"] == pytest.approx(-1.00, abs=0.01)
    assert by_offer["TRE749"]["cogs"] == pytest.approx(518.70, abs=0.01)
    assert by_offer["TRE749"]["profit"] == pytest.approx(191.36, abs=0.01)
    assert sum(r["qty"] for r in by_offer.values()) == 2
    assert sum(r["revenue"] for r in by_offer.values()) == pytest.approx(3352.00, abs=0.01)
    assert sum(r["cogs"] for r in by_offer.values()) == pytest.approx(1037.40, abs=0.01)
    assert sum(r["profit"] for r in by_offer.values()) == pytest.approx(382.72, abs=0.01)

    ops_tre749 = svc.operations(
        date(2026, 11, 1), date(2026, 12, 18), account_id="acc1", marketplace="ym", sku="5931590429"
    )["operations"]
    assert len(ops_tre749) == 8
    cogs_op = next(op for op in ops_tre749 if op["event_pk"] == "cogs:5931590429")
    assert cogs_op["binding_basis"] == "Только SKU"

    ops_all = svc.operations(
        date(2026, 11, 1), date(2026, 12, 18), account_id="acc1", marketplace="ym"
    )["operations"]
    assert len(ops_all) == 16
    assert sum(op["amount"] for op in ops_all) == pytest.approx(382.72, abs=0.01)


def test_tz2_three_marketplace_and_mixed_operations_schema_parity() -> None:
    """WB, Ozon, YM, and mixed mode share identical operations() schema & recognition_mode."""

    class _MultiMpCh:
        def __init__(self, accounts: list[tuple[str, str]]) -> None:
            self.accounts = accounts

        def query(self, sql: str, parameters: dict[str, Any] | None = None, **_kw: Any) -> _Result:
            mp_f = (parameters or {}).get("mp") or ""
            if "FROM dim_account" in sql:
                return _Result([(m, a) for m, a in self.accounts if not mp_f or m == mp_f])
            if "FROM dim_product FINAL" in sql:
                return _Result(
                    [
                        ("wb", "wb-1", "1001", "WB-1", "WB", ""),
                        ("ozon", "oz-1", "2001", "OZ-1", "OZ", ""),
                        ("ym", "ym-1", "3001", "YM-1", "YM", ""),
                    ],
                    ["marketplace", "account_id", "product_id", "offer_id", "title", "image_url"],
                )
            if "FROM dim_offer_cost FINAL" in sql:
                return _Result([("WB-1", 100.0, 0), ("OZ-1", 100.0, 0), ("YM-1", 100.0, 0)])
            if "FROM raw_wb_sales_report FINAL" in sql:
                return _Result(
                    [
                        (
                            date(2026, 12, 2),
                            "wb-1",
                            json.dumps(
                                {
                                    "nm_id": "1001",
                                    "sa_name": "WB-1",
                                    "srid": "wb-srid-1",
                                    "rrd_id": 11,
                                    "doc_type_name": "Продажа",
                                    "supplier_oper_name": "Продажа",
                                    "quantity": 1,
                                    "retail_price_withdisc_rub": "500",
                                    "retail_amount": "500",
                                    "ppvz_for_pay": "450",
                                }
                            ),
                        )
                    ],
                    ["day", "account_id", "payload"],
                )
            if "WITH ym_os_rows AS" in sql:
                return _Result(
                    [
                        (
                            date(2026, 12, 2),
                            "ym-1",
                            "ym-ord-1",
                            "3001",
                            "YM-1",
                            1,
                            500.0,
                            500.0,
                            0,
                            1,
                            1.0,
                            ["[]"],
                        )
                    ],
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
            if "FROM mrt_ads_daily FINAL" in sql:
                if "marketplace = 'wb'" in sql:
                    return _Result([("wb-1", 50.0)], ["account_id", "total_cost"])
                if "marketplace = 'ym'" in sql:
                    return _Result([("ym-1", 50.0)], ["account_id", "total_cost"])
            if "FROM mrt_finance_daily FINAL" in sql:
                if "marketplace = 'wb'" in sql:
                    return _Result(
                        [("wb-1", 450.0, 1, date(2026, 12, 2))],
                        ["account_id", "total_net_accrued", "fin_days", "last_day"],
                    )
                if "marketplace = 'ozon'" in sql:
                    return _Result(
                        [("oz-1", 450.0, 1, date(2026, 12, 2))],
                        ["account_id", "total_net_accrued", "fin_days", "last_day"],
                    )
                if "marketplace = 'ym'" in sql:
                    return _Result(
                        [("ym-1", 0.0, 1, date(2026, 12, 2))],
                        ["account_id", "total_net_accrued", "fin_days", "last_day"],
                    )
            return _Result([])

        def query_row_block_stream(self, sql: str, **_kw: Any) -> _Stream:
            if "FROM raw_ozon_finance_ops" not in sql:
                return _Stream([])
            return _Stream(
                [
                    [
                        (
                            "oz-1",
                            json.dumps(
                                {
                                    "date": "2026-12-02",
                                    "accrual_id": "oz-acc-1",
                                    "unit_number": "oz-post-1",
                                    "total_amount": {"amount": "450.00"},
                                    "posting": {
                                        "products": [
                                            {
                                                "sku": 2001,
                                                "offer_id": "OZ-1",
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
                    ]
                ]
            )

    required_keys = {"order_id", "event_pk", "binding_basis", "participates_in_profit"}
    all_accounts = [("wb", "wb-1"), ("ozon", "oz-1"), ("ym", "ym-1")]
    for mp in ("wb", "ozon", "ym", None):
        ch = _MultiMpCh(all_accounts)
        resp = ArticleEconomicsService(ch, "org-1").operations(
            date(2026, 12, 2),
            date(2026, 12, 2),
            marketplace=mp,
            recognition_mode="operations",
        )
        assert resp["recognition_mode"] == "operations"
        ops = resp["operations"]
        assert ops, f"Expected operations for marketplace={mp}"
        for op in ops:
            assert required_keys.issubset(op.keys()), f"Missing keys for {mp}: {op.keys()}"
            assert isinstance(op["participates_in_profit"], bool)
            assert op["binding_basis"] in {
                "Заказ и SKU",
                "Только SKU",
                "Без привязки",
                "Заказ (без SKU)",
                "Заказ вне продаж",
            }
        # Unallocated entries never break schema parity
        unalloc_ops = [op for op in ops if op["sku"] == "unallocated"]
        if mp in ("wb", "ym", None):
            assert unalloc_ops, f"Expected unallocated ops for marketplace={mp}"
            assert all(op["binding_basis"] == "Без привязки" for op in unalloc_ops)


def test_non_sale_expense_offer_and_unique_order_fallback() -> None:
    orders = [
        {"account_id": "acc1", "order_id": oid, "offer_id": offer, "status": "CANCELLED"}
        for oid, offer in [(1, "X"), (2, "X"), (2, "Y")]
    ]
    services = [
        {
            "account_id": "acc1",
            "order_id": oid,
            "offer_id": offer,
            "event_date": date(2026, 12, 12),
            "service_row_id": str(i),
            "service_sheet": "returns_storage",
            "service_category": "reverse_logistics",
            "cost_after_netting": cost,
        }
        for i, (oid, offer, cost) in enumerate([(1, "", 25), (2, "Y", 50), (2, "", 10)])
    ]
    ch = _MockTz2Ch(accounts=[("ym", "acc1")], catalogue=[], ym_orders=orders, ym_services=services)
    result = ArticleEconomicsService(ch, "org-1").build(
        date(2026, 12, 1), date(2026, 12, 18), "acc1", "ym"
    )
    costs = {row["sku"]: row["reverse_logistics"] for row in result["items"]}
    assert costs == {"X": 25, "Y": 50, "unallocated": 10}
    assert result["total"]["revenue"] == 0


def test_boost_shares_preserve_cents_and_reversals() -> None:
    from backend.app.services.article_economics_service import _boost_shares

    weights = {"B": Decimal(1), "A": Decimal(1), "C": Decimal(1)}
    for amount in (Decimal("0.01"), Decimal("-37.94"), Decimal("300")):
        parts = _boost_shares(amount, weights)
        assert sum(parts.values()) == amount
        assert all(x * amount >= 0 for x in parts.values())
        assert parts == _boost_shares(amount, dict(reversed(list(weights.items()))))
    assert _boost_shares(Decimal("51.5"), {}) == {}
