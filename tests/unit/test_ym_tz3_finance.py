"""TZ 3.0 Finance tests: YM netting/bonus/agent report parsers, FinanceSummaryService & parity."""

from __future__ import annotations

import csv
import os
import pathlib
from datetime import date, datetime
from typing import Any

import httpx
import pytest

from backend.app.services.finance_ym_service import FinanceSummaryService
from collectors.ym import client as ym_client
from collectors.ym.parsers import (
    _read_xlsx_raw_sheets,
    parse_united_netting_with_stats,
    parse_ym_agent_report_xlsx,
)

_REPO_TZ_DIR = pathlib.Path(__file__).resolve().parents[2] / "191226" / "BormoStats_FBS_TZ_2_3_rev1"
_ENV_TZ_DIR = os.getenv("YM_TZ23_DIR", "").strip()
TZ_DIR = pathlib.Path(_ENV_TZ_DIR) if _ENV_TZ_DIR else _REPO_TZ_DIR
SOURCES_DIR = TZ_DIR / "sources"
FIN_DIR = TZ_DIR / "02_Finance"


def _parse_ru_float(raw: Any) -> float:
    return float(str(raw or "0").replace("\xa0", "").replace(" ", "").replace(",", "."))


def _sheet_to_dicts(
    raw_rows: list[dict[str, str]], anchor: str = "ID бизнес-аккаунта"
) -> list[dict[str, str]]:
    h_idx = next(
        i for i, r in enumerate(raw_rows) if any(anchor == str(v).strip() for v in r.values())
    )
    headers = dict(raw_rows[h_idx])
    return [
        {headers[k]: v for k, v in r.items() if k in headers and str(headers[k]).strip()}
        for r in raw_rows[h_idx + 1 :]
    ]


class _Result:
    def __init__(self, rows: list[Any], cols: list[str] | None = None) -> None:
        self.result_rows: list[Any] = []
        if cols:
            self.column_names = list(cols)
            self.result_rows = rows
        elif rows and isinstance(rows[0], dict):
            self.column_names = list(rows[0].keys())
            self.result_rows = [[r.get(c) for c in self.column_names] for r in rows]
        else:
            self.column_names = []
            self.result_rows = rows
        self._cols = self.column_names

    def named_results(self) -> list[dict[str, Any]]:
        if self._cols:
            return [dict(zip(self._cols, r, strict=False)) for r in self.result_rows]
        return [dict(r) if isinstance(r, dict) else r for r in self.result_rows]


class _FinanceMockCh:
    """In-memory ClickHouse mock for FinanceSummaryService tests."""

    def __init__(
        self,
        *,
        accounts: list[tuple[str, str]],
        tables: dict[str, list[str]] | None = None,
        mart_rows: list[dict[str, Any]] | None = None,
        ym_bank_orders: list[dict[str, Any]] | None = None,
        ym_finance_rows: list[dict[str, Any]] | None = None,
        ym_bonus_rows: list[dict[str, Any]] | None = None,
        ym_service_rows: list[dict[str, Any]] | None = None,
        ym_agent_reports: list[dict[str, Any]] | None = None,
        ozon_balances: list[dict[str, Any]] | None = None,
        task_runs: list[dict[str, Any]] | None = None,
    ) -> None:
        self.accounts = accounts
        self.tables = tables or {
            "raw_ym_bank_orders": [
                "account_id",
                "bank_order_id",
                "bank_order_date",
                "bank_order_amount",
                "currency",
            ],
            "raw_ym_finance": [
                "account_id",
                "transaction_id",
                "event_date",
                "order_id",
                "offer_id",
                "transaction_type",
                "service_type",
                "transaction_source",
                "payment_status",
                "service_name",
                "amount",
                "payout",
                "bank_order_id",
                "bank_order_date",
                "bank_order_amount",
                "currency",
            ],
            "raw_ym_netting_bonuses": [
                "account_id",
                "transaction_id",
                "event_date",
                "order_id",
                "offer_id",
                "transaction_type",
                "transaction_source",
                "payment_status",
                "bonus_status",
                "bonus_account_year_month",
                "service_name",
                "amount",
            ],
            "raw_ym_marketplace_services": [
                "account_id",
                "event_date",
                "order_id",
                "offer_id",
                "service_sheet",
                "service_category",
                "netted_bonuses",
                "promo_bonuses",
                "loyalty_discount",
            ],
            "raw_ym_agent_reports": [
                "organization_id",
                "account_id",
                "business_id",
                "contract_number",
                "period_month",
                "received_rub",
                "returned_rub",
                "services_rub",
                "penalties_rub",
                "compensations_rub",
                "premia_rub",
                "payable_rub",
                "transferred_rub",
            ],
            "raw_ozon_finance_balance": [
                "account_id",
                "day",
                "opening_balance",
                "closing_balance",
                "payouts",
            ],
            "sys_task_runs": ["task_name", "status", "finished_at", "started_at"],
        }
        self.mart_rows = mart_rows or []
        self.ym_bank_orders = ym_bank_orders or []
        self.ym_finance_rows = ym_finance_rows or []
        self.ym_bonus_rows = ym_bonus_rows or []
        self.ym_service_rows = ym_service_rows or []
        self.ym_agent_reports = ym_agent_reports or []
        self.ozon_balances = ozon_balances or []
        self.task_runs = task_runs or []

    def query(self, sql: str, parameters: dict[str, Any] | None = None, **_kw: Any) -> _Result:
        s = " ".join(sql.split())
        if "FROM system.columns" in s:
            tbl = (parameters or {}).get("tbl") or ""
            return _Result([(c,) for c in self.tables.get(tbl, [])])
        if "FROM dim_account" in s:
            mp = (parameters or {}).get("mp") or ""
            return _Result([(m, a) for m, a in self.accounts if not mp or m == mp])
        if "FROM mrt_finance_daily FINAL" in s:
            return _Result(self.mart_rows)
        if "FROM sys_task_runs" in s:
            return _Result(self.task_runs)
        if "FROM sys_watermarks" in s:
            return _Result([])
        if "FROM raw_ym_bank_orders FINAL" in s:
            return _Result(self.ym_bank_orders)
        if "FROM raw_ym_finance FINAL" in s:
            d1 = (parameters or {}).get("date_from") or (parameters or {}).get("m_start")
            d2 = (parameters or {}).get("date_to") or (parameters or {}).get("m_end")
            if isinstance(d1, date) and isinstance(d2, date):
                rows = [
                    r
                    for r in self.ym_finance_rows
                    if (
                        (d1 <= r["event_date"] <= d2)
                        or (
                            isinstance(r.get("bank_order_date"), date)
                            and d1 <= r["bank_order_date"] <= d2
                        )
                    )
                ]
                return _Result(rows)
            return _Result(self.ym_finance_rows)
        if "FROM raw_ym_netting_bonuses FINAL" in s:
            return _Result(self.ym_bonus_rows)
        if "FROM raw_ym_marketplace_services FINAL" in s:
            return _Result(self.ym_service_rows)
        if "FROM raw_ym_agent_reports FINAL" in s:
            rows = [
                {
                    **r,
                    "raw_amount": r.get("raw_amount", r.get("payable_rub")),
                }
                for r in self.ym_agent_reports
            ]
            return _Result(rows)
        if "FROM raw_ozon_finance_balance FINAL" in s:
            return _Result(self.ozon_balances)
        if "SELECT count()" in s:
            return _Result([(0,)])
        return _Result([])


@pytest.mark.skipif(not TZ_DIR.is_dir(), reason="TZ 2.0/3.0 confidential directory not present")
def test_tz3_united_netting_december_725_rows_match_03_status_csv() -> None:
    sheets = _read_xlsx_raw_sheets(
        (SOURCES_DIR / "united_netting_01_12_2026-18_12_2026.xlsx").read_bytes()
    )
    records = _sheet_to_dicts(sheets["Отчёт о платежах"])
    money_rows, _bonus_rows, stats = parse_united_netting_with_stats(records, "r1", "217081369")

    assert stats["read_rows"] == 725
    assert stats["rejected"] == 0
    assert stats["filtered_out"] == 0
    assert stats["accepted_money"] == 489
    assert stats["accepted_bonus"] == 226
    assert stats["cancelled_money"] == 10
    assert (
        stats["accepted_money"]
        + stats["accepted_bonus"]
        + stats["cancelled_money"]
        + stats["filtered_out"]
        + stats["rejected"]
        == 725
    )
    # Empty transactionId in XLSX must NOT drop any rows; synthetic deterministic IDs assigned
    assert all(r["transaction_id"] for r in money_rows)

    with (FIN_DIR / "03_status.csv").open(encoding="utf-8-sig") as f:
        status_ref = list(csv.DictReader(f, delimiter=";"))
    ref_by_status = {
        r["Статус ЯМ"]: (int(r["Строк"]), round(_parse_ru_float(r["Сумма со знаком"]), 2))
        for r in status_ref
    }

    money_by_status: dict[str, list[float]] = {}
    for r in money_rows:
        money_by_status.setdefault(r["payment_status"], []).append(r["amount"])

    for st in (
        "Будет переведён по графику выплат",
        "Будет удержан из платежей покупателей",
        "Переведён по графику выплат",
        "Удержан из платежей покупателей",
    ):
        cnt, total = ref_by_status[st]
        assert len(money_by_status[st]) == cnt
        assert round(sum(money_by_status[st]), 2) == total

    assert len(money_by_status["Будет переведён по графику выплат"]) == 57
    assert round(sum(money_by_status["Будет переведён по графику выплат"]), 2) == 120313.81
    assert len(money_by_status["Будет удержан из платежей покупателей"]) == 357
    assert round(sum(money_by_status["Будет удержан из платежей покупателей"]), 2) == -23250.06

    # Bank order №137666 appears on 75 Nov rows -> total payout is 13,118.47 ONCE (not 983,885.25)
    bo_rows = [r for r in money_rows if str(r.get("bank_order_id") or "") == "137666"]
    assert len(bo_rows) == 75
    unique_bo = {
        (str(r["bank_order_id"]), round(float(r["bank_order_amount"]), 2)) for r in bo_rows
    }
    assert unique_bo == {("137666", 13118.47)}
    assert round(sum(float(r["bank_order_amount"]) for r in bo_rows), 2) == 983885.25
    assert round(sum(r["amount"] for r in bo_rows), 2) == 13118.47


@pytest.mark.skipif(not TZ_DIR.is_dir(), reason="TZ 2.0/3.0 confidential directory not present")
def test_tz3_payout_order_14_12_skips_footer_and_matches_13118_47() -> None:
    sheets = _read_xlsx_raw_sheets(
        (SOURCES_DIR / "united_netting_217007687_14-12-2026.xlsx").read_bytes()
    )
    records = _sheet_to_dicts(sheets["Отчёт о платежном поручении"])
    money_rows, bonus_rows, stats = parse_united_netting_with_stats(records, "r1", "217081369")

    assert len(money_rows) == 75
    assert len(bonus_rows) == 0
    assert stats["filtered_out"] == 4
    assert stats["rejected"] == 0
    assert round(sum(r["amount"] for r in money_rows), 2) == 13118.47


@pytest.mark.skipif(not TZ_DIR.is_dir(), reason="TZ 2.0/3.0 confidential directory not present")
def test_tz3_bonus_report_214_rows_and_period_month() -> None:
    sheets = _read_xlsx_raw_sheets(
        (SOURCES_DIR / "united-netting-28fac777-b958-4e24-8b7f-bbb1143c684b.xlsx").read_bytes()
    )
    records = _sheet_to_dicts(sheets["Отчёт по баллам"])
    money_rows, bonus_rows, stats = parse_united_netting_with_stats(records, "r1", "217081369")

    assert len(money_rows) == 0
    assert len(bonus_rows) == 214
    assert stats["accepted_bonus"] == 214
    assert stats["rejected"] == 0
    assert all(str(r.get("bonus_account_year_month") or "").strip() for r in bonus_rows)


@pytest.mark.skipif(not TZ_DIR.is_dir(), reason="TZ 2.0/3.0 confidential directory not present")
def test_tz3_agent_report_november_closure_90114_99() -> None:
    content = (
        SOURCES_DIR / "period_closure_income_by_contract_217007687_18-12-2026.xlsx"
    ).read_bytes()
    rep = parse_ym_agent_report_xlsx(content, organization_id="org-1", account_id="217081369")

    assert rep["business_id"] == "217007687"
    assert rep["period_month"] == "2026-11"
    assert rep["received_rub"] == pytest.approx(140213.00, abs=0.01)
    assert rep["returned_rub"] == pytest.approx(30556.00, abs=0.01)
    assert rep["services_rub"] == pytest.approx(25590.56, abs=0.01)
    assert rep["premia_rub"] == pytest.approx(6048.55, abs=0.01)
    assert rep["payable_rub"] == pytest.approx(90114.99, abs=0.01)
    assert rep["transferred_rub"] == pytest.approx(0.00, abs=0.01)
    assert (
        round(
            rep["received_rub"] - rep["returned_rub"] - rep["services_rub"] + rep["premia_rub"], 2
        )
        == 90114.99
    )


def test_tz3_finance_summary_single_day_payout_dedup_bonuses_and_agent_incomplete() -> None:
    """Single-day 2026-12-14 dedups bank order №137666 to 13,118.47; bonus diff & agent status."""
    raw_fin_rows = [
        {
            "account_id": "217081369",
            "transaction_id": f"tx-p-{i}",
            "event_date": date(2026, 11, 20),
            "order_id": 1000 + i,
            "offer_id": "SKU1",
            "transaction_type": "Начисление",
            "service_type": "Платёж покупателя",
            "transaction_source": "Платёж покупателя",
            "payment_status": "Переведён по графику выплат",
            "service_name": "Товар",
            "amount": 1906.44 if i == 0 else 1906.445,
            "payout": 13118.47,
            "bank_order_id": "137666",
            "bank_order_date": date(2026, 12, 14),
            "bank_order_amount": 13118.47,
            "currency": "RUB",
        }
        for i in range(9)
    ] + [
        {
            "account_id": "217081369",
            "transaction_id": f"tx-d-{i}",
            "event_date": date(2026, 11, 20),
            "order_id": 2000 + i,
            "offer_id": "SKU1",
            "transaction_type": "Удержание",
            "service_type": "Размещение",
            "transaction_source": "Оплата услуг Маркета",
            "payment_status": "Удержан из платежей покупателей",
            "service_name": "Услуга",
            "amount": -61.205,
            "payout": 0.0,
            "bank_order_id": "137666",
            "bank_order_date": date(2026, 12, 14),
            "bank_order_amount": 13118.47,
            "currency": "RUB",
        }
        for i in range(66)
    ]
    ch = _FinanceMockCh(
        accounts=[("ym", "217081369")],
        mart_rows=[
            {
                "marketplace": "ym",
                "account_id": "217081369",
                "day": date(2026, 12, 14),
                "net_accrued": 0.0,
                "payouts": 0.0,
            }
        ],
        ym_finance_rows=raw_fin_rows,
        ym_bonus_rows=[
            {
                "account_id": "217081369",
                "transaction_id": "b-1",
                "event_date": date(2026, 12, 14),
                "order_id": 1001,
                "offer_id": "SKU1",
                "transaction_type": "Списание",
                "transaction_source": "Скидка за участие в совместных акциях",
                "payment_status": "Справочно: списан с баланса",
                "bonus_status": "confirmed_netting",
                "bonus_account_year_month": "2026-12",
                "service_name": "Размещение",
                "amount": -100574.67,
            }
        ],
        ym_service_rows=[
            {
                "account_id": "217081369",
                "event_date": date(2026, 12, 14),
                "order_id": 1001,
                "offer_id": "SKU1",
                "service_sheet": "placement",
                "service_category": "commission",
                "netted_bonuses": 101613.94,
                "promo_bonuses": 0.0,
                "loyalty_discount": 0.0,
            }
        ],
        ym_agent_reports=[
            {
                "organization_id": "org-1",
                "account_id": "217081369",
                "business_id": "217007687",
                "contract_number": "72370204/26",
                "period_month": "2026-12",
                "payable_rub": 90114.99,
            }
        ],
    )
    res = FinanceSummaryService(ch).summary(
        "org-1", date(2026, 12, 14), date(2026, 12, 14), marketplace="ym"
    )
    # Single-day payout deduplicated to 13,118.47 ONCE (never 75 * 13,118.47 = 983,885.25)
    assert res["payouts_rub"] == pytest.approx(13118.47, abs=0.01)
    assert res["payouts_kopecks"] == 1311847
    assert len(res["payouts"]) == 1
    assert res["payouts"][0]["bank_order_id"] == "137666"

    # Bonus summary & netting_vs_services_diff (101,613.94 - 100,574.67 = 1,039.27)
    assert res["bonuses"]["available"] is True
    diff = res["bonuses"]["netting_vs_services_diff"]
    assert diff["service_discounts_rub"] == pytest.approx(101613.94, abs=0.01)
    assert diff["bonus_netting_rub"] == pytest.approx(100574.67, abs=0.01)
    assert diff["diff_rub"] == pytest.approx(1039.27, abs=0.01)
    assert len(diff["by_date"]) == 1

    # Incomplete ledger marks agent reconciliation as "Детализация неполная"
    assert res["agent_reconciliation"]["status"] == "Детализация неполная"
    assert res["agent_reconciliation"]["months"][0]["period_month"] == "2026-12"


def test_tz3_zero_row_with_sales_guard_and_shows_boost_isolation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Zero-row netting with sales returns partial + skips watermark; shows-boost never wipes."""
    import contextlib
    import sys

    workers_dir = str(pathlib.Path(__file__).resolve().parents[2] / "workers")
    if workers_dir not in sys.path:
        sys.path.insert(0, workers_dir)
    from app.tasks import ym_collect

    saved_watermarks: list[Any] = []
    logged_runs: list[tuple[str, str]] = []

    class _GuardCh:
        def query(self, sql: str, parameters: dict[str, Any] | None = None) -> _Result:
            if "FROM raw_ym_orders" in sql or "FROM stg_sales" in sql:
                return _Result([(5,)])
            return _Result([])

    class _EmptyNettingClient:
        def campaigns(self) -> list[dict[str, Any]]:
            return [{"id": 217081369, "business": {"id": 217007687}}]

        def generate_and_fetch_report(
            self, kind: str, _body: dict[str, Any], **_kw: Any
        ) -> list[Any]:
            if kind == "shows-boost":
                raise RuntimeError("shows-boost temporary outage")
            return []

        def close(self) -> None:
            return None

    @contextlib.contextmanager
    def noop_lock(*_a: Any, **_kw: Any) -> Any:
        yield type("Lock", (), {"ensure_held": staticmethod(lambda: None)})()

    monkeypatch.setattr(ym_collect, "_client", lambda: _EmptyNettingClient())
    monkeypatch.setattr(ym_collect, "get_ch_client", lambda: _GuardCh())
    monkeypatch.setattr(ym_collect, "get_redis_client", lambda: object())
    monkeypatch.setattr(ym_collect, "lock_scope", noop_lock)
    monkeypatch.setattr(ym_collect, "insert_rows", lambda *_a: 0)
    monkeypatch.setattr(ym_collect, "set_watermark", lambda *a: saved_watermarks.append(a))
    monkeypatch.setattr(
        ym_collect,
        "log_task_run",
        lambda _ch, _tn, _rid, _st, status, _rows, msg, **_kw: logged_runs.append((status, msg)),
    )
    monkeypatch.setattr(ym_collect, "new_run_context", lambda: ("run-1", datetime(2026, 12, 18)))
    monkeypatch.setattr(ym_collect, "ensure_ym_account_registered", lambda *_a: None)
    monkeypatch.setattr(ym_collect, "_with_product_ids", lambda _c, rows, **_k: rows)
    monkeypatch.setattr(ym_collect, "REPORT_WINDOW_PAUSE_SECONDS", 0.0)
    monkeypatch.setattr(ym_collect, "YM_BUSINESS_ID", "217007687")
    monkeypatch.setattr(ym_collect, "YM_CAMPAIGN_ID", "217081369")
    monkeypatch.setattr(ym_collect, "YM_ACCOUNT_ID", "217081369")
    monkeypatch.setattr(
        ym_collect,
        "get_watermark",
        lambda *_a, **_kw: datetime(2026, 12, 10),
    )

    out = ym_collect._collect_business_report(
        "ym_finance_recent",
        "united-netting",
        3,
        "raw_ym_finance",
        ym_collect.FINANCE_COLUMNS,
        ym_collect.parse_united_netting,
        account_id="217081369",
    )
    assert out["status"] == "partial"
    assert out["reason"] == "empty_netting_with_sales"
    assert saved_watermarks == []
    assert any(st == "partial" for st, _ in logged_runs)

    # shows-boost failure does not raise into finance payments table or wipe existing data
    from common.marketplace_credentials import legacy_connections

    fin_written: list[str] = []
    monkeypatch.setattr(
        ym_collect.credentials,
        "snapshot",
        lambda: legacy_connections(
            {
                **os.environ,
                "YM_BUSINESS_ID": "217007687",
                "YM_CAMPAIGN_ID": "217081369",
                "YM_ACCOUNT_ID": "217081369",
            }
        ),
    )
    monkeypatch.setattr(
        ym_collect, "ym_marketplace_services_collect", lambda **_k: {"status": "success"}
    )
    monkeypatch.setattr(ym_collect, "_sync_bonuses_for_window", lambda *_a, **_k: [])
    monkeypatch.setattr(
        ym_collect,
        "_collect_business_report",
        lambda *a, **k: fin_written.append(a[3]) or {"status": "success", "rows": 10},
    )
    monkeypatch.setattr(ym_collect, "get_redis_client", lambda: object())
    res_fin = ym_collect.ym_finance_recent(account_id="217081369")
    assert res_fin["status"] == "success"
    assert fin_written == ["raw_ym_finance"]


def test_tz3_http_403_finance_and_accounting_permission_message() -> None:
    """HTTP 403 on reports/united-netting raises YmAuthError mentioning finance-and-accounting."""
    req = httpx.Request(
        "POST", "https://api.partner.market.yandex.ru/v2/reports/united-netting/generate"
    )
    resp = httpx.Response(403, request=req, json={"errors": [{"message": "Forbidden"}]})
    http_err = httpx.HTTPStatusError("403 Forbidden", request=req, response=resp)

    class _FakeHttp:
        def post(self, *_a: Any, **_kw: Any) -> Any:
            raise http_err

        def close(self) -> None:
            return None

    client = ym_client.YmClient.__new__(ym_client.YmClient)
    client.api_key = "test-key"
    client.http = _FakeHttp()  # type: ignore[assignment]
    with pytest.raises(ym_client.YmAuthError, match="finance-and-accounting"):
        client._post("/v2/reports/united-netting/generate", {"businessId": 1})


def test_tz3_wb_ozon_ym_parity_for_finance_summary() -> None:
    """WB and Ozon return None for unknown fields, bonuses.available=False, agent 'Не применимо'."""
    for mp, acc in (("wb", "wb-1"), ("ozon", "oz-1")):
        ch = _FinanceMockCh(
            accounts=[(mp, acc)],
            mart_rows=[
                {
                    "marketplace": mp,
                    "account_id": acc,
                    "day": date(2026, 12, 14),
                    "net_accrued": 1234.56,
                    "payouts": None,
                }
            ],
        )
        res = FinanceSummaryService(ch).summary(
            "org-1", date(2026, 12, 14), date(2026, 12, 14), marketplace=mp
        )
        assert res["payouts_rub"] is None
        assert res["payouts_kopecks"] is None
        assert res["debt_delta_rub"] is None
        assert res["opening_balance_rub"] is None
        assert res["closing_balance_rub"] is None
        assert res["bonuses"]["available"] is False
        assert res["agent_reconciliation"]["status"] == "Не применимо"

    # YM reports bonuses.available=True and agent status other than "Не применимо"
    ch_ym = _FinanceMockCh(
        accounts=[("ym", "ym-1")],
        mart_rows=[
            {
                "marketplace": "ym",
                "account_id": "ym-1",
                "day": date(2026, 12, 14),
                "net_accrued": 500.0,
                "payouts": None,
            }
        ],
    )
    res_ym = FinanceSummaryService(ch_ym).summary(
        "org-1", date(2026, 12, 14), date(2026, 12, 14), marketplace="ym"
    )
    assert res_ym["bonuses"]["available"] is True
    assert res_ym["agent_reconciliation"]["status"] != "Не применимо"
