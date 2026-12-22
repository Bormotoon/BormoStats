"""Black-box acceptance tests for Wave 3 («Финансовый блок "Финдиректор"»).

Exercises the real FastAPI application (``app.main.app``) end-to-end with
offline in-memory ClickHouse doubles across all four marketplace modes
(``wb``, ``ozon``, ``ym``, ``all``):

1. Marketplace parity: ``cogs_method`` (``flat`` / ``fifo`` / ``weighted_avg``)
   on Article Economics and P&L (including returns and partial batch
   write-offs), DDS auto-payouts sync (with deduplication and WB
   ``no_direct_payout_feed`` honesty), and Balance Sheet receivables with zero
   cross-marketplace terminology leakage.
2. Financial accuracy & cross-module accounting identities:
   - DDS identity exact to ``Decimal("0.01")`` across manual ops, CSV/XLSX/1C
     imports, auto-payouts, and loan receipts/payments.
   - Loan accounting split (``bullet_end``, ``annuity``, ``differentiated``):
     interest into P&L below EBITDA, principal + interest into DDS financing,
     principal repayment reducing Balance Sheet loan liability.
   - Balance Sheet identity (``total_assets == total_liabilities + equity``),
     P&L ↔ DDS ↔ Balance bridge, MoM snapshot growth, and capital KPIs.
3. RBAC enforcement across ``Owner``, ``Admin``, ``Manager``, ``Viewer``, and
   unauthenticated callers (``401`` before validation).
4. Multi-sheet XLSX exports (``supplies``, ``cashflow``, ``balance``) and
   additive SQL migration verification (``0076``-``0078``).
"""

from __future__ import annotations

import base64
import io
import json
import re
import zipfile
from collections import defaultdict
from collections.abc import Iterator
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from xml.etree import ElementTree as ET

import pytest
from app.core.auth import ROLE_SCOPES, AuthContext, AuthMethod
from app.core.config import Settings
from app.core.deps import get_app_settings, get_ch_client, get_query_cache
from app.main import app as real_app
from app.models.organization import OrgMemberRole
from app.services.cashflow_service import _build_xlsx_stdlib
from fastapi.testclient import TestClient

from common.financing_math import (
    RepaymentType,
    build_repayment_schedule,
    monthly_interest_for_month,
    remaining_principal_as_of,
)
from tests.fakes import FakeClickHouse
from warehouse import apply_migrations

FORBIDDEN_WB_LEAK_TERMS = ("СПП WB", "склад WB", "штрафы ВБ", "nmID")


class _Wave3AcceptanceCH(FakeClickHouse):
    """Unified offline ClickHouse double supporting Supplies, Economics, P&L, DDS, and Balance."""

    def __init__(self) -> None:
        super().__init__()
        self.org_accounts: dict[tuple[str, str, str], str] = {
            ("org-a", "wb", "wb-1"): "WB Кабинет",
            ("org-a", "ozon", "oz-1"): "Ozon Кабинет",
            ("org-a", "ym", "ym-1"): "YM Кабинет",
            ("org-b", "wb", "wb-b"): "WB Foreign",
        }
        self.settings_rows: dict[str, dict[str, Any]] = {
            "org-a": {
                "organization_id": "org-a",
                "cogs_method": "flat",
                "ebitda_multiplier": 3.0,
                "headcount": 4,
                "payroll_monthly_rub": 200_000.0,
                "tax_reserve_rate_pct": 0.0,
            }
        }
        self.batches: dict[str, dict[str, Any]] = {}
        self.cash_accounts: dict[str, dict[str, Any]] = {}
        self.cashflow_ops: dict[tuple[str, int], dict[str, Any]] = {}
        self.planned_ops: dict[tuple[str, int], dict[str, Any]] = {}
        self.loans: dict[str, dict[str, Any]] = {}
        self.balance_snapshots: list[dict[str, Any]] = []
        self.batch_queries: int = 0

        # Marketplace raw/mart fixtures for December 2026
        self.raw_marketplace_balance: list[dict[str, Any]] = [
            {
                "marketplace": "wb",
                "account_id": "wb-1",
                "snapshot_ts": datetime(2026, 12, 15, 12, 0, 0),
                "balance": 24_000.0,
                "for_withdraw": 19_000.0,
            },
            {
                "marketplace": "wb",
                "account_id": "wb-b",
                "snapshot_ts": datetime(2026, 12, 15, 12, 0, 0),
                "balance": 999_000.0,
                "for_withdraw": 900_000.0,
            },
        ]
        self.raw_ozon_finance_balance: list[dict[str, Any]] = [
            {
                "account_id": "oz-1",
                "day": date(2026, 12, 10),
                "closing_balance": 31_000.0,
                "payouts": -15_000.0,
            },
            {
                "account_id": "oz-1",
                "day": date(2026, 12, 14),
                "closing_balance": 35_000.0,
                "payouts": 0.0,
            },
        ]
        self.raw_ym_agent_reports: list[dict[str, Any]] = [
            {
                "organization_id": "org-a",
                "account_id": "ym-1",
                "contract_number": "C-YM-1",
                "period_month": "2026-11",
                "payable_rub": 40_000.0,
                "transferred_rub": 34_000.0,  # closed AR = 6,000
            }
        ]
        self.raw_ym_finance: list[dict[str, Any]] = [
            {
                "account_id": "ym-1",
                "contract_number": "C-YM-1",
                "bank_order_id": "BO-DEC-1",
                "bank_order_date": date(2026, 12, 8),
                "event_date": date(2026, 12, 8),
                "bank_order_amount": 8_000.0,
                "payout": 0.0,
                "currency": "RUB",
            },
            # Duplicate bank order row on second transaction -> must be deduplicated!
            {
                "account_id": "ym-1",
                "contract_number": "C-YM-1",
                "bank_order_id": "BO-DEC-1",
                "bank_order_date": date(2026, 12, 8),
                "event_date": date(2026, 12, 8),
                "bank_order_amount": 8_000.0,
                "payout": 0.0,
                "currency": "RUB",
            },
        ]
        self.mrt_finance_daily: list[dict[str, Any]] = [
            {
                "day": date(2026, 12, 2),
                "marketplace": "wb",
                "account_id": "wb-1",
                "revenue": 3_000.0,
                "net_accrued": 2_700.0,
                "payouts": None,  # WB has no direct payout feed
                "closing_balance": 24_000.0,
                "for_withdraw": 19_000.0,
                "ads": 0.0,
                "financing": 0.0,
            },
            {
                "day": date(2026, 12, 4),
                "marketplace": "wb",
                "account_id": "wb-1",
                "revenue": -1_000.0,
                "net_accrued": -900.0,
                "payouts": None,
                "closing_balance": 24_000.0,
                "for_withdraw": 19_000.0,
                "ads": 0.0,
                "financing": 0.0,
            },
            {
                "day": date(2026, 12, 10),
                "marketplace": "ozon",
                "account_id": "oz-1",
                "revenue": 0.0,
                "net_accrued": 0.0,
                "payouts": -15_000.0,  # covered by raw_ozon_finance_balance
                "closing_balance": 31_000.0,
                "for_withdraw": None,
                "ads": 0.0,
                "financing": 0.0,
            },
            {
                "day": date(2026, 12, 12),
                "marketplace": "ozon",
                "account_id": "oz-1",
                "revenue": 0.0,
                "net_accrued": 0.0,
                "payouts": -4_000.0,  # fallback Ozon payout
                "closing_balance": 35_000.0,
                "for_withdraw": None,
                "ads": 0.0,
                "financing": 0.0,
            },
            {
                "day": date(2026, 12, 5),
                "marketplace": "ym",
                "account_id": "ym-1",
                "revenue": 2_000.0,
                "net_accrued": 18_000.0,
                "payouts": -2_000.0,
                "closing_balance": None,
                "for_withdraw": None,
                "ads": 0.0,
                "financing": 0.0,
            },
            # Same day as BO-DEC-1: mrt_finance_daily_ym.sql excludes bank_order_id != ''
            {
                "day": date(2026, 12, 8),
                "marketplace": "ym",
                "account_id": "ym-1",
                "revenue": 0.0,
                "net_accrued": 0.0,
                "payouts": 0.0,
                "closing_balance": None,
                "for_withdraw": None,
                "ads": 0.0,
                "financing": 0.0,
            },
        ]
        self.mrt_stock_daily: list[dict[str, Any]] = [
            {
                "day": date(2026, 12, 15),
                "marketplace": "wb",
                "account_id": "wb-1",
                "product_id": "1001",
                "stock_end": 10,
            },
            {
                "day": date(2026, 12, 14),
                "marketplace": "ozon",
                "account_id": "oz-1",
                "product_id": "2001",
                "stock_end": 6,
            },
            {
                "day": date(2026, 12, 13),
                "marketplace": "ym",
                "account_id": "ym-1",
                "product_id": "3001",
                "stock_end": 4,
            },
        ]
        self.pnl_rows: list[dict[str, Any]] = [
            {
                "month": date(2026, 12, 1),
                "organization_id": "org-a",
                "marketplace": "wb",
                "account_id": "wb-1",
                "revenue_rub": 3_000.0,
                "commission_rub": 300.0,
                "logistics_rub": 0.0,
                "returns_cost_rub": 1_000.0,
                "storage_rub": 0.0,
                "other_costs_rub": 0.0,
                "net_accrued_rub": 1_800.0,
                "cogs_rub": 1_000.0,  # 2 net units * 500 flat
                "gross_profit_rub": 800.0,
                "ad_cost_rub": 0.0,
                "additional_expenses_rub": 0.0,
                "operating_profit_rub": 800.0,
                "ebitda_rub": 800.0,
                "net_profit_rub": 800.0,
                "margin_pct": 40.0,
            },
            {
                "month": date(2026, 12, 1),
                "organization_id": "org-a",
                "marketplace": "ozon",
                "account_id": "oz-1",
                "revenue_rub": 0.0,
                "commission_rub": 0.0,
                "logistics_rub": 0.0,
                "returns_cost_rub": 0.0,
                "storage_rub": 0.0,
                "other_costs_rub": 0.0,
                "net_accrued_rub": 0.0,
                "cogs_rub": 0.0,  # +1,000 via raw_ozon_cis_buyouts
                "gross_profit_rub": 0.0,
                "ad_cost_rub": 0.0,
                "additional_expenses_rub": 0.0,
                "operating_profit_rub": 0.0,
                "ebitda_rub": 0.0,
                "net_profit_rub": 0.0,
                "margin_pct": 0.0,
            },
            {
                "month": date(2026, 12, 1),
                "organization_id": "org-a",
                "marketplace": "ym",
                "account_id": "ym-1",
                "revenue_rub": 2_000.0,
                "commission_rub": 100.0,
                "logistics_rub": 70.0,
                "returns_cost_rub": 0.0,
                "storage_rub": 0.0,
                "other_costs_rub": 0.0,
                "net_accrued_rub": 1_830.0,
                "cogs_rub": 1_000.0,  # 2 units * 500 flat
                "gross_profit_rub": 830.0,
                "ad_cost_rub": 0.0,
                "additional_expenses_rub": 0.0,
                "operating_profit_rub": 830.0,
                "ebitda_rub": 830.0,
                "net_profit_rub": 830.0,
                "margin_pct": 41.5,
            },
        ]
        self.responders.append(self._respond)

    @staticmethod
    def _to_ym(d: date | str) -> int:
        dt = d if isinstance(d, date) else date.fromisoformat(str(d)[:10])
        return dt.year * 100 + dt.month

    def _org_accts(self, oid: str, mp: str = "", aid: str = "") -> list[tuple[str, str, str]]:
        return [
            (m, a, t)
            for (o, m, a), t in sorted(self.org_accounts.items())
            if o == oid and (not mp or m == mp) and (not aid or a == aid)
        ]

    def insert(
        self,
        table: str,
        data: Any,
        column_names: Any = (),
        **kwargs: Any,
    ) -> None:
        super().insert(table, data, column_names, **kwargs)
        cols = list(column_names)
        for vals in data:
            rec = dict(zip(cols, vals, strict=True))
            if table == "dim_org_accounting_settings":
                self.settings_rows[str(rec["organization_id"])] = rec
            elif table == "dim_supply_batch":
                self.batches[str(rec["batch_id"])] = rec

    def command(self, sql: str, parameters: dict[str, Any] | None = None, **kwargs: Any) -> None:
        super().command(sql, parameters, **kwargs)
        p = dict(parameters or {})
        if "INSERT INTO dim_cash_account" in sql:
            self.cash_accounts[str(p["cash_account_id"])] = dict(p)
        elif "INSERT INTO fct_cashflow_operation" in sql:
            self.cashflow_ops[(str(p["op_id"]), self._to_ym(p["op_date"]))] = dict(p)
        elif "ALTER TABLE fct_cashflow_operation DELETE" in sql:
            self.cashflow_ops.pop((str(p["op_id"]), int(p["old_ym"])), None)
        elif "INSERT INTO dim_planned_cashflow" in sql:
            self.planned_ops[(str(p["planned_id"]), self._to_ym(p["planned_date"]))] = dict(p)
        elif "ALTER TABLE dim_planned_cashflow DELETE" in sql:
            self.planned_ops.pop((str(p["pid"]), int(p["old_ym"])), None)
        elif "INSERT INTO dim_financing_instrument" in sql:
            self.loans[str(p["instrument_id"])] = dict(p)
        elif "ALTER TABLE dim_supply_batch DELETE" in sql:
            bid = p.get("bid")
            old_ym = p.get("old_ym")
            if bid in self.batches:
                cur_ym = int(self.batches[bid]["batch_date"].strftime("%Y%m"))
                if old_ym is None or cur_ym == old_ym:
                    del self.batches[bid]
        elif "INSERT INTO mrt_balance_sheet_monthly" in sql:
            self.balance_snapshots = [
                s
                for s in self.balance_snapshots
                if not (
                    s["organization_id"] == p["organization_id"]
                    and s["snapshot_month"] == p["snapshot_month"]
                )
            ]
            self.balance_snapshots.append(dict(p))

    def query_row_block_stream(self, sql: str, **kwargs: Any) -> Any:
        class _EmptyStream:
            def __enter__(self) -> _EmptyStream:
                return self

            def __exit__(self, *args: Any) -> None:
                pass

            def __iter__(self) -> Iterator[Any]:
                return iter([])

        return _EmptyStream()

    def _respond(self, sql: str, params: dict[str, Any]) -> list[dict[str, Any]] | None:
        oid = str(params.get("oid") or params.get("organization_id") or "org-a")

        sql_head = sql.lstrip()

        if "FROM system.tables" in sql:
            return [{"cnt": 0}]

        if "FROM sys_marketplace_connection" in sql:
            return [{"cnt": 1}]

        if sql_head.startswith(
            (
                "SELECT marketplace, account_id FROM dim_account",
                "SELECT marketplace,account_id FROM dim_account",
                "SELECT marketplace, account_id, title FROM dim_account",
                "SELECT count() FROM dim_account",
            )
        ):
            mp = str(params.get("mp") or "")
            aid = str(params.get("aid") or "")
            matched = self._org_accts(oid, mp, aid)
            if "count()" in sql:
                return [{"cnt": len(matched)}]
            if "title" in sql:
                return [{"marketplace": m, "account_id": a, "title": t} for m, a, t in matched]
            return [{"marketplace": m, "account_id": a} for m, a, _t in matched]

        if "FROM dim_org_accounting_settings" in sql:
            row = self.settings_rows.get(oid)
            return [row] if row else []

        if "FROM dim_supply_batch" in sql:
            self.batch_queries += 1
            bid = params.get("bid")
            as_of = params.get("as_of")
            rows = [
                r
                for r in self.batches.values()
                if r["organization_id"] == oid
                and int(r.get("is_deleted", 0)) == 0
                and (bid is None or r["batch_id"] == bid)
                and (as_of is None or r["batch_date"] <= as_of)
            ]
            rows.sort(key=lambda r: (r["batch_date"], r["batch_id"]))
            return rows

        if "FROM dim_cash_account" in sql:
            rows = [
                r
                for r in self.cash_accounts.values()
                if r["organization_id"] == oid and int(r.get("is_deleted", 0)) == 0
            ]
            if "is_active = 1" in sql:
                rows = [r for r in rows if int(r.get("is_active", 1)) == 1]
            return rows

        if "FROM fct_cashflow_operation" in sql:
            rows = [
                r
                for r in self.cashflow_ops.values()
                if r["organization_id"] == oid and int(r.get("is_deleted", 0)) == 0
            ]
            cids = params.get("cids")
            if cids is not None:
                cids_set = set(cids)
                rows = [r for r in rows if r["cash_account_id"] in cids_set]
            if "sum(amount_rub) AS net_amount" in sql or "sum(amount_rub) AS net_ops" in sql:
                as_of = params.get("as_of")
                if "net_ops" in sql:
                    total = sum(
                        float(r["amount_rub"])
                        for r in rows
                        if as_of is None or r["op_date"] <= as_of
                    )
                    return [{"net_ops": total}]
                sums: dict[str, float] = {}
                for r in rows:
                    if as_of is not None and r["op_date"] > as_of:
                        continue
                    cid = str(r["cash_account_id"])
                    sums[cid] = sums.get(cid, 0.0) + float(r["amount_rub"])
                return [{"cash_account_id": k, "net_amount": v} for k, v in sums.items()]
            if "SELECT DISTINCT external_ref" in sql:
                return [{"external_ref": r["external_ref"]} for r in rows if r.get("external_ref")]
            if "SELECT category, marketplace, account_id, amount_rub" in sql:
                as_of = params["as_of"]
                return [
                    {
                        "category": r["category"],
                        "marketplace": r["marketplace"],
                        "account_id": r["account_id"],
                        "amount_rub": r["amount_rub"],
                    }
                    for r in rows
                    if r["op_date"] <= as_of and float(r["amount_rub"]) < 0
                ]
            if "SELECT category_group, category, marketplace, account_id, amount_rub" in sql:
                dfrom, dto = params["dfrom"], params["dto"]
                return [
                    {
                        "category_group": r["category_group"],
                        "category": r.get("category", ""),
                        "marketplace": r["marketplace"],
                        "account_id": r["account_id"],
                        "amount_rub": r["amount_rub"],
                    }
                    for r in rows
                    if dfrom <= r["op_date"] <= dto
                ]
            if "op_id = {op_id:String}" in sql:
                return [r for r in rows if r["op_id"] == params["op_id"]]
            if "cash_account_id = {cid:String}" in sql:
                rows = [r for r in rows if r["cash_account_id"] == params["cid"]]
            if "category_group = {cg:String}" in sql:
                rows = [r for r in rows if r["category_group"] == params["cg"]]
            if "marketplace = {mp:String}" in sql:
                rows = [r for r in rows if r["marketplace"] == params["mp"]]
            if "account_id = {aid:String}" in sql:
                rows = [r for r in rows if r["account_id"] == params["aid"]]
            if "source = {src:String}" in sql:
                rows = [r for r in rows if r["source"] == params["src"]]
            return sorted(rows, key=lambda r: (r["op_date"], r["op_id"]), reverse=True)

        if "FROM dim_planned_cashflow" in sql:
            rows = [
                r
                for r in self.planned_ops.values()
                if r["organization_id"] == oid and int(r.get("is_deleted", 0)) == 0
            ]
            if "planned_id = {pid:String}" in sql:
                return [r for r in rows if r["planned_id"] == params["pid"]]
            if "status = {st:String}" in sql:
                rows = [r for r in rows if r["status"] == params["st"]]
            return sorted(rows, key=lambda r: r["planned_date"])

        if "FROM dim_financing_instrument" in sql:
            as_of = params.get("as_of")
            rows = [
                r
                for r in self.loans.values()
                if r["organization_id"] == oid
                and int(r.get("is_deleted", 0)) == 0
                and (as_of is None or (r["status"] == "active" and r["received_date"] <= as_of))
            ]
            if "instrument_id = {iid:String}" in sql:
                return [r for r in rows if r["instrument_id"] == params["iid"]]
            if "status = 'active'" in sql:
                rows = [r for r in rows if r["status"] == "active"]
            return rows

        if "FROM raw_marketplace_balance" in sql:
            mp = "wb" if "marketplace = 'wb'" in sql else "ozon"
            as_of = params["as_of"]
            aids = set(params.get("aids", []))
            allowed = {a for m, a, _ in self._org_accts(oid, mp)} & aids
            latest: dict[str, dict[str, Any]] = {}
            for r in self.raw_marketplace_balance:
                if r["marketplace"] != mp or r["account_id"] not in allowed:
                    continue
                if r["snapshot_ts"].date() > as_of:
                    continue
                prev = latest.get(r["account_id"])
                if prev is None or r["snapshot_ts"] > prev["snapshot_ts"]:
                    latest[r["account_id"]] = r
            if mp == "wb":
                return [
                    {
                        "account_id": aid,
                        "balance": r["balance"],
                        "for_withdraw": r["for_withdraw"],
                        "latest_ts": r["snapshot_ts"],
                    }
                    for aid, r in latest.items()
                ]
            return [
                {"account_id": aid, "balance": r["balance"], "latest_ts": r["snapshot_ts"]}
                for aid, r in latest.items()
            ]

        if "FROM raw_ozon_finance_balance" in sql:
            allowed = {a for _m, a, _ in self._org_accts(oid, "ozon")}
            if "closing_balance" in sql:
                as_of = params["as_of"]
                aids = set(params.get("aids", [])) & allowed
                latest_oz: dict[str, dict[str, Any]] = {}
                for r in self.raw_ozon_finance_balance:
                    if r["account_id"] not in aids or r["day"] > as_of:
                        continue
                    prev = latest_oz.get(r["account_id"])
                    if prev is None or r["day"] > prev["day"]:
                        latest_oz[r["account_id"]] = r
                return [
                    {
                        "account_id": aid,
                        "closing_balance": r["closing_balance"],
                        "latest_day": r["day"],
                    }
                    for aid, r in latest_oz.items()
                ]
            return [
                {"account_id": r["account_id"], "day": r["day"], "payouts": r["payouts"]}
                for r in self.raw_ozon_finance_balance
                if r["account_id"] in allowed and r["payouts"] != 0
            ]

        if "FROM raw_ym_agent_reports" in sql:
            aids = set(params.get("aids", [])) & {a for _, a, _ in self._org_accts(oid, "ym")}
            return [
                r
                for r in self.raw_ym_agent_reports
                if r["organization_id"] == oid and r["account_id"] in aids
            ]

        if "FROM raw_ym_finance" in sql:
            allowed = {a for _, a, _ in self._org_accts(oid, "ym")}
            aids_param = params.get("aids")
            if aids_param is not None:
                allowed &= set(aids_param)
            as_of = params.get("as_of")
            return [
                {
                    "account_id": r["account_id"],
                    "contract_number": r["contract_number"],
                    "bank_order_id": r["bank_order_id"],
                    "bo_date": r["bank_order_date"],
                    "bank_order_date": r["bank_order_date"],
                    "event_date": r["event_date"],
                    "amt": r["bank_order_amount"],
                    "bank_order_amount": r["bank_order_amount"],
                    "payout": r["payout"],
                    "currency": r["currency"],
                }
                for r in self.raw_ym_finance
                if r["account_id"] in allowed
                and r["bank_order_id"] != ""
                and (as_of is None or (r["bank_order_date"] or r["event_date"]) <= as_of)
            ]

        if "FROM mrt_finance_daily" in sql:
            if "AS adjustment" in sql:
                return []
            if "total_net_accrued" in sql:
                if "marketplace = 'wb'" in sql:
                    return [
                        {
                            "account_id": "wb-1",
                            "total_net_accrued": 1800.0,
                            "fin_days": 10,
                            "last_day": date(2026, 12, 10),
                        }
                    ]
                if "marketplace = 'ym'" in sql:
                    return [
                        {
                            "account_id": "ym-1",
                            "total_net_accrued": 1830.0,
                            "fin_days": 10,
                            "last_day": date(2026, 12, 10),
                        }
                    ]
                return []
            if "closing_balance" in sql and "marketplace = 'wb'" in sql:
                return []
            if "payouts IS NOT NULL" in sql:
                mp = (
                    "wb"
                    if "marketplace = 'wb'" in sql
                    else ("ozon" if "marketplace = 'ozon'" in sql else "ym")
                )
                return [
                    {"account_id": r["account_id"], "day": r["day"], "payouts": r["payouts"]}
                    for r in self.mrt_finance_daily
                    if r["marketplace"] == mp and r["payouts"] is not None and r["payouts"] != 0
                ]
            if "SELECT account_id, day, net_accrued, payouts" in sql:
                as_of = params["as_of"]
                aids = set(params.get("aids", [])) & {a for _, a, _ in self._org_accts(oid, "ym")}
                return [
                    {
                        "account_id": r["account_id"],
                        "day": r["day"],
                        "net_accrued": r["net_accrued"],
                        "payouts": r["payouts"],
                    }
                    for r in self.mrt_finance_daily
                    if r["marketplace"] == "ym" and r["account_id"] in aids and r["day"] <= as_of
                ]
            mp_f = str(params.get("mp") or "")
            return [r for r in self.mrt_finance_daily if not mp_f or r["marketplace"] == mp_f]

        if "FROM mrt_pnl_monthly" in sql:
            return [r for r in self.pnl_rows if r["organization_id"] == oid]

        if "FROM mrt_balance_sheet_monthly" in sql:
            snaps = [s for s in self.balance_snapshots if s["organization_id"] == oid]
            if "SELECT equity_rub" in sql:
                pm = params["pm"]
                matched = [s for s in snaps if s["snapshot_month"] == pm]
                return [{"equity_rub": matched[0]["equity_rub"]}] if matched else []
            snaps.sort(key=lambda s: s["snapshot_month"], reverse=True)
            return snaps

        if "FROM mrt_stock_daily" in sql:
            if (
                "argMax" in sql
                or "max_day" in sql
                or "GROUP BY marketplace, account_id, product_id" in sql
            ):
                as_of = params.get("as_of")
                allowed = {(m, a) for m, a, _ in self._org_accts(oid)}
                max_days: dict[tuple[str, str], date] = {}
                for r in self.mrt_stock_daily:
                    k = (r["marketplace"], r["account_id"])
                    if k not in allowed or (as_of is not None and r["day"] > as_of):
                        continue
                    if k not in max_days or r["day"] > max_days[k]:
                        max_days[k] = r["day"]
                grouped: dict[tuple[str, str, str], float] = defaultdict(float)
                for r in self.mrt_stock_daily:
                    k = (r["marketplace"], r["account_id"])
                    if k in max_days and r["day"] == max_days[k]:
                        grouped[(r["marketplace"], r["account_id"], r["product_id"])] += float(
                            r["stock_end"]
                        )
                return [
                    {"marketplace": m, "account_id": a, "product_id": p, "stock_qty": q}
                    for (m, a, p), q in sorted(grouped.items())
                ]
            return []

        if (
            "FROM mrt_ads_daily" in sql
            or "FROM dim_additional_expense" in sql
            or "FROM dim_sku_adjustment" in sql
        ):
            return []

        if "FROM dim_product" in sql:
            if "AS cost" in sql:
                return [{"product_id": "2001", "cost": 500.0, "is_confirmed_zero": 0}]
            return [
                {
                    "marketplace": "wb",
                    "account_id": "wb-1",
                    "product_id": "1001",
                    "pid": "1001",
                    "offer_id": "WB-1",
                    "title": "WB Item",
                    "image_url": "",
                },
                {
                    "marketplace": "ozon",
                    "account_id": "oz-1",
                    "product_id": "2001",
                    "pid": "2001",
                    "offer_id": "OZ-1",
                    "title": "Ozon Item",
                    "image_url": "",
                },
                {
                    "marketplace": "ym",
                    "account_id": "ym-1",
                    "product_id": "3001",
                    "pid": "3001",
                    "offer_id": "YM-1",
                    "title": "YM Item",
                    "image_url": "",
                },
            ]

        if "FROM v_offer_cost" in sql:
            return [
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
                    "cost_price_rub": 500.0,
                },
                {
                    "marketplace": "ym",
                    "account_id": "ym-1",
                    "product_id": "3001",
                    "cost_price_rub": 500.0,
                },
            ]

        if "FROM dim_offer_cost" in sql:
            return [
                {
                    "offer_id": "WB-1",
                    "cost_price_rub": 500.0,
                    "is_confirmed_zero": 0,
                    "erp_available_qty": 0.0,
                    "erp_intransit_qty": 0.0,
                },
                {
                    "offer_id": "OZ-1",
                    "cost_price_rub": 500.0,
                    "is_confirmed_zero": 0,
                    "erp_available_qty": 0.0,
                    "erp_intransit_qty": 0.0,
                },
                {
                    "offer_id": "YM-1",
                    "cost_price_rub": 500.0,
                    "is_confirmed_zero": 0,
                    "erp_available_qty": 0.0,
                    "erp_intransit_qty": 0.0,
                },
            ]

        if "FROM raw_wb_sales_report" in sql:
            if "retail_base" in sql:
                return []
            return [
                {
                    "day": date(2026, 12, 2),
                    "account_id": "wb-1",
                    "payload": json.dumps(
                        {
                            "nm_id": "1001",
                            "sa_name": "WB-1",
                            "srid": "wb-s-1",
                            "rrd_id": 1,
                            "doc_type_name": "Продажа",
                            "supplier_oper_name": "Продажа",
                            "quantity": 3,
                            "retail_price_withdisc_rub": "1000",
                            "retail_amount": "1000",
                            "ppvz_for_pay": "900",
                        }
                    ),
                },
                {
                    "day": date(2026, 12, 4),
                    "account_id": "wb-1",
                    "payload": json.dumps(
                        {
                            "nm_id": "1001",
                            "sa_name": "WB-1",
                            "srid": "wb-s-1",
                            "rrd_id": 2,
                            "doc_type_name": "Возврат",
                            "supplier_oper_name": "Возврат",
                            "quantity": 1,
                            "retail_price_withdisc_rub": "1000",
                            "retail_amount": "1000",
                            "ppvz_for_pay": "900",
                        }
                    ),
                },
            ]

        if "FROM raw_ozon_cis_buyouts" in sql:
            return [
                {
                    "account_id": "oz-1",
                    "day": date(2026, 12, 3),
                    "sku": "2001",
                    "offer_id": "OZ-1",
                    "product_name": "Ozon Item",
                    "seller_price": 1000.0,
                    "quantity": 2,
                    "amount": 1800.0,
                    "payload": json.dumps(
                        {
                            "products": [
                                {
                                    "sku": "2001",
                                    "posting_number": "cis-1",
                                    "offer_id": "OZ-1",
                                    "name": "Ozon Item",
                                    "quantity": 2,
                                    "seller_price_per_instance": 1000,
                                    "amount": 1800,
                                }
                            ]
                        }
                    ),
                    "posting_number": "cis-1",
                    "commission": 200.0,
                    "payout": 1800.0,
                }
            ]

        if "FROM raw_ym_offer_mappings" in sql:
            return [{"account_id": "ym-1", "offer_id": "YM-1", "market_sku": 3001}]

        if "FROM stg_sales AS s FINAL" in sql:
            if "os_qty" in sql:
                return [
                    {
                        "day": date(2026, 12, 5),
                        "account_id": "ym-1",
                        "order_id": "ym-ord-1",
                        "offer_id": "YM-1",
                        "product_id": "3001",
                        "is_return": 0,
                        "qty": 2,
                        "price_gross": 1000.0,
                        "eff_buyer_price": 950.0,
                        "os_qty": 2,
                        "os_rev_share": 1.0,
                        "os_fee": 100.0,
                        "os_acquiring": 20.0,
                        "os_logistics": 50.0,
                        "os_comm_arr": "[]",
                        "commission_pct": None,
                        "acquiring_rub": None,
                        "logistics_rub": None,
                    }
                ]
            mp_filter = str(params.get("mp") or "")
            rows = [
                {
                    "day": date(2026, 12, 2),
                    "marketplace": "wb",
                    "account_id": "wb-1",
                    "product_id": "1001",
                    "offer_id": "WB-1",
                    "order_id": "wb-s-1",
                    "is_return": 0,
                    "qty": 3,
                    "flat_cost": 500.0,
                    "sales_revenue": 3000.0,
                    "returns_amount": 0.0,
                    "net_buyer_revenue": 3000.0,
                    "missing_buyer": 0,
                    "payout_after_commission": 2700.0,
                    "cogs": 1500.0,
                    "missing_costs": 0,
                },
                {
                    "day": date(2026, 12, 4),
                    "marketplace": "wb",
                    "account_id": "wb-1",
                    "product_id": "1001",
                    "offer_id": "WB-1",
                    "order_id": "wb-s-1",
                    "is_return": 1,
                    "qty": 1,
                    "flat_cost": 500.0,
                    "sales_revenue": 0.0,
                    "returns_amount": 1000.0,
                    "net_buyer_revenue": -1000.0,
                    "missing_buyer": 0,
                    "payout_after_commission": -900.0,
                    "cogs": -500.0,
                    "missing_costs": 0,
                },
                {
                    "day": date(2026, 12, 5),
                    "marketplace": "ym",
                    "account_id": "ym-1",
                    "product_id": "3001",
                    "offer_id": "YM-1",
                    "order_id": "ym-ord-1",
                    "is_return": 0,
                    "qty": 2,
                    "flat_cost": 500.0,
                    "sales_revenue": 2000.0,
                    "returns_amount": 0.0,
                    "net_buyer_revenue": 1900.0,
                    "missing_buyer": 0,
                    "payout_after_commission": 1830.0,
                    "cogs": 1000.0,
                    "missing_costs": 0,
                },
            ]
            return [r for r in rows if not mp_filter or r["marketplace"] == mp_filter]

        return None


def _auth_ctx(role: OrgMemberRole, org: str = "org-a") -> AuthContext:
    return AuthContext(
        principal_id="u-accept",
        organization_id=org,
        role=role,
        auth_method=AuthMethod.user_key,
        scopes=ROLE_SCOPES[role],
    )


def _read_xlsx_workbook(payload: bytes) -> dict[str, list[list[str]]]:
    """Parse multi-sheet XLSX using openpyxl when available, else stdlib OOXML XML."""
    assert payload.startswith(b"PK\x03\x04"), "Invalid XLSX zip header"
    try:
        import openpyxl  # type: ignore[import-not-found]

        wb = openpyxl.load_workbook(io.BytesIO(payload), data_only=True)
        out: dict[str, list[list[str]]] = {}
        for name in wb.sheetnames:
            ws = wb[name]
            out[name] = [
                ["" if v is None else str(v) for v in row] for row in ws.iter_rows(values_only=True)
            ]
        return out
    except ModuleNotFoundError:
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
                    vals: list[str] = []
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
                        vals.append(val)
                    rows.append(vals)
                sheets[name] = rows
        return sheets


@pytest.fixture
def acceptance_env(
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[tuple[TestClient, _Wave3AcceptanceCH, Any]]:
    import app.core.auth as auth_module

    ch = _Wave3AcceptanceCH()
    real_app.dependency_overrides[get_ch_client] = lambda: ch
    real_app.dependency_overrides[get_query_cache] = lambda: None
    real_app.dependency_overrides[get_app_settings] = lambda: Settings(
        webhook_secret_key="acceptance-secret",
        bridge_allow_private_targets=True,
    )
    orig_resolve = auth_module.resolve_auth_context

    def set_role(role: OrgMemberRole | None, org: str = "org-a") -> None:
        if role is None:
            monkeypatch.setattr(auth_module, "resolve_auth_context", orig_resolve)
        else:
            monkeypatch.setattr(
                auth_module,
                "resolve_auth_context",
                lambda *_a, _r=role, _o=org, **_k: _auth_ctx(_r, _o),
            )

    set_role(OrgMemberRole.admin)
    try:
        with TestClient(real_app) as client:
            yield client, ch, set_role
    finally:
        auth_module.resolve_auth_context = orig_resolve
        real_app.dependency_overrides.clear()


# ---------------------------------------------------------------------------
# 1. Marketplace Parity (wb, ozon, ym, all)
# ---------------------------------------------------------------------------


def test_acceptance_cogs_method_parity_and_returns_across_all_modes(
    acceptance_env: tuple[TestClient, _Wave3AcceptanceCH, Any],
) -> None:
    client, ch, _set_role = acceptance_env
    headers = {"X-API-Key": "accept-key"}

    # Create landed cost batches across wb, ozon, ym with partial write-off
    batches_payload = [
        # WB: 1 @ 100, 2 @ 200. Sale 3 (500), Return 1 (-200) => FIFO 300, WA 333.33
        {
            "marketplace": "wb",
            "account_id": "wb-1",
            "product_id": "1001",
            "offer_id": "WB-1",
            "batch_date": "2026-11-01",
            "stage": "mp_warehouse",
            "qty_initial": 1,
            "purchase_rub": 100.0,
        },
        {
            "marketplace": "wb",
            "account_id": "wb-1",
            "product_id": "1001",
            "offer_id": "WB-1",
            "batch_date": "2026-11-10",
            "stage": "mp_warehouse",
            "qty_initial": 5,
            "qty_remaining": 2,  # partial write-off already applied
            "purchase_rub": 1000.0,
        },
        # Ozon (2 CIS buyouts): 1 @ 120 + 1 fallback @ 500 => FIFO/WA 620
        {
            "marketplace": "ozon",
            "account_id": "oz-1",
            "product_id": "2001",
            "offer_id": "OZ-1",
            "batch_date": "2026-11-01",
            "stage": "mp_warehouse",
            "qty_initial": 1,
            "purchase_rub": 120.0,
        },
        # YM (2 sales): 2 @ 150 => FIFO/WA 300
        {
            "marketplace": "ym",
            "account_id": "ym-1",
            "product_id": "3001",
            "offer_id": "YM-1",
            "batch_date": "2026-11-01",
            "stage": "mp_warehouse",
            "qty_initial": 2,
            "purchase_rub": 300.0,
        },
    ]
    for bp in batches_payload:
        r = client.post("/api/v1/supplies/batches", headers=headers, json=bp)
        assert r.status_code == 201, r.text

    params_base = {"date_from": "2026-12-01", "date_to": "2026-12-10"}

    # 1a. Default "flat" mode issues ZERO queries to dim_supply_batch and preserves baseline COGS
    ch.batch_queries = 0
    r_econ_flat = client.get("/api/v1/economics", headers=headers, params=params_base)
    r_pnl_flat = client.get("/api/v1/pnl", headers=headers, params=params_base)
    r_daily_flat = client.get("/api/v1/pnl/daily", headers=headers, params=params_base)
    assert r_econ_flat.status_code == 200
    assert r_pnl_flat.status_code == 200
    assert r_daily_flat.status_code == 200
    assert ch.batch_queries == 0
    assert r_econ_flat.json()["cogs_method"] == "flat"
    assert r_daily_flat.json()["cogs_method"] == "flat"
    assert r_econ_flat.json()["total"]["cogs"] == pytest.approx(3000.0, abs=0.01)
    assert round(sum(row["cogs_rub"] for row in r_pnl_flat.json()), 2) == 3000.0

    # 1b. Switch org setting to "fifo" -> inherited across wb/ozon/ym/all
    r_set = client.put("/api/v1/supplies/settings", headers=headers, json={"cogs_method": "fifo"})
    assert r_set.status_code == 200
    assert r_set.json()["cogs_method"] == "fifo"

    expected_fifo = {"wb": 300.0, "ozon": 620.0, "ym": 300.0, "all": 1220.0}
    for mode, exp_cogs in expected_fifo.items():
        q = dict(params_base)
        if mode != "all":
            q["marketplace"] = mode
        e_resp = client.get("/api/v1/economics", headers=headers, params=q)
        p_resp = client.get("/api/v1/pnl", headers=headers, params=q)
        d_resp = client.get("/api/v1/pnl/daily", headers=headers, params=q)
        assert e_resp.status_code == 200
        assert p_resp.status_code == 200
        assert d_resp.status_code == 200
        assert e_resp.json()["cogs_method"] == "fifo"
        assert round(e_resp.json()["total"]["cogs"], 2) == exp_cogs
        assert round(sum(row["cogs_rub"] for row in p_resp.json()), 2) == exp_cogs
        assert round(sum(row["cogs"] for row in d_resp.json()["items"]), 2) == exp_cogs

    # 1c. Explicit "weighted_avg" override (WB 333.33 + OZ 620 + YM 300 = 1253.33)
    e_wa = client.get(
        "/api/v1/economics",
        headers=headers,
        params={**params_base, "cogs_method": "weighted_avg"},
    )
    p_wa = client.get(
        "/api/v1/pnl",
        headers=headers,
        params={**params_base, "cogs_method": "weighted_avg"},
    )
    assert e_wa.status_code == 200 and p_wa.status_code == 200
    assert e_wa.json()["cogs_method"] == "weighted_avg"
    assert round(e_wa.json()["total"]["cogs"], 2) == 1253.33
    assert round(sum(row["cogs_rub"] for row in p_wa.json()), 2) == 1253.33


@pytest.mark.parametrize(
    ("mode", "expected_synced", "expected_ozon", "expected_ym"),
    [
        ("wb", 0, 0, 0),
        ("ozon", 2, 2, 0),
        ("ym", 2, 0, 2),
        ("all", 4, 2, 2),
    ],
)
def test_acceptance_dds_auto_payout_sync_parity_and_dedup(
    acceptance_env: tuple[TestClient, _Wave3AcceptanceCH, Any],
    mode: str,
    expected_synced: int,
    expected_ozon: int,
    expected_ym: int,
) -> None:
    client, _ch, _set_role = acceptance_env
    headers = {"X-API-Key": "accept-key"}

    r1 = client.post(
        "/api/v1/cashflow/sync-payouts",
        headers=headers,
        json={"date_from": "2026-12-01", "date_to": "2026-12-31", "marketplace": mode},
    )
    assert r1.status_code == 200, r1.text
    data = r1.json()
    assert data["synced"] == expected_synced
    assert data["skipped_existing"] == 0

    if mode in ("wb", "all"):
        wb_st = data["by_marketplace"]["wb"]
        assert wb_st["synced"] == 0
        assert wb_st["status"] == "no_direct_payout_feed"
    if mode in ("ozon", "all"):
        assert data["by_marketplace"]["ozon"]["synced"] == expected_ozon
        assert data["by_marketplace"]["ozon"]["total_amount_rub"] == 19000.0
    if mode in ("ym", "all"):
        assert data["by_marketplace"]["ym"]["synced"] == expected_ym
        assert data["by_marketplace"]["ym"]["total_amount_rub"] == 10000.0

    # Operations synced must all be positive inflows
    ops = client.get("/api/v1/cashflow/operations", headers=headers).json()["items"]
    assert len(ops) == expected_synced
    assert all(op["amount_rub"] > 0 and op["source"] == "mp_auto_payout" for op in ops)

    # Re-running sync deduplicates 100% of previously synced payouts
    r2 = client.post(
        "/api/v1/cashflow/sync-payouts",
        headers=headers,
        json={"date_from": "2026-12-01", "date_to": "2026-12-31", "marketplace": mode},
    )
    assert r2.status_code == 200
    assert r2.json()["synced"] == 0
    assert r2.json()["skipped_existing"] == expected_synced


def test_acceptance_balance_receivables_parity_and_no_term_leakage(
    acceptance_env: tuple[TestClient, _Wave3AcceptanceCH, Any],
) -> None:
    client, _ch, _set_role = acceptance_env
    headers = {"X-API-Key": "accept-key"}

    for mp in ("wb", "ozon", "ym", "all"):
        resp = client.get(
            "/api/v1/balance",
            headers=headers,
            params={"as_of": "2026-12-15", "marketplace": mp},
        )
        assert resp.status_code == 200, (mp, resp.text)
        body = resp.json()
        dump = json.dumps(body, ensure_ascii=False)
        for bad_term in FORBIDDEN_WB_LEAK_TERMS:
            assert bad_term not in dump, (mp, bad_term)

        ar = body["assets"]["receivable"]
        if mp == "wb":
            assert ar["wb_rub"] == 24000.0
            assert ar["wb_for_withdraw_rub"] == 19000.0
            assert ar["ozon_rub"] == 0.0 and ar["ym_rub"] == 0.0
        elif mp == "ozon":
            assert ar["ozon_rub"] == 35000.0
            assert ar["wb_rub"] == 0.0 and ar["ym_rub"] == 0.0
            assert all(
                a["for_withdraw_rub"] is None and a["for_withdraw_display"] == "Не применимо"
                for a in ar["accounts"]
            )
        elif mp == "ym":
            # Closed Nov (40k - 34k = 6k) + unclosed Dec (18k - 2k - 8k deduped) = 14k
            assert ar["ym_rub"] == 14000.0
            assert ar["wb_rub"] == 0.0 and ar["ozon_rub"] == 0.0
            assert all(
                a["for_withdraw_rub"] is None and a["for_withdraw_display"] == "Не применимо"
                for a in ar["accounts"]
            )
        else:
            assert ar["wb_rub"] == 24000.0
            assert ar["ozon_rub"] == 35000.0
            assert ar["ym_rub"] == 14000.0
            assert ar["total_rub"] == 73000.0


# ---------------------------------------------------------------------------
# 2. Financial Accuracy & Cross-Module Accounting Identities
# ---------------------------------------------------------------------------


def test_acceptance_dds_identity_with_manual_imports_payouts_and_loans(
    acceptance_env: tuple[TestClient, _Wave3AcceptanceCH, Any],
) -> None:
    client, _ch, _set_role = acceptance_env
    headers = {"X-API-Key": "accept-key"}

    acc_r = client.post(
        "/api/v1/cashflow/accounts",
        headers=headers,
        json={
            "name": "Основной расчётный",
            "kind": "bank",
            "opening_balance_rub": 10000.25,
            "opening_date": "2026-11-01",
        },
    )
    assert acc_r.status_code == 201
    cid = acc_r.json()["cash_account_id"]

    # Manual pre-period (November) + December op
    assert (
        client.post(
            "/api/v1/cashflow/operations",
            headers=headers,
            json={
                "cash_account_id": cid,
                "op_date": "2026-11-20",
                "amount_rub": 5000.10,
                "category_group": "operating",
                "category": "other",
            },
        ).status_code
        == 201
    )
    assert (
        client.post(
            "/api/v1/cashflow/operations",
            headers=headers,
            json={
                "cash_account_id": cid,
                "op_date": "2026-12-03",
                "amount_rub": -1234.56,
                "category_group": "investing",
                "category": "equipment",
            },
        ).status_code
        == 201
    )

    # Statement imports: CSV + XLSX + 1CClientBankExchange
    csv_stmt = (
        "Дата;Сумма;Группа;Статья;Контрагент\n"
        "06.12.2026;15000,75;Операционная;Выплата;Ozon\n"
        "07.12.2026;-2500,30;Операционная;Логистика;СДЭК\n"
    )
    assert (
        client.post(
            "/api/v1/cashflow/operations/import",
            headers=headers,
            json={"content": csv_stmt, "cash_account_id": cid},
        ).json()["imported"]
        == 2
    )

    xlsx_stmt = _build_xlsx_stdlib(
        [
            (
                "Выписка",
                [
                    ["date", "amount", "category_group", "category", "counterparty"],
                    ["2026-12-09", -800.15, "operating", "Налоги", "ИФНС"],
                ],
            )
        ]
    )
    assert (
        client.post(
            "/api/v1/cashflow/operations/import",
            headers=headers,
            json={
                "file_base64": base64.b64encode(xlsx_stmt).decode("ascii"),
                "filename": "bank.xlsx",
                "cash_account_id": cid,
            },
        ).json()["imported"]
        == 1
    )

    stmt_1c = (
        "1CClientBankExchange\n"
        "СекцияДокумент=Платежное поручение\n"
        "Номер=77\n"
        "Дата=11.12.2026\n"
        "Сумма=4000.40\n"
        "ДатаПоступило=11.12.2026\n"
        "Плательщик=ООО Покупатель\n"
        "НазначениеПлатежа=Оплата по счёту\n"
        "КонецДокумента\n"
        "КонецФайла\n"
    )
    assert (
        client.post(
            "/api/v1/cashflow/operations/import",
            headers=headers,
            json={"content": stmt_1c, "cash_account_id": cid},
        ).json()["imported"]
        == 1
    )

    # Auto-payouts sync (Ozon 19k + YM 10k = 29k)
    assert (
        client.post(
            "/api/v1/cashflow/sync-payouts",
            headers=headers,
            json={"date_from": "2026-12-01", "date_to": "2026-12-31", "cash_account_id": cid},
        ).json()["synced"]
        == 4
    )

    # Loan receipt (+50,000) & principal+interest payment (-10,500)
    loan_r = client.post(
        "/api/v1/cashflow/loans",
        headers=headers,
        json={
            "kind": "loan",
            "counterparty": "Банк Партнёр",
            "cash_account_id": cid,
            "principal_rub": 50000.0,
            "received_date": "2026-12-01",
            "term_months": 5,
            "annual_rate_pct": 12.0,
            "repayment_type": "differentiated",
            "record_receipt_in_dds": True,
        },
    )
    assert loan_r.status_code == 201
    assert (
        client.post(
            "/api/v1/cashflow/operations",
            headers=headers,
            json={
                "cash_account_id": cid,
                "op_date": "2026-12-31",
                "amount_rub": -10500.00,
                "category_group": "financing",
                "category": "loan_payment",
            },
        ).status_code
        == 201
    )

    # Verify DDS exact Decimal("0.01") identity on ledger and monthly report
    ops_dec = client.get(
        "/api/v1/cashflow/operations",
        headers=headers,
        params={"date_from": "2026-12-01", "date_to": "2026-12-31"},
    ).json()
    assert ops_dec["reconciliation_ok"] is True
    open_d = Decimal(str(ops_dec["opening_cash_rub"]))
    in_d = Decimal(str(ops_dec["total_inflows_rub"]))
    out_d = Decimal(str(ops_dec["total_outflows_rub"]))
    close_d = Decimal(str(ops_dec["closing_cash_rub"]))
    assert open_d == Decimal("15000.35")
    assert (open_d + in_d - out_d) == close_d

    monthly = client.get(
        "/api/v1/cashflow/monthly",
        headers=headers,
        params={"date_from": "2026-11-01", "date_to": "2026-12-31"},
    ).json()
    for row in [*monthly["months"], monthly["totals"]]:
        assert row["reconciliation_ok"] is True
        r_open = Decimal(str(row["opening_cash_rub"]))
        r_in = Decimal(str(row["total_inflows_rub"]))
        r_out = Decimal(str(row["total_outflows_rub"]))
        r_close = Decimal(str(row["closing_cash_rub"]))
        assert abs((r_open + r_in - r_out) - r_close) == Decimal("0.00")


@pytest.mark.parametrize("repayment_type", ["bullet_end", "annuity", "differentiated"])
def test_acceptance_loan_split_pnl_dds_and_balance_across_schedules(
    acceptance_env: tuple[TestClient, _Wave3AcceptanceCH, Any],
    repayment_type: RepaymentType,
) -> None:
    client, _ch, _set_role = acceptance_env
    headers = {"X-API-Key": "accept-key"}

    acc_r = client.post(
        "/api/v1/cashflow/accounts",
        headers=headers,
        json={"name": "Счёт займов", "opening_balance_rub": 200000.0, "opening_date": "2026-11-01"},
    )
    cid = acc_r.json()["cash_account_id"]

    # Baseline P&L in Dec 2026 before loan
    base_pnl = client.get(
        "/api/v1/pnl", headers=headers, params={"date_from": "2026-12-01", "date_to": "2026-12-31"}
    ).json()
    base_ebitda = round(sum(r["ebitda_rub"] for r in base_pnl), 2)
    base_net = round(sum(r["net_profit_rub"] for r in base_pnl), 2)

    # Create loan received 2026-11-15 -> first installment due 2026-12-15
    loan_r = client.post(
        "/api/v1/cashflow/loans",
        headers=headers,
        json={
            "kind": "loan",
            "counterparty": f"Кредитор {repayment_type}",
            "cash_account_id": cid,
            "principal_rub": 120000.0,
            "received_date": "2026-11-15",
            "term_months": 6,
            "annual_rate_pct": 12.0,
            "repayment_type": repayment_type,
            "record_receipt_in_dds": True,
        },
    )
    assert loan_r.status_code == 201
    loan_id = loan_r.json()["instrument_id"]

    sched_api = client.get(f"/api/v1/cashflow/loans/{loan_id}/schedule", headers=headers).json()[
        "schedule"
    ]
    expected_sched = build_repayment_schedule(
        Decimal("120000"), date(2026, 11, 15), 6, Decimal("12"), repayment_type
    )
    assert len(sched_api) == 6
    inst1 = expected_sched[0]
    assert Decimal(str(sched_api[0]["principal_payment_rub"])) == inst1.principal_payment_rub
    assert Decimal(str(sched_api[0]["interest_payment_rub"])) == inst1.interest_payment_rub
    assert Decimal(str(sched_api[0]["total_payment_rub"])) == inst1.total_payment_rub

    # 1) Receipt enters DDS financing inflow (+120k)
    nov_monthly = client.get(
        "/api/v1/cashflow/monthly",
        headers=headers,
        params={"date_from": "2026-11-01", "date_to": "2026-11-30"},
    ).json()["months"][0]
    assert nov_monthly["financing_inflows_rub"] == 120000.0

    # 2) Payment calendar in Dec 2026 reflects full principal + interest financing outflow
    cal_resp = client.get(
        "/api/v1/cashflow/calendar",
        headers=headers,
        params={"horizon_days": 30, "as_of_date": "2026-12-01", "include_loans": True},
    )
    assert cal_resp.status_code == 200, cal_resp.text
    cal = cal_resp.json()
    dec15_events = [
        ev
        for day_row in cal["daily_projection"]
        if day_row["day"] == "2026-12-15"
        for ev in day_row["events"]
    ]
    assert any(
        ev["category_group"] == "financing"
        and Decimal(str(ev["amount_rub"])) == -inst1.total_payment_rub
        for ev in dec15_events
    )

    # 3) P&L: ONLY interest flows into P&L below EBITDA (EBITDA unchanged)
    pnl_with_loan = client.get(
        "/api/v1/pnl",
        headers=headers,
        params={"date_from": "2026-12-01", "date_to": "2026-12-31"},
    ).json()
    new_ebitda = round(sum(r["ebitda_rub"] for r in pnl_with_loan), 2)
    new_net = round(sum(r["net_profit_rub"] for r in pnl_with_loan), 2)
    total_loan_int = round(sum(r["loan_interest_rub"] for r in pnl_with_loan), 2)
    assert new_ebitda == base_ebitda
    assert Decimal(str(total_loan_int)) == monthly_interest_for_month(
        expected_sched, date(2026, 12, 1)
    )
    assert Decimal(str(round(base_net - new_net, 2))) == inst1.interest_payment_rub

    daily_with_loan = client.get(
        "/api/v1/pnl/daily",
        headers=headers,
        params={"date_from": "2026-12-01", "date_to": "2026-12-31"},
    ).json()
    dec15_daily = next(it for it in daily_with_loan["items"] if it["day"] == "2026-12-15")
    assert Decimal(str(dec15_daily["loan_interest_rub"])) == inst1.interest_payment_rub

    # 4) Balance Sheet: principal repayment reduces loan liability
    bs_before = client.get(
        "/api/v1/balance", headers=headers, params={"as_of": "2026-12-10"}
    ).json()
    bs_after = client.get("/api/v1/balance", headers=headers, params={"as_of": "2026-12-20"}).json()
    exp_rem_before = float(
        remaining_principal_as_of(
            expected_sched, date(2026, 11, 15), Decimal("120000"), date(2026, 12, 10)
        )
    )
    exp_rem_after = float(
        remaining_principal_as_of(
            expected_sched, date(2026, 11, 15), Decimal("120000"), date(2026, 12, 20)
        )
    )
    assert bs_before["liabilities"]["loans_principal_rub"] == exp_rem_before == 120000.0
    assert bs_after["liabilities"]["loans_principal_rub"] == exp_rem_after
    if repayment_type == "bullet_end":
        assert exp_rem_after == 120000.0
    else:
        assert exp_rem_after < 120000.0
        assert round(exp_rem_before - exp_rem_after, 2) == float(inst1.principal_payment_rub)


def test_acceptance_balance_sheet_identity_bridge_snapshots_and_kpis(
    acceptance_env: tuple[TestClient, _Wave3AcceptanceCH, Any],
) -> None:
    client, _ch, _set_role = acceptance_env
    headers = {"X-API-Key": "accept-key"}

    acc_r = client.post(
        "/api/v1/cashflow/accounts",
        headers=headers,
        json={
            "name": "Базовый счёт",
            "opening_balance_rub": 100000.0,
            "opening_date": "2026-11-01",
        },
    )
    cid = acc_r.json()["cash_account_id"]
    client.post(
        "/api/v1/cashflow/operations",
        headers=headers,
        json={
            "cash_account_id": cid,
            "op_date": "2026-12-05",
            "amount_rub": 25000.0,
            "category_group": "operating",
            "category": "mp_payout",
            "marketplace": "ozon",
            "account_id": "oz-1",
        },
    )
    client.post(
        "/api/v1/cashflow/loans",
        headers=headers,
        json={
            "kind": "loan",
            "counterparty": "Банк",
            "cash_account_id": cid,
            "principal_rub": 60000.0,
            "received_date": "2026-11-10",
            "term_months": 6,
            "annual_rate_pct": 12.0,
            "repayment_type": "differentiated",
            "record_receipt_in_dds": True,
        },
    )

    # Save Nov snapshot first so Dec calculates MoM equity growth
    nov_snap = client.post(
        "/api/v1/balance/snapshot", headers=headers, json={"as_of": "2026-11-30"}
    )
    assert nov_snap.status_code == 200
    assert nov_snap.json()["snapshot_month"] == "2026-11-01"

    dec_bs = client.get("/api/v1/balance", headers=headers, params={"as_of": "2026-12-15"}).json()
    assets = Decimal(str(dec_bs["assets"]["total_assets_rub"]))
    liab = Decimal(str(dec_bs["liabilities"]["total_liabilities_rub"]))
    equity = Decimal(str(dec_bs["equity"]["equity_rub"]))

    # Accounting identity exact to Decimal("0.01")
    assert assets == liab + equity
    assert dec_bs["reconciliation"]["balance_equation_diff_rub"] == 0.0
    checks = {c["name"]: c for c in dec_bs["reconciliation"]["checks"]}
    assert checks["balance_identity"]["status"] == "ok"
    assert checks["cash_dds_sync"]["status"] == "ok"
    assert "pnl_dds_bridge" in checks

    # MoM growth & Capital KPIs
    assert dec_bs["equity"]["equity_prev_month_rub"] == nov_snap.json()["equity_rub"]
    assert dec_bs["equity"]["equity_mom_growth_rub"] == pytest.approx(
        round(dec_bs["equity"]["equity_rub"] - nov_snap.json()["equity_rub"], 2), abs=0.01
    )
    kpis = dec_bs["kpis"]
    assert kpis["ebitda_multiplier"] == 3.0
    assert kpis["valuation_rub"] == pytest.approx(max(0.0, kpis["ebitda_12m_rub"]) * 3.0, abs=0.01)
    assert kpis["credit_load_pct"] == pytest.approx(
        round(
            (dec_bs["liabilities"]["loans_principal_rub"] / dec_bs["assets"]["total_assets_rub"])
            * 100.0,
            2,
        ),
        abs=0.01,
    )
    assert kpis["headcount"] == 4
    assert kpis["payroll_per_employee_rub"] == 50000.0
    assert kpis["net_profit_12m_per_employee_rub"] == pytest.approx(
        round(kpis["net_profit_12m_rub"] / 4.0, 2), abs=0.01
    )


# ---------------------------------------------------------------------------
# 3. RBAC Enforcement (Owner, Admin, Manager, Viewer, Unauthenticated)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path", "payload"),
    [
        ("GET", "/api/v1/cashflow/accounts", None),
        ("POST", "/api/v1/cashflow/accounts", {"name": "A"}),
        ("GET", "/api/v1/cashflow/operations", None),
        ("POST", "/api/v1/cashflow/operations", {"op_date": "2026-12-01", "amount_rub": 100.0}),
        ("POST", "/api/v1/cashflow/operations/import", {"content": "date;amount\n2026-12-01;10"}),
        ("GET", "/api/v1/cashflow/monthly", None),
        ("POST", "/api/v1/cashflow/sync-payouts", {}),
        ("GET", "/api/v1/cashflow/calendar", None),
        ("GET", "/api/v1/cashflow/loans", None),
        (
            "POST",
            "/api/v1/cashflow/loans",
            {
                "counterparty": "B",
                "principal_rub": 1000.0,
                "received_date": "2026-12-01",
                "term_months": 3,
            },
        ),
        ("GET", "/api/v1/cashflow/export.xlsx", None),
        ("GET", "/api/v1/balance", None),
        ("POST", "/api/v1/balance/snapshot", {}),
        ("GET", "/api/v1/balance/history", None),
        ("GET", "/api/v1/balance/export.xlsx", None),
    ],
)
def test_acceptance_rbac_cashflow_loans_and_balance(
    acceptance_env: tuple[TestClient, _Wave3AcceptanceCH, Any],
    method: str,
    path: str,
    payload: dict[str, Any] | None,
) -> None:
    client, _ch, set_role = acceptance_env

    # Unauthenticated -> 401 before body validation
    set_role(None)
    assert client.request(method, path, json={}).status_code == 401

    # Manager and Viewer -> 403
    for denied in (OrgMemberRole.manager, OrgMemberRole.viewer):
        set_role(denied)
        r = client.request(method, path, headers={"X-API-Key": "k"}, json=payload)
        assert r.status_code == 403, (denied, method, path, r.text)

    # Owner and Admin -> 200/201
    for allowed in (OrgMemberRole.owner, OrgMemberRole.admin):
        set_role(allowed)
        r = client.request(method, path, headers={"X-API-Key": "k"}, json=payload)
        expected = (
            201
            if (
                method == "POST"
                and path
                in {
                    "/api/v1/cashflow/accounts",
                    "/api/v1/cashflow/operations",
                    "/api/v1/cashflow/loans",
                }
            )
            else 200
        )
        assert r.status_code == expected, (allowed, method, path, r.text)


def test_acceptance_rbac_supplies_read_vs_write(
    acceptance_env: tuple[TestClient, _Wave3AcceptanceCH, Any],
) -> None:
    client, _ch, set_role = acceptance_env
    batch_body = {"offer_id": "SKU-RBAC", "batch_date": "2026-12-01", "qty_initial": 5}

    # Unauthenticated -> 401
    set_role(None)
    assert client.get("/api/v1/supplies/batches").status_code == 401
    assert client.post("/api/v1/supplies/batches", json={}).status_code == 401

    # Viewer -> 403 on both read and write
    set_role(OrgMemberRole.viewer)
    assert client.get("/api/v1/supplies/batches", headers={"X-API-Key": "k"}).status_code == 403
    assert client.get("/api/v1/supplies/settings", headers={"X-API-Key": "k"}).status_code == 403
    assert client.get("/api/v1/supplies/export.xlsx", headers={"X-API-Key": "k"}).status_code == 403
    assert (
        client.post(
            "/api/v1/supplies/batches", headers={"X-API-Key": "k"}, json=batch_body
        ).status_code
        == 403
    )

    # Manager -> 200 on read, 403 on write
    set_role(OrgMemberRole.manager)
    assert client.get("/api/v1/supplies/batches", headers={"X-API-Key": "k"}).status_code == 200
    assert client.get("/api/v1/supplies/settings", headers={"X-API-Key": "k"}).status_code == 200
    assert client.get("/api/v1/supplies/export.xlsx", headers={"X-API-Key": "k"}).status_code == 200
    assert (
        client.post(
            "/api/v1/supplies/batches", headers={"X-API-Key": "k"}, json=batch_body
        ).status_code
        == 403
    )
    assert (
        client.put(
            "/api/v1/supplies/settings", headers={"X-API-Key": "k"}, json={"cogs_method": "fifo"}
        ).status_code
        == 403
    )
    assert (
        client.patch(
            "/api/v1/supplies/batches/b1", headers={"X-API-Key": "k"}, json={"qty_remaining": 3}
        ).status_code
        == 403
    )
    assert (
        client.delete("/api/v1/supplies/batches/b1", headers={"X-API-Key": "k"}).status_code == 403
    )

    # Admin and Owner -> 200/201 on read and write
    for allowed in (OrgMemberRole.admin, OrgMemberRole.owner):
        set_role(allowed)
        created = client.post(
            "/api/v1/supplies/batches", headers={"X-API-Key": "k"}, json=batch_body
        )
        assert created.status_code == 201
        bid = created.json()["batch_id"]
        assert (
            client.patch(
                f"/api/v1/supplies/batches/{bid}",
                headers={"X-API-Key": "k"},
                json={"qty_remaining": 3},
            ).status_code
            == 200
        )
        assert (
            client.put(
                "/api/v1/supplies/settings",
                headers={"X-API-Key": "k"},
                json={"cogs_method": "flat"},
            ).status_code
            == 200
        )
        assert (
            client.delete(f"/api/v1/supplies/batches/{bid}", headers={"X-API-Key": "k"}).status_code
            == 200
        )


# ---------------------------------------------------------------------------
# 4. Multi-Sheet XLSX Exports & Additive Migrations (0076-0078)
# ---------------------------------------------------------------------------


def test_acceptance_multisheet_xlsx_exports_all_modules(
    acceptance_env: tuple[TestClient, _Wave3AcceptanceCH, Any],
) -> None:
    client, _ch, _set_role = acceptance_env
    headers = {"X-API-Key": "accept-key"}

    # Seed one record per module so workbooks contain data rows
    client.post(
        "/api/v1/supplies/batches",
        headers=headers,
        json={
            "marketplace": "ozon",
            "account_id": "oz-1",
            "offer_id": "OZ-XLSX",
            "batch_date": "2026-12-01",
            "qty_initial": 10,
            "purchase_rub": 2000.0,
        },
    )
    acc = client.post(
        "/api/v1/cashflow/accounts",
        headers=headers,
        json={"name": "Экспорт счёт", "opening_balance_rub": 50000.0, "opening_date": "2026-12-01"},
    ).json()
    client.post(
        "/api/v1/cashflow/operations",
        headers=headers,
        json={
            "cash_account_id": acc["cash_account_id"],
            "op_date": "2026-12-05",
            "amount_rub": 12000.0,
            "category_group": "operating",
            "category": "mp_payout",
            "marketplace": "ozon",
            "account_id": "oz-1",
        },
    )
    client.post(
        "/api/v1/cashflow/loans",
        headers=headers,
        json={
            "kind": "loan",
            "counterparty": "Банк Экспорт",
            "cash_account_id": acc["cash_account_id"],
            "principal_rub": 40000.0,
            "received_date": "2026-12-01",
            "term_months": 4,
            "annual_rate_pct": 12.0,
            "repayment_type": "annuity",
        },
    )

    # 1. Supplies XLSX
    r_sup = client.get(
        "/api/v1/supplies/export.xlsx", headers=headers, params={"marketplace": "ozon"}
    )
    assert r_sup.status_code == 200
    sup_sheets = _read_xlsx_workbook(r_sup.content)
    assert list(sup_sheets.keys()) == ["Партии поставок", "Сводка по этапам", "Настройки учёта"]
    assert any("OZ-XLSX" in " ".join(row) for row in sup_sheets["Партии поставок"])

    # 2. Cashflow XLSX
    r_cf = client.get(
        "/api/v1/cashflow/export.xlsx",
        headers=headers,
        params={"date_from": "2026-12-01", "date_to": "2026-12-31"},
    )
    assert r_cf.status_code == 200
    cf_sheets = _read_xlsx_workbook(r_cf.content)
    assert list(cf_sheets.keys()) == [
        "ДДС по месяцам",
        "Журнал операций",
        "Платёжный календарь",
        "Займы и инвестиции",
    ]
    assert any("Банк Экспорт" in " ".join(row) for row in cf_sheets["Займы и инвестиции"])

    # 3. Balance XLSX
    r_bal = client.get(
        "/api/v1/balance/export.xlsx", headers=headers, params={"as_of": "2026-12-15"}
    )
    assert r_bal.status_code == 200
    bal_sheets = _read_xlsx_workbook(r_bal.content)
    assert list(bal_sheets.keys()) == [
        "Баланс",
        "Дебиторка МП",
        "Товарные остатки",
        "Сверка P&L-ДДС-Баланс",
    ]
    ar_rows = bal_sheets["Дебиторка МП"]
    assert any(r and r[0] == "Ozon" and "Не применимо" in r for r in ar_rows)
    assert any(r and r[0] == "Яндекс Маркет" and "Не применимо" in r for r in ar_rows)

    # Zero WB-specific leakage across all 3 workbooks (except explicit WB row in Balance AR)
    for sheets in (sup_sheets, cf_sheets):
        flat = " ".join(" ".join(r) for rows in sheets.values() for r in rows)
        for bad_term in FORBIDDEN_WB_LEAK_TERMS:
            assert bad_term not in flat


def test_acceptance_cashflow_horizon_days_query_validation(
    acceptance_env: tuple[TestClient, _Wave3AcceptanceCH, Any],
) -> None:
    client, _ch, _set_role = acceptance_env
    headers = {"X-API-Key": "accept-key"}

    for horizon in (30, 60, 90):
        r_cal = client.get(
            "/api/v1/cashflow/calendar",
            headers=headers,
            params={"horizon_days": horizon, "as_of_date": "2026-12-01"},
        )
        assert r_cal.status_code == 200, (horizon, r_cal.text)
        assert r_cal.json()["horizon_days"] == horizon
        assert len(r_cal.json()["daily_projection"]) == horizon + 1

        r_xlsx = client.get(
            "/api/v1/cashflow/export.xlsx",
            headers=headers,
            params={"horizon_days": horizon},
        )
        assert r_xlsx.status_code == 200, (horizon, r_xlsx.text)
        assert r_xlsx.content.startswith(b"PK\x03\x04")

    r_cal_bad = client.get(
        "/api/v1/cashflow/calendar",
        headers=headers,
        params={"horizon_days": 45},
    )
    assert r_cal_bad.status_code == 422

    r_xlsx_bad = client.get(
        "/api/v1/cashflow/export.xlsx",
        headers=headers,
        params={"horizon_days": 45},
    )
    assert r_xlsx_bad.status_code == 422


def test_acceptance_wave3_additive_migrations_and_rollbacks() -> None:
    manifest = apply_migrations.discover_migrations()
    assert apply_migrations.verify_manifest(manifest) == []

    by_version = {m.version: m for m in manifest}
    for version in (
        "0076_supply_batches_landed_cost",
        "0077_cashflow_calendar_and_loans",
        "0078_balance_sheet_snapshots",
    ):
        mig = by_version[version]
        assert mig.destructive is False
        assert mig.rollback_path is not None and mig.rollback_path.is_file()
        assert not re.search(r"\b(DROP|TRUNCATE|MODIFY)\b", mig.sql, re.IGNORECASE)
