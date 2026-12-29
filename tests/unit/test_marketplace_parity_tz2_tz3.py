"""Comprehensive 3-marketplace parity tests (WB, Ozon, YM, and mixed mode) for TZ 2.0 & 3.0."""

from __future__ import annotations

import contextlib
import json
import sys
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest

from backend.app.services.article_economics_service import ArticleEconomicsService
from backend.app.services.finance_ym_service import FinanceSummaryService
from common.marketplace_credentials import legacy_connections

WORKERS_DIR = str(Path(__file__).resolve().parents[2] / "workers")
if WORKERS_DIR not in sys.path:
    sys.path.insert(0, WORKERS_DIR)


def _import_collectors():
    from app.tasks import ozon_collect, wb_collect, ym_collect

    return wb_collect, ozon_collect, ym_collect


@contextlib.contextmanager
def _noop_lock(*_a: Any, **_kw: Any) -> Any:
    yield type("Lock", (), {"ensure_held": staticmethod(lambda: None)})()


class _Result:
    def __init__(self, rows: list[Any] | None = None, cols: list[str] | None = None) -> None:
        raw = rows or []
        if cols:
            self.column_names = list(cols)
            self.result_rows = raw
        elif raw and isinstance(raw[0], dict):
            self.column_names = list(raw[0].keys())
            self.result_rows = [[r.get(c) for c in self.column_names] for r in raw]
        else:
            self.column_names = []
            self.result_rows = raw
        self._cols = self.column_names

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


# ---------------------------------------------------------------------------
# 1. Zero-row-with-sales guard & ingestion_stats (WB, Ozon, YM)
# ---------------------------------------------------------------------------


def test_wb_sales_report_empty_with_sales_guard_and_ingestion_stats(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    wb_collect, _, _ = _import_collectors()

    class _GuardCh:
        def query(self, sql: str, parameters: dict[str, Any] | None = None) -> _Result:
            if "FROM stg_sales" in sql or "FROM raw_wb_orders" in sql:
                return _Result([(3,)])
            return _Result([])

    class _WbClient:
        def __init__(self, lines: list[dict[str, Any]]) -> None:
            self._lines = lines

        def sales_report_lines(self, _d1: date, _d2: date) -> list[dict[str, Any]]:
            return list(self._lines)

        def close(self) -> None:
            return None

    watermarks: list[Any] = []
    logged: list[tuple[str, str, dict[str, Any]]] = []

    monkeypatch.setattr(wb_collect, "get_ch_client", lambda: _GuardCh())
    monkeypatch.setattr(wb_collect, "get_redis_client", lambda: object())
    monkeypatch.setattr(wb_collect, "ensure_marketplace_account_registered", lambda *_a: None)
    monkeypatch.setattr(wb_collect, "lock_scope", _noop_lock)
    monkeypatch.setattr(
        wb_collect, "new_run_context", lambda: ("wb-run-1", datetime(2026, 12, 10, tzinfo=UTC))
    )
    monkeypatch.setattr(wb_collect, "observe_empty_payload", lambda *_a: None)
    monkeypatch.setattr(wb_collect, "set_watermark", lambda *a: watermarks.append(a))
    monkeypatch.setattr(
        wb_collect,
        "log_task_run",
        lambda _ch, _tn, _rid, _st, status, _rows, msg, **kw: logged.append(
            (status, msg, dict(kw.get("meta") or {}))
        ),
    )

    # Case A: 0 rows returned while orders/sales exist -> partial, no watermark advance
    monkeypatch.setattr(wb_collect, "_wb_client", lambda _kind: _WbClient([]))
    monkeypatch.setattr(wb_collect, "insert_rows", lambda *_a: 0)
    monkeypatch.setattr(wb_collect, "parse_sales_report_lines", lambda *_a, **_k: [])

    res_empty = wb_collect._collect_sales_report("wb-1", date(2026, 12, 1), date(2026, 12, 3))
    assert res_empty["status"] == "partial"
    assert res_empty["reason"] == "empty_finance_with_sales"
    assert watermarks == []
    assert res_empty["ingestion_stats"] == {
        "read_rows": 0,
        "accepted_rows": 0,
        "filtered_out": 0,
        "rejected": 0,
    }
    assert logged[-1][0] == "partial"
    assert logged[-1][2]["reason"] == "empty_finance_with_sales"
    assert logged[-1][2]["ingestion_stats"] == res_empty["ingestion_stats"]

    # Case B: Normal non-empty run -> success, watermark advanced, ingestion_stats in meta
    raw_lines = [{"rrd_id": 101}, {"rrd_id": 102}, {"rrd_id": 103}]
    monkeypatch.setattr(wb_collect, "_wb_client", lambda _kind: _WbClient(raw_lines))
    monkeypatch.setattr(wb_collect, "parse_sales_report_lines", lambda lines, **_k: lines[:2])
    monkeypatch.setattr(wb_collect, "insert_rows", lambda _ch, _tbl, _cols, rows: len(rows))

    res_ok = wb_collect._collect_sales_report("wb-1", date(2026, 12, 1), date(2026, 12, 3))
    assert res_ok["status"] == "success"
    assert res_ok["rows"] == 2
    assert len(watermarks) == 1
    expected_stats = {
        "read_rows": 3,
        "accepted_rows": 2,
        "filtered_out": 0,
        "rejected": 1,
    }
    assert res_ok["ingestion_stats"] == expected_stats
    assert logged[-1][0] == "success"
    assert logged[-1][2]["ingestion_stats"] == expected_stats


def test_ozon_finance_empty_with_sales_guard_and_ingestion_stats(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, ozon_collect, _ = _import_collectors()

    # The collector test mocks insertion, so the real daily refresh is tested separately.
    from app.utils import ozon_accrual_refresh

    monkeypatch.setattr(ozon_accrual_refresh, "reconcile_accrual_day", lambda *_a, **_kw: True)

    class _GuardCh:
        def query(self, sql: str, parameters: dict[str, Any] | None = None) -> _Result:
            if "FROM stg_sales" in sql or "FROM raw_ozon_postings" in sql:
                return _Result([(4,)])
            return _Result([])

    class _OzonClient:
        def __init__(self, rows_by_day: list[dict[str, Any]]) -> None:
            self._rows = rows_by_day

        def finance_accrual_types(self) -> dict[int, str]:
            return {1: "Sale"}

        def finance_accruals_for_day(self, _d: date) -> list[dict[str, Any]]:
            return list(self._rows)

    watermarks: list[Any] = []
    logged: list[tuple[str, str, dict[str, Any]]] = []

    monkeypatch.setattr(ozon_collect, "get_ch_client", lambda: _GuardCh())
    monkeypatch.setattr(ozon_collect, "get_redis_client", lambda: object())
    monkeypatch.setattr(ozon_collect, "ensure_marketplace_account_registered", lambda *_a: None)
    monkeypatch.setattr(ozon_collect, "lock_scope", _noop_lock)
    monkeypatch.setattr(
        ozon_collect, "new_run_context", lambda: ("oz-run-1", datetime(2026, 12, 10, tzinfo=UTC))
    )
    monkeypatch.setattr(ozon_collect, "observe_empty_payload", lambda *_a: None)
    monkeypatch.setattr(ozon_collect, "set_watermark", lambda *a: watermarks.append(a))
    monkeypatch.setattr(
        ozon_collect,
        "log_task_run",
        lambda _ch, _tn, _rid, _st, status, _rows, msg, **kw: logged.append(
            (status, msg, dict(kw.get("meta") or {}))
        ),
    )

    # Case A: 0 rows returned while orders/sales exist -> partial, no watermark advance
    monkeypatch.setattr(ozon_collect, "_ozon_client", lambda: _OzonClient([]))
    monkeypatch.setattr(ozon_collect, "parse_finance_accruals", lambda *_a, **_k: [])
    monkeypatch.setattr(ozon_collect, "insert_rows", lambda *_a: 0)

    res_empty = ozon_collect._collect_finance(
        "oz-1", from_day=date(2026, 12, 1), to_day=date(2026, 12, 1)
    )
    assert res_empty["status"] == "partial"
    assert res_empty["reason"] == "empty_finance_with_sales"
    assert watermarks == []
    assert res_empty["ingestion_stats"] == {
        "read_rows": 0,
        "accepted_rows": 0,
        "filtered_out": 0,
        "rejected": 0,
    }
    assert logged[-1][0] == "partial"
    assert logged[-1][2]["reason"] == "empty_finance_with_sales"
    assert logged[-1][2]["ingestion_stats"] == res_empty["ingestion_stats"]

    # Case B: Partial non-empty run -> no watermark advance, ingestion_stats in meta
    raw_ops = [{"accrual_id": 1}, {"accrual_id": 2}, {"accrual_id": 3}, {"accrual_id": 4}]
    monkeypatch.setattr(ozon_collect, "_ozon_client", lambda: _OzonClient(raw_ops))
    monkeypatch.setattr(ozon_collect, "parse_finance_accruals", lambda rows, **_k: rows[:3])
    monkeypatch.setattr(ozon_collect, "insert_rows", lambda _ch, _tbl, _cols, rows: len(rows))

    res_partial = ozon_collect._collect_finance(
        "oz-1", from_day=date(2026, 12, 1), to_day=date(2026, 12, 1)
    )
    assert res_partial["status"] == "partial"
    assert res_partial["incomplete_day"] == "2026-12-01"
    assert res_partial["rows"] == 3
    assert watermarks == []
    expected_stats = {
        "read_rows": 4,
        "accepted_rows": 3,
        "filtered_out": 0,
        "rejected": 1,
    }
    assert res_partial["ingestion_stats"] == expected_stats
    assert logged[-1][0] == "partial"
    assert logged[-1][2]["ingestion_stats"] == expected_stats

    # Case C: All source rows accepted; only now may the watermark advance.
    monkeypatch.setattr(ozon_collect, "parse_finance_accruals", lambda rows, **_k: rows)
    res_ok = ozon_collect._collect_finance(
        "oz-1", from_day=date(2026, 12, 1), to_day=date(2026, 12, 1)
    )
    assert res_ok["status"] == "success"
    assert res_ok["rows"] == 4
    assert len(watermarks) == 1
    assert logged[-1][0] == "success"


def test_ym_finance_recent_empty_with_sales_guard_and_ingestion_stats(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, _, ym_collect = _import_collectors()

    class _GuardCh:
        def query(self, sql: str, parameters: dict[str, Any] | None = None) -> _Result:
            if "FROM raw_ym_orders" in sql or "FROM stg_sales" in sql:
                return _Result([(5,)])
            return _Result([])

    class _YmClient:
        def __init__(self, rows: list[dict[str, Any]]) -> None:
            self._rows = rows

        def campaigns(self) -> list[dict[str, Any]]:
            return [{"id": 217081369, "business": {"id": 217007687}}]

        def generate_and_fetch_report(
            self, _kind: str, _body: dict[str, Any], **_kw: Any
        ) -> list[dict[str, Any]]:
            return list(self._rows)

        def close(self) -> None:
            return None

    watermarks: list[Any] = []
    logged: list[tuple[str, str, dict[str, Any]]] = []

    monkeypatch.setattr(
        ym_collect.credentials,
        "snapshot",
        lambda: legacy_connections(
            {
                "YM_API_KEY": "test-key",
                "YM_BUSINESS_ID": "217007687",
                "YM_CAMPAIGN_ID": "217081369",
                "YM_ACCOUNT_ID": "217081369",
            }
        ),
    )
    monkeypatch.setattr(ym_collect, "get_ch_client", lambda: _GuardCh())
    monkeypatch.setattr(ym_collect, "get_redis_client", lambda: object())
    monkeypatch.setattr(ym_collect, "lock_scope", _noop_lock)
    monkeypatch.setattr(ym_collect, "ensure_ym_account_registered", lambda *_a, **_k: None)
    monkeypatch.setattr(ym_collect, "_with_product_ids", lambda _c, rows, **_k: rows)
    monkeypatch.setattr(ym_collect, "REPORT_WINDOW_PAUSE_SECONDS", 0.0)
    monkeypatch.setattr(ym_collect, "YM_BUSINESS_ID", "217007687")
    monkeypatch.setattr(ym_collect, "YM_CAMPAIGN_ID", "217081369")
    monkeypatch.setattr(ym_collect, "YM_ACCOUNT_ID", "217081369")
    monkeypatch.setattr(
        ym_collect, "new_run_context", lambda: ("ym-run-1", datetime(2026, 12, 18, tzinfo=UTC))
    )
    monkeypatch.setattr(
        ym_collect, "get_watermark", lambda *_a, **_kw: datetime(2026, 12, 10, tzinfo=UTC)
    )
    monkeypatch.setattr(ym_collect, "set_watermark", lambda *a: watermarks.append(a))
    monkeypatch.setattr(ym_collect, "observe_empty_payload", lambda *_a: None)
    monkeypatch.setattr(
        ym_collect, "ym_marketplace_services_collect", lambda **_k: {"status": "success"}
    )
    monkeypatch.setattr(ym_collect, "_sync_bonuses_for_window", lambda *_a, **_k: [])
    monkeypatch.setattr(ym_collect, "trigger_post_backfill_rebuild", lambda *_a, **_k: None)
    monkeypatch.setattr(
        ym_collect,
        "log_task_run",
        lambda _ch, _tn, _rid, _st, status, _rows, msg, **kw: logged.append(
            (status, msg, dict(kw.get("meta") or {}))
        ),
    )

    # Case A: 0 rows returned while orders/sales exist -> partial, no watermark advance
    monkeypatch.setattr(ym_collect, "_client", lambda: _YmClient([]))
    monkeypatch.setattr(ym_collect, "insert_rows", lambda *_a: 0)

    res_empty = ym_collect.ym_finance_recent(account_id="217081369")
    assert res_empty["status"] == "partial"
    assert res_empty["reason"] == "empty_netting_with_sales"
    assert watermarks == []
    assert res_empty["ingestion_stats"]["read_rows"] == 0
    assert res_empty["ingestion_stats"]["accepted_money"] == 0
    assert res_empty["ingestion_stats"]["filtered_out"] == 0
    assert res_empty["ingestion_stats"]["rejected"] == 0
    assert logged[-1][0] == "partial"
    assert logged[-1][2]["reason"] == "empty_netting_with_sales"
    assert logged[-1][2]["ingestion_stats"] == res_empty["ingestion_stats"]

    # Case B: Normal non-empty run -> success, watermark advanced, ingestion_stats populated
    netting_row = {
        "ID бизнес-аккаунта": "217007687",
        "ID магазина": "217081369",
        "Дата транзакции": "2026-12-15",
        "Номер заказа": "65000000001",
        "Ваш SKU": "YM-SKU-1",
        "ID транзакции": "tx-ym-1",
        "Тип транзакции": "Начисление",
        "Источник транзакции": "Платёж покупателя",
        "Статус платежа": "Переведён по графику выплат",
        "Сумма транзакции, ₽": "500.00",
    }
    monkeypatch.setattr(ym_collect, "_client", lambda: _YmClient([netting_row]))
    monkeypatch.setattr(ym_collect, "insert_rows", lambda _ch, _tbl, _cols, rows: len(rows))

    res_ok = ym_collect.ym_finance_recent(account_id="217081369")
    assert res_ok["status"] == "success"
    assert res_ok["rows"] == 1
    assert len(watermarks) == 1
    stats_ok = res_ok["ingestion_stats"]
    assert stats_ok["read_rows"] == 1
    assert stats_ok["accepted_money"] == 1
    assert stats_ok["filtered_out"] == 0
    assert stats_ok["rejected"] == 0
    assert logged[-1][0] == "success"


# ---------------------------------------------------------------------------
# 2. ArticleEconomicsService.build() & .operations() 3-MP parity
# ---------------------------------------------------------------------------


class _ParityEconomicsCh:
    """In-memory ClickHouse mock covering WB, Ozon, YM, and mixed mode."""

    def __init__(
        self,
        *,
        accounts: list[tuple[str, str]],
        include_out_of_window_returns: bool = True,
        include_non_sale_items: bool = True,
    ) -> None:
        self.accounts = accounts
        self.include_out_of_window_returns = include_out_of_window_returns
        self.include_non_sale_items = include_non_sale_items

    def query(self, sql: str, parameters: dict[str, Any] | None = None, **_kw: Any) -> _Result:
        s = " ".join(sql.split())
        params = parameters or {}

        if "FROM dim_account" in s:
            mp = params.get("mp") or ""
            return _Result([(m, a) for m, a in self.accounts if not mp or m == mp])

        if "FROM dim_product FINAL" in s:
            return _Result(
                [
                    ("wb", "wb-1", "1001", "WB-SKU-1", "WB Item", ""),
                    ("ozon", "oz-1", "2001", "OZ-SKU-1", "Ozon Item", ""),
                    ("ym", "ym-1", "3001", "YM-SKU-1", "YM Item", ""),
                ],
                ["marketplace", "account_id", "product_id", "offer_id", "title", "image_url"],
            )

        if "FROM dim_offer_cost FINAL" in s:
            return _Result([("WB-SKU-1", 100.0, 0), ("OZ-SKU-1", 100.0, 0), ("YM-SKU-1", 100.0, 0)])

        if "FROM dim_offer_cost_history FINAL" in s:
            return _Result(
                [
                    ("WB-SKU-1", date(2026, 11, 1), 100.0, 0),
                    ("OZ-SKU-1", date(2026, 11, 1), 100.0, 0),
                    ("YM-SKU-1", date(2026, 11, 1), 100.0, 0),
                ]
            )

        # ---- WB realization report ----
        if "FROM raw_wb_sales_report FINAL" in s:
            if "addDays(" in s:
                if not self.include_out_of_window_returns:
                    return _Result([], ["day", "account_id", "payload"])
                return _Result(
                    [
                        (
                            date(2026, 12, 15),
                            "wb-1",
                            json.dumps(
                                {
                                    "nm_id": "1001",
                                    "sa_name": "WB-SKU-1",
                                    "srid": "wb-srid-1",
                                    "rrd_id": 102,
                                    "doc_type_name": "Возврат",
                                    "supplier_oper_name": "Возврат",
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
            rows_wb: list[tuple[Any, ...]] = [
                (
                    date(2026, 12, 2),
                    "wb-1",
                    json.dumps(
                        {
                            "nm_id": "1001",
                            "sa_name": "WB-SKU-1",
                            "srid": "wb-srid-1",
                            "rrd_id": 101,
                            "doc_type_name": "Продажа",
                            "supplier_oper_name": "Продажа",
                            "quantity": 2,
                            "retail_price_withdisc_rub": "500",
                            "retail_amount": "500",
                            "ppvz_for_pay": "450",
                        }
                    ),
                ),
            ]
            if self.include_non_sale_items:
                rows_wb.extend(
                    [
                        (
                            date(2026, 12, 3),
                            "wb-1",
                            json.dumps(
                                {
                                    "rrd_id": 103,
                                    "doc_type_name": "Возврат",
                                    "supplier_oper_name": "Возврат",
                                    "delivery_rub": "40",
                                }
                            ),
                        ),
                        (
                            date(2026, 12, 4),
                            "wb-1",
                            json.dumps(
                                {
                                    "rrd_id": 104,
                                    "doc_type_name": "",
                                    "supplier_oper_name": "Хранение",
                                    "storage_fee": "25",
                                }
                            ),
                        ),
                    ]
                )
            return _Result(rows_wb, ["day", "account_id", "payload"])

        # ---- Ozon postings (for recognition_mode='delivery') ----
        if "FROM raw_ozon_postings FINAL" in s:
            return _Result(
                [
                    (
                        "oz-1",
                        "oz-post-1",
                        json.dumps(
                            {
                                "status": "delivered",
                                "delivered_at": "2026-12-02",
                                "delivery_schema": "FBS",
                            }
                        ),
                    )
                ]
            )

        # ---- Ozon out-of-window returns (recognition_mode='delivery') ----
        if "FROM raw_ozon_finance_ops FINAL" in s:
            if not self.include_out_of_window_returns:
                return _Result([])
            return _Result(
                [
                    (
                        "oz-1",
                        "oz-op-ret-1",
                        json.dumps(
                            {
                                "date": "2026-12-15",
                                "accrual_id": "oz-op-ret-1",
                                "unit_number": "oz-post-1",
                                "total_amount": {"amount": "-450.00"},
                                "posting": {
                                    "posting_number": "oz-post-1",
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
                                    ],
                                },
                            }
                        ),
                    )
                ]
            )

        # ---- YM orders, sales, services, bonuses, finance ----
        if "SELECT account_id, order_id, status, substatus, offer_id FROM raw_ym_orders FINAL" in s:
            return _Result(
                [
                    {
                        "account_id": "ym-1",
                        "order_id": 9001,
                        "status": "DELIVERED",
                        "substatus": "",
                    },
                    {
                        "account_id": "ym-1",
                        "order_id": 9002,
                        "status": "CANCELLED",
                        "substatus": "UNREDEEMED",
                    },
                    {
                        "account_id": "ym-1",
                        "order_id": 9003,
                        "status": "CANCELLED",
                        "substatus": "USER_CHANGED_MIND",
                    },
                    {"account_id": "ym-1", "order_id": 9004, "status": "DELIVERY", "substatus": ""},
                ]
            )

        if "WITH ym_os_rows AS" in s:
            return _Result(
                [
                    (
                        date(2026, 12, 2),
                        "ym-1",
                        "9001",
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

        if "FROM raw_ym_marketplace_services FINAL" in s:
            svc_rows: list[dict[str, Any]] = [
                {
                    "account_id": "ym-1",
                    "event_date": date(2026, 12, 2),
                    "service_sheet": "Размещение товаров на витрине",
                    "service_category": "commission",
                    "order_id": "9001",
                    "offer_id": "YM-SKU-1",
                    "campaign_id": "217081369",
                    "cost_after_netting": 80.0,
                    "netted_bonuses": 0.0,
                    "promo_bonuses": 0.0,
                    "cost_before_netting": 80.0,
                    "record_type": "service",
                },
            ]
            if self.include_non_sale_items:
                svc_rows.extend(
                    [
                        {
                            "account_id": "ym-1",
                            "event_date": date(2026, 12, 3),
                            "service_sheet": "Обработка невыкупа",
                            "service_category": "reverse_logistics",
                            "order_id": "9002",
                            "offer_id": "YM-SKU-1",
                            "campaign_id": "217081369",
                            "cost_after_netting": 30.0,
                            "netted_bonuses": 0.0,
                            "promo_bonuses": 0.0,
                            "cost_before_netting": 30.0,
                            "record_type": "service",
                        },
                        {
                            "account_id": "ym-1",
                            "event_date": date(2026, 12, 3),
                            "service_sheet": "Обработка отменённого заказа",
                            "service_category": "reverse_logistics",
                            "order_id": "9003",
                            "offer_id": "YM-SKU-1",
                            "campaign_id": "217081369",
                            "cost_after_netting": 20.0,
                            "netted_bonuses": 0.0,
                            "promo_bonuses": 0.0,
                            "cost_before_netting": 20.0,
                            "record_type": "service",
                        },
                        {
                            "account_id": "ym-1",
                            "event_date": date(2026, 12, 4),
                            "service_sheet": "Доставка",
                            "service_category": "logistics",
                            "order_id": "9004",
                            "offer_id": "YM-SKU-1",
                            "campaign_id": "217081369",
                            "cost_after_netting": 15.0,
                            "netted_bonuses": 0.0,
                            "promo_bonuses": 0.0,
                            "cost_before_netting": 15.0,
                            "record_type": "service",
                        },
                        {
                            "account_id": "ym-1",
                            "event_date": date(2026, 12, 4),
                            "service_sheet": "boost_impressions",
                            "service_category": "marketing",
                            "order_id": "",
                            "offer_id": "",
                            "campaign_id": "217081369",
                            "cost_after_netting": 20.0,
                            "netted_bonuses": 0.0,
                            "promo_bonuses": 0.0,
                            "cost_before_netting": 20.0,
                            "record_type": "service",
                        },
                    ]
                )
            return _Result(svc_rows)

        if "FROM raw_ym_netting_bonuses FINAL" in s:
            if not self.include_out_of_window_returns:
                return _Result([])
            return _Result(
                [
                    {
                        "account_id": "ym-1",
                        "transaction_id": "b-storno-nov-order",
                        "event_date": date(2026, 12, 3),
                        "order_id": "8888",
                        "offer_id": "YM-SKU-1",
                        "transaction_type": "Возврат списания",
                        "transaction_source": "Услуги за участие в совместных акциях",
                        "payment_status": "Переведён",
                        "bonus_status": "restoration",
                        "service_name": "Размещение товаров на витрине",
                        "amount": 25.0,
                    }
                ]
            )

        if "FROM raw_ym_finance FINAL" in s:
            rows_ym: list[dict[str, Any]] = [
                {
                    "account_id": "ym-1",
                    "transaction_id": "ym-tx-1",
                    "event_date": date(2026, 12, 2),
                    "order_id": "9001",
                    "offer_id": "YM-SKU-1",
                    "transaction_type": "Начисление",
                    "service_type": "Платёж покупателя",
                    "service_name": "Платёж покупателя",
                    "transaction_source": "Платёж покупателя",
                    "payment_status": "Переведён по графику выплат",
                    "amount": 1000.0,
                }
            ]
            if self.include_out_of_window_returns:
                # Dec 3 storno on a Nov order (8888)
                rows_ym.append(
                    {
                        "account_id": "ym-1",
                        "transaction_id": "ym-tx-storno-nov",
                        "event_date": date(2026, 12, 3),
                        "order_id": "8888",
                        "offer_id": "YM-SKU-1",
                        "transaction_type": "Удержание",
                        "service_type": "Услуга",
                        "service_name": "Корректировка за ноябрьский заказ",
                        "transaction_source": "Услуга",
                        "payment_status": "Удержан из платежей покупателей",
                        "amount": -50.0,
                    }
                )
            return _Result(rows_ym)

        # ---- Ads ----
        if "FROM raw_ym_ads AS a FINAL" in s:
            return _Result([("ym-1", "3001", 30.0)], ["account_id", "sku", "cost"])

        if "FROM mrt_ads_daily FINAL" in s:
            if "marketplace = 'wb'" in s:
                return _Result([("wb-1", 50.0)], ["account_id", "total_cost"])
            if "marketplace = 'ym'" in s:
                return _Result([("ym-1", 50.0)], ["account_id", "total_cost"])

        if "FROM raw_ozon_sku_ad_reports FINAL" in s:
            return _Result([("oz-1", date(2026, 12, 3), "camp-oz", "2001", 20.0)])

        # ---- Finance daily status ----
        if "FROM mrt_finance_daily FINAL" in s:
            if "marketplace = 'wb'" in s:
                return _Result(
                    [("wb-1", 835.0, 1, date(2026, 12, 4))],
                    ["account_id", "total_net_accrued", "fin_days", "last_day"],
                )
            if "marketplace = 'ozon'" in s:
                return _Result(
                    [("oz-1", 865.0, 1, date(2026, 12, 4))],
                    ["account_id", "total_net_accrued", "fin_days", "last_day"],
                )
            if "marketplace = 'ym'" in s:
                return _Result(
                    [("ym-1", 900.0, 1, date(2026, 12, 4))],
                    ["account_id", "total_net_accrued", "fin_days", "last_day"],
                )

        return _Result([])

    def query_row_block_stream(self, sql: str, **_kw: Any) -> _Stream:
        if "FROM raw_ozon_finance_ops" not in sql:
            return _Stream([])
        blocks: list[tuple[Any, ...]] = [
            (
                "oz-1",
                json.dumps(
                    {
                        "date": "2026-12-02",
                        "accrual_id": "oz-op-sale-1",
                        "unit_number": "oz-post-1",
                        "total_amount": {"amount": "900.00"},
                        "posting": {
                            "posting_number": "oz-post-1",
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
                            ],
                        },
                    }
                ),
            ),
        ]
        if self.include_non_sale_items:
            blocks.append(
                (
                    "oz-1",
                    json.dumps(
                        {
                            "date": "2026-12-04",
                            "accrual_id": "oz-op-storage-1",
                            "type": "OperationMarketplaceServiceItemTemporaryStorage",
                            "total_amount": {"amount": "-35.00"},
                            "services": [
                                {
                                    "name": "MarketplaceServiceItemTemporaryStorage",
                                    "price": {"amount": "-35.00"},
                                }
                            ],
                        }
                    ),
                )
            )
        return _Stream([blocks])


@pytest.mark.parametrize("mp", ["wb", "ozon", "ym", None])
def test_article_economics_non_sale_breakdown_parity(mp: str | None) -> None:
    accounts = [("wb", "wb-1"), ("ozon", "oz-1"), ("ym", "ym-1")]
    ch = _ParityEconomicsCh(
        accounts=accounts,
        include_out_of_window_returns=False,
        include_non_sale_items=True,
    )
    res = ArticleEconomicsService(ch, "org-1").build(
        date(2026, 12, 1),
        date(2026, 12, 10),
        marketplace=mp,
        recognition_mode="operations",
    )
    nsb = res["non_sale_breakdown"]
    expected_mps = ["wb", "ozon", "ym"] if mp is None else [mp]
    assert set(nsb.keys()) == set(expected_mps)

    for m in expected_mps:
        aid = {"wb": "wb-1", "ozon": "oz-1", "ym": "ym-1"}[m]
        entry = nsb[m][aid]
        assert set(entry.keys()) == {
            "unredeemed",
            "cancelled",
            "open",
            "ads_no_order",
            "storage_and_other",
        }
        if m == "wb":
            assert entry["unredeemed"] == pytest.approx(40.0)
            assert entry["storage_and_other"] == pytest.approx(25.0)
            assert entry["ads_no_order"] == pytest.approx(50.0)
            assert entry["cancelled"] == 0.0
            assert entry["open"] == 0.0
        elif m == "ozon":
            assert entry["storage_and_other"] == pytest.approx(35.0)
            assert entry["unredeemed"] == 0.0
            assert entry["cancelled"] == 0.0
            assert entry["open"] == 0.0
        elif m == "ym":
            assert entry["unredeemed"] == pytest.approx(30.0)
            assert entry["cancelled"] == pytest.approx(20.0)
            assert entry["open"] == pytest.approx(15.0)
            assert entry["ads_no_order"] == pytest.approx(20.0)
            assert entry["storage_and_other"] == 0.0


@pytest.mark.parametrize("mp", ["wb", "ozon", "ym", None])
def test_article_economics_recognition_mode_operations_vs_delivery(mp: str | None) -> None:
    accounts = [("wb", "wb-1"), ("ozon", "oz-1"), ("ym", "ym-1")]
    ch = _ParityEconomicsCh(accounts=accounts, include_out_of_window_returns=True)
    svc = ArticleEconomicsService(ch, "org-1")

    res_ops = svc.build(
        date(2026, 12, 1),
        date(2026, 12, 10),
        marketplace=mp,
        recognition_mode="operations",
    )
    res_del = svc.build(
        date(2026, 12, 1),
        date(2026, 12, 10),
        marketplace=mp,
        recognition_mode="delivery",
    )

    expected_mps = ["wb", "ozon", "ym"] if mp is None else [mp]
    assert res_ops["recognition_mode"] == "operations"
    assert res_del["recognition_mode"] == "delivery"
    for m in expected_mps:
        assert res_ops["recognition_mode_applied"][m] == "operations"
        assert res_del["recognition_mode_applied"][m] == "delivery"

    ops_items = {(i["marketplace"], i["sku"]): i for i in res_ops["items"]}
    del_items = {(i["marketplace"], i["sku"]): i for i in res_del["items"]}

    if mp in ("wb", None):
        # WB out-of-window return on Dec 15 for Dec 2 srid is pulled in under delivery mode
        assert ops_items[("wb", "1001")]["qty"] == 2
        assert del_items[("wb", "1001")]["qty"] == 1
        assert del_items[("wb", "1001")]["revenue"] == pytest.approx(500.0)

    if mp in ("ozon", None):
        # Ozon out-of-window return on Dec 15 for Dec 2 posting is pulled in under delivery mode
        assert ops_items[("ozon", "2001")]["qty"] == 2
        assert del_items[("ozon", "2001")]["qty"] == 1
        assert del_items[("ozon", "2001")]["revenue"] == pytest.approx(500.0)

    if mp in ("ym", None):
        # YM Dec 3 storno on Nov order (8888) stays inside operations mode;
        # delivery mode tracks delivered orders
        assert res_ops["ym_non_sale_breakdown"]["ym-1"]["unredeemed"] == pytest.approx(30.0)
        assert res_ops["ym_non_sale_breakdown"]["ym-1"]["cancelled"] == pytest.approx(20.0)
        assert ops_items[("ym", "3001")]["qty"] == 2
        assert del_items[("ym", "3001")]["qty"] == 2


@pytest.mark.parametrize("mp", ["wb", "ozon", "ym", None])
def test_article_economics_operations_schema_and_accounting_identity(mp: str | None) -> None:
    accounts = [("wb", "wb-1"), ("ozon", "oz-1"), ("ym", "ym-1")]
    ch = _ParityEconomicsCh(
        accounts=accounts,
        include_out_of_window_returns=False,
        include_non_sale_items=False,
    )
    svc = ArticleEconomicsService(ch, "org-1")
    report = svc.build(
        date(2026, 12, 1),
        date(2026, 12, 10),
        marketplace=mp,
        recognition_mode="operations",
    )
    ops_resp = svc.operations(
        date(2026, 12, 1),
        date(2026, 12, 10),
        marketplace=mp,
        recognition_mode="operations",
    )
    ops = ops_resp["operations"]
    assert ops, f"Expected non-empty operations for marketplace={mp}"

    required_keys = {
        "order_id",
        "event_pk",
        "order_status",
        "binding_basis",
        "participates_in_profit",
    }
    valid_bases = {
        "Заказ и SKU",
        "Только SKU",
        "Без привязки",
        "Заказ (без SKU)",
        "Заказ вне продаж",
    }
    for op in ops:
        assert required_keys.issubset(op.keys()), f"Missing keys for {mp}: {op.keys()}"
        assert isinstance(op["participates_in_profit"], bool)
        assert op["binding_basis"] in valid_bases

    # Verify accounting identity for every priced SKU (wb/ozon/ym)
    items_by_key = {
        (it["marketplace"], it["sku"]): it for it in report["items"] if it["sku"] != "unallocated"
    }
    for (item_mp, item_sku), it in items_by_key.items():
        sku_ops = [
            op
            for op in ops
            if op["marketplace"] == item_mp
            and op["sku"] == item_sku
            and op["participates_in_profit"]
        ]
        assert sku_ops, f"Expected participating ops for ({item_mp}, {item_sku})"
        sum_qty = sum(int(op.get("qty_contribution") or 0) for op in sku_ops)
        assert sum_qty == int(it["qty"]), (
            f"qty identity failed for ({item_mp}, {item_sku}): ops={sum_qty} item={it['qty']}"
        )
        if it.get("profit") is not None:
            sum_amt = sum(float(op.get("amount") or 0.0) for op in sku_ops)
            assert sum_amt == pytest.approx(float(it["profit"]), abs=0.05), (
                f"profit identity failed for ({item_mp}, {item_sku}): "
                f"ops={sum_amt} item={it['profit']}"
            )


# ---------------------------------------------------------------------------
# 3. FinanceSummaryService.summary() & .operations() 3-MP parity
# ---------------------------------------------------------------------------


class _ParityFinanceCh:
    """In-memory ClickHouse mock for FinanceSummaryService 3-MP parity tests."""

    def __init__(self, accounts: list[tuple[str, str]]) -> None:
        self.accounts = accounts
        self.tables = {
            "raw_wb_sales_report": [
                "account_id",
                "rrd_id",
                "report_id",
                "day",
                "nm_id",
                "doc_type",
                "oper_name",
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
                "payload",
            ],
            "raw_ozon_accrual_snapshots": [
                "account_id",
                "accrual_id",
                "component_key",
                "operation_day",
                "service_group",
                "operation_type",
                "offer_id",
                "sku",
                "amount",
                "source",
                "payload",
            ],
            "raw_ozon_finance_balance": [
                "account_id",
                "day",
                "opening_balance",
                "closing_balance",
                "payouts",
            ],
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
                "payload",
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
            "sys_task_runs": ["task_name", "status", "finished_at", "started_at", "meta_json"],
        }

    def query(self, sql: str, parameters: dict[str, Any] | None = None, **_kw: Any) -> _Result:
        s = " ".join(sql.split())
        params = parameters or {}

        if "FROM system.columns" in s:
            tbl = params.get("tbl") or ""
            return _Result([(c,) for c in self.tables.get(tbl, [])])

        if "FROM dim_account" in s:
            mp = params.get("mp") or ""
            return _Result([(m, a) for m, a in self.accounts if not mp or m == mp])

        if "FROM sys_task_runs" in s:
            prefix = str(params.get("prefix") or "")
            run_map = {
                "tasks.wb_collect.": [
                    {
                        "task_name": "tasks.wb_collect.wb_finance_report",
                        "status": "success",
                        "finished_at": datetime(2026, 12, 14, 10, 0, tzinfo=UTC),
                        "started_at": datetime(2026, 12, 14, 9, 55, tzinfo=UTC),
                        "meta_json": json.dumps(
                            {
                                "ingestion_stats": {
                                    "read_rows": 120,
                                    "accepted_rows": 115,
                                    "filtered_out": 5,
                                    "rejected": 0,
                                }
                            }
                        ),
                    }
                ],
                "tasks.ozon_collect.": [
                    {
                        "task_name": "tasks.ozon_collect.ozon_finance_incremental",
                        "status": "success",
                        "finished_at": datetime(2026, 12, 14, 10, 5, tzinfo=UTC),
                        "started_at": datetime(2026, 12, 14, 10, 0, tzinfo=UTC),
                        "meta_json": json.dumps(
                            {
                                "ingestion_stats": {
                                    "read_rows": 80,
                                    "accepted_rows": 78,
                                    "filtered_out": 1,
                                    "rejected": 1,
                                    "rejected_reasons": {"missing_sku": 1},
                                }
                            }
                        ),
                    }
                ],
                "tasks.ym_collect.": [
                    {
                        "task_name": "tasks.ym_collect.ym_finance_recent",
                        "status": "partial",
                        "finished_at": datetime(2026, 12, 14, 10, 10, tzinfo=UTC),
                        "started_at": datetime(2026, 12, 14, 10, 6, tzinfo=UTC),
                        "meta_json": json.dumps(
                            {
                                "ingestion_stats": {
                                    "read_rows": 50,
                                    "accepted_money": 35,
                                    "accepted_bonus": 12,
                                    "filtered_out": 2,
                                    "rejected": 1,
                                    "rejected_reasons": {"bad_date": 1},
                                }
                            }
                        ),
                    }
                ],
            }
            return _Result(run_map.get(prefix, []))

        if "FROM sys_watermarks" in s:
            return _Result([])

        if "FROM mrt_finance_daily FINAL" in s:
            out: list[dict[str, Any]] = []
            for mp, aid in self.accounts:
                if mp == "wb":
                    out.append(
                        {
                            "marketplace": "wb",
                            "account_id": aid,
                            "day": date(2026, 12, 14),
                            "net_accrued": 1200.0,
                            "payouts": None,
                        }
                    )
                elif mp == "ozon":
                    out.append(
                        {
                            "marketplace": "ozon",
                            "account_id": aid,
                            "day": date(2026, 12, 14),
                            "net_accrued": 800.0,
                            "payouts": None,
                        }
                    )
                elif mp == "ym":
                    out.append(
                        {
                            "marketplace": "ym",
                            "account_id": aid,
                            "day": date(2026, 12, 14),
                            "net_accrued": 500.0,
                            "payouts": 400.0,
                        }
                    )
            mp_filter = params.get("mp") or ""
            return _Result([r for r in out if not mp_filter or r["marketplace"] == mp_filter])

        if "FROM raw_ym_bank_orders FINAL" in s:
            return _Result(
                [
                    {
                        "account_id": "ym-1",
                        "bank_order_id": "BO-137666",
                        "bank_order_date": date(2026, 12, 14),
                        "bank_order_amount": 400.0,
                        "currency": "RUB",
                    }
                ]
            )

        if "FROM raw_ym_finance FINAL" in s:
            return _Result(
                [
                    {
                        "account_id": "ym-1",
                        "transaction_id": "ym-f-1",
                        "event_date": date(2026, 12, 14),
                        "order_id": "9001",
                        "offer_id": "YM-SKU-1",
                        "transaction_type": "Начисление",
                        "service_type": "Платёж покупателя",
                        "transaction_source": "Платёж покупателя",
                        "payment_status": "Переведён по графику выплат",
                        "service_name": "Платёж покупателя",
                        "amount": 500.0,
                        "payout": 400.0,
                        "bank_order_id": "BO-137666",
                        "bank_order_date": date(2026, 12, 14),
                        "bank_order_amount": 400.0,
                        "currency": "RUB",
                        "payload": "{}",
                    }
                ]
            )

        if "FROM raw_ym_netting_bonuses FINAL" in s:
            return _Result(
                [
                    {
                        "account_id": "ym-1",
                        "transaction_id": "ym-b-1",
                        "event_date": date(2026, 12, 14),
                        "order_id": "9001",
                        "offer_id": "YM-SKU-1",
                        "transaction_type": "Начисление",
                        "transaction_source": "Баллы за скидку Маркета",
                        "payment_status": "Начислено",
                        "bonus_status": "confirmed_accrual",
                        "bonus_account_year_month": "2026-12",
                        "service_name": "Скидка",
                        "amount": 25.0,
                    }
                ]
            )

        if "FROM raw_ym_marketplace_services FINAL" in s:
            return _Result([])

        if "FROM raw_ym_agent_reports FINAL" in s:
            return _Result(
                [
                    {
                        "organization_id": "org-1",
                        "account_id": "ym-1",
                        "business_id": "217007687",
                        "contract_number": "C-1",
                        "period_month": date(2026, 12, 1),
                        "received_rub": 500.0,
                        "returned_rub": 0.0,
                        "services_rub": -100.0,
                        "penalties_rub": 0.0,
                        "compensations_rub": 0.0,
                        "premia_rub": 0.0,
                        "payable_rub": 400.0,
                        "transferred_rub": 400.0,
                        "raw_amount": 400.0,
                    }
                ]
            )

        if "FROM raw_wb_sales_report FINAL" in s:
            return _Result(
                [
                    {
                        "account_id": "wb-1",
                        "rrd_id": "555",
                        "report_id": "rep-1",
                        "day": date(2026, 12, 14),
                        "nm_id": "1001",
                        "doc_type": "Продажа",
                        "oper_name": "Продажа",
                        "sales": 1500.0,
                        "returns": 0.0,
                        "commission": -300.0,
                        "acquiring": 0.0,
                        "logistics": 0.0,
                        "reverse_logistics": 0.0,
                        "storage": 0.0,
                        "acceptance": 0.0,
                        "penalties": 0.0,
                        "other": 0.0,
                        "net_accrued": 1200.0,
                        "payload": json.dumps({"srid": "wb-srid-555"}),
                    }
                ]
            )

        if "FROM raw_ozon_accrual_snapshots FINAL" in s:
            return _Result(
                [
                    {
                        "account_id": "oz-1",
                        "accrual_id": "oz-a-1",
                        "component_key": "oz-c-1",
                        "operation_day": date(2026, 12, 14),
                        "service_group": "sales",
                        "operation_type": "Sale",
                        "offer_id": "OZ-SKU-1",
                        "sku": "2001",
                        "amount": 800.0,
                        "source": "accrual_by_day",
                        "payload": json.dumps({"posting": {"posting_number": "oz-post-1"}}),
                    }
                ]
            )

        if "FROM raw_ozon_finance_balance FINAL" in s:
            return _Result([])

        if "SELECT count()" in s:
            return _Result([(1,)])

        return _Result([])


@pytest.mark.parametrize("mp", ["wb", "ozon", "ym", None])
def test_finance_summary_delivery_mode_ingestion_counters_and_platform_fields(
    mp: str | None,
) -> None:
    accounts = [("wb", "wb-1"), ("ozon", "oz-1"), ("ym", "ym-1")]
    svc = FinanceSummaryService(_ParityFinanceCh(accounts))
    res = svc.summary(
        "org-1",
        date(2026, 12, 14),
        date(2026, 12, 14),
        marketplace=mp,
        recognition_mode="delivery",
    )
    assert res["recognition_mode"] == "delivery"

    counters = res["ingestion_counters"]
    by_mp = counters["by_marketplace"]
    agg = counters["ingestion_stats"]
    expected_mps = ["wb", "ozon", "ym"] if mp is None else [mp]
    assert set(by_mp.keys()) == set(expected_mps)

    if mp == "wb":
        assert by_mp["wb"]["read_rows"] == 120
        assert by_mp["wb"]["accepted_rows"] == 115
        assert agg["read_rows"] == 120
        assert agg["accepted_rows"] == 115
        assert agg["rejected"] == 0
        assert res["bonuses"]["available"] is False
        assert res["agent_reconciliation"]["status"] == "Не применимо"
        assert res["payouts_rub"] is None
        assert res["opening_balance_rub"] is None
        assert res["closing_balance_rub"] is None
    elif mp == "ozon":
        assert by_mp["ozon"]["read_rows"] == 80
        assert by_mp["ozon"]["rejected"] == 1
        assert agg["rejected_reasons"] == {"missing_sku": 1}
        assert res["bonuses"]["available"] is False
        assert res["agent_reconciliation"]["status"] == "Не применимо"
        assert res["payouts_rub"] is None
        assert res["opening_balance_rub"] is None
        assert res["closing_balance_rub"] is None
    elif mp == "ym":
        assert by_mp["ym"]["read_rows"] == 50
        assert by_mp["ym"]["accepted_money"] == 35
        assert by_mp["ym"]["accepted_bonus"] == 12
        assert agg["rejected_reasons"] == {"bad_date": 1}
        assert res["bonuses"]["available"] is True
        assert res["agent_reconciliation"]["status"] != "Не применимо"
    else:
        assert agg["read_rows"] == 120 + 80 + 50
        assert agg["accepted_rows"] == 115 + 78
        assert agg["accepted_money"] == 35
        assert agg["accepted_bonus"] == 12
        assert agg["filtered_out"] == 5 + 1 + 2
        assert agg["rejected"] == 0 + 1 + 1
        assert agg["rejected_reasons"] == {"missing_sku": 1, "bad_date": 1}
        assert res["bonuses"]["available"] is True
        assert res["agent_reconciliation"]["status"] != "Не применимо"


@pytest.mark.parametrize("mp", ["wb", "ozon", "ym", None])
def test_finance_operations_schema_parity(mp: str | None) -> None:
    accounts = [("wb", "wb-1"), ("ozon", "oz-1"), ("ym", "ym-1")]
    svc = FinanceSummaryService(_ParityFinanceCh(accounts))
    res = svc.operations(
        "org-1",
        date(2026, 12, 14),
        date(2026, 12, 14),
        marketplace=mp,
    )
    items = res["items"]
    assert items, f"Expected finance operations for marketplace={mp}"
    expected_mps = {"wb", "ozon", "ym"} if mp is None else {mp}
    assert {it["marketplace"] for it in items} == expected_mps

    required_keys = {
        "marketplace",
        "account_id",
        "operation_id",
        "order_id",
        "sku",
        "event_date",
        "category",
        "source",
        "status",
        "amount_rub",
        "amount_kopecks",
        "bank_order_id",
        "bank_order_date",
        "participates_in_accrual",
        "description",
    }
    for it in items:
        assert required_keys.issubset(it.keys())
        assert isinstance(it["participates_in_accrual"], bool)
        if it["marketplace"] in ("wb", "ozon"):
            assert it["bank_order_id"] is None
            assert it["bank_order_date"] is None
