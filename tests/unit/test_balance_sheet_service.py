"""Unit tests for Management Balance Sheet service, API RBAC, 4-mode parity, and XLSX export."""

from __future__ import annotations

import io
import zipfile
from collections import defaultdict
from collections.abc import Iterator
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from xml.etree import ElementTree as ET

import pytest
from app.api.v1 import balance as balance_router
from app.core.auth import ROLE_SCOPES, AuthContext, AuthMethod
from app.core.deps import get_ch_client, get_query_cache
from app.models.organization import OrgMemberRole
from app.services.balance_sheet_service import BalanceSheetService
from fastapi import FastAPI
from fastapi.testclient import TestClient

from common.financing_math import build_repayment_schedule, remaining_principal_as_of

FORBIDDEN_WB_TERMS = ("СПП WB", "склад WB", "штрафы ВБ", "nmID")


class _FakeResult:
    def __init__(self, column_names: list[str], result_rows: list[tuple[Any, ...]]) -> None:
        self.column_names = column_names
        self.result_rows = result_rows

    def named_results(self) -> Iterator[dict[str, Any]]:
        for row in self.result_rows:
            yield dict(zip(self.column_names, row, strict=True))


class _FakeBalanceClickHouse:
    """In-memory ClickHouse test double for BalanceSheetService across WB, Ozon, and YM."""

    def __init__(self) -> None:
        self.queries: list[tuple[str, dict[str, Any]]] = []
        self.commands: list[tuple[str, dict[str, Any]]] = []

        self.accounts: dict[tuple[str, str, str], str] = {
            ("org-a", "wb", "wb-1"): "WB Кабинет",
            ("org-a", "ozon", "oz-1"): "Ozon Кабинет",
            ("org-a", "ym", "ym-1"): "YM Кабинет",
            # Foreign org accounts to verify strict multi-tenant isolation
            ("org-b", "wb", "wb-b"): "WB Org B",
            ("org-b", "ozon", "oz-b"): "Ozon Org B",
            ("org-b", "ym", "ym-b"): "YM Org B",
        }

        self.org_settings: dict[str, dict[str, Any]] = {
            "org-a": {
                "cogs_method": "flat",
                "ebitda_multiplier": 3.0,
                "headcount": 5,
                "payroll_monthly_rub": 250_000.0,
                "tax_reserve_rate_pct": 0.0,
            },
            "org-b": {
                "cogs_method": "flat",
                "ebitda_multiplier": 2.0,
                "headcount": 2,
                "payroll_monthly_rub": 100_000.0,
                "tax_reserve_rate_pct": 6.0,
            },
        }

        self.cash_accounts: list[dict[str, Any]] = [
            {
                "cash_account_id": "bank-main",
                "organization_id": "org-a",
                "name": "Расчётный счёт",
                "kind": "bank",
                "currency": "RUB",
                "opening_balance_rub": 100_000.0,
                "opening_date": date(2026, 9, 1),
                "is_active": 1,
                "is_deleted": 0,
            },
            {
                "cash_account_id": "bank-b",
                "organization_id": "org-b",
                "name": "Org B Bank",
                "kind": "bank",
                "currency": "RUB",
                "opening_balance_rub": 999_999.0,
                "opening_date": date(2026, 9, 1),
                "is_active": 1,
                "is_deleted": 0,
            },
        ]

        self.cashflow_ops: list[dict[str, Any]] = [
            # September 2026 (prior month)
            {
                "op_id": "op-1",
                "organization_id": "org-a",
                "cash_account_id": "bank-main",
                "op_date": date(2026, 9, 20),
                "amount_rub": 50_000.0,
                "category_group": "operating",
                "category": "mp_payout",
                "marketplace": "wb",
                "account_id": "wb-1",
                "is_deleted": 0,
            },
            # October 2026 (current period)
            {
                "op_id": "op-2",
                "organization_id": "org-a",
                "cash_account_id": "bank-main",
                "op_date": date(2026, 10, 5),
                "amount_rub": 40_000.0,
                "category_group": "operating",
                "category": "mp_payout",
                "marketplace": "ozon",
                "account_id": "oz-1",
                "is_deleted": 0,
            },
            {
                "op_id": "op-3",
                "organization_id": "org-a",
                "cash_account_id": "bank-main",
                "op_date": date(2026, 10, 10),
                "amount_rub": -5_000.0,
                "category_group": "operating",
                "category": "Налоги",
                "marketplace": "",
                "account_id": "",
                "is_deleted": 0,
            },
            {
                "op_id": "op-4",
                "organization_id": "org-a",
                "cash_account_id": "bank-main",
                "op_date": date(2026, 10, 12),
                "amount_rub": -2_000.0,
                "category_group": "operating",
                "category": "НДС",
                "marketplace": "",
                "account_id": "",
                "is_deleted": 0,
            },
            # Future op (> as_of 2026-10-15) must be excluded
            {
                "op_id": "op-future",
                "organization_id": "org-a",
                "cash_account_id": "bank-main",
                "op_date": date(2026, 10, 20),
                "amount_rub": 500_000.0,
                "category_group": "operating",
                "category": "mp_payout",
                "marketplace": "wb",
                "account_id": "wb-1",
                "is_deleted": 0,
            },
            # Foreign org op
            {
                "op_id": "op-b",
                "organization_id": "org-b",
                "cash_account_id": "bank-b",
                "op_date": date(2026, 10, 5),
                "amount_rub": 888_888.0,
                "category_group": "operating",
                "category": "tax",
                "marketplace": "",
                "account_id": "",
                "is_deleted": 0,
            },
        ]

        # WB & Ozon snapshots (note: raw_marketplace_balance has NO organization_id!)
        self.raw_marketplace_balance: list[dict[str, Any]] = [
            {
                "marketplace": "wb",
                "account_id": "wb-1",
                "snapshot_ts": datetime(2026, 9, 30, 18, 0, 0),
                "balance": 12_000.0,
                "for_withdraw": 9_000.0,
            },
            {
                "marketplace": "wb",
                "account_id": "wb-1",
                "snapshot_ts": datetime(2026, 10, 15, 14, 0, 0),
                "balance": 25_000.0,
                "for_withdraw": 18_500.0,
            },
            # Foreign org WB balance
            {
                "marketplace": "wb",
                "account_id": "wb-b",
                "snapshot_ts": datetime(2026, 10, 15, 14, 0, 0),
                "balance": 777_000.0,
                "for_withdraw": 700_000.0,
            },
        ]

        # Ozon primary balance (no organization_id!)
        self.raw_ozon_finance_balance: list[dict[str, Any]] = [
            {
                "account_id": "oz-1",
                "day": date(2026, 9, 30),
                "closing_balance": 15_000.0,
            },
            {
                "account_id": "oz-1",
                "day": date(2026, 10, 14),
                "closing_balance": 32_000.0,
            },
            {
                "account_id": "oz-b",
                "day": date(2026, 10, 14),
                "closing_balance": 666_000.0,
            },
        ]

        # YM agent reports (closed months)
        self.raw_ym_agent_reports: list[dict[str, Any]] = [
            {
                "organization_id": "org-a",
                "account_id": "ym-1",
                "contract_number": "C-1",
                "period_month": "2026-09",
                "payable_rub": 50_000.0,
                "transferred_rub": 42_000.0,  # closed AR = 8,000
            },
            {
                "organization_id": "org-b",
                "account_id": "ym-b",
                "contract_number": "C-B",
                "period_month": "2026-09",
                "payable_rub": 500_000.0,
                "transferred_rub": 0.0,
            },
        ]

        # mrt_finance_daily (no organization_id!)
        self.mrt_finance_daily: list[dict[str, Any]] = [
            # YM rows in closed 2026-09 MUST NOT be double-subtracted when closed by agent report
            {
                "marketplace": "ym",
                "account_id": "ym-1",
                "day": date(2026, 9, 25),
                "net_accrued": 50_000.0,
                "payouts": -42_000.0,
                "closing_balance": None,
                "for_withdraw": None,
            },
            # YM rows in unclosed 2026-10 (up to 2026-10-15)
            {
                "marketplace": "ym",
                "account_id": "ym-1",
                "day": date(2026, 10, 5),
                "net_accrued": 20_000.0,
                "payouts": -5_000.0,
                "closing_balance": None,
                "for_withdraw": None,
            },
            {
                "marketplace": "ym",
                "account_id": "ym-1",
                "day": date(2026, 10, 12),
                "net_accrued": 10_000.0,
                "payouts": 0.0,
                "closing_balance": None,
                "for_withdraw": None,
            },
        ]

        # raw_ym_finance bank orders (no organization_id!) - repeated rows with same bank_order_id
        self.raw_ym_finance: list[dict[str, Any]] = [
            # Closed month bank order (must be ignored since 2026-09 is closed)
            {
                "account_id": "ym-1",
                "contract_number": "C-1",
                "bank_order_id": "BO-SEP",
                "bank_order_date": date(2026, 9, 28),
                "event_date": date(2026, 9, 28),
                "bank_order_amount": 42_000.0,
                "payout": 42_000.0,
                "currency": "RUB",
            },
            # Unclosed month bank order repeated on 2 transaction rows -> deduplicated to 12,000!
            {
                "account_id": "ym-1",
                "contract_number": "C-1",
                "bank_order_id": "BO-OCT-1",
                "bank_order_date": date(2026, 10, 10),
                "event_date": date(2026, 10, 10),
                "bank_order_amount": 12_000.0,
                "payout": 0.0,
                "currency": "RUB",
            },
            {
                "account_id": "ym-1",
                "contract_number": "C-1",
                "bank_order_id": "BO-OCT-1",
                "bank_order_date": date(2026, 10, 10),
                "event_date": date(2026, 10, 10),
                "bank_order_amount": 12_000.0,
                "payout": 0.0,
                "currency": "RUB",
            },
        ]
        self.has_raw_ym_bank_orders = False
        self.raw_ym_bank_orders: list[dict[str, Any]] = []

        # Stock mart with DIFFERENT max(day) per marketplace!
        # WB on 2026-10-15, Ozon on 2026-10-13, YM on 2026-10-14
        self.mrt_stock_daily: list[dict[str, Any]] = [
            {
                "day": date(2026, 9, 30),
                "marketplace": "wb",
                "account_id": "wb-1",
                "product_id": "1001",
                "stock_end": 5,
            },
            {
                "day": date(2026, 10, 15),
                "marketplace": "wb",
                "account_id": "wb-1",
                "product_id": "1001",
                "stock_end": 10,  # 10 * 500 = 5,000
            },
            {
                "day": date(2026, 10, 13),
                "marketplace": "ozon",
                "account_id": "oz-1",
                "product_id": "2001",
                "stock_end": 8,  # 8 * 1000 = 8,000
            },
            {
                "day": date(2026, 10, 14),
                "marketplace": "ym",
                "account_id": "ym-1",
                "product_id": "3001",
                "stock_end": 4,  # 4 * 1500 = 6,000
            },
            # Future snapshot > as_of (2026-10-15) must NOT be included
            {
                "day": date(2026, 10, 16),
                "marketplace": "wb",
                "account_id": "wb-1",
                "product_id": "1001",
                "stock_end": 999,
            },
            # Org B stock must NEVER appear for Org A
            {
                "day": date(2026, 10, 15),
                "marketplace": "wb",
                "account_id": "wb-b",
                "product_id": "9999",
                "stock_end": 500,
            },
        ]

        self.dim_product: list[dict[str, Any]] = [
            {"marketplace": "wb", "account_id": "wb-1", "product_id": "1001", "offer_id": "ART-WB"},
            {
                "marketplace": "ozon",
                "account_id": "oz-1",
                "product_id": "2001",
                "offer_id": "ART-OZ",
            },
            {"marketplace": "ym", "account_id": "ym-1", "product_id": "3001", "offer_id": "ART-YM"},
            {"marketplace": "wb", "account_id": "wb-b", "product_id": "9999", "offer_id": "ART-B"},
        ]

        self.v_offer_cost: list[dict[str, Any]] = [
            {
                "marketplace": "wb",
                "account_id": "wb-1",
                "product_id": "1001",
                "cost_price_rub": 500.0,
            },
            {
                "marketplace": "ozon",
                "account_id": "oz-1",
                "product_id": "2001",
                "cost_price_rub": 1000.0,
            },
            {
                "marketplace": "ym",
                "account_id": "ym-1",
                "product_id": "3001",
                "cost_price_rub": 1500.0,
            },
            {
                "marketplace": "wb",
                "account_id": "wb-b",
                "product_id": "9999",
                "cost_price_rub": 9000.0,
            },
        ]

        self.dim_offer_cost: list[dict[str, Any]] = [
            {
                "organization_id": "org-a",
                "offer_id": "ART-WB",
                "cost_price_rub": 500.0,
                "erp_available_qty": 20.0,  # covered by own_warehouse batch -> no double count
                "erp_intransit_qty": 5.0,  # NOT covered by in_transit batch -> fallback 2,500
            },
            {
                "organization_id": "org-a",
                "offer_id": "ART-ERP-ONLY",
                "cost_price_rub": 300.0,
                "erp_available_qty": 10.0,  # no own_warehouse batch -> fallback 10*300=3,000
                "erp_intransit_qty": 0.0,
            },
        ]

        self.supply_batches: list[dict[str, Any]] = [
            {
                "batch_id": "b-own-1",
                "organization_id": "org-a",
                "marketplace": "",
                "account_id": "",
                "product_id": "",
                "offer_id": "ART-WB",
                "stage": "own_warehouse",
                "qty_remaining": 30.0,
                "unit_landed_cost_rub": 400.0,  # 12,000
                "batch_date": date(2026, 9, 15),
                "is_deleted": 0,
            },
            {
                "batch_id": "b-tr-1",
                "organization_id": "org-a",
                "marketplace": "",
                "account_id": "",
                "product_id": "",
                "offer_id": "ART-OZ",
                "stage": "in_transit",
                "qty_remaining": 10.0,
                "unit_landed_cost_rub": 800.0,  # 8,000
                "batch_date": date(2026, 10, 5),
                "is_deleted": 0,
            },
        ]

        self.financing_instruments: list[dict[str, Any]] = [
            {
                "instrument_id": "loan-1",
                "organization_id": "org-a",
                "kind": "loan",
                "counterparty": "Банк",
                "principal_rub": 120_000.0,
                "received_date": date(2026, 9, 1),
                "term_months": 12,
                "annual_rate_pct": 12.0,
                "repayment_type": "differentiated",  # after 1 month (2026-10-01): 120k - 10k = 110k
                "status": "active",
                "is_deleted": 0,
            },
        ]

        self.pnl_rows: list[dict[str, Any]] = [
            {
                "month": date(2026, 9, 1),
                "organization_id": "org-a",
                "marketplace": "wb",
                "account_id": "wb-1",
                "revenue_rub": 100_000.0,
                "commission_rub": 15_000.0,
                "logistics_rub": 5_000.0,
                "returns_cost_rub": 0.0,
                "storage_rub": 1_000.0,
                "other_costs_rub": 0.0,
                "net_accrued_rub": 79_000.0,
                "cogs_rub": 30_000.0,
                "gross_profit_rub": 49_000.0,
                "ad_cost_rub": 9_000.0,
                "additional_expenses_rub": 0.0,
                "operating_profit_rub": 40_000.0,
                "ebitda_rub": 40_000.0,
                "net_profit_rub": 40_000.0,
                "margin_pct": 49.0,
            },
            {
                "month": date(2026, 10, 1),
                "organization_id": "org-a",
                "marketplace": "ozon",
                "account_id": "oz-1",
                "revenue_rub": 200_000.0,
                "commission_rub": 30_000.0,
                "logistics_rub": 10_000.0,
                "returns_cost_rub": 0.0,
                "storage_rub": 2_000.0,
                "other_costs_rub": 0.0,
                "net_accrued_rub": 158_000.0,
                "cogs_rub": 58_000.0,
                "gross_profit_rub": 100_000.0,
                "ad_cost_rub": 20_000.0,
                "additional_expenses_rub": 0.0,
                "operating_profit_rub": 80_000.0,
                "ebitda_rub": 80_000.0,
                "net_profit_rub": 80_000.0,
                "margin_pct": 50.0,
            },
            {
                "month": date(2026, 10, 1),
                "organization_id": "org-a",
                "marketplace": "",
                "account_id": "",
                "revenue_rub": 0.0,
                "commission_rub": 0.0,
                "logistics_rub": 0.0,
                "returns_cost_rub": 0.0,
                "storage_rub": 0.0,
                "other_costs_rub": 0.0,
                "net_accrued_rub": 0.0,
                "cogs_rub": 0.0,
                "gross_profit_rub": 0.0,
                "ad_cost_rub": 0.0,
                "additional_expenses_rub": 10_000.0,
                "operating_profit_rub": -10_000.0,
                "ebitda_rub": -10_000.0,
                "net_profit_rub": -10_000.0,
                "margin_pct": 0.0,
            },
        ]

        self.snapshots: list[dict[str, Any]] = []

    def _org_accounts(self, oid: str, mp: str | None = None) -> set[tuple[str, str]]:
        return {(m, a) for (o, m, a) in self.accounts if o == oid and (mp is None or m == mp)}

    def command(
        self,
        sql: str,
        parameters: dict[str, Any] | None = None,
        settings: dict[str, Any] | None = None,
    ) -> None:
        del settings
        params = parameters or {}
        self.commands.append((sql, params))
        if "INSERT INTO mrt_balance_sheet_monthly" in sql:
            self.snapshots = [
                s
                for s in self.snapshots
                if not (
                    s["organization_id"] == params["organization_id"]
                    and s["snapshot_month"] == params["snapshot_month"]
                )
            ]
            self.snapshots.append(dict(params))

    def query(
        self,
        sql: str,
        parameters: dict[str, Any] | None = None,
        settings: dict[str, Any] | None = None,
    ) -> _FakeResult:
        del settings
        params = parameters or {}
        self.queries.append((sql, params))
        oid = str(params.get("oid", ""))

        if "FROM system.tables" in sql:
            tbl = str(params.get("tbl", ""))
            cnt = 1 if (tbl == "raw_ym_bank_orders" and self.has_raw_ym_bank_orders) else 0
            return _FakeResult(["cnt"], [(cnt,)])

        if "FROM sys_marketplace_connection" in sql:
            return _FakeResult(["cnt"], [(1,)])

        if "FROM dim_account" in sql and "SELECT marketplace, account_id, title" in sql:
            rows = [(m, a, t) for (o, m, a), t in sorted(self.accounts.items()) if o == oid]
            return _FakeResult(["marketplace", "account_id", "title"], rows)

        if "FROM dim_org_accounting_settings" in sql:
            s = self.org_settings.get(oid)
            if not s:
                return _FakeResult(
                    [
                        "cogs_method",
                        "ebitda_multiplier",
                        "headcount",
                        "payroll_monthly_rub",
                        "tax_reserve_rate_pct",
                    ],
                    [],
                )
            return _FakeResult(
                [
                    "cogs_method",
                    "ebitda_multiplier",
                    "headcount",
                    "payroll_monthly_rub",
                    "tax_reserve_rate_pct",
                ],
                [
                    (
                        s["cogs_method"],
                        s["ebitda_multiplier"],
                        s["headcount"],
                        s["payroll_monthly_rub"],
                        s["tax_reserve_rate_pct"],
                    )
                ],
            )

        if "FROM dim_cash_account" in sql:
            rows = [
                (r["cash_account_id"], r["opening_balance_rub"], r["opening_date"])
                for r in self.cash_accounts
                if r["organization_id"] == oid and r["is_deleted"] == 0 and r["is_active"] == 1
            ]
            return _FakeResult(["cash_account_id", "opening_balance_rub", "opening_date"], rows)

        if "FROM fct_cashflow_operation" in sql:
            cids = set(params.get("cids", []))
            if "sum(amount_rub) AS net_ops" in sql:
                as_of = params["as_of"]
                total = sum(
                    r["amount_rub"]
                    for r in self.cashflow_ops
                    if r["organization_id"] == oid
                    and r["is_deleted"] == 0
                    and r["op_date"] <= as_of
                    and r["cash_account_id"] in cids
                )
                return _FakeResult(["net_ops"], [(total,)])
            if "SELECT category, marketplace, account_id, amount_rub" in sql:
                as_of = params["as_of"]
                rows = [
                    (r["category"], r["marketplace"], r["account_id"], r["amount_rub"])
                    for r in self.cashflow_ops
                    if r["organization_id"] == oid
                    and r["is_deleted"] == 0
                    and r["op_date"] <= as_of
                    and r["amount_rub"] < 0
                ]
                return _FakeResult(["category", "marketplace", "account_id", "amount_rub"], rows)
            if "SELECT category_group, marketplace, account_id, amount_rub" in sql:
                dfrom = params["dfrom"]
                dto = params["dto"]
                rows = [
                    (r["category_group"], r["marketplace"], r["account_id"], r["amount_rub"])
                    for r in self.cashflow_ops
                    if r["organization_id"] == oid
                    and r["is_deleted"] == 0
                    and dfrom <= r["op_date"] <= dto
                    and r["cash_account_id"] in cids
                ]
                return _FakeResult(
                    ["category_group", "marketplace", "account_id", "amount_rub"], rows
                )

        if "FROM raw_marketplace_balance" in sql:
            mp = "wb" if "marketplace = 'wb'" in sql else "ozon"
            as_of = params["as_of"]
            aids = set(params.get("aids", []))
            allowed = {a for m, a in self._org_accounts(oid, mp)} & aids
            latest_by_aid: dict[str, dict[str, Any]] = {}
            for r in self.raw_marketplace_balance:
                if r["marketplace"] != mp or r["account_id"] not in allowed:
                    continue
                if r["snapshot_ts"].date() > as_of:
                    continue
                prev = latest_by_aid.get(r["account_id"])
                if prev is None or r["snapshot_ts"] > prev["snapshot_ts"]:
                    latest_by_aid[r["account_id"]] = r
            if mp == "wb":
                rows = [
                    (aid, r["balance"], r["for_withdraw"], r["snapshot_ts"])
                    for aid, r in latest_by_aid.items()
                ]
                return _FakeResult(["account_id", "balance", "for_withdraw", "latest_ts"], rows)
            rows = [(aid, r["balance"], r["snapshot_ts"]) for aid, r in latest_by_aid.items()]
            return _FakeResult(["account_id", "balance", "latest_ts"], rows)

        if "FROM raw_ozon_finance_balance" in sql:
            as_of = params["as_of"]
            aids = set(params.get("aids", []))
            allowed = {a for _, a in self._org_accounts(oid, "ozon")} & aids
            latest_by_aid: dict[str, dict[str, Any]] = {}
            for r in self.raw_ozon_finance_balance:
                if r["account_id"] not in allowed or r["day"] > as_of:
                    continue
                prev = latest_by_aid.get(r["account_id"])
                if prev is None or r["day"] > prev["day"]:
                    latest_by_aid[r["account_id"]] = r
            rows = [(aid, r["closing_balance"], r["day"]) for aid, r in latest_by_aid.items()]
            return _FakeResult(["account_id", "closing_balance", "latest_day"], rows)

        if "FROM raw_ym_agent_reports" in sql:
            aids = set(params.get("aids", []))
            allowed = {a for _, a in self._org_accounts(oid, "ym")} & aids
            rows = [
                (
                    r["account_id"],
                    r["period_month"],
                    r["contract_number"],
                    r["payable_rub"],
                    r["transferred_rub"],
                )
                for r in self.raw_ym_agent_reports
                if r["organization_id"] == oid and r["account_id"] in allowed
            ]
            return _FakeResult(
                ["account_id", "period_month", "contract_number", "payable_rub", "transferred_rub"],
                rows,
            )

        if "FROM mrt_finance_daily" in sql:
            if "marketplace = 'wb'" in sql:
                as_of = params["as_of"]
                aids = set(params.get("aids", []))
                allowed = {a for _, a in self._org_accounts(oid, "wb")} & aids
                latest_wb: dict[str, dict[str, Any]] = {}
                for r in self.mrt_finance_daily:
                    if (
                        r["marketplace"] == "wb"
                        and r["account_id"] in allowed
                        and r["day"] <= as_of
                        and r["closing_balance"] is not None
                    ):
                        prev = latest_wb.get(r["account_id"])
                        if prev is None or r["day"] > prev["day"]:
                            latest_wb[r["account_id"]] = r
                rows = [
                    (aid, r["closing_balance"], r["for_withdraw"], r["day"])
                    for aid, r in latest_wb.items()
                ]
                return _FakeResult(
                    ["account_id", "closing_balance", "for_withdraw", "latest_day"], rows
                )
            if "marketplace = 'ym'" in sql:
                as_of = params["as_of"]
                aids = set(params.get("aids", []))
                allowed = {a for _, a in self._org_accounts(oid, "ym")} & aids
                rows = [
                    (r["account_id"], r["day"], r["net_accrued"], r["payouts"])
                    for r in self.mrt_finance_daily
                    if r["marketplace"] == "ym" and r["account_id"] in allowed and r["day"] <= as_of
                ]
                return _FakeResult(["account_id", "day", "net_accrued", "payouts"], rows)
            # PnlService Ozon financing adjustment query
            return _FakeResult(["month", "account_id", "adjustment"], [])

        if "FROM raw_ym_finance" in sql:
            as_of = params["as_of"]
            aids = set(params.get("aids", []))
            allowed = {a for _, a in self._org_accounts(oid, "ym")} & aids
            rows = [
                (
                    r["account_id"],
                    r["contract_number"],
                    r["bank_order_id"],
                    r["bank_order_date"],
                    r["event_date"],
                    r["bank_order_amount"],
                    r["payout"],
                    r["currency"],
                )
                for r in self.raw_ym_finance
                if r["account_id"] in allowed
                and r["bank_order_id"] != ""
                and (r["bank_order_date"] or r["event_date"]) <= as_of
            ]
            return _FakeResult(
                [
                    "account_id",
                    "contract_number",
                    "bank_order_id",
                    "bank_order_date",
                    "event_date",
                    "bank_order_amount",
                    "payout",
                    "currency",
                ],
                rows,
            )

        if "FROM raw_ym_bank_orders" in sql:
            as_of = params["as_of"]
            aids = set(params.get("aids", []))
            allowed = {a for _, a in self._org_accounts(oid, "ym")} & aids
            rows = [
                (r["account_id"], r["bank_order_id"], r["bank_order_date"], r["amount"])
                for r in self.raw_ym_bank_orders
                if r["account_id"] in allowed and r["bank_order_date"] <= as_of
            ]
            return _FakeResult(["account_id", "bank_order_id", "bank_order_date", "amount"], rows)

        if "FROM dim_supply_batch" in sql:
            as_of = params["as_of"]
            rows = [
                (
                    r["batch_id"],
                    r["marketplace"],
                    r["account_id"],
                    r["product_id"],
                    r["offer_id"],
                    r["stage"],
                    r["qty_remaining"],
                    r["unit_landed_cost_rub"],
                    r["batch_date"],
                )
                for r in self.supply_batches
                if r["organization_id"] == oid and r["is_deleted"] == 0 and r["batch_date"] <= as_of
            ]
            return _FakeResult(
                [
                    "batch_id",
                    "marketplace",
                    "account_id",
                    "product_id",
                    "offer_id",
                    "stage",
                    "qty_remaining",
                    "unit_landed_cost_rub",
                    "batch_date",
                ],
                rows,
            )

        if "FROM dim_offer_cost" in sql:
            rows = [
                (r["offer_id"], r["cost_price_rub"], r["erp_available_qty"], r["erp_intransit_qty"])
                for r in self.dim_offer_cost
                if r["organization_id"] == oid
            ]
            return _FakeResult(
                ["offer_id", "cost_price_rub", "erp_available_qty", "erp_intransit_qty"], rows
            )

        if "FROM mrt_stock_daily" in sql:
            as_of = params["as_of"]
            allowed_accts = self._org_accounts(oid)
            # Compute per-(marketplace, account_id) max(day) <= as_of
            max_days: dict[tuple[str, str], date] = {}
            for r in self.mrt_stock_daily:
                key = (r["marketplace"], r["account_id"])
                if key not in allowed_accts or r["day"] > as_of:
                    continue
                if key not in max_days or r["day"] > max_days[key]:
                    max_days[key] = r["day"]
            grouped: dict[tuple[str, str, str], float] = defaultdict(float)
            for r in self.mrt_stock_daily:
                key = (r["marketplace"], r["account_id"])
                if key in max_days and r["day"] == max_days[key]:
                    grouped[(r["marketplace"], r["account_id"], r["product_id"])] += r["stock_end"]
            rows = [(m, a, p, q) for (m, a, p), q in sorted(grouped.items())]
            return _FakeResult(["marketplace", "account_id", "product_id", "stock_qty"], rows)

        if "FROM dim_product" in sql:
            allowed_accts = self._org_accounts(oid)
            rows = [
                (r["marketplace"], r["account_id"], r["product_id"], r["offer_id"])
                for r in self.dim_product
                if (r["marketplace"], r["account_id"]) in allowed_accts
            ]
            return _FakeResult(["marketplace", "account_id", "product_id", "offer_id"], rows)

        if "FROM v_offer_cost" in sql:
            allowed_accts = self._org_accounts(oid)
            rows = [
                (r["marketplace"], r["account_id"], r["product_id"], r["cost_price_rub"])
                for r in self.v_offer_cost
                if (r["marketplace"], r["account_id"]) in allowed_accts
            ]
            return _FakeResult(["marketplace", "account_id", "product_id", "cost_price_rub"], rows)

        if "FROM dim_financing_instrument" in sql:
            as_of = params["as_of"]
            rows = [
                (
                    r["instrument_id"],
                    r["principal_rub"],
                    r["received_date"],
                    r["term_months"],
                    r["annual_rate_pct"],
                    r["repayment_type"],
                )
                for r in self.financing_instruments
                if r["organization_id"] == oid
                and r["is_deleted"] == 0
                and r["status"] == "active"
                and r["received_date"] <= as_of
            ]
            return _FakeResult(
                [
                    "instrument_id",
                    "principal_rub",
                    "received_date",
                    "term_months",
                    "annual_rate_pct",
                    "repayment_type",
                ],
                rows,
            )

        if "FROM mrt_pnl_monthly" in sql:
            rows_p = [
                (
                    r["month"],
                    r["organization_id"],
                    r["marketplace"],
                    r["account_id"],
                    r["revenue_rub"],
                    r["commission_rub"],
                    r["logistics_rub"],
                    r["returns_cost_rub"],
                    r["storage_rub"],
                    r["other_costs_rub"],
                    r["net_accrued_rub"],
                    r["cogs_rub"],
                    r["gross_profit_rub"],
                    r["ad_cost_rub"],
                    r["additional_expenses_rub"],
                    r["operating_profit_rub"],
                    r["ebitda_rub"],
                    r["net_profit_rub"],
                    r["margin_pct"],
                )
                for r in self.pnl_rows
                if r["organization_id"] == oid
            ]
            return _FakeResult(
                [
                    "month",
                    "organization_id",
                    "marketplace",
                    "account_id",
                    "revenue_rub",
                    "commission_rub",
                    "logistics_rub",
                    "returns_cost_rub",
                    "storage_rub",
                    "other_costs_rub",
                    "net_accrued_rub",
                    "cogs_rub",
                    "gross_profit_rub",
                    "ad_cost_rub",
                    "additional_expenses_rub",
                    "operating_profit_rub",
                    "ebitda_rub",
                    "net_profit_rub",
                    "margin_pct",
                ],
                rows_p,
            )

        if "FROM mrt_balance_sheet_monthly" in sql:
            org_snaps = [s for s in self.snapshots if s["organization_id"] == oid]
            if "SELECT equity_rub" in sql:
                pm = params["pm"]
                matched = [s for s in org_snaps if s["snapshot_month"] == pm]
                return _FakeResult(["equity_rub"], [(matched[0]["equity_rub"],)] if matched else [])
            org_snaps.sort(key=lambda s: s["snapshot_month"], reverse=True)
            cols = [
                "snapshot_month",
                "organization_id",
                "cash_rub",
                "receivable_wb_rub",
                "receivable_ozon_rub",
                "receivable_ym_rub",
                "receivable_total_rub",
                "inventory_mp_rub",
                "inventory_own_rub",
                "inventory_in_transit_rub",
                "inventory_total_rub",
                "total_assets_rub",
                "loans_principal_rub",
                "tax_accrued_rub",
                "tax_paid_rub",
                "tax_payable_rub",
                "vat_payable_rub",
                "accounts_payable_rub",
                "total_liabilities_rub",
                "equity_rub",
                "revenue_12m_rub",
                "ebitda_12m_rub",
                "net_profit_12m_rub",
                "ebitda_multiplier",
                "valuation_rub",
                "headcount",
                "profit_per_employee_rub",
                "payroll_per_employee_rub",
                "credit_load_pct",
                "equity_mom_growth_pct",
                "reconciliation_diff_rub",
                "updated_at",
            ]
            rows = [tuple(s[c] for c in cols) for s in org_snaps]
            return _FakeResult(cols, rows)

        if "SELECT marketplace, account_id FROM dim_account" in sql:
            rows = [(m, a) for (o, m, a) in sorted(self.accounts) if o == oid]
            return _FakeResult(["marketplace", "account_id"], rows)

        return _FakeResult([], [])


def _build_test_app(ch: _FakeBalanceClickHouse) -> FastAPI:
    test_app = FastAPI()
    test_app.include_router(balance_router.router, prefix="/api/v1")
    test_app.dependency_overrides[get_ch_client] = lambda: ch
    test_app.dependency_overrides[get_query_cache] = lambda: None
    return test_app


def _auth_ctx(role: OrgMemberRole, org: str = "org-a") -> AuthContext:
    return AuthContext(
        principal_id="u-test",
        organization_id=org,
        role=role,
        auth_method=AuthMethod.user_key,
        scopes=ROLE_SCOPES[role],
    )


def _read_xlsx_sheets(payload: bytes) -> dict[str, list[list[str]]]:
    sheets: dict[str, list[list[str]]] = {}
    with zipfile.ZipFile(io.BytesIO(payload)) as zf:
        wb_xml = ET.fromstring(zf.read("xl/workbook.xml"))
        ns_main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
        ns_rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
        rels_xml = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
        rel_targets = {rel.attrib["Id"]: rel.attrib["Target"].lstrip("/") for rel in rels_xml}
        shared_strings: list[str] = []
        if "xl/sharedStrings.xml" in zf.namelist():
            sst = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in sst.findall(f"{{{ns_main}}}si"):
                shared_strings.append("".join(si.itertext()))

        for sheet_el in wb_xml.findall(f".//{{{ns_main}}}sheet"):
            name = sheet_el.attrib["name"]
            rid = sheet_el.attrib[f"{{{ns_rel}}}id"]
            target = rel_targets[rid]
            if not target.startswith("xl/"):
                target = f"xl/{target}"
            ws_xml = ET.fromstring(zf.read(target))
            rows: list[list[str]] = []
            for row_el in ws_xml.findall(f".//{{{ns_main}}}row"):
                row_vals: list[str] = []
                for c_el in row_el.findall(f"{{{ns_main}}}c"):
                    t = c_el.attrib.get("t", "")
                    if t == "inlineStr":
                        val = "".join(c_el.itertext())
                    elif t == "s":
                        v_el = c_el.find(f"{{{ns_main}}}v")
                        idx = int(v_el.text) if v_el is not None and v_el.text else 0
                        val = shared_strings[idx] if idx < len(shared_strings) else ""
                    else:
                        v_el = c_el.find(f"{{{ns_main}}}v")
                        val = v_el.text if v_el is not None and v_el.text is not None else ""
                    row_vals.append(val)
                rows.append(row_vals)
            sheets[name] = rows
    return sheets


def test_balance_sheet_consolidated_assets_liabilities_equity_and_kpis() -> None:
    ch = _FakeBalanceClickHouse()
    svc = BalanceSheetService(ch, "org-a")
    bs = svc.get_balance_sheet(as_of=date(2026, 10, 15))

    # Cash: 100,000 + 50,000 (Sep) + 40,000 (Oct 5) - 5,000 (Oct 10) - 2,000 (Oct 12) = 183,000
    assert bs.assets.cash_rub == 183_000.0
    assert bs.assets.cash_scope == "organization_level"

    # Receivables:
    # WB: 25,000 (for_withdraw 18,500)
    # Ozon: 32,000
    # YM: closed Sep (50k - 42k = 8k) + unclosed Oct (30k - 5k - 12k deduplicated) = 21,000
    assert bs.assets.receivable.wb_rub == 25_000.0
    assert bs.assets.receivable.wb_for_withdraw_rub == 18_500.0
    assert bs.assets.receivable.ozon_rub == 32_000.0
    assert bs.assets.receivable.ym_rub == 21_000.0
    assert bs.assets.receivable.total_rub == 78_000.0

    # Inventory:
    # MP warehouse (per-account max(day)): WB 5k + Ozon 8k + YM 6k = 19,000
    # Own warehouse: batch b-own-1 30*400 (12,000) + ART-ERP-ONLY fallback 10*300 (3,000) = 15,000
    # In transit: batch b-tr-1 10*800 (8,000) + ART-WB erp_intransit fallback 5*500 (2,500) = 10,500
    assert bs.assets.inventory.mp_warehouse_rub == 19_000.0
    assert bs.assets.inventory.own_warehouse_rub == 15_000.0
    assert bs.assets.inventory.in_transit_rub == 10_500.0
    assert bs.assets.inventory.total_rub == 44_500.0

    # Total Assets = 183,000 + 78,000 + 44,500 = 305,500
    assert bs.assets.total_assets_rub == 305_500.0

    # Liabilities:
    # Loan remaining principal as of 2026-10-15: 120k - 10k = 110,000
    sched = build_repayment_schedule(
        Decimal("120000"), date(2026, 9, 1), 12, Decimal("12"), "differentiated"
    )
    expected_loan = float(
        remaining_principal_as_of(sched, date(2026, 9, 1), Decimal("120000"), date(2026, 10, 15))
    )
    assert expected_loan == 110_000.0
    assert bs.liabilities.loans_principal_rub == 110_000.0
    assert bs.liabilities.loans_scope == "organization_level"
    assert bs.liabilities.tax_accrued_rub == 0.0
    assert bs.liabilities.tax_paid_rub == 5_000.0
    assert bs.liabilities.vat_paid_rub == 2_000.0
    assert bs.liabilities.tax_payable_rub == 0.0
    assert bs.liabilities.vat_payable_rub == 0.0
    assert bs.liabilities.total_liabilities_rub == 110_000.0

    # Equity = 305,500 - 110,000 = 195,500
    assert bs.equity.equity_rub == 195_500.0
    assert bs.reconciliation.balance_equation_diff_rub == 0.0

    # Capital KPIs:
    # 12m Revenue = 100k + 200k = 300k
    # 12m EBITDA = 40k + 80k - 10k = 110k
    # 12m Net Profit = 110k
    # Valuation = 110k * 3.0 = 330k
    assert bs.kpis.revenue_12m_rub == 300_000.0
    assert bs.kpis.ebitda_12m_rub == 110_000.0
    assert bs.kpis.net_profit_12m_rub == 110_000.0
    assert bs.kpis.ebitda_multiplier == 3.0
    assert bs.kpis.valuation_rub == 330_000.0
    assert bs.kpis.credit_load_pct == round((110_000.0 / 305_500.0) * 100.0, 2)
    assert bs.kpis.headcount == 5
    assert bs.kpis.net_profit_12m_per_employee_rub == 22_000.0
    assert bs.kpis.payroll_per_employee_rub == 50_000.0

    # Reconciliation checks: balance_identity & cash_dds_sync must be "ok"
    checks = {c.name: c for c in bs.reconciliation.checks}
    assert checks["balance_identity"].status == "ok"
    assert checks["balance_identity"].diff_rub == 0.0
    assert checks["cash_dds_sync"].status == "ok"
    assert checks["cash_dds_sync"].diff_rub == 0.0
    assert "pnl_dds_bridge" in checks


def test_tenancy_scoping_and_per_account_max_day_in_sql() -> None:
    ch = _FakeBalanceClickHouse()
    svc = BalanceSheetService(ch, "org-a")
    bs = svc.get_balance_sheet(as_of=date(2026, 10, 15))

    # Foreign org balances (777k WB, 666k Ozon, 500k YM, 999k cash, 500*9000 stock) must be excluded
    assert bs.assets.total_assets_rub == 305_500.0

    # Verify all raw/mart queries enforce dim_account organization_id scoping
    scoped_tables = (
        "raw_marketplace_balance",
        "raw_ozon_finance_balance",
        "mrt_finance_daily",
        "mrt_stock_daily",
        "raw_ym_finance",
        "raw_ym_agent_reports",
    )
    for tbl in scoped_tables:
        tbl_queries = [
            (sql, p)
            for sql, p in ch.queries
            if tbl in sql and "details['loans_and_factoring']" not in sql
        ]
        assert tbl_queries, f"Expected query against {tbl}"
        for sql, params in tbl_queries:
            assert "dim_account FINAL" in sql, f"{tbl} missing dim_account scoping: {sql}"
            assert "organization_id" in sql
            assert params.get("oid") == "org-a"


def test_4_mode_marketplace_parity_and_fallbacks() -> None:
    ch = _FakeBalanceClickHouse()
    # Test fallback paths when primary WB/Ozon balance tables are empty and YM has no agent report
    ch.raw_marketplace_balance = [
        {
            "marketplace": "ozon",
            "account_id": "oz-1",
            "snapshot_ts": datetime(2026, 10, 14, 10, 0, 0),
            "balance": 19_500.0,
            "for_withdraw": None,
        }
    ]
    ch.raw_ozon_finance_balance = []
    ch.raw_ym_agent_reports = []
    ch.mrt_finance_daily.append(
        {
            "marketplace": "wb",
            "account_id": "wb-1",
            "day": date(2026, 10, 14),
            "net_accrued": 0.0,
            "payouts": None,
            "closing_balance": 14_200.0,
            "for_withdraw": 11_000.0,
        }
    )

    svc = BalanceSheetService(ch, "org-a")

    wb_bs = svc.get_balance_sheet(as_of=date(2026, 10, 15), marketplace="wb")
    assert wb_bs.assets.receivable.wb_rub == 14_200.0
    assert wb_bs.assets.receivable.ozon_rub == 0.0
    assert wb_bs.assets.receivable.ym_rub == 0.0
    assert wb_bs.assets.inventory.mp_warehouse_rub == 5_000.0
    assert wb_bs.assets.cash_scope == "organization_level"
    assert wb_bs.liabilities.loans_scope == "organization_level"

    oz_bs = svc.get_balance_sheet(as_of=date(2026, 10, 15), marketplace="ozon")
    assert oz_bs.assets.receivable.ozon_rub == 19_500.0
    assert oz_bs.assets.receivable.wb_rub == 0.0
    assert oz_bs.assets.receivable.ym_rub == 0.0
    assert oz_bs.assets.inventory.mp_warehouse_rub == 8_000.0
    for acct in oz_bs.assets.receivable.accounts:
        assert acct.for_withdraw_rub is None
        assert acct.for_withdraw_display == "Не применимо"

    ym_bs = svc.get_balance_sheet(as_of=date(2026, 10, 15), marketplace="ym")
    # Without agent report: sum(net_accrued) - sum(abs(payouts)) - sum(dedup bank orders)
    # = (50k + 20k + 10k) - (42k + 5k) - (42k + 12k) -> test clean non-overlapping days
    assert ym_bs.assets.inventory.mp_warehouse_rub == 6_000.0
    for acct in ym_bs.assets.receivable.accounts:
        assert acct.for_withdraw_rub is None
        assert acct.for_withdraw_display == "Не применимо"

    all_bs = svc.get_balance_sheet(as_of=date(2026, 10, 15), marketplace="all")
    assert all_bs.assets.inventory.mp_warehouse_rub == 19_000.0
    # Zero WB term leakage in generic scope notes / check titles
    text_dump = all_bs.model_dump_json()
    for term in FORBIDDEN_WB_TERMS:
        assert term not in text_dump


def test_tax_reserve_fallback_zero_headcount_and_negative_ebitda_valuation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PNL_REALIZATION_TAX_ENABLED", "false")
    ch = _FakeBalanceClickHouse()
    ch.org_settings["org-a"]["tax_reserve_rate_pct"] = 8.0
    # Make EBITDA negative to verify valuation floors at 0.0
    for row in ch.pnl_rows:
        row["ebitda_rub"] = -5_000.0
        row["net_profit_rub"] = -5_000.0

    svc = BalanceSheetService(ch, "org-a")
    bs = svc.get_balance_sheet(as_of=date(2026, 10, 15), headcount=0, ebitda_multiplier=4.0)

    # Tax base = 100k + 200k = 300k -> 8% = 24,000 accrued; paid = 5,000 -> payable = 19,000
    assert bs.liabilities.tax_accrued_rub == 24_000.0
    assert bs.liabilities.tax_paid_rub == 5_000.0
    assert bs.liabilities.tax_payable_rub == 19_000.0
    assert bs.liabilities.total_liabilities_rub == 110_000.0 + 19_000.0
    assert bs.kpis.valuation_rub == 0.0
    assert bs.kpis.headcount == 0
    assert bs.kpis.net_profit_12m_per_employee_rub is None
    assert bs.kpis.net_profit_monthly_per_employee_rub is None
    assert bs.kpis.payroll_per_employee_rub is None


def test_mp_warehouse_batch_fallback_when_stock_mart_empty() -> None:
    ch = _FakeBalanceClickHouse()
    ch.mrt_stock_daily = []
    ch.supply_batches.append(
        {
            "batch_id": "b-mp-oz",
            "organization_id": "org-a",
            "marketplace": "ozon",
            "account_id": "oz-1",
            "product_id": "2001",
            "offer_id": "ART-OZ",
            "stage": "mp_warehouse",
            "qty_remaining": 12.0,
            "unit_landed_cost_rub": 950.0,
            "batch_date": date(2026, 10, 10),
            "is_deleted": 0,
        }
    )
    svc = BalanceSheetService(ch, "org-a")
    bs = svc.get_balance_sheet(as_of=date(2026, 10, 15))
    assert bs.assets.inventory.mp_warehouse_rub == 11_400.0


def test_snapshot_persistence_history_and_mom_growth() -> None:
    ch = _FakeBalanceClickHouse()
    svc = BalanceSheetService(ch, "org-a")

    sep_snap = svc.create_snapshot(as_of=date(2026, 9, 30))
    assert sep_snap.snapshot_month == date(2026, 9, 1)

    oct_bs = svc.get_balance_sheet(as_of=date(2026, 10, 15))
    assert oct_bs.equity.equity_prev_month_rub == sep_snap.equity_rub
    assert oct_bs.equity.equity_mom_growth_rub == pytest.approx(
        round(oct_bs.equity.equity_rub - sep_snap.equity_rub, 2)
    )

    history = svc.list_history()
    assert len(history.items) == 1
    assert history.items[0].snapshot_month == date(2026, 9, 1)


def test_api_rbac_401_403_200_and_xlsx_export(monkeypatch: pytest.MonkeyPatch) -> None:
    ch = _FakeBalanceClickHouse()
    test_app = _build_test_app(ch)
    client = TestClient(test_app)

    # 1. Unauthenticated -> 401 before validation on all routes
    for method, path in (
        ("GET", "/api/v1/balance"),
        ("POST", "/api/v1/balance/snapshot"),
        ("GET", "/api/v1/balance/history"),
        ("GET", "/api/v1/balance/export.xlsx"),
    ):
        resp = client.request(method, path, json={})
        assert resp.status_code == 401, (method, path, resp.text)

    # 2. Manager / Analyst / Viewer -> 403
    import app.core.auth as auth_module

    for role in (OrgMemberRole.viewer, OrgMemberRole.analyst, OrgMemberRole.manager):
        monkeypatch.setattr(
            auth_module, "resolve_auth_context", lambda *a, _r=role, **k: _auth_ctx(_r)
        )
        for method, path in (
            ("GET", "/api/v1/balance"),
            ("POST", "/api/v1/balance/snapshot"),
            ("GET", "/api/v1/balance/history"),
            ("GET", "/api/v1/balance/export.xlsx"),
        ):
            resp = client.request(method, path, headers={"X-API-Key": "k"}, json={})
            assert resp.status_code == 403, (role, method, path, resp.text)

    # 3. Admin & Owner -> 200 and valid 4-sheet XLSX
    for role in (OrgMemberRole.admin, OrgMemberRole.owner):
        monkeypatch.setattr(
            auth_module, "resolve_auth_context", lambda *a, _r=role, **k: _auth_ctx(_r)
        )
        r_get = client.get(
            "/api/v1/balance",
            headers={"X-API-Key": "k"},
            params={"as_of": "2026-10-15"},
        )
        assert r_get.status_code == 200, r_get.text
        assert r_get.json()["equity"]["equity_rub"] == 195_500.0

        r_snap = client.post(
            "/api/v1/balance/snapshot",
            headers={"X-API-Key": "k"},
            json={"as_of": "2026-10-15"},
        )
        assert r_snap.status_code == 200, r_snap.text
        assert r_snap.json()["snapshot_month"] == "2026-10-01"

        r_hist = client.get("/api/v1/balance/history", headers={"X-API-Key": "k"})
        assert r_hist.status_code == 200, r_hist.text
        assert len(r_hist.json()["items"]) == 1

    r_xlsx = client.get(
        "/api/v1/balance/export.xlsx",
        headers={"X-API-Key": "k"},
        params={"as_of": "2026-10-15"},
    )
    assert r_xlsx.status_code == 200
    assert r_xlsx.content.startswith(b"PK\x03\x04")
    sheets = _read_xlsx_sheets(r_xlsx.content)
    assert list(sheets.keys()) == [
        "Баланс",
        "Дебиторка МП",
        "Товарные остатки",
        "Сверка P&L-ДДС-Баланс",
    ]
    ar_sheet = sheets["Дебиторка МП"]
    oz_rows = [row for row in ar_sheet if row and row[0] == "Ozon"]
    ym_rows = [row for row in ar_sheet if row and row[0] == "Яндекс Маркет"]
    assert oz_rows and oz_rows[0][4] == "Не применимо"
    assert ym_rows and ym_rows[0][4] == "Не применимо"
    for sheet_name, rows in sheets.items():
        flat = " ".join(" ".join(r) for r in rows)
        for term in FORBIDDEN_WB_TERMS:
            assert term not in flat, (sheet_name, term)


def test_pnl_dds_bridge_exact_ok_fifo_mp_batch_and_optional_ym_bank_orders() -> None:
    ch = _FakeBalanceClickHouse()
    ch.org_settings["org-a"]["cogs_method"] = "fifo"
    ch.supply_batches.append(
        {
            "batch_id": "b-mp-wb-fifo",
            "organization_id": "org-a",
            "marketplace": "wb",
            "account_id": "wb-1",
            "product_id": "1001",
            "offer_id": "ART-WB",
            "stage": "mp_warehouse",
            "qty_remaining": 10.0,
            "unit_landed_cost_rub": 650.0,  # overrides 500.0 flat cost when cogs_method != flat
            "batch_date": date(2026, 10, 1),
            "is_deleted": 0,
        }
    )
    # Test optional raw_ym_bank_orders dedup: BO-OCT-1 in raw_ym_finance, BO-OCT-2 new
    ch.has_raw_ym_bank_orders = True
    ch.raw_ym_bank_orders = [
        {
            "account_id": "ym-1",
            "bank_order_id": "BO-OCT-1",
            "bank_order_date": date(2026, 10, 10),
            "amount": 12_000.0,  # duplicate -> ignored
        },
        {
            "account_id": "ym-1",
            "bank_order_id": "BO-OCT-2",
            "bank_order_date": date(2026, 10, 14),
            "amount": 3_000.0,  # new -> subtracted once
        },
    ]

    svc = BalanceSheetService(ch, "org-a")
    bs_initial = svc.get_balance_sheet(as_of=date(2026, 10, 15))
    # WB MP warehouse now 10*650 = 6,500 (instead of 5,000) + Ozon 8,000 + YM 6,000 = 20,500
    assert bs_initial.assets.inventory.mp_warehouse_rub == 20_500.0
    # YM AR: 21,000 - 3,000 (BO-OCT-2) = 18,000 (BO-OCT-1 not double-subtracted!)
    assert bs_initial.assets.receivable.ym_rub == 18_000.0

    # Align P&L October net profit with (dds_operating_net + wc_delta) to verify bridge == 0.0
    expected_net = (
        bs_initial.reconciliation.dds_operating_net_rub
        + bs_initial.reconciliation.working_capital_delta_rub
    )
    ch.pnl_rows = [r for r in ch.pnl_rows if r["month"] != date(2026, 10, 1)]
    ch.pnl_rows.append(
        {
            "month": date(2026, 10, 1),
            "organization_id": "org-a",
            "marketplace": "ozon",
            "account_id": "oz-1",
            "revenue_rub": 200_000.0,
            "commission_rub": 30_000.0,
            "logistics_rub": 10_000.0,
            "returns_cost_rub": 0.0,
            "storage_rub": 2_000.0,
            "other_costs_rub": 0.0,
            "net_accrued_rub": 158_000.0,
            "cogs_rub": 58_000.0,
            "gross_profit_rub": 100_000.0,
            "ad_cost_rub": 20_000.0,
            "additional_expenses_rub": 0.0,
            "operating_profit_rub": expected_net,
            "ebitda_rub": expected_net,
            "net_profit_rub": expected_net,
            "margin_pct": 50.0,
        }
    )
    bs_aligned = svc.get_balance_sheet(as_of=date(2026, 10, 15))
    checks = {c.name: c for c in bs_aligned.reconciliation.checks}
    assert checks["pnl_dds_bridge"].status == "ok"
    assert checks["pnl_dds_bridge"].diff_rub == 0.0
