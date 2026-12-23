"""P&L data access: additional expenses and monthly P&L view."""

from __future__ import annotations

import calendar
import json
import uuid
from collections import defaultdict
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import structlog
from app.db.ch import PARTITION_LOCAL_FINAL, insert_values_sql, utc_now
from app.models.pnl import (
    AdditionalExpense,
    AdditionalExpenseCreate,
    AdditionalExpenseUpdate,
    PnlRow,
)
from app.services.supply_batch_service import SupplyBatchService
from app.services.tax_settings_service import TaxSettingsService
from app.services.tenancy import filter_active_accounts
from clickhouse_connect.driver import Client
from fastapi import HTTPException

from common.article_economics import AccrualEconomics
from common.cogs_resolver import CogsMethod, InventoryEvent, resolve_cogs_multi_sku
from common.financing_math import build_repayment_schedule, monthly_interest_for_month
from common.fulfillment import expand_fulfillment_filter
from common.ozon_buyouts import parse_buyouts
from common.pnl_tax import TaxProfile, calculate_tax

LOGGER = structlog.get_logger(__name__)

_EXP_COLUMNS: tuple[tuple[str, str], ...] = (
    ("expense_id", "String"),
    ("organization_id", "String"),
    ("category", "String"),
    ("amount_rub", "Float64"),
    ("month", "Date"),
    ("expense_date", "Nullable(Date)"),
    ("description", "String"),
    ("source", "String"),
    ("external_ref", "String"),
    ("created_at", "DateTime"),
    ("updated_at", "DateTime"),
)

_EXP_COLS = ", ".join(name for name, _ in _EXP_COLUMNS)
_EXP_INSERT = insert_values_sql("dim_additional_expense", _EXP_COLUMNS)


class PnlService:
    def __init__(self, ch: Client, organization_id: str) -> None:
        self._ch = ch
        self._org = organization_id
        self._cis_receipts: dict[tuple[str, str], Decimal] = {}

    def list_expenses(self) -> list[AdditionalExpense]:
        rows = self._ch.query(
            f"SELECT {_EXP_COLS} FROM dim_additional_expense FINAL"
            " WHERE organization_id = {oid:String}"
            " ORDER BY month DESC, expense_date DESC, category",
            parameters={"oid": self._org},
        )
        return [_row_to_expense(r) for r in rows.named_results()]

    def get_expense(self, expense_id: str) -> AdditionalExpense | None:
        rows = self._ch.query(
            f"SELECT {_EXP_COLS} FROM dim_additional_expense FINAL"
            " WHERE organization_id = {oid:String} AND expense_id = {eid:String}",
            parameters={"oid": self._org, "eid": expense_id},
        )
        res = list(rows.named_results())
        return _row_to_expense(res[0]) if res else None

    def create_expense(self, data: AdditionalExpenseCreate) -> AdditionalExpense:
        now = utc_now()
        month_val = (
            data.expense_date.strftime("%Y-%m")
            if data.expense_date is not None
            else (data.month or "")
        )
        expense = AdditionalExpense(
            expense_id=str(uuid.uuid4()),
            organization_id=self._org,
            category=data.category,
            amount_rub=data.amount_rub,
            month=month_val,
            expense_date=data.expense_date,
            description=data.description,
            created_at=now,
            updated_at=now,
        )
        self._write(expense)
        return expense

    def update_expense(
        self, expense_id: str, data: AdditionalExpenseUpdate
    ) -> AdditionalExpense | None:
        existing = self.get_expense(expense_id)
        if existing is None:
            return None
        from common.dates_msk import next_updated_at

        now = next_updated_at(existing.updated_at)
        changes = data.model_dump(exclude_none=True)
        if data.expense_date is not None:
            changes["month"] = data.expense_date.strftime("%Y-%m")
        elif (
            data.month is not None
            and existing.expense_date is not None
            and data.month != existing.month
        ):
            raise HTTPException(
                status_code=422, detail="Для переноса дневного расхода укажите expense_date"
            )
        expense = existing.model_copy(
            update={
                **changes,
                "created_at": existing.created_at or now,
                "updated_at": now,
            }
        )
        self._write(expense)
        if expense.month != existing.month:
            # month is part of the replacement key: remove the old key after moving.
            self._ch.command(
                "ALTER TABLE dim_additional_expense DELETE"
                " WHERE organization_id = {oid:String} AND expense_id = {eid:String}"
                " AND month = {month:Date}",
                parameters={"oid": self._org, "eid": expense_id, "month": f"{existing.month}-01"},
                settings={"mutations_sync": 2},
            )
        return expense

    def delete_expense(self, expense_id: str) -> bool:
        existing = self.get_expense(expense_id)
        if existing is None:
            return False
        self._ch.command(
            "ALTER TABLE dim_additional_expense DELETE"
            " WHERE organization_id = {oid:String} AND expense_id = {eid:String}",
            parameters={"oid": self._org, "eid": expense_id},
            settings={"mutations_sync": 2},
        )
        return True

    def get_pnl(
        self,
        date_from: date | None = None,
        date_to: date | None = None,
        marketplace: str = "",
        account_id: str = "",
        fulfillment_model: str = "",
        cogs_method: str | None = None,
    ) -> list[PnlRow]:
        resolved_cogs_method = SupplyBatchService(self._ch, self._org).resolve_cogs_method(
            cogs_method
        )
        allowed_models = expand_fulfillment_filter(fulfillment_model)
        query_params: dict[str, Any] = {"oid": self._org}
        model_filter = ""
        if allowed_models:
            model_filter = (
                " AND marketplace != '' AND fulfillment_model IN {allowed_models:Array(String)}"
            )
            query_params["allowed_models"] = list(allowed_models)
        rows = self._ch.query(
            f"SELECT {_PNL_AGG_COLS} FROM mrt_pnl_monthly AS m FINAL"
            f" WHERE m.organization_id = {{oid:String}}{model_filter}"
            " GROUP BY m.month, m.organization_id, m.marketplace, m.account_id"
            " ORDER BY m.month DESC, m.marketplace",
            parameters=query_params,
            settings=PARTITION_LOCAL_FINAL,
        )
        result = [_row_to_pnl(r) for r in rows.named_results()]
        active_accounts: set[tuple[str, str]] | None = None
        try:
            acct_rows = list(
                self._ch.query(
                    "SELECT marketplace, account_id FROM dim_account FINAL"
                    " WHERE organization_id = {oid:String}",
                    parameters={"oid": self._org},
                ).result_rows
            )
            if acct_rows:
                active_accounts = set(
                    filter_active_accounts(
                        self._ch,
                        [(str(r[0]), str(r[1])) for r in acct_rows],
                        self._org,
                    )
                )
        except Exception:
            active_accounts = None
        result = [
            r
            for r in result
            if (date_from is None or r.month[:7] >= str(date_from)[:7])
            and (date_to is None or r.month[:7] <= str(date_to)[:7])
            and (
                not r.marketplace
                or (
                    (not marketplace or r.marketplace == marketplace)
                    and (not account_id or r.account_id == account_id)
                    and (
                        active_accounts is None or (r.marketplace, r.account_id) in active_accounts
                    )
                )
            )
        ]
        self._apply_financing(result, allowed_models)
        if not allowed_models:
            self._apply_cis(result)
        if resolved_cogs_method in ("fifo", "weighted_avg"):
            self._apply_cogs_method(
                result,
                method=resolved_cogs_method,
                allowed_models=allowed_models,
            )
        self._apply_sku_adjustments(
            result,
            date_from=date_from,
            date_to=date_to,
            marketplace=marketplace,
            account_id=account_id,
            active_accounts=active_accounts,
            allowed_models=allowed_models,
        )
        self._apply_finance_completeness(result, allowed_models)
        self._apply_realization_tax(result, allowed_models)
        self._apply_loan_interest(
            result,
            date_from=date_from,
            date_to=date_to,
            marketplace=marketplace,
            account_id=account_id,
            allowed_models=allowed_models,
        )
        return result

    def _apply_loan_interest(
        self,
        rows: list[PnlRow],
        *,
        date_from: date | None = None,
        date_to: date | None = None,
        marketplace: str = "",
        account_id: str = "",
        allowed_models: tuple[str, ...] = (),
    ) -> None:
        if marketplace or account_id or allowed_models:
            return
        try:
            loan_rows = list(
                self._ch.query(
                    "SELECT instrument_id, principal_rub, received_date, term_months,"
                    " annual_rate_pct, repayment_type"
                    " FROM dim_financing_instrument FINAL"
                    " WHERE organization_id = {oid:String} AND is_deleted = 0"
                    " AND status = 'active'",
                    parameters={"oid": self._org},
                ).named_results()
            )
        except Exception:
            return
        if not loan_rows:
            return

        schedules = []
        for lr in loan_rows:
            try:
                rec_raw = lr.get("received_date")
                if rec_raw is None:
                    continue
                rec_date = (
                    rec_raw if isinstance(rec_raw, date) else date.fromisoformat(str(rec_raw)[:10])
                )
                principal = Decimal(str(lr.get("principal_rub") or 0))
                term_months = int(lr.get("term_months") or 0)
                annual_rate = Decimal(str(lr.get("annual_rate_pct") or 0))
                rep_type = str(lr.get("repayment_type") or "annuity").strip().lower()
                if (
                    principal <= Decimal(0)
                    or term_months < 1
                    or annual_rate < Decimal(0)
                    or rep_type not in ("bullet_end", "annuity", "differentiated")
                ):
                    continue
                schedules.append(
                    build_repayment_schedule(
                        principal_rub=principal,
                        received_date=rec_date,
                        term_months=term_months,
                        annual_rate_pct=annual_rate,
                        repayment_type=rep_type,  # type: ignore[arg-type]
                    )
                )
            except Exception:
                continue
        if not schedules:
            return

        target_months: set[str] = {r.month[:7] for r in rows if len(r.month) >= 7}
        if date_from is not None and date_to is not None and date_from <= date_to:
            cur_m = date_from.replace(day=1)
            end_m = date_to.replace(day=1)
            for _ in range(120):
                if cur_m > end_m:
                    break
                target_months.add(cur_m.strftime("%Y-%m"))
                cur_m = (cur_m.replace(day=28) + date.resolution * 4).replace(day=1)
        if not target_months:
            return

        org_row_by_month: dict[str, PnlRow] = {}
        for r in rows:
            if r.marketplace == "" and len(r.month) >= 7:
                m_key = r.month[:7]
                if m_key not in org_row_by_month or r.account_id == "":
                    org_row_by_month[m_key] = r

        synthesized = False
        for m_str in sorted(target_months):
            try:
                month_start = date.fromisoformat(f"{m_str}-01")
            except ValueError:
                continue
            interest = sum(
                (monthly_interest_for_month(sched, month_start) for sched in schedules),
                Decimal("0.00"),
            ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            if interest <= Decimal("0.00"):
                continue

            org_row = org_row_by_month.get(m_str)
            if org_row is None:
                org_row = PnlRow(
                    month=m_str,
                    organization_id=self._org,
                    marketplace="",
                    account_id="",
                    revenue_rub=0.0,
                    commission_rub=0.0,
                    logistics_rub=0.0,
                    returns_cost_rub=0.0,
                    storage_rub=0.0,
                    other_costs_rub=0.0,
                    net_accrued_rub=0.0,
                    cogs_rub=0.0,
                    gross_profit_rub=0.0,
                    ad_cost_rub=0.0,
                    additional_expenses_rub=0.0,
                    operating_profit_rub=0.0,
                    ebitda_rub=0.0,
                    net_profit_rub=0.0,
                    margin_pct=0.0,
                    organic_revenue_rub=0.0,
                )
                rows.append(org_row)
                org_row_by_month[m_str] = org_row
                synthesized = True

            interest_f = float(interest)
            org_row.loan_interest_rub = round(org_row.loan_interest_rub + interest_f, 2)
            if org_row.profit_before_tax_rub is not None:
                org_row.profit_before_tax_rub = round(org_row.profit_before_tax_rub - interest_f, 2)
            if org_row.net_profit_rub is not None:
                org_row.net_profit_rub = round(org_row.net_profit_rub - interest_f, 2)

        if synthesized:
            rows.sort(
                key=lambda r: (
                    -(int(r.month[:4]) * 100 + int(r.month[5:7])) if len(r.month) >= 7 else 0,
                    r.marketplace,
                    r.account_id,
                )
            )

    def _apply_cogs_method(
        self,
        rows: list[PnlRow],
        *,
        method: CogsMethod,
        allowed_models: tuple[str, ...] = (),
    ) -> None:
        if method == "flat":
            return
        mp_rows = [r for r in rows if r.marketplace]
        if not mp_rows:
            return
        months = sorted({r.month[:7] for r in mp_rows if len(r.month) >= 7})
        if not months:
            return
        start_d = date.fromisoformat(f"{months[0]}-01")
        y_max, m_max = map(int, months[-1].split("-"))
        stop_d = date(y_max, m_max, calendar.monthrange(y_max, m_max)[1])

        lots = SupplyBatchService(self._ch, self._org).load_lots_for_period(stop_d)
        if not lots:
            return

        # FIN-04: replay FIFO/WA chronologically from min(batch_date) so COGS is
        # invariant to date_from; mp_rows loop below applies deltas only to requested months.
        replay_start = min(start_d, min(lot.batch_date for lot in lots))
        accts = sorted({(r.marketplace, r.account_id) for r in mp_rows})
        params: dict[str, Any] = {
            "oid": self._org,
            "start": replay_start,
            "stop": stop_d,
            "accts": accts,
        }
        model_filter = ""
        if allowed_models:
            model_filter = " AND s.fulfillment_model IN {allowed_models:Array(String)}"
            params["allowed_models"] = list(allowed_models)

        prod_offers: dict[tuple[str, str, str], str] = {}
        try:
            for pr in self._ch.query(
                "SELECT marketplace, account_id, toString(product_id) AS pid, offer_id"
                " FROM dim_product FINAL"
                " WHERE (marketplace, account_id) IN {accts:Array(Tuple(String, String))}",
                parameters=params,
            ).named_results():
                off_s = str(pr.get("offer_id") or "").strip()
                if off_s:
                    prod_offers[(str(pr["marketplace"]), str(pr["account_id"]), str(pr["pid"]))] = (
                        off_s
                    )
        except Exception:
            pass

        dim_offer_costs: dict[str, Decimal] = {}
        try:
            for cr in self._ch.query(
                "SELECT offer_id, cost_price_rub FROM dim_offer_cost FINAL"
                " WHERE organization_id = {oid:String}",
                parameters=params,
            ).named_results():
                if cr.get("cost_price_rub") is not None:
                    dim_offer_costs[str(cr["offer_id"]).strip()] = Decimal(
                        str(cr["cost_price_rub"])
                    )
        except Exception:
            pass

        sales_rows: list[dict[str, Any]] = []
        try:
            sales_rows = list(
                self._ch.query(
                    "SELECT s.day AS day, s.marketplace AS marketplace, s.account_id AS account_id,"
                    " toString(s.product_id) AS product_id,"
                    " ifNull(s.offer_id, '') AS offer_id,"
                    " ifNull(toString(s.order_id), '') AS order_id,"
                    " s.is_return AS is_return, s.qty AS qty,"
                    " if(ifNull(oc.cost_price_rub, 0) > 0, oc.cost_price_rub,"
                    "    if({oid:String} = 'default', ifNull(c.cost_price_rub, 0), 0)) AS flat_cost"
                    " FROM stg_sales AS s FINAL"
                    " LEFT JOIN dim_product_cost AS c FINAL"
                    "   ON s.marketplace = c.marketplace AND s.product_id = toString(c.product_id)"
                    " LEFT JOIN v_offer_cost AS oc"
                    "   ON s.marketplace = oc.marketplace AND s.account_id = oc.account_id"
                    "   AND s.product_id = oc.product_id"
                    " WHERE s.day BETWEEN {start:Date} AND {stop:Date}"
                    "   AND (s.marketplace, s.account_id) IN {accts:Array(Tuple(String, String))}"
                    f"{model_filter}",
                    parameters=params,
                ).named_results()
            )
        except Exception:
            sales_rows = []

        events_with_keys: list[tuple[Any, InventoryEvent]] = []
        flat_costs_by_key: dict[Any, Decimal | None] = {}
        flat_totals_by_key: dict[Any, Decimal] = defaultdict(lambda: Decimal(0))

        for sr in sales_rows:
            mp_s = str(sr["marketplace"])
            aid_s = str(sr["account_id"])
            pid_s = str(sr.get("product_id") or "").strip()
            off_s = str(sr.get("offer_id") or "").strip() or prod_offers.get(
                (mp_s, aid_s, pid_s), ""
            )
            ev_d_raw = sr["day"]
            ev_d = (
                ev_d_raw if isinstance(ev_d_raw, date) else date.fromisoformat(str(ev_d_raw)[:10])
            )
            m_str = ev_d.strftime("%Y-%m")
            q_raw = Decimal(str(sr.get("qty") or 0))
            if q_raw == Decimal(0):
                continue
            is_ret = int(sr.get("is_return") or 0) == 1 or q_raw < Decimal(0)
            q_abs = abs(q_raw)
            signed_q = -q_abs if is_ret else q_abs
            flat_c = Decimal(str(sr.get("flat_cost") or 0))
            if flat_c <= Decimal(0) and off_s in dim_offer_costs:
                flat_c = dim_offer_costs[off_s]
            key = (m_str, mp_s, aid_s, off_s or pid_s)
            flat_costs_by_key[key] = flat_c
            flat_totals_by_key[key] += signed_q * flat_c
            events_with_keys.append(
                (
                    key,
                    InventoryEvent(
                        event_date=ev_d,
                        marketplace=mp_s,
                        account_id=aid_s,
                        product_id=pid_s,
                        offer_id=off_s,
                        qty=q_abs,
                        is_return=is_ret,
                        order_id=str(sr.get("order_id") or ""),
                    ),
                )
            )

        if not allowed_models:
            ozon_aids = sorted({aid for mp_c, aid in accts if mp_c == "ozon"})
            for o_aid in ozon_aids:
                try:
                    snaps = list(
                        self._ch.query(
                            "SELECT day, posting_number, sku, offer_id, quantity, payload"
                            " FROM raw_ozon_cis_buyouts FINAL"
                            " WHERE account_id = {aid:String}"
                            " AND day BETWEEN {start:Date} AND {stop:Date}",
                            parameters={"aid": o_aid, "start": replay_start, "stop": stop_d},
                        ).named_results()
                    )
                except Exception:
                    snaps = []
                if not snaps:
                    continue
                cis_items: list[dict[str, Any]] = []
                for sn in snaps:
                    sn_d = sn["day"]
                    ev_d = sn_d if isinstance(sn_d, date) else date.fromisoformat(str(sn_d)[:10])
                    raw_pl = sn.get("payload")
                    if raw_pl and isinstance(raw_pl, str) and raw_pl.strip().startswith("{"):
                        try:
                            for parsed in parse_buyouts(json.loads(raw_pl, parse_float=Decimal)):
                                cis_items.append({**parsed, "day": ev_d})
                            continue
                        except Exception:
                            pass
                    if sn.get("posting_number") and sn.get("sku"):
                        cis_items.append(
                            {
                                "day": ev_d,
                                "posting_number": str(sn["posting_number"]),
                                "sku": str(sn["sku"]),
                                "offer_id": str(sn.get("offer_id") or ""),
                                "quantity": Decimal(str(sn.get("quantity") or 1)),
                            }
                        )
                if not cis_items:
                    continue
                postings = sorted(
                    {str(c["posting_number"]) for c in cis_items if c.get("posting_number")}
                )
                already_dom: set[str] = set()
                if postings:
                    try:
                        found = self._ch.query(
                            "SELECT DISTINCT JSONExtractString(payload, 'unit_number')"
                            " FROM raw_ozon_finance_ops FINAL"
                            " WHERE account_id = {aid:String} AND source = 'accrual_by_day'"
                            " AND JSONExtractString(payload, 'accrued_category') = 'POSTING'"
                            " AND JSONExtractString(payload, 'unit_number')"
                            " IN {postings:Array(String)}",
                            parameters={"aid": o_aid, "postings": postings},
                        ).result_rows
                        already_dom = {str(r[0]) for r in found if r[0]}
                    except Exception:
                        pass
                seen_cis: set[tuple[str, str]] = set()
                for c in cis_items:
                    post_s = str(c["posting_number"])
                    sku_s = str(c["sku"])
                    if post_s in already_dom or (post_s, sku_s) in seen_cis:
                        continue
                    seen_cis.add((post_s, sku_s))
                    off_s = str(c.get("offer_id") or "").strip() or prod_offers.get(
                        ("ozon", o_aid, sku_s), ""
                    )
                    ev_d = c["day"]
                    m_str = ev_d.strftime("%Y-%m")
                    q_c = Decimal(str(c["quantity"]))
                    flat_c = dim_offer_costs.get(off_s, Decimal(0))
                    key = (m_str, "ozon", o_aid, off_s or sku_s)
                    flat_costs_by_key.setdefault(key, flat_c)
                    flat_totals_by_key[key] += q_c * flat_c
                    events_with_keys.append(
                        (
                            key,
                            InventoryEvent(
                                event_date=ev_d,
                                marketplace="ozon",
                                account_id=o_aid,
                                product_id=sku_s,
                                offer_id=off_s,
                                qty=abs(q_c),
                                is_return=(q_c < Decimal(0)),
                                order_id=post_s,
                            ),
                        )
                    )

        if not events_with_keys:
            return

        resolved_map = resolve_cogs_multi_sku(
            events_with_keys,
            lots,
            method=method,
            flat_unit_costs=flat_costs_by_key,
        )
        delta_by_row: dict[tuple[str, str, str], Decimal] = defaultdict(lambda: Decimal(0))
        for key, res in resolved_map.items():
            if res.total_cogs_rub is None:
                continue
            m_str, mp_s, aid_s, _ = key
            delta_by_row[(m_str, mp_s, aid_s)] += flat_totals_by_key[key] - res.total_cogs_rub

        for row in mp_rows:
            delta = delta_by_row.get((row.month[:7], row.marketplace, row.account_id), Decimal(0))
            if delta == Decimal(0):
                continue
            delta_f = float(delta)
            row.cogs_rub = round(row.cogs_rub - delta_f, 2)
            row.gross_profit_rub = round(row.gross_profit_rub + delta_f, 2)
            row.operating_profit_rub = round(row.operating_profit_rub + delta_f, 2)
            row.ebitda_rub = round(row.ebitda_rub + delta_f, 2)
            if row.net_profit_rub is not None:
                row.net_profit_rub = round(row.net_profit_rub + delta_f, 2)
            net_rev = row.revenue_rub - row.returns_cost_rub
            row.margin_pct = (
                round((row.gross_profit_rub / net_rev) * 100.0, 2) if net_rev > 0 else 0.0
            )

    def _apply_sku_adjustments(
        self,
        rows: list[PnlRow],
        *,
        date_from: date | None,
        date_to: date | None,
        marketplace: str,
        account_id: str,
        active_accounts: set[tuple[str, str]] | None,
        allowed_models: tuple[str, ...] = (),
    ) -> None:
        where = [
            "organization_id = {oid:String}",
            "is_deleted = 0",
            "(marketplace, account_id) IN ("
            "SELECT marketplace, account_id FROM dim_account FINAL"
            " WHERE organization_id = {oid:String})",
        ]
        params: dict[str, Any] = {"oid": self._org}
        if date_from is not None:
            where.append("event_date >= {dfrom:Date}")
            params["dfrom"] = date_from
        if date_to is not None:
            where.append("event_date <= {dto:Date}")
            params["dto"] = date_to
        if marketplace:
            where.append("marketplace = {mp:String}")
            params["mp"] = marketplace
        if account_id:
            where.append("account_id = {aid:String}")
            params["aid"] = account_id

        adj_rows: list[dict[str, Any]] = []
        try:
            adj_rows = list(
                self._ch.query(
                    "SELECT formatDateTime(toStartOfMonth(event_date), '%Y-%m') AS m,"
                    " marketplace, account_id, product_id, kind, qty,"
                    " unit_buyout_rub, extra_cost_rub, total_amount_rub"
                    " FROM dim_sku_adjustment FINAL"
                    f" WHERE {' AND '.join(where)}",
                    parameters=params,
                ).named_results()
            )
        except Exception:
            adj_rows = []

        if adj_rows:
            allowed_sku_keys: set[tuple[str, str, str]] | None = None
            ym_allowed_aids: set[str] | None = None
            if allowed_models:
                allowed_sku_keys = set()
                ym_allowed_aids = set()
                try:
                    sales_rows = self._ch.query(
                        "SELECT DISTINCT marketplace, account_id, toString(product_id)"
                        " FROM stg_sales FINAL"
                        " WHERE fulfillment_model IN {allowed_models:Array(String)}"
                        " AND (marketplace, account_id) IN ("
                        "SELECT marketplace, account_id FROM dim_account FINAL"
                        " WHERE organization_id = {oid:String})",
                        parameters={"oid": self._org, "allowed_models": list(allowed_models)},
                    ).result_rows
                    for sr in sales_rows:
                        allowed_sku_keys.add((str(sr[0]), str(sr[1]), str(sr[2])))
                except Exception:
                    allowed_sku_keys = None
                try:
                    from common.fulfillment import normalize_fulfillment_model

                    for c_aid, c_type in self._ch.query(
                        "SELECT account_id, campaign_type FROM raw_ym_campaigns FINAL"
                        " WHERE (marketplace, account_id) IN ("
                        "SELECT marketplace, account_id FROM dim_account FINAL"
                        " WHERE organization_id = {oid:String} AND marketplace = 'ym')",
                        parameters={"oid": self._org},
                    ).result_rows:
                        ym_m = normalize_fulfillment_model(c_type, marketplace="ym") or "FBY"
                        if ym_m in allowed_models:
                            ym_allowed_aids.add(str(c_aid))
                except Exception:
                    ym_allowed_aids = None

            grouped: dict[tuple[str, str, str], dict[str, Decimal]] = {}
            for r in adj_rows:
                m_str = str(r.get("m") or r.get("event_date") or "")[:7]
                if len(m_str) < 7:
                    continue
                mp = str(r["marketplace"])
                aid = str(r["account_id"])
                pid = str(r.get("product_id") or "").strip()
                if active_accounts is not None and (mp, aid) not in active_accounts:
                    continue
                if allowed_models:
                    if mp == "ym":
                        if ym_allowed_aids is not None and aid not in ym_allowed_aids:
                            continue
                    elif allowed_sku_keys is not None and (mp, aid, pid) not in allowed_sku_keys:
                        continue
                bucket = grouped.setdefault(
                    (m_str, mp, aid),
                    {
                        "ext_ad": Decimal(0),
                        "buyout_rev": Decimal(0),
                        "buyout_extra": Decimal(0),
                    },
                )
                kind = str(r.get("kind") or "")
                if kind == "external_ad":
                    bucket["ext_ad"] += Decimal(str(r.get("total_amount_rub") or 0))
                elif kind == "self_buyout":
                    q_v = Decimal(str(r.get("qty") or 0))
                    unit_v = Decimal(str(r.get("unit_buyout_rub") or 0))
                    extra_v = Decimal(str(r.get("extra_cost_rub") or 0))
                    tot_v = Decimal(str(r.get("total_amount_rub") or 0))
                    rev_v = q_v * unit_v
                    if extra_v == Decimal(0) and tot_v > rev_v:
                        extra_v = tot_v - rev_v
                    bucket["buyout_rev"] += rev_v
                    bucket["buyout_extra"] += extra_v

            row_by_key = {
                (r.month[:7], r.marketplace, r.account_id): r for r in rows if r.marketplace
            }
            synthesized = False
            for (m_str, mp, aid), vals in grouped.items():
                row = row_by_key.get((m_str, mp, aid))
                if row is None:
                    row = PnlRow(
                        month=m_str,
                        organization_id=self._org,
                        marketplace=mp,
                        account_id=aid,
                        revenue_rub=0.0,
                        commission_rub=0.0,
                        logistics_rub=0.0,
                        returns_cost_rub=0.0,
                        storage_rub=0.0,
                        other_costs_rub=0.0,
                        net_accrued_rub=0.0,
                        cogs_rub=0.0,
                        gross_profit_rub=0.0,
                        ad_cost_rub=0.0,
                        additional_expenses_rub=0.0,
                        operating_profit_rub=0.0,
                        ebitda_rub=0.0,
                        net_profit_rub=0.0,
                        margin_pct=0.0,
                    )
                    rows.append(row)
                    row_by_key[(m_str, mp, aid)] = row
                    synthesized = True
                ext_ad = float(vals["ext_ad"])
                buyout_rev = float(vals["buyout_rev"])
                buyout_extra = float(vals["buyout_extra"])
                deduction = ext_ad + buyout_extra
                row.external_ad_rub = round(row.external_ad_rub + ext_ad, 2)
                row.self_buyout_revenue_rub = round(row.self_buyout_revenue_rub + buyout_rev, 2)
                row.self_buyout_extra_cost_rub = round(
                    row.self_buyout_extra_cost_rub + buyout_extra, 2
                )
                row.operating_profit_rub = round(row.operating_profit_rub - deduction, 2)
                row.ebitda_rub = round(row.ebitda_rub - deduction, 2)
                if row.net_profit_rub is not None:
                    row.net_profit_rub = round(row.net_profit_rub - deduction, 2)
            if synthesized:
                rows.sort(key=lambda r: (r.month[:7], r.marketplace), reverse=True)

        for row in rows:
            row.organic_revenue_rub = round(row.revenue_rub - row.self_buyout_revenue_rub, 2)
            row.total_ad_spend_rub = round(row.ad_cost_rub + row.external_ad_rub, 2)
            row.total_drr_pct = (
                round((row.total_ad_spend_rub / row.organic_revenue_rub) * 100.0, 2)
                if row.organic_revenue_rub > 0
                else None
            )

    def _apply_finance_completeness(
        self, rows: list[PnlRow], allowed_models: tuple[str, ...] = ()
    ) -> None:
        """Prevent false 0 revenue and phantom loss when mrt_finance_daily is missing."""
        candidate_rows = [
            r for r in rows if r.marketplace and r.revenue_rub == 0.0 and r.net_accrued_rub == 0.0
        ]
        if not candidate_rows:
            return
        sales_by_key: dict[tuple[str, str, str], float] = {}
        try:
            sales_params: dict[str, Any] = {
                "accts": sorted({(r.marketplace, r.account_id) for r in candidate_rows})
            }
            sales_model_filter = ""
            if allowed_models:
                sales_model_filter = " AND fulfillment_model IN {allowed_models:Array(String)}"
                sales_params["allowed_models"] = list(allowed_models)
            sales_rows = self._ch.query(
                "SELECT formatDateTime(toStartOfMonth(day), '%Y-%m') AS m,"
                " marketplace, account_id,"
                " sumIf(price_gross * qty, is_return = 0) AS sales_rev"
                " FROM stg_sales FINAL"
                " WHERE (marketplace, account_id) IN {accts:Array(Tuple(String, String))}"
                f"{sales_model_filter}"
                " GROUP BY m, marketplace, account_id",
                parameters=sales_params,
            ).named_results()
            for sr in sales_rows:
                sales_by_key[(str(sr["m"])[:7], str(sr["marketplace"]), str(sr["account_id"]))] = (
                    float(sr.get("sales_rev") or 0.0)
                )
        except Exception:
            sales_by_key = {}
        incomplete_rows = [
            r
            for r in candidate_rows
            if r.cogs_rub > 0.0
            or sales_by_key.get((r.month[:7], r.marketplace, r.account_id), 0.0) > 0.0
        ]
        if not incomplete_rows:
            return
        task_prefixes = {
            "ym": "tasks.ym_collect.ym_finance",
            "wb": "tasks.wb_collect.wb_finance",
            "ozon": "tasks.ozon_collect.ozon_finance",
        }
        mp_run_status: dict[str, str] = {}
        from common.task_runs import query_scoped_task_runs

        for mp_code in {r.marketplace for r in incomplete_rows if r.marketplace in task_prefixes}:
            mp_accounts = [
                (r.marketplace, r.account_id) for r in incomplete_rows if r.marketplace == mp_code
            ]
            try:
                scoped_runs = query_scoped_task_runs(
                    self._ch,
                    allowed_accounts=mp_accounts,
                    task_prefix=task_prefixes[mp_code],
                    limit=50,
                    allow_unscoped_legacy=True,
                )
                if scoped_runs and str(scoped_runs[0].get("status") or "") in {
                    "rate_limited",
                    "partial",
                }:
                    mp_run_status[mp_code] = str(scoped_runs[0]["status"])
            except Exception:
                pass
        for row in incomplete_rows:
            row.finance_status = mp_run_status.get(row.marketplace, "missing")
            row.sales_revenue_rub = sales_by_key.get(
                (row.month[:7], row.marketplace, row.account_id)
            )
            row.gross_profit_rub = 0.0
            row.operating_profit_rub = 0.0
            row.ebitda_rub = 0.0
            row.profit_before_tax_rub = None
            row.net_profit_rub = None
            row.margin_pct = 0.0

    def _apply_financing(self, rows: list[PnlRow], allowed_models: tuple[str, ...] = ()) -> None:
        accounts = sorted({r.account_id for r in rows if r.marketplace == "ozon"})
        if not accounts:
            return
        fin_params: dict[str, Any] = {"accounts": accounts}
        model_filter = ""
        if allowed_models:
            model_filter = " AND fulfillment_model IN {allowed_models:Array(String)}"
            fin_params["allowed_models"] = list(allowed_models)
        amounts = self._ch.query(
            "SELECT toStartOfMonth(day) AS month, account_id,"
            " -sum(details['loans_and_factoring']) AS adjustment"
            " FROM mrt_finance_daily FINAL WHERE marketplace='ozon'"
            " AND account_id IN {accounts:Array(String)}"
            f"{model_filter}"
            " GROUP BY month, account_id",
            parameters=fin_params,
        ).named_results()
        by_key = {(str(r["month"])[:7], r["account_id"]): float(r["adjustment"]) for r in amounts}
        for row in rows:
            if row.marketplace != "ozon":
                continue
            adjustment = by_key.get((row.month[:7], row.account_id), 0.0)
            row.financing_adjustment_rub = adjustment
            row.other_costs_rub -= adjustment
            for field in (
                "net_accrued_rub",
                "gross_profit_rub",
                "operating_profit_rub",
                "ebitda_rub",
                "net_profit_rub",
            ):
                value = getattr(row, field)
                if value is not None:
                    setattr(row, field, value + adjustment)
            net_rev = row.revenue_rub - row.returns_cost_rub
            row.margin_pct = (
                round((row.gross_profit_rub / net_rev) * 100.0, 2) if net_rev > 0 else 0.0
            )

    def _apply_cis(self, rows: list[PnlRow]) -> None:
        from app.services.ozon_cis_service import OzonCisDataError, cis_adjustments

        self._cis_receipts = {}
        for row in rows:
            if row.marketplace != "ozon":
                continue
            account_id = row.account_id
            year, month_number = map(int, row.month[:7].split("-"))
            first = date(year, month_number, 1)
            last = date(year, month_number, calendar.monthrange(year, month_number)[1])
            try:
                adjustments = cis_adjustments(self._ch, account_id, first, last)
            except OzonCisDataError:
                row.is_estimated = True
                if not row.data_status_reason:
                    row.data_status_reason = "ozon_cis_lookup_failed"
                continue
            receipts = sum((v["receipts"] for v in adjustments.values()), Decimal(0))
            cogs = sum((v["cogs"] for v in adjustments.values()), Decimal(0))
            row.revenue_rub += float(sum(v["revenue"] for v in adjustments.values()))
            row.commission_rub += float(sum(v["commission"] for v in adjustments.values()))
            row.net_accrued_rub += float(receipts)
            row.cogs_rub += float(cogs)
            for field in (
                "gross_profit_rub",
                "operating_profit_rub",
                "ebitda_rub",
                "net_profit_rub",
            ):
                value = getattr(row, field)
                if value is not None:
                    setattr(row, field, value + float(receipts - cogs))
            self._cis_receipts[(row.month[:7], account_id)] = receipts
            net_rev = row.revenue_rub - row.returns_cost_rub
            row.margin_pct = (
                round((row.gross_profit_rub / net_rev) * 100.0, 2) if net_rev > 0 else 0.0
            )

    def _apply_realization_tax(
        self, rows: list[PnlRow], allowed_models: tuple[str, ...] = ()
    ) -> None:
        tax_svc = TaxSettingsService(self._ch, self._org)
        profiles: dict[tuple[str, str], TaxProfile] = {}
        applicable_rows: list[PnlRow] = []
        for row in rows:
            if not row.marketplace:
                continue
            key = (row.marketplace, row.account_id)
            if key not in profiles:
                profiles[key] = tax_svc.resolve_for_account(row.marketplace, row.account_id)
            if profiles[key].is_active:
                applicable_rows.append(row)
        if not applicable_rows:
            return

        from common.dates_msk import moscow_today

        today = moscow_today()

        ozon_rows = [r for r in applicable_rows if r.marketplace == "ozon"]
        ozon_reports: dict[tuple[str, str], dict[str, Any]] = {}
        ozon_days: dict[tuple[str, str], int] = {}
        ozon_report_errors: dict[str, str] = {}
        if ozon_rows and not allowed_models:
            ozon_aids = sorted({r.account_id for r in ozon_rows})
            for aid in ozon_aids:
                try:
                    reports = self._ch.query(
                        "SELECT month, sum(sale_amount) - sum(return_amount) AS tax_base,"
                        " max(ingested_at) AS fetched_at"
                        " FROM raw_ozon_realization_reports FINAL WHERE account_id = {aid:String}"
                        " GROUP BY month",
                        parameters={"aid": aid},
                    )
                    for r in reports.named_results():
                        ozon_reports[(aid, str(r["month"])[:7])] = r
                except Exception as exc:
                    LOGGER.exception(
                        "pnl_ozon_realization_query_failed",
                        organization_id=self._org,
                        account_id=aid,
                    )
                    ozon_report_errors[aid] = (
                        f"Не удалось прочитать отчёт реализации Ozon: {type(exc).__name__}"
                    )
                try:
                    coverage = self._ch.query(
                        "SELECT toStartOfMonth(day) AS month, uniqExact(day) AS days"
                        " FROM raw_ozon_finance_balance FINAL"
                        " WHERE account_id = {aid:String} GROUP BY month",
                        parameters={"aid": aid},
                    )
                    for r in coverage.named_results():
                        ozon_days[(aid, str(r["month"])[:7])] = int(r["days"])
                except Exception:
                    LOGGER.warning(
                        "pnl_ozon_balance_coverage_failed",
                        organization_id=self._org,
                        account_id=aid,
                    )

        wb_rows = [r for r in applicable_rows if r.marketplace == "wb"]
        wb_reports: dict[tuple[str, str], dict[str, Any]] = {}
        wb_fallback: dict[tuple[str, str], Decimal] = {}
        wb_report_errors: dict[str, str] = {}
        if wb_rows:
            wb_aids = sorted({r.account_id for r in wb_rows})
            wb_months = sorted({f"{r.month[:7]}-01" for r in wb_rows})
            if not allowed_models:
                wb_query = (
                    "SELECT account_id, toStartOfMonth(day) AS month, count() AS rows_cnt, "
                    "sum(multiIf("
                    "positionCaseInsensitiveUTF8(if(doc_type != '', doc_type, "
                    "if(JSONHas(payload, 'docTypeName'), "
                    "JSONExtractString(payload, 'docTypeName'), "
                    "JSONExtractString(payload, 'doc_type_name'))), 'сторно') > 0 "
                    "AND positionCaseInsensitiveUTF8(if(doc_type != '', doc_type, "
                    "if(JSONHas(payload, 'docTypeName'), "
                    "JSONExtractString(payload, 'docTypeName'), "
                    "JSONExtractString(payload, 'doc_type_name'))), 'возврат') > 0, "
                    "abs(if(JSONHas(payload, 'retailAmount'), "
                    "toDecimal64OrZero(toString(JSONExtractRaw(payload, 'retailAmount')), 2), "
                    "toDecimal64OrZero(toString(JSONExtractRaw(payload, 'retail_amount')), 2))), "
                    "positionCaseInsensitiveUTF8(if(doc_type != '', doc_type, "
                    "if(JSONHas(payload, 'docTypeName'), "
                    "JSONExtractString(payload, 'docTypeName'), "
                    "JSONExtractString(payload, 'doc_type_name'))), 'сторно') > 0 "
                    "AND positionCaseInsensitiveUTF8(if(doc_type != '', doc_type, "
                    "if(JSONHas(payload, 'docTypeName'), "
                    "JSONExtractString(payload, 'docTypeName'), "
                    "JSONExtractString(payload, 'doc_type_name'))), 'продаж') > 0, "
                    "-abs(if(JSONHas(payload, 'retailAmount'), "
                    "toDecimal64OrZero(toString(JSONExtractRaw(payload, 'retailAmount')), 2), "
                    "toDecimal64OrZero(toString(JSONExtractRaw(payload, 'retail_amount')), 2))), "
                    "lowerUTF8(if(doc_type != '', doc_type, "
                    "if(JSONHas(payload, 'docTypeName'), "
                    "JSONExtractString(payload, 'docTypeName'), "
                    "JSONExtractString(payload, 'doc_type_name')))) LIKE 'продаж%', "
                    "if(JSONHas(payload, 'retailAmount'), "
                    "toDecimal64OrZero(toString(JSONExtractRaw(payload, 'retailAmount')), 2), "
                    "toDecimal64OrZero(toString(JSONExtractRaw(payload, 'retail_amount')), 2)), "
                    "lowerUTF8(if(doc_type != '', doc_type, "
                    "if(JSONHas(payload, 'docTypeName'), "
                    "JSONExtractString(payload, 'docTypeName'), "
                    "JSONExtractString(payload, 'doc_type_name')))) LIKE 'возврат%', "
                    "-abs(if(JSONHas(payload, 'retailAmount'), "
                    "toDecimal64OrZero(toString(JSONExtractRaw(payload, 'retailAmount')), 2), "
                    "toDecimal64OrZero(toString(JSONExtractRaw(payload, 'retail_amount')), 2))), "
                    "toDecimal64(0, 2)"
                    ")) AS retail_base, "
                    "max(ingested_at) AS fetched_at "
                    "FROM raw_wb_sales_report FINAL "
                    "WHERE account_id IN {aids:Array(String)} "
                    "AND toStartOfMonth(day) IN {months:Array(Date)} "
                    "GROUP BY account_id, month"
                )
                try:
                    for r in self._ch.query(
                        wb_query, parameters={"aids": wb_aids, "months": wb_months}
                    ).named_results():
                        wb_reports[(r["account_id"], str(r["month"])[:7])] = r
                except Exception as exc:
                    LOGGER.exception(
                        "pnl_wb_realization_query_failed",
                        organization_id=self._org,
                        account_ids=wb_aids,
                    )
                    for aid in wb_aids:
                        wb_report_errors[aid] = (
                            f"Не удалось прочитать отчёт реализации WB: {type(exc).__name__}"
                        )

            needs_fallback_aids = [
                r.account_id
                for r in wb_rows
                if (r.account_id, r.month[:7]) not in wb_reports
                or wb_reports[(r.account_id, r.month[:7])]["rows_cnt"] <= 0
            ]
            if needs_fallback_aids:
                wb_fin_params: dict[str, Any] = {
                    "aids": sorted(set(needs_fallback_aids)),
                    "months": wb_months,
                }
                wb_fin_model_filter = ""
                if allowed_models:
                    wb_fin_model_filter = " AND fulfillment_model IN {allowed_models:Array(String)}"
                    wb_fin_params["allowed_models"] = list(allowed_models)
                wb_finance_query = (
                    "SELECT account_id, toStartOfMonth(day) AS month, "
                    "sum(sales + returns) AS revenue_base "
                    "FROM mrt_finance_daily FINAL "
                    "WHERE marketplace = 'wb' AND account_id IN {aids:Array(String)} "
                    "AND toStartOfMonth(day) IN {months:Array(Date)} "
                    f"{wb_fin_model_filter}"
                    "GROUP BY account_id, month"
                )
                try:
                    for r in self._ch.query(
                        wb_finance_query,
                        parameters=wb_fin_params,
                    ).named_results():
                        wb_fallback[(r["account_id"], str(r["month"])[:7])] = Decimal(
                            str(r["revenue_base"])
                        )
                except Exception:
                    LOGGER.warning(
                        "pnl_wb_fallback_finance_query_failed",
                        organization_id=self._org,
                    )

        ym_rows = [r for r in applicable_rows if r.marketplace == "ym"]
        ym_finance: dict[tuple[str, str], dict[str, Any]] = {}
        if ym_rows:
            ym_aids = sorted({r.account_id for r in ym_rows})
            ym_months = sorted({f"{r.month[:7]}-01" for r in ym_rows})
            ym_fin_params: dict[str, Any] = {"aids": ym_aids, "months": ym_months}
            ym_model_filter = ""
            if allowed_models:
                ym_model_filter = " AND fulfillment_model IN {allowed_models:Array(String)}"
                ym_fin_params["allowed_models"] = list(allowed_models)
            ym_query = (
                "SELECT account_id, toStartOfMonth(day) AS month, "
                "sum(sales + returns) AS revenue_base, "
                "countIf(sales != 0 OR returns != 0 OR net_accrued != 0) AS tx_cnt "
                "FROM mrt_finance_daily FINAL "
                "WHERE marketplace = 'ym' AND account_id IN {aids:Array(String)} "
                "AND toStartOfMonth(day) IN {months:Array(Date)} "
                f"{ym_model_filter}"
                "GROUP BY account_id, month"
            )
            try:
                for r in self._ch.query(ym_query, parameters=ym_fin_params).named_results():
                    ym_finance[(r["account_id"], str(r["month"])[:7])] = r
            except Exception:
                LOGGER.warning(
                    "pnl_ym_tax_finance_query_failed",
                    organization_id=self._org,
                )

        for row in rows:
            profile = profiles.get((row.marketplace, row.account_id))
            if profile is None or not profile.is_active:
                continue

            row.tax_enabled = True
            row.tax_regime = profile.regime
            row.tax_rate_pct = float(profile.tax_rate_pct)
            row.vat_enabled = profile.vat_enabled
            row.vat_rate_pct = float(profile.vat_rate_pct)
            row.vat_mode = profile.vat_mode
            row.tax_label = profile.summary_label()
            row.profit_before_tax_rub = row.net_profit_rub
            profit_before_dec = (
                Decimal(str(row.profit_before_tax_rub))
                if row.profit_before_tax_rub is not None
                else None
            )
            month = row.month[:7]
            year, month_number = map(int, month.split("-"))
            last_day_of_month = date(year, month_number, calendar.monthrange(year, month_number)[1])
            is_month_closed = last_day_of_month < today

            revenue_base: Decimal | None = None
            status_candidate = "estimated"
            error_reason: str | None = None

            if row.marketplace == "ozon":
                if allowed_models:
                    revenue_base = Decimal(str(row.revenue_rub)) - Decimal(
                        str(row.returns_cost_rub)
                    )
                    status_candidate = "estimated"
                else:
                    receipts = getattr(self, "_cis_receipts", {}).get(
                        (row.month[:7], row.account_id), Decimal(0)
                    )
                    report = ozon_reports.get((row.account_id, month))
                    if report is None:
                        try:
                            revenue_base = self._buyer_tax_base(row.account_id, month)
                            status_candidate = "estimated"
                            if row.account_id in ozon_report_errors:
                                error_reason = ozon_report_errors[row.account_id]
                        except Exception as exc:
                            LOGGER.exception(
                                "pnl_ozon_buyer_tax_base_failed",
                                organization_id=self._org,
                                account_id=row.account_id,
                                month=month,
                            )
                            revenue_base = Decimal(str(row.revenue_rub)) - Decimal(
                                str(row.returns_cost_rub)
                            )
                            status_candidate = "estimated"
                            error_reason = ozon_report_errors.get(row.account_id) or (
                                f"Ошибка чтения операций Ozon для базы налога "
                                f"({type(exc).__name__}); использована выручка P&L"
                            )
                    else:
                        row.realization_fetched_at = str(report["fetched_at"])
                        if (
                            ozon_days.get((row.account_id, month), 0)
                            != calendar.monthrange(year, month_number)[1]
                        ):
                            try:
                                revenue_base = self._buyer_tax_base(row.account_id, month)
                            except Exception:
                                revenue_base = Decimal(str(report["tax_base"])) + receipts
                            status_candidate = "estimated"
                        else:
                            revenue_base = Decimal(str(report["tax_base"])) + receipts
                            status_candidate = "confirmed"

            elif row.marketplace == "wb":
                wb_rep = wb_reports.get((row.account_id, month))
                if wb_rep is not None and wb_rep["rows_cnt"] > 0:
                    revenue_base = Decimal(str(wb_rep["retail_base"]))
                    if wb_rep.get("fetched_at"):
                        row.realization_fetched_at = str(wb_rep["fetched_at"])
                    status_candidate = "confirmed" if is_month_closed else "estimated"
                else:
                    revenue_base = wb_fallback.get(
                        (row.account_id, month),
                        Decimal(str(row.revenue_rub)) - Decimal(str(row.returns_cost_rub)),
                    )
                    status_candidate = "estimated"
                    if row.account_id in wb_report_errors:
                        error_reason = wb_report_errors[row.account_id]

            elif row.marketplace == "ym":
                ym_data = ym_finance.get((row.account_id, month))
                if ym_data is not None:
                    revenue_base = Decimal(str(ym_data["revenue_base"]))
                    has_tx = ym_data["tx_cnt"] > 0
                else:
                    revenue_base = Decimal(str(row.revenue_rub)) - Decimal(
                        str(row.returns_cost_rub)
                    )
                    has_tx = row.revenue_rub != 0 or row.net_accrued_rub != 0
                status_candidate = "confirmed" if (is_month_closed and has_tx) else "estimated"

            if revenue_base is None:
                revenue_base = Decimal(0)

            # Profit-based regimes cannot be confirmed when pre-tax profit is missing
            if profit_before_dec is None and profile.regime in ("usn_income_expense", "osno"):
                status_candidate = "estimated"
                error_reason = error_reason or (
                    "Неполные финансовые данные — налог на прибыль рассчитан предварительно"
                )
            elif profit_before_dec is None:
                status_candidate = "estimated"

            calc = calculate_tax(
                profile,
                revenue_base=revenue_base,
                profit_before_tax=profit_before_dec,
            )
            row.tax_base_rub = float(calc.tax_base_rub)
            row.income_tax_rub = float(calc.income_tax_rub)
            row.vat_rub = float(calc.vat_rub)
            row.tax_rub = float(calc.total_tax_rub)
            row.tax_status = status_candidate
            row.tax_error_reason = error_reason
            if profit_before_dec is not None:
                row.net_profit_rub = float(
                    (profit_before_dec - calc.total_tax_rub).quantize(Decimal("0.01"))
                )

            net_rev = row.revenue_rub - row.returns_cost_rub
            base_rev = net_rev if net_rev > 0 else row.revenue_rub
            row.margin_pct = (
                round((row.gross_profit_rub / base_rev) * 100.0, 2) if base_rev > 0 else 0.0
            )

    def _buyer_tax_base(self, account_id: str, month: str) -> Decimal:
        """Buyer receipts net of returns, using the same sources as article economics."""
        params = {"aid": account_id, "month": month + "-01"}
        engine = AccrualEconomics()
        for record in self._ch.query(
            "SELECT payload FROM raw_ozon_finance_ops FINAL"
            " WHERE account_id={aid:String} AND source='accrual_by_day'"
            " AND operation_ts>=toDateTime({month:Date}, 'Europe/Moscow')"
            " AND operation_ts<toDateTime(addMonths({month:Date},1), 'Europe/Moscow')",
            parameters=params,
        ).named_results():
            try:
                engine.add(json.loads(record["payload"], parse_float=Decimal))
            except Exception:
                continue
        try:
            buyouts = self._ch.query(
                "SELECT day, sku, offer_id, product_name AS title, "
                "seller_price AS price, quantity, amount, payload "
                "FROM raw_ozon_cis_buyouts FINAL "
                "WHERE account_id={aid:String} AND day>={month:Date} "
                "AND day<addMonths({month:Date},1)",
                parameters=params,
            ).named_results()
        except Exception:
            buyouts = self._ch.query(
                "SELECT day, payload FROM raw_ozon_cis_buyouts FINAL "
                "WHERE account_id={aid:String} AND day>={month:Date} "
                "AND day<addMonths({month:Date},1)",
                parameters=params,
            ).named_results()
        for record in buyouts:
            raw = record.get("payload")
            if raw and isinstance(raw, str) and raw.strip().startswith("{"):
                engine.add_buyouts(record["day"], json.loads(raw, parse_float=Decimal))
            elif record.get("sku"):
                posting = str(record.get("offer_id") or record.get("sku"))
                sku = str(record["sku"])
                qty = Decimal(str(record.get("quantity") or 1))
                price = Decimal(str(record.get("price") or 0))
                amt = Decimal(str(record.get("amount") or 0))
                p_obj = {
                    "products": [
                        {
                            "sku": sku,
                            "posting_number": posting,
                            "offer_id": str(record.get("offer_id") or ""),
                            "name": str(record.get("title") or ""),
                            "quantity": qty,
                            "seller_price_per_instance": price,
                            "amount": amt,
                        }
                    ]
                }
                engine.add_buyouts(record["day"], p_obj)
        return sum(
            (r["buyer_revenue"] + r.get("buyer_cis", Decimal(0)) for r in engine.rows.values()),
            Decimal(0),
        )

    def _write(self, expense: AdditionalExpense) -> None:
        self._ch.command(
            _EXP_INSERT,
            parameters={
                "expense_id": expense.expense_id,
                "organization_id": expense.organization_id,
                "category": expense.category,
                "amount_rub": expense.amount_rub,
                "month": f"{expense.month}-01",
                "expense_date": expense.expense_date,
                "description": expense.description,
                "source": expense.source,
                "external_ref": expense.external_ref,
                "created_at": expense.created_at,
                "updated_at": expense.updated_at,
            },
        )


def _row_to_expense(r: dict[str, Any]) -> AdditionalExpense:
    return AdditionalExpense(
        expense_id=r["expense_id"],
        organization_id=r["organization_id"],
        category=r["category"],
        amount_rub=float(r["amount_rub"]),
        month=str(r["month"])[:7],
        expense_date=r.get("expense_date"),
        description=r["description"],
        source=str(r.get("source") or "manual"),
        external_ref=str(r.get("external_ref") or ""),
        created_at=r.get("created_at"),
        updated_at=r.get("updated_at"),
    )


_PNL_COLS = (
    "month, organization_id, marketplace, account_id, revenue_rub, commission_rub, "
    "logistics_rub, returns_cost_rub, storage_rub, other_costs_rub, net_accrued_rub, "
    "cogs_rub, gross_profit_rub, ad_cost_rub, additional_expenses_rub, "
    "operating_profit_rub, ebitda_rub, net_profit_rub, margin_pct"
)

_PNL_AGG_COLS = (
    "m.month AS month, m.organization_id AS organization_id, "
    "m.marketplace AS marketplace, m.account_id AS account_id, "
    "sum(m.revenue_rub) AS revenue_rub, sum(m.commission_rub) AS commission_rub, "
    "sum(m.logistics_rub) AS logistics_rub, sum(m.returns_cost_rub) AS returns_cost_rub, "
    "sum(m.storage_rub) AS storage_rub, sum(m.other_costs_rub) AS other_costs_rub, "
    "sum(m.net_accrued_rub) AS net_accrued_rub, sum(m.cogs_rub) AS cogs_rub, "
    "sum(m.gross_profit_rub) AS gross_profit_rub, sum(m.ad_cost_rub) AS ad_cost_rub, "
    "sum(m.additional_expenses_rub) AS additional_expenses_rub, "
    "sum(m.operating_profit_rub) AS operating_profit_rub, sum(m.ebitda_rub) AS ebitda_rub, "
    "sum(m.net_profit_rub) AS net_profit_rub, "
    "if(sum(m.revenue_rub) - sum(m.returns_cost_rub) > 0, "
    "round(sum(m.gross_profit_rub) / (sum(m.revenue_rub) - sum(m.returns_cost_rub)) "
    "* 100.0, 2), 0.0) AS margin_pct"
)


def _row_to_pnl(r: dict[str, Any]) -> PnlRow:
    return PnlRow(
        month=str(r["month"])[:7],
        organization_id=r["organization_id"],
        marketplace=r.get("marketplace", ""),
        account_id=r.get("account_id", ""),
        revenue_rub=float(r["revenue_rub"]),
        commission_rub=float(r["commission_rub"]),
        logistics_rub=float(r["logistics_rub"]),
        returns_cost_rub=float(r["returns_cost_rub"]),
        storage_rub=float(r["storage_rub"]),
        other_costs_rub=float(r["other_costs_rub"]),
        net_accrued_rub=float(r["net_accrued_rub"]),
        cogs_rub=float(r["cogs_rub"]),
        gross_profit_rub=float(r["gross_profit_rub"]),
        ad_cost_rub=float(r["ad_cost_rub"]),
        additional_expenses_rub=float(r["additional_expenses_rub"]),
        operating_profit_rub=float(r["operating_profit_rub"]),
        ebitda_rub=float(r["ebitda_rub"]),
        net_profit_rub=float(r["net_profit_rub"]),
        margin_pct=float(r["margin_pct"]),
    )
