"""Per-article unit economics, independently reconcilable to financial accruals."""

from __future__ import annotations

import calendar
import contextlib
import json
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import structlog
from app.services.daily_pnl_service import allocate
from app.services.pnl_service import PnlService
from app.services.supply_batch_service import SupplyBatchService
from app.services.tax_settings_service import TaxSettingsService
from app.services.tenancy import filter_active_accounts
from clickhouse_connect.driver import Client

from common.article_economics import (
    CENT,
    EXPENSES,
    ZERO,
    AccrualEconomics,
    metric_row,
    number,
    ozon_fee_name,
)
from common.cogs_resolver import (
    CogsResolutionResult,
    InventoryEvent,
    resolve_cogs_multi_sku,
)
from common.finance import classify_ym_finance, classify_ym_netting_contour
from common.fulfillment import expand_fulfillment_filter, normalize_fulfillment_model
from common.ozon_buyouts import parse_buyouts
from common.ozon_cpo import parse_cpo_day
from common.ozon_finance_control import balance_accrued, reconcile_balance_days, source_amount
from common.pnl_tax import TaxProfile, calculate_tax
from common.ym_bonus_overlap import distinct_bonus_rows

LOGGER = structlog.get_logger(__name__)

_REF_IMG_PATH = Path(__file__).resolve().parents[3] / "common" / "economics_reference_images.json"
REFERENCE_IMAGES: dict[str, str] = (
    json.loads(_REF_IMG_PATH.read_text(encoding="utf-8")) if _REF_IMG_PATH.is_file() else {}
)


def _extract_ym_comm_subtypes(
    comm_arr_raw: str | list[Any] | None,
) -> dict[str, tuple[Decimal, bool]]:
    """Extract per-type (amount, is_estimated) from YM order_stats commissions JSON.

    Preserves 0 and negative values when `actual` is not None (never uses `> 0`).
    """
    if not comm_arr_raw:
        return {}
    if isinstance(comm_arr_raw, str):
        try:
            parsed = json.loads(comm_arr_raw)
        except Exception:
            return {}
    else:
        parsed = comm_arr_raw
    if not isinstance(parsed, list):
        return {}
    out: dict[str, tuple[Decimal, bool]] = {}
    for entry in parsed:
        if not isinstance(entry, dict):
            continue
        ctype = str(entry.get("type") or "").strip().upper()
        if not ctype:
            continue
        actual = entry.get("actual")
        predicted = entry.get("predicted")
        if actual is not None:
            val = number(actual)
            is_est = False
        elif predicted is not None:
            val = number(predicted)
            is_est = True
        else:
            continue
        prev_val, prev_est = out.get(ctype, (ZERO, False))
        out[ctype] = (prev_val + val, prev_est or is_est)
    return out


def _parse_event_date(raw_val: Any) -> date | None:
    if isinstance(raw_val, date):
        return raw_val
    s = str(raw_val or "")[:10]
    if len(s) == 10:
        try:
            return date.fromisoformat(s)
        except ValueError:
            return None
    return None


def _classify_ym_non_sale_category(status: str, substatus: str = "", svc_text: str = "") -> str:
    st = status.upper().strip()
    sub = substatus.upper().strip()
    txt = svc_text.lower()
    if "UNREDEEMED" in st or "UNREDEEMED" in sub or "невыкуп" in txt:
        return "unredeemed"
    if "CANCELLED" in st or "CANCELLED" in sub or "отмен" in txt:
        return "cancelled"
    return "open"


def _ym_service_mapping(
    sheet: str,
    svc_cat: str,
    cost_after: Decimal,
    netted: Decimal,
) -> tuple[str, str, Decimal]:
    if sheet == "placement":
        return "commission", "commission", cost_after + netted
    if sheet == "delivery_customer":
        return "logistics", "logistics_delivery", cost_after
    if sheet == "middle_mile":
        if svc_cat == "reverse_logistics":
            return "reverse_logistics", "reverse_logistics", cost_after + netted
        return "logistics", "logistics_middle_mile", cost_after + netted
    if sheet == "order_processing":
        return "logistics", "logistics_middle_mile", cost_after
    if sheet == "payment_acceptance":
        return "acquiring", "acquiring_acceptance", cost_after
    if sheet == "payment_transfer":
        return "acquiring", "acquiring_transfer", cost_after
    if sheet == "returns_storage":
        return "reverse_logistics", "reverse_logistics", cost_after
    if sheet == "reviews":
        return "marketing", "marketing", cost_after
    if sheet == "boost_sales":
        # Never add separate promo_bonuses (col R) to cost/netted
        return "marketing", "marketing", cost_after + netted
    exp_f = svc_cat if svc_cat in EXPENSES or svc_cat == "commission" else "other_services"
    return exp_f, exp_f, cost_after + netted


def _verified_ym_settlement(
    row: dict[str, Any], account: str, day: date, amount: Decimal, settlements: set[tuple[Any, ...]]
) -> bool:
    return (
        not row.get("order_id")
        and not row.get("offer_id")
        and (account, row.get("transaction_id"), day, row.get("act_id"), amount) in settlements
    )


def _boost_shares(amount: Decimal, weights: dict[str, Decimal]) -> dict[str, Decimal]:
    """Round cumulative shares to keep signs and the exact campaign total."""
    total = sum(weights.values(), ZERO)
    if total <= ZERO:
        return {}
    result = {}
    running = previous = ZERO
    for offer, weight in sorted(weights.items()):
        running += weight
        cumulative = (amount * running / total).quantize(CENT)
        result[offer] = cumulative - previous
        previous = cumulative
    return result


class ArticleEconomicsService:
    def __init__(self, ch: Client, organization_id: str) -> None:
        self.ch = ch
        self.org = organization_id

    def build(
        self,
        date_from: date,
        date_to: date,
        account_id: str | None = None,
        marketplace: str | None = None,
        *,
        calc_version: str = "v2",
        eaeu_mode: str = "confirmed",
        ad_mode: str = "strict",
        collect_operations: bool = False,
        fulfillment_model: str = "",
        recognition_mode: str = "operations",
        cogs_method: str | None = None,
    ) -> dict[str, Any]:
        resolved_cogs_method = SupplyBatchService(self.ch, self.org).resolve_cogs_method(
            cogs_method
        )
        allowed_models = expand_fulfillment_filter(fulfillment_model)
        sku_models: dict[tuple[str, str, str], set[str]] = defaultdict(set)
        excluded_unattributed_rub = ZERO
        params: dict[str, Any] = {
            "oid": self.org,
            "start": date_from,
            "stop": date_to,
            "mp": marketplace or "",
            "aid": account_id or "",
        }
        if allowed_models:
            params["allowed_models"] = list(allowed_models)
        accounts_query = (
            "SELECT marketplace, account_id FROM dim_account FINAL"
            " WHERE organization_id = {oid:String}"
            " AND ({mp:String} = '' OR marketplace = {mp:String})"
            " AND ({aid:String} = '' OR account_id = {aid:String})"
            " ORDER BY marketplace, account_id"
        )
        accounts_rows = list(self.ch.query(accounts_query, parameters=params).result_rows)
        accounts: list[tuple[str, str]] = filter_active_accounts(
            self.ch,
            [(str(r[0]), str(r[1])) for r in accounts_rows],
            self.org,
        )
        if not accounts:
            return {
                "items": [],
                "total": None,
                "notes": ["Нет доступных кабинетов."],
            }
        marketplaces = sorted({mp for mp, _ in accounts})
        account_ids = sorted({aid for _, aid in accounts})
        params["accounts"] = accounts
        params["account_ids"] = account_ids
        params["marketplaces"] = marketplaces

        warnings: list[str] = []
        errors: list[str] = []

        # 1. Product cards keyed by composite (marketplace, account_id, product_id)
        catalogue: list[dict[str, Any]] = []
        try:
            catalogue = list(
                self.ch.query(
                    "SELECT marketplace, account_id, product_id, offer_id, title, image_url"
                    " FROM dim_product FINAL"
                    " WHERE (marketplace, account_id) IN {accounts:Array(Tuple(String, String))}",
                    parameters=params,
                ).named_results()
            )
        except Exception:
            LOGGER.exception("article_economics_catalogue_failed", organization_id=self.org)
            msg = "Не удалось загрузить каталог товаров из ClickHouse."
            warnings.append(msg)
            errors.append(msg)
        cards: dict[tuple[str, str, str], dict[str, Any]] = {
            (r["marketplace"], r["account_id"], str(r["product_id"])): r for r in catalogue
        }
        sku_cards_fallback: dict[tuple[str, str], dict[str, Any]] = {
            (r["marketplace"], str(r["product_id"])): r for r in catalogue
        }
        all_cards_fallback: dict[str, dict[str, Any]] = {str(r["product_id"]): r for r in catalogue}

        # 2. Costs: offer-level (keyed by product_id in v_offer_cost) and organization offer_id
        offer_costs: dict[tuple[str, str, str], Decimal] = {}
        try:
            for r in self.ch.query(
                "SELECT marketplace, account_id, toString(product_id), cost_price_rub"
                " FROM v_offer_cost"
                " WHERE (marketplace, account_id) IN {accounts:Array(Tuple(String, String))}",
                parameters=params,
            ).result_rows:
                if r[3] is not None:
                    offer_costs[(str(r[0]), str(r[1]), str(r[2]))] = number(r[3])
        except Exception:
            LOGGER.exception("article_economics_offer_costs_failed", organization_id=self.org)
            warnings.append("Не удалось загрузить себестоимость по кабинетам из ClickHouse.")

        dim_offer_costs: dict[str, Decimal] = {}
        confirmed_zero_offers: set[str] = set()
        try:
            try:
                cost_rows = self.ch.query(
                    "SELECT offer_id, cost_price_rub, is_confirmed_zero FROM dim_offer_cost FINAL"
                    " WHERE organization_id = {oid:String}",
                    parameters=params,
                ).result_rows
            except Exception:
                cost_rows = [
                    (r[0], r[1], 0)
                    for r in self.ch.query(
                        "SELECT offer_id, cost_price_rub FROM dim_offer_cost FINAL"
                        " WHERE organization_id = {oid:String}",
                        parameters=params,
                    ).result_rows
                ]
            for r in cost_rows:
                if r[1] is not None:
                    off = str(r[0])
                    dim_offer_costs[off] = number(r[1])
                    if len(r) > 2 and int(r[2] or 0) == 1:
                        confirmed_zero_offers.add(off)
        except Exception:
            LOGGER.exception("article_economics_dim_offer_costs_failed", organization_id=self.org)
            warnings.append("Не удалось загрузить себестоимость артикулов из ClickHouse.")

        history_offer_costs: dict[str, Decimal] = {}
        history_cost_series: dict[str, list[tuple[date, Decimal, bool]]] = defaultdict(list)
        try:
            try:
                hist_rows = self.ch.query(
                    "SELECT offer_id, effective_day, cost_price_rub, is_confirmed_zero"
                    " FROM dim_offer_cost_history FINAL"
                    " WHERE organization_id = {oid:String}"
                    " AND effective_day <= {stop:Date}"
                    " ORDER BY offer_id, effective_day",
                    parameters=params,
                ).result_rows
            except Exception:
                hist_rows = [
                    (r[0], date_to, r[1], 0)
                    for r in self.ch.query(
                        "SELECT offer_id, argMax(cost_price_rub, effective_day)"
                        " FROM dim_offer_cost_history FINAL"
                        " WHERE organization_id = {oid:String}"
                        " AND effective_day >= {start:Date} AND effective_day <= {stop:Date}"
                        " GROUP BY offer_id",
                        parameters=params,
                    ).result_rows
                ]
            for r in hist_rows:
                if len(r) == 4 and r[2] is not None:
                    off = str(r[0])
                    eff = r[1] if isinstance(r[1], date) else date.fromisoformat(str(r[1])[:10])
                    val = number(r[2])
                    cz = int(r[3] or 0) == 1
                    history_cost_series[off].append((eff, val, cz))
                    if eff >= date_from:
                        history_offer_costs[off] = val
                        if cz:
                            confirmed_zero_offers.add(off)
                elif len(r) >= 2 and r[1] is not None:
                    history_offer_costs[str(r[0])] = number(r[1])
        except Exception:
            LOGGER.debug("article_economics_cost_history_skipped", organization_id=self.org)

        sku_costs: dict[tuple[str, str], Decimal] = {}
        if self.org == "default":
            try:
                for r in self.ch.query(
                    "SELECT marketplace, toString(product_id), cost_price_rub"
                    " FROM dim_product_cost FINAL"
                    " WHERE marketplace IN {marketplaces:Array(String)}",
                    parameters=params,
                ).result_rows:
                    if r[2] is not None:
                        sku_costs[(str(r[0]), str(r[1]))] = number(r[2])
            except Exception:
                LOGGER.exception("article_economics_sku_costs_failed", organization_id=self.org)
                warnings.append("Не удалось загрузить глобальную себестоимость из ClickHouse.")

        def resolve_cost(
            mp: str, acc: str, offer: str, sku: str, *, on_day: date | None = None
        ) -> Decimal | None:
            if on_day is not None and offer in history_cost_series:
                eligible = [entry for entry in history_cost_series[offer] if entry[0] <= on_day]
                if eligible:
                    return eligible[-1][1]
            if (mp, acc, sku) in offer_costs:
                return offer_costs[(mp, acc, sku)]
            if (mp, acc, offer) in offer_costs:
                return offer_costs[(mp, acc, offer)]
            if offer in history_offer_costs:
                return history_offer_costs[offer]
            if offer in dim_offer_costs:
                return dim_offer_costs[offer]
            if (mp, sku) in sku_costs:
                return sku_costs[(mp, sku)]
            return None

        # 3. Engines per (marketplace, account_id)
        engines: dict[tuple[str, str], AccrualEconomics] = {
            (mp, aid): AccrualEconomics(
                calc_version=calc_version,
                collect_operations=collect_operations,
            )
            for mp, aid in accounts
        }
        allocated_by_key: dict[tuple[str, str], dict[str, Decimal]] = {}
        linked_ads_by_key: dict[tuple[str, str], Decimal] = defaultdict(lambda: ZERO)
        matched_campaigns_by_key: dict[tuple[str, str], int] = defaultdict(int)
        covered_cis: set[tuple[str, date]] = set()
        cis_missing_days: list[str] = []
        cis_complete = True
        total_req_days = max(1, (date_to - date_from).days + 1)
        unreconciled_delta_total = ZERO
        unreconciled_breakdown: dict[str, float] = {}
        reconciliation_unavailable_accounts: list[str] = []
        unattributed_ops: dict[tuple[str, str], dict[str, Decimal]] = defaultdict(
            lambda: defaultdict(lambda: ZERO)
        )
        mp_finance_status: dict[str, str] = {}
        mp_last_finance_at: dict[str, str | None] = {}
        mp_finance_error_msg: dict[str, str | None] = {}
        source_coverage: dict[str, dict[str, str]] = {}
        recognition_mode_applied: dict[str, str] = {}

        def _inspect_task_rate_limit(
            task_prefix: str, rate_limit_msg: str, default_fail_msg: str
        ) -> tuple[str | None, str | None]:
            try:
                from common.task_runs import query_scoped_task_runs

                scoped_runs = query_scoped_task_runs(
                    self.ch,
                    allowed_accounts=accounts,
                    task_prefix=task_prefix,
                    limit=50,
                    allow_unscoped_legacy=True,
                )
                if scoped_runs:
                    first_run = scoped_runs[0]
                    r_status = str(first_run.get("status") or "")
                    r_msg = first_run.get("message")
                    if r_status == "partial" and (first_run.get("meta") or {}).get("reason") in {
                        "partial_finance_day",
                        "all_rows_rejected_or_filtered",
                    }:
                        return r_status, "Финансовый отчёт Ozon содержит неполностью принятый день."
                    if r_status in {"rate_limited", "partial"}:
                        return r_status, rate_limit_msg
                    if r_status == "failed":
                        return None, str(r_msg or default_fail_msg)
            except Exception:
                pass
            return None, None

        # Ozon branch
        ozon_accounts = [aid for mp, aid in accounts if mp == "ozon"]
        ozon_finance_days: dict[str, set[date]] = defaultdict(set)
        ozon_finance_rows_by_acc: dict[str, int] = defaultdict(int)
        ozon_balance_reconciliation: dict[str, dict[str, Any]] = {}
        ozon_raw_daily: dict[str, dict[date, Decimal]] = defaultdict(dict)
        ozon_raw_invalid: set[str] = set()
        ozon_sales_loaded_by_acc: set[str] = set()
        ozon_ads_loaded = False
        ozon_cis_events: dict[tuple[str, str], list[tuple[date, str, Decimal]]] = defaultdict(list)
        cis_unconfirmed: dict[tuple[str, str], Decimal] = defaultdict(lambda: ZERO)
        cis_unconfirmed_qty: dict[tuple[str, str], Decimal] = defaultdict(lambda: ZERO)
        if ozon_accounts:
            ozon_params = {**params, "ozon_accounts": ozon_accounts}
            ozon_posting_models: dict[tuple[str, str], str] = {}
            ozon_posting_dates: dict[tuple[str, str], str] = {}
            ozon_delivered_postings: dict[str, set[str]] = defaultdict(set)
            ozon_seen_op_ids: dict[str, set[tuple[date, str]]] = defaultdict(set)
            ozon_delivery_applied = False
            with contextlib.suppress(Exception):
                for p_aid, p_num, p_raw in self.ch.query(
                    "SELECT account_id, posting_number, payload FROM raw_ozon_postings FINAL"
                    " WHERE account_id IN {ozon_accounts:Array(String)}"
                    " AND created_at >= toDateTime(addDays({start:Date}, -90), 'Europe/Moscow')"
                    " AND created_at < toDateTime(addDays({stop:Date}, 2), 'Europe/Moscow')",
                    parameters=ozon_params,
                ).result_rows:
                    p_obj = (
                        json.loads(p_raw, parse_float=Decimal) if isinstance(p_raw, str) else p_raw
                    )
                    if not isinstance(p_obj, dict):
                        continue
                    pm = normalize_fulfillment_model(
                        p_obj.get("delivery_schema"), marketplace="ozon"
                    )
                    if not pm:
                        if int((p_obj.get("delivery_method") or {}).get("warehouse_id") or 0) > 0:
                            pm = "FBS"
                        elif int((p_obj.get("analytics_data") or {}).get("warehouse_id") or 0) > 0:
                            pm = "FBO"
                    if pm and p_num:
                        ozon_posting_models[(str(p_aid), str(p_num))] = pm
                    if p_num and p_obj.get("created_at"):
                        ozon_posting_dates[(str(p_aid), str(p_num))] = str(p_obj["created_at"])
                    if recognition_mode == "delivery" and p_num:
                        p_status = str(p_obj.get("status") or "").strip().lower()
                        if (
                            p_status == "delivered"
                            or p_obj.get("delivered_at")
                            or p_obj.get("fact_delivery_date")
                        ):
                            deliv_d = (
                                _parse_event_date(p_obj.get("delivered_at"))
                                or _parse_event_date(p_obj.get("fact_delivery_date"))
                                or _parse_event_date(p_obj.get("delivering_date"))
                                or _parse_event_date(p_obj.get("in_process_at"))
                                or _parse_event_date(p_obj.get("created_at"))
                            )
                            if deliv_d is not None and date_from <= deliv_d <= date_to:
                                ozon_delivered_postings[str(p_aid)].add(str(p_num).strip())

            def _ozon_op_model(acc_v: str, pl: dict[str, Any]) -> str:
                posting_v = pl.get("posting") or {}
                m_val = normalize_fulfillment_model(
                    posting_v.get("delivery_schema"), marketplace="ozon"
                )
                if not m_val:
                    unit_v = str(
                        pl.get("unit_number") or posting_v.get("posting_number") or ""
                    ).strip()
                    if unit_v:
                        m_val = ozon_posting_models.get((acc_v, unit_v), "")
                return m_val

            snapshot_accounts: set[str] = set()
            period_key_str = f"{date_from.isoformat()}:{date_to.isoformat()}"
            with contextlib.suppress(Exception):
                reg_rows = list(
                    self.ch.query(
                        "SELECT account_id, active_snapshot_version, synced_at"
                        " FROM sys_snapshot_registry FINAL"
                        " WHERE account_id IN {ozon_accounts:Array(String)}"
                        " AND source = 'ozon_accrual_xlsx'"
                        " AND period_key = {pkey:String}"
                        " AND status = 'published'",
                        parameters={**ozon_params, "pkey": period_key_str},
                    ).result_rows
                )
                for acc_r, snap_ver, _sync_ts in reg_rows:
                    acc_s = str(acc_r)
                    ver_s = str(snap_ver or "")
                    if not ver_s:
                        continue
                    snap_rows = list(
                        self.ch.query(
                            "SELECT operation_day, payload FROM raw_ozon_accrual_snapshots FINAL"
                            " WHERE account_id = {aid_s:String} AND snapshot_version = {ver:String}"
                            " AND operation_day >= {start:Date} AND operation_day <= {stop:Date}",
                            parameters={**ozon_params, "aid_s": acc_s, "ver": ver_s},
                        ).result_rows
                    )
                    if snap_rows:
                        snapshot_accounts.add(acc_s)
                        for op_d, raw_p in snap_rows:
                            op_day = (
                                op_d
                                if isinstance(op_d, date)
                                else date.fromisoformat(str(op_d)[:10])
                            )
                            if op_day < date_from or op_day > date_to:
                                continue
                            payload = (
                                json.loads(raw_p, parse_float=Decimal)
                                if isinstance(raw_p, str)
                                else raw_p
                            )
                            op_model = _ozon_op_model(acc_s, payload)
                            if op_model:
                                for p_item in (payload.get("posting") or {}).get("products") or []:
                                    p_sku = str(p_item.get("sku") or "").strip()
                                    if p_sku:
                                        sku_models[("ozon", acc_s, p_sku)].add(op_model)
                            ozon_finance_days[acc_s].add(op_day)
                            if allowed_models and op_model not in allowed_models:
                                if not op_model:
                                    excluded_unattributed_rub += number(payload.get("total_amount"))
                                continue
                            source_posting = str(payload.get("accrual_id") or "")
                            if (acc_s, source_posting) in ozon_posting_dates:
                                payload["_bormostats_order_created_at"] = ozon_posting_dates[
                                    (acc_s, source_posting)
                                ]
                            engines[("ozon", acc_s)].add(payload)
                            ozon_finance_rows_by_acc[acc_s] += 1

            api_ozon_accounts = [a for a in ozon_accounts if a not in snapshot_accounts]
            ops_sql = """SELECT account_id, payload, type, operation_id
              FROM raw_ozon_finance_ops FINAL
              WHERE account_id IN {api_ozon_accounts:Array(String)} AND source='accrual_by_day'
              AND operation_ts >= toDateTime(addDays({start:Date},-1), 'Europe/Moscow')
              AND operation_ts < toDateTime(addDays({stop:Date},2), 'Europe/Moscow')"""
            if api_ozon_accounts:
                try:
                    stream = self.ch.query_row_block_stream(
                        ops_sql,
                        parameters={**ozon_params, "api_ozon_accounts": api_ozon_accounts},
                        settings={"max_block_size": 1024},
                    )
                    with stream:
                        for block in stream:
                            for op_row in block:
                                acc_id, raw = op_row[:2]
                                acc_str = str(acc_id)
                                payload = json.loads(raw, parse_float=Decimal)
                                if len(op_row) > 2 and op_row[2]:
                                    payload["_bormostats_operation_type"] = str(op_row[2])
                                op_date_raw = str(payload.get("date") or "")[:10]
                                if len(op_date_raw) == 10:
                                    try:
                                        op_day_parsed = date.fromisoformat(op_date_raw)
                                    except ValueError:
                                        ozon_raw_invalid.add(acc_str)
                                        continue
                                    if op_day_parsed < date_from or op_day_parsed > date_to:
                                        continue
                                    ozon_finance_days[acc_str].add(op_day_parsed)
                                else:
                                    ozon_raw_invalid.add(acc_str)
                                    continue
                                op_id_val = str(
                                    payload.get("operation_id")
                                    or payload.get("accrual_id")
                                    or (op_row[3] if len(op_row) > 3 else "")
                                    or ""
                                ).strip()
                                if not op_id_val:
                                    # Historical malformed data must remain visible as unverified,
                                    # not disappear from the financial total; new loads reject it.
                                    ozon_raw_invalid.add(acc_str)
                                elif (op_day_parsed, op_id_val) in ozon_seen_op_ids[acc_str]:
                                    ozon_raw_invalid.add(acc_str)
                                    continue
                                else:
                                    ozon_seen_op_ids[acc_str].add((op_day_parsed, op_id_val))
                                    if not payload.get("accrual_id"):
                                        payload["accrual_id"] = op_id_val
                                try:
                                    raw_amount = source_amount(payload.get("total_amount"))
                                    currency = payload.get("total_amount") or {}
                                    if isinstance(currency, dict) and currency.get(
                                        "currency"
                                    ) not in (None, "", "RUB"):
                                        raise ValueError("Non-RUB accrual")
                                    day_sums = ozon_raw_daily[acc_str]
                                    day_sums[op_day_parsed] = (
                                        day_sums.get(op_day_parsed, ZERO) + raw_amount
                                    )
                                except ValueError:
                                    ozon_raw_invalid.add(acc_str)
                                posting = payload.get("posting") or {}
                                op_model = _ozon_op_model(acc_str, payload)
                                if op_model:
                                    for p_item in posting.get("products") or []:
                                        p_sku = str(p_item.get("sku") or "").strip()
                                        if p_sku:
                                            sku_models[("ozon", acc_str, p_sku)].add(op_model)
                                if allowed_models and op_model not in allowed_models:
                                    if not op_model:
                                        excluded_unattributed_rub += number(
                                            payload.get("total_amount")
                                        )
                                    continue
                                order_key = str(
                                    posting.get("posting_number")
                                    or payload.get("unit_number")
                                    or ""
                                )
                                if (acc_str, order_key) in ozon_posting_dates:
                                    payload["_bormostats_order_created_at"] = ozon_posting_dates[
                                        (acc_str, order_key)
                                    ]
                                engines[("ozon", acc_str)].add(payload)
                                ozon_finance_rows_by_acc[acc_str] += 1
                                has_sku = any(
                                    str(p.get("sku") or "").strip()
                                    for p in (posting.get("products") or [])
                                )
                                non_item = payload.get("non_item_fee")
                                if non_item:
                                    amt = -number(non_item.get("accrued"))
                                    if amt != ZERO:
                                        op_name = str(ozon_fee_name(non_item, payload))
                                        lbl = (
                                            f"{op_name} ({op_date_raw})" if op_date_raw else op_name
                                        )
                                        unattributed_ops[("ozon", acc_str)][lbl] += amt
                                for fee in (payload.get("container_fees") or {}).get("fees") or []:
                                    amt = -number(fee.get("accrued"))
                                    if amt != ZERO:
                                        op_name = str(ozon_fee_name(fee, payload))
                                        lbl = (
                                            f"{op_name} ({op_date_raw})" if op_date_raw else op_name
                                        )
                                        unattributed_ops[("ozon", acc_str)][lbl] += amt
                                if (
                                    not has_sku
                                    and not non_item
                                    and not (
                                        (payload.get("container_fees") or {}).get("fees") or []
                                    )
                                    and not ((payload.get("item_fees") or {}).get("fees") or [])
                                ):
                                    amt = -number(payload.get("total_amount"))
                                    if amt != ZERO:
                                        op_name = str(
                                            payload.get("operation_type_name")
                                            or payload.get("operation_type")
                                            or "Прочее начисление Ozon"
                                        )
                                        lbl = (
                                            f"{op_name} ({op_date_raw})" if op_date_raw else op_name
                                        )
                                        unattributed_ops[("ozon", acc_str)][lbl] += amt
                except Exception:
                    ozon_raw_invalid.update(api_ozon_accounts)
                    LOGGER.exception(
                        "article_economics_ozon_ops_failed",
                        organization_id=self.org,
                        accounts=ozon_accounts,
                    )
                    warnings.append("Не удалось загрузить финансовые операции Ozon из ClickHouse.")

                if recognition_mode == "delivery":
                    delivered_all = sorted(
                        {
                            pn
                            for a in api_ozon_accounts
                            for pn in ozon_delivered_postings.get(a, set())
                        }
                    )
                    if delivered_all:
                        try:
                            ext_oz_sql = (
                                "SELECT account_id, operation_id, payload"
                                " FROM raw_ozon_finance_ops FINAL"
                                " WHERE account_id IN {api_ozon_accounts:Array(String)}"
                                " AND source='accrual_by_day'"
                                " AND operation_ts >= toDateTime("
                                "   addDays({stop:Date}, 1), 'Europe/Moscow')"
                                " AND operation_ts < toDateTime("
                                "   addDays({stop:Date}, 36), 'Europe/Moscow')"
                                " AND ("
                                "   JSONExtractString(payload, 'posting', 'posting_number')"
                                "     IN {delivered_postings:Array(String)}"
                                "   OR JSONExtractString(payload, 'unit_number')"
                                "     IN {delivered_postings:Array(String)}"
                                " )"
                            )
                            delivery_cutoff = date_to + timedelta(days=35)
                            for ext_row in self.ch.query(
                                ext_oz_sql,
                                parameters={
                                    **ozon_params,
                                    "api_ozon_accounts": api_ozon_accounts,
                                    "delivered_postings": delivered_all,
                                },
                            ).result_rows:
                                if len(ext_row) >= 3:
                                    acc_id, op_id_col, raw = ext_row[0], ext_row[1], ext_row[2]
                                else:
                                    acc_id, op_id_col, raw = ext_row[0], "", ext_row[1]
                                acc_str = str(acc_id)
                                payload = (
                                    json.loads(raw, parse_float=Decimal)
                                    if isinstance(raw, str)
                                    else raw
                                )
                                if not isinstance(payload, dict):
                                    continue
                                op_day_ext = _parse_event_date(payload.get("date"))
                                if (
                                    op_day_ext is None
                                    or op_day_ext <= date_to
                                    or op_day_ext > delivery_cutoff
                                ):
                                    continue
                                posting = payload.get("posting") or {}
                                p_num_val = str(
                                    posting.get("posting_number")
                                    or payload.get("unit_number")
                                    or ""
                                ).strip()
                                if not p_num_val or p_num_val not in ozon_delivered_postings.get(
                                    acc_str, set()
                                ):
                                    continue
                                op_id_val = str(
                                    op_id_col
                                    or payload.get("operation_id")
                                    or payload.get("accrual_id")
                                    or ""
                                ).strip()
                                if (
                                    op_id_val
                                    and (op_day_ext, op_id_val) in ozon_seen_op_ids[acc_str]
                                ):
                                    continue
                                if op_id_val:
                                    ozon_seen_op_ids[acc_str].add((op_day_ext, op_id_val))
                                op_model = _ozon_op_model(acc_str, payload)
                                if allowed_models and op_model not in allowed_models:
                                    continue
                                engines[("ozon", acc_str)].add(payload)
                                ozon_finance_rows_by_acc[acc_str] += 1
                            ozon_delivery_applied = True
                        except Exception:
                            LOGGER.debug(
                                "article_economics_ozon_delivery_mode_skipped",
                                organization_id=self.org,
                                accounts=api_ozon_accounts,
                            )
            recognition_mode_applied["ozon"] = "delivery" if ozon_delivery_applied else "operations"

            # CIS Buyouts
            snapshots: list[tuple[Any, ...]] = []
            cis_sql = (
                "SELECT account_id, day, sku, offer_id, product_name AS title,"
                " seller_price AS price, quantity, amount, payload, posting_number "
                "FROM raw_ozon_cis_buyouts FINAL"
                " WHERE account_id IN {ozon_accounts:Array(String)}"
                " AND day >= {start:Date} AND day <= {stop:Date}"
                " ORDER BY account_id, day, posting_number, sku"
            )
            if not allowed_models:
                try:
                    snapshots = list(self.ch.query(cis_sql, parameters=ozon_params).result_rows)
                except Exception:
                    LOGGER.exception(
                        "article_economics_ozon_cis_failed",
                        organization_id=self.org,
                        accounts=ozon_accounts,
                    )
                    warnings.append("Не удалось загрузить СНГ-выкупы Ozon из ClickHouse.")
                if not snapshots:
                    cis_fallback_sql = (
                        "SELECT account_id, day, payload FROM raw_ozon_cis_buyouts FINAL"
                        " WHERE account_id IN {ozon_accounts:Array(String)}"
                        " AND day >= {start:Date} AND day <= {stop:Date}"
                    )
                    try:
                        snapshots = list(
                            self.ch.query(cis_fallback_sql, parameters=ozon_params).result_rows
                        )
                    except Exception:
                        LOGGER.exception(
                            "article_economics_ozon_cis_fallback_failed",
                            organization_id=self.org,
                            accounts=ozon_accounts,
                        )

            for row in snapshots:
                account, day = row[:2]
                acc_str = str(account)
                day_val = date.fromisoformat(str(day)[:10]) if not isinstance(day, date) else day
                covered_cis.add((acc_str, day_val))
                raw = row[8] if len(row) >= 9 else row[2]
                try:
                    payload = (
                        json.loads(raw, parse_float=Decimal)
                        if isinstance(raw, str)
                        else (raw or {})
                    )
                except ValueError, TypeError:
                    payload = {}
                if not isinstance(payload, dict):
                    payload = {}
                if len(row) >= 9 and not isinstance(payload.get("products"), list):
                    _, _, sku_col, offer_col, title_col, price_col, qty_col, amt_col, _ = row[:9]
                    if not (sku_col or offer_col or qty_col or amt_col):
                        continue
                    raw_posting = str(payload.get("posting_number") or "").strip()
                    column_posting = str(row[9] or "").strip() if len(row) >= 10 else ""
                    actual_posting = raw_posting or column_posting
                    if raw_posting and column_posting and raw_posting != column_posting:
                        actual_posting = ""
                    if actual_posting in (str(sku_col).strip(), str(offer_col or "").strip()):
                        actual_posting = ""  # never synthesize an order key from the article
                    payload = {
                        "products": [
                            {
                                "sku": str(sku_col).strip(),
                                "posting_number": actual_posting,
                                "offer_id": str(offer_col or "").strip(),
                                "name": str(title_col or ""),
                                "quantity": payload.get("quantity")
                                if payload.get("quantity") is not None
                                else qty_col,
                                "seller_price_per_instance": payload.get(
                                    "seller_price_per_instance"
                                )
                                if payload.get("seller_price_per_instance") is not None
                                else price_col,
                                "amount": payload.get("amount")
                                if payload.get("amount") is not None
                                else amt_col,
                            }
                        ]
                    }
                valid_products = []
                for rec in payload.get("products") or []:
                    if not isinstance(rec, dict):
                        continue
                    sku_str = str(rec.get("sku") or "").strip()
                    posting = str(rec.get("posting_number") or "").strip()
                    offer = str(rec.get("offer_id") or "").strip()
                    if eaeu_mode == "exclude":
                        continue
                    if not posting or posting in {sku_str, offer}:
                        unconfirmed_key = (acc_str, sku_str or "unallocated")
                        cis_unconfirmed[unconfirmed_key] += number(rec.get("amount"))
                        cis_unconfirmed_qty[unconfirmed_key] += number(rec.get("quantity"))
                        _ = engines[("ozon", acc_str)].rows[unconfirmed_key[1]]
                        continue
                    try:
                        parse_buyouts({"products": [rec]})
                    except ValueError:
                        unconfirmed_key = (acc_str, sku_str or "unallocated")
                        cis_unconfirmed[unconfirmed_key] += number(rec.get("amount"))
                        cis_unconfirmed_qty[unconfirmed_key] += number(rec.get("quantity"))
                        _ = engines[("ozon", acc_str)].rows[unconfirmed_key[1]]
                        continue
                    valid_products.append(rec)
                    sku_cards_fallback.setdefault(
                        ("ozon", sku_str), {"offer_id": offer, "title": str(rec.get("name") or "")}
                    )
                # Process individually: a repeated SKU/posting is deduplicated by the engine.
                for rec in valid_products:
                    engines[("ozon", acc_str)].add_buyouts(
                        day_val, {"products": [rec]}, mode=eaeu_mode
                    )

            for aid in ozon_accounts:
                eng_cis = engines[("ozon", aid)]
                for day_str, posting, sku_str, qty in eng_cis.buyout_events:
                    ozon_cis_events[(aid, sku_str)].append(
                        (date.fromisoformat(day_str), posting, qty)
                    )
                for _, sku_str in eng_cis.buyout_conflicts:
                    cis_unconfirmed.setdefault((aid, sku_str), ZERO)
            if cis_unconfirmed:
                warnings.append(
                    "Часть выкупов ЕАЭС не подтверждена идентификатором "
                    "или имеет конфликт количества. Суммы не добавлены повторно."
                )

            requested_days = [
                date_from + timedelta(days=i) for i in range((date_to - date_from).days + 1)
            ]
            cis_missing_days = sorted(
                {
                    day.isoformat()
                    for account in ozon_accounts
                    for day in requested_days
                    if (account, day) not in covered_cis
                }
            )
            cis_complete = not cis_missing_days and not cis_unconfirmed

            sku_ads_by_acc: dict[str, list[tuple[Any, ...]]] = defaultdict(list)
            ad_sql = (
                "SELECT account_id, day, campaign_id, toString(sku) AS sku, cost"
                " FROM raw_ozon_sku_ad_reports FINAL"
                " WHERE account_id IN {ozon_accounts:Array(String)}"
                " AND day >= {start:Date} AND day <= {stop:Date}"
            )
            try:
                for row in self.ch.query(ad_sql, parameters=ozon_params).result_rows:
                    if allowed_models:
                        excluded_unattributed_rub -= number(row[4] if len(row) > 4 else 0)
                    else:
                        ozon_ads_loaded = True
                        sku_ads_by_acc[str(row[0])].append(row[1:])
            except Exception:
                LOGGER.exception(
                    "article_economics_ozon_ads_failed",
                    organization_id=self.org,
                    accounts=ozon_accounts,
                )
                warnings.append("Не удалось загрузить рекламные отчёты Ozon из ClickHouse.")

            cpo_by_acc: dict[str, dict[str, list[dict[str, Any]]]] = defaultdict(dict)
            if not allowed_models:
                try:
                    for aid_c, day_c, count_c, cost_c, payload_c in self.ch.query(
                        "SELECT account_id, day, row_count, cost, payload"
                        " FROM raw_ozon_cpo_daily FINAL"
                        " WHERE account_id IN {ozon_accounts:Array(String)}"
                        " AND day BETWEEN {start:Date} AND {stop:Date}",
                        parameters=ozon_params,
                    ).result_rows:
                        if str(aid_c) not in ozon_accounts or str(aid_c) in snapshot_accounts:
                            continue
                        try:
                            day_obj = date.fromisoformat(str(day_c)[:10])
                            rows_c = parse_cpo_day(json.loads(payload_c), day_obj)
                            if len(rows_c) != int(count_c) or sum(
                                (x["cost"] for x in rows_c), ZERO
                            ) != number(cost_c):
                                raise ValueError("CPO snapshot totals do not reconcile")
                            cpo_by_acc[str(aid_c)][day_obj.isoformat()] = rows_c
                            ozon_ads_loaded = True
                        except ValueError, TypeError, KeyError:
                            warnings.append("Неподтверждённый снимок CPO Ozon: расход не разнесён.")
                except Exception:
                    if any(engines[("ozon", aid)].cpo_charges for aid in ozon_accounts):
                        warnings.append("Отчёт CPO Ozon ещё не загружен или недоступен.")

            for aid in ozon_accounts:
                eng = engines[("ozon", aid)]
                allocated_by_key[("ozon", aid)] = eng.allocate()
                linked_ads, matched_campaigns = eng.bind_ad_costs(
                    sku_ads_by_acc.get(aid, []), ad_mode=ad_mode
                )
                if eng.cpo_charges or cpo_by_acc.get(aid):
                    linked_ads += eng.bind_cpo_costs(cpo_by_acc.get(aid, {}), ad_mode=ad_mode)
                if linked_ads:
                    allocated_by_key[("ozon", aid)]["marketing"] = (
                        allocated_by_key[("ozon", aid)].get("marketing", ZERO) - linked_ads
                    )
                linked_ads_by_key[("ozon", aid)] = linked_ads
                matched_campaigns_by_key[("ozon", aid)] = matched_campaigns

            # Check Ozon sales presence (for missing finance diagnostics)
            try:
                ozon_sales_model_filter = (
                    " AND fulfillment_model IN {allowed_models:Array(String)}"
                    if allowed_models
                    else ""
                )
                if len(ozon_accounts) == 1:
                    ozon_sales_cnt = self.ch.query(
                        "SELECT count() FROM stg_sales FINAL"
                        " WHERE marketplace = 'ozon'"
                        " AND account_id IN {ozon_accounts:Array(String)}"
                        " AND day BETWEEN {start:Date} AND {stop:Date}"
                        f"{ozon_sales_model_filter}",
                        parameters=ozon_params,
                    ).result_rows
                    if ozon_sales_cnt and int(ozon_sales_cnt[0][0] or 0) > 0:
                        ozon_sales_loaded_by_acc.add(ozon_accounts[0])
                else:
                    ozon_sales_rows = self.ch.query(
                        "SELECT DISTINCT account_id FROM stg_sales FINAL"
                        " WHERE marketplace = 'ozon'"
                        " AND account_id IN {ozon_accounts:Array(String)}"
                        " AND day BETWEEN {start:Date} AND {stop:Date}"
                        f"{ozon_sales_model_filter}",
                        parameters=ozon_params,
                    ).result_rows
                    for row in ozon_sales_rows:
                        if row and row[0]:
                            ozon_sales_loaded_by_acc.add(str(row[0]))
            except Exception:
                pass
            ozon_sales_loaded = bool(ozon_sales_loaded_by_acc)

            # Independent day-level control from raw official balance response. This is
            # deliberately separate from delivery recognition, EAEU and SKU allocations.
            balance_values: dict[str, dict[date, Decimal]] = defaultdict(dict)
            balance_invalid: set[str] = set()
            try:
                for aid_b, day_b, raw_b in self.ch.query(
                    "SELECT account_id, day, payload FROM raw_ozon_finance_balance FINAL"
                    " WHERE account_id IN {ozon_accounts:Array(String)}"
                    " AND day BETWEEN {start:Date} AND {stop:Date}",
                    parameters=ozon_params,
                ).result_rows:
                    aid_b = str(aid_b)
                    if aid_b not in ozon_accounts:
                        continue
                    try:
                        d_b = date.fromisoformat(str(day_b)[:10])
                        obj_b = (
                            json.loads(raw_b, parse_float=Decimal)
                            if isinstance(raw_b, str)
                            else raw_b
                        )
                        balance_values[aid_b][d_b] = balance_accrued(obj_b)
                    except ValueError, TypeError:
                        balance_invalid.add(aid_b)
            except Exception:
                balance_invalid.update(ozon_accounts)
            confirmed_empty: dict[str, set[date]] = defaultdict(set)
            try:
                from common.task_runs import query_scoped_task_runs

                runs = query_scoped_task_runs(
                    self.ch,
                    allowed_accounts=[("ozon", aid) for aid in ozon_accounts],
                    task_names=[
                        "tasks.ozon_collect.ozon_finance_incremental",
                        "tasks.ozon_collect.ozon_finance_backfill_days",
                    ],
                    limit=500,
                )
                for run in runs:
                    meta = run.get("meta") or {}
                    aid_e = str(meta.get("account_id") or "")
                    if aid_e not in ozon_accounts or run.get("status") != "success":
                        continue
                    for day_e in meta.get("confirmed_empty_days") or []:
                        confirmed_empty[aid_e].add(date.fromisoformat(str(day_e)))
            except Exception:
                pass
            for aid_b in ozon_accounts:
                control = reconcile_balance_days(
                    requested_days,
                    ozon_raw_daily.get(aid_b, {}),
                    balance_values.get(aid_b, {}),
                    confirmed_empty=confirmed_empty.get(aid_b, set()),
                    source_errors=aid_b in ozon_raw_invalid or aid_b in balance_invalid,
                )
                if aid_b in snapshot_accounts:
                    control["status"] = "not_applicable"
                    control["basis"] = "Выбран снимок XLSX, не API начислений"
                ozon_balance_reconciliation[aid_b] = control
                if control["status"] == "mismatch":
                    warnings.append(
                        "Ozon: начисления API и баланс расходятся по датам; требуется сверка."
                    )

            # Reconcile Ozon with mrt_finance_daily & check completeness
            ozon_finance_status = "complete"
            ozon_last_finance_at: str | None = None
            ozon_finance_error_msg: str | None = None
            ozon_fin_by_acc: dict[str, dict[str, Any]] = {}
            try:
                ozon_fin_sql = (
                    "SELECT account_id, sum(net_accrued) AS total_net_accrued,"
                    " count() AS fin_days, maxOrNull(day) AS last_day"
                    " FROM mrt_finance_daily FINAL"
                    " WHERE marketplace = 'ozon' AND account_id IN {ozon_accounts:Array(String)}"
                    " AND day BETWEEN {start:Date} AND {stop:Date}"
                    + (
                        " AND fulfillment_model IN {allowed_models:Array(String)}"
                        if allowed_models
                        else ""
                    )
                    + " GROUP BY account_id"
                )
                for fin_row in self.ch.query(ozon_fin_sql, parameters=ozon_params).named_results():
                    aid_val = str(fin_row.get("account_id") or ozon_accounts[0])
                    ozon_fin_by_acc[aid_val] = fin_row
                    if fin_row.get("last_day"):
                        ozon_last_finance_at = str(fin_row["last_day"])
            except Exception:
                LOGGER.exception(
                    "article_economics_ozon_finance_reconcile_failed",
                    organization_id=self.org,
                    accounts=ozon_accounts,
                )
                warnings.append("Не удалось сверить начисления Ozon с mrt_finance_daily.")

            rl_status, rl_msg = _inspect_task_rate_limit(
                "tasks.ozon_collect.ozon_finance",
                "Финансовый отчёт Ozon ожидает лимита API (HTTP 429); данные за период неполные.",
                "Ошибка загрузки финансового отчёта Ozon.",
            )
            if rl_status:
                ozon_finance_status = rl_status
                ozon_finance_error_msg = rl_msg
            elif rl_msg:
                ozon_finance_error_msg = rl_msg

            for aid_val in ozon_accounts:
                eng = engines[("ozon", aid_val)]
                fin_row = ozon_fin_by_acc.get(aid_val)
                fin_days = int((fin_row or {}).get("fin_days") or 0)
                target_net = (
                    Decimal(str(fin_row["total_net_accrued"]))
                    if fin_row and fin_row.get("total_net_accrued") is not None
                    else ZERO
                )
                raw_fin_rows = ozon_finance_rows_by_acc.get(aid_val, 0)
                if raw_fin_rows == 0 and fin_days == 0:
                    if eng.raw_total != ZERO or aid_val in ozon_sales_loaded_by_acc:
                        reconciliation_unavailable_accounts.append(f"ozon:{aid_val}")
                        if ozon_finance_status == "complete":
                            ozon_finance_status = "missing"
                        if not ozon_finance_error_msg:
                            ozon_finance_error_msg = (
                                "Финансовые транзакции Ozon за выбранный период не загружены."
                            )
                    continue
                if (
                    not allowed_models
                    and len(ozon_finance_days.get(aid_val, set())) < total_req_days
                    and fin_days < total_req_days
                    and ozon_finance_status == "complete"
                ):
                    ozon_finance_status = "partial"
                    if not ozon_finance_error_msg:
                        covered_oz_cnt = len(ozon_finance_days.get(aid_val, set()))
                        ozon_finance_error_msg = (
                            f"Финансовые транзакции Ozon покрывают "
                            f"{covered_oz_cnt} из {total_req_days} дн. периода."
                        )
                # The raw balance API is the independent accounting control.
                # Never compare a partial mart total against the full raw period
                # or include separate EAEU receipts in the internal-RF control.
                if not allowed_models and aid_val not in snapshot_accounts:
                    control = ozon_balance_reconciliation.get(aid_val, {})
                    compared = int(control.get("compared_days") or 0)
                    if compared < total_req_days or control.get("source_errors"):
                        # Legacy closed zero periods are supported only with full
                        # mart coverage and no sales, raw accruals or EAEU receipts.
                        # Missing finance for an active account is never zero.
                        confirmed_empty_mart = (
                            compared == 0
                            and not control.get("source_errors")
                            and fin_days >= total_req_days
                            and target_net == ZERO
                            and raw_fin_rows == 0
                            and eng.raw_total == ZERO
                            and aid_val not in ozon_sales_loaded_by_acc
                        )
                        if not confirmed_empty_mart:
                            reconciliation_unavailable_accounts.append(f"ozon:{aid_val}")
                    else:
                        delta = Decimal(str(control.get("signed_delta_rub") or 0))
                        if abs(delta) >= CENT:
                            unreconciled_delta_total += delta
                            unreconciled_breakdown[f"ozon:{aid_val}"] = float(delta)
                elif fin_days >= total_req_days:
                    # Scope-filtered or imported XLSX mode lacks comparable raw
                    # account balances; compare a complete matching mart only.
                    delta = target_net - eng.raw_total
                    if abs(delta) > CENT:
                        unreconciled_delta_total += delta
                        unreconciled_breakdown[f"ozon:{aid_val}"] = float(delta)
                elif fin_days or raw_fin_rows:
                    reconciliation_unavailable_accounts.append(f"ozon:{aid_val}")

            mp_finance_status["ozon"] = ozon_finance_status
            mp_last_finance_at["ozon"] = ozon_last_finance_at
            mp_finance_error_msg["ozon"] = ozon_finance_error_msg
            source_coverage["ozon"] = {
                "orders": "loaded"
                if (ozon_sales_loaded or any(ozon_finance_rows_by_acc.values()))
                else "missing",
                "finance": ozon_finance_status,
                "balance": (
                    "loaded"
                    if all(c["status"] == "matched" for c in ozon_balance_reconciliation.values())
                    else "missing"
                    if all(
                        c["status"] == "unavailable" for c in ozon_balance_reconciliation.values()
                    )
                    else "partial"
                ),
                "cis": "loaded" if cis_complete else "partial",
                "ads": (
                    "partial"
                    if ozon_ads_loaded
                    and any(
                        engines[("ozon", aid)].ad_allocation_status in ("partial", "unallocated")
                        for aid in ozon_accounts
                    )
                    else "loaded"
                    if ozon_ads_loaded
                    else "missing"
                ),
            }

        # WB branch
        wb_accounts = [aid for mp, aid in accounts if mp == "wb"]
        self._last_wb_op_resolver: Any = None
        wb_sku_estimated: dict[tuple[str, str], bool] = defaultdict(bool)
        wb_sku_status_reason: dict[tuple[str, str], str] = {}
        if wb_accounts:
            wb_params = {**params, "wb_accounts": wb_accounts}
            wb_srid_models: dict[tuple[str, str], str] = {}
            wb_warehouse_models: dict[tuple[str, str], str] = {}
            with contextlib.suppress(Exception):
                for s_aid, s_id, s_fm in self.ch.query(
                    "SELECT account_id, srid, fulfillment_model FROM stg_sales FINAL"
                    " WHERE marketplace = 'wb' AND account_id IN {wb_accounts:Array(String)}"
                    " AND srid IS NOT NULL AND srid != '' AND fulfillment_model != ''"
                    " AND day >= addDays({start:Date}, -90) AND day <= addDays({stop:Date}, 2)",
                    parameters=wb_params,
                ).result_rows:
                    if s_id and s_fm:
                        wb_srid_models[(str(s_aid), str(s_id))] = str(s_fm).upper()
                for o_aid, o_id, o_fm in self.ch.query(
                    "SELECT account_id, order_id, fulfillment_model FROM stg_orders FINAL"
                    " WHERE marketplace = 'wb' AND account_id IN {wb_accounts:Array(String)}"
                    " AND order_id != '' AND fulfillment_model != ''"
                    " AND day >= addDays({start:Date}, -90) AND day <= addDays({stop:Date}, 2)",
                    parameters=wb_params,
                ).result_rows:
                    if o_id and o_fm:
                        wb_srid_models.setdefault((str(o_aid), str(o_id)), str(o_fm).upper())
            with contextlib.suppress(Exception):
                for w_aid, w_name, w_fm in self.ch.query(
                    "SELECT account_id, name, fulfillment_model FROM raw_wb_warehouses FINAL"
                    " WHERE account_id IN {wb_accounts:Array(String)}",
                    parameters=wb_params,
                ).result_rows:
                    if w_name and w_fm:
                        wb_warehouse_models[(str(w_aid), str(w_name).strip().lower())] = str(
                            w_fm
                        ).upper()

            def _resolve_wb_op_model(aid_v: str, p_obj: dict[str, Any]) -> str:
                raw_wt = (
                    p_obj.get("warehouseType")
                    or p_obj.get("warehouse_type")
                    or p_obj.get("delivery_method")
                )
                norm_wt = normalize_fulfillment_model(raw_wt, marketplace="wb")
                if norm_wt:
                    return norm_wt
                srid_v = str(p_obj.get("srid") or "").strip()
                if srid_v and (aid_v, srid_v) in wb_srid_models:
                    return wb_srid_models[(aid_v, srid_v)]
                office_v = (
                    str(p_obj.get("office_name") or p_obj.get("officeName") or "").strip().lower()
                )
                if office_v and (aid_v, office_v) in wb_warehouse_models:
                    return wb_warehouse_models[(aid_v, office_v)]
                oper_v = str(
                    p_obj.get("supplier_oper_name")
                    or p_obj.get("sellerOperName")
                    or p_obj.get("doc_type_name")
                    or p_obj.get("docTypeName")
                    or ""
                ).lower()
                if (
                    number(p_obj.get("storage_fee") or p_obj.get("storageFee") or 0) != ZERO
                    or number(p_obj.get("acceptance") or 0) != ZERO
                    or "хранен" in oper_v
                    or "приемк" in oper_v
                    or "приёмк" in oper_v
                ):
                    return "FBW"
                return ""

            wb_unattr_engines: dict[str, AccrualEconomics] = defaultdict(AccrualEconomics)
            self._last_wb_op_resolver = _resolve_wb_op_model
            wb_report_days: dict[str, set[date]] = defaultdict(set)
            wb_fallback_net_by_acc: dict[str, Decimal] = defaultdict(lambda: ZERO)
            wb_sales_loaded_by_acc: set[str] = set()
            wb_seen_rrd_ids: dict[str, set[str]] = defaultdict(set)
            wb_sale_srids: dict[str, set[str]] = defaultdict(set)
            wb_delivery_applied = False
            wb_ads_loaded = False

            wb_sql = (
                "SELECT day, account_id, payload FROM raw_wb_sales_report FINAL"
                " WHERE account_id IN {wb_accounts:Array(String)}"
                " AND day BETWEEN {start:Date} AND {stop:Date}"
            )
            try:
                for r in self.ch.query(wb_sql, parameters=wb_params).named_results():
                    day_val = r["day"]
                    if isinstance(day_val, str):
                        day_val = date.fromisoformat(day_val[:10])
                    aid_val = str(r["account_id"])
                    wb_report_days[aid_val].add(day_val)
                    raw_p = r["payload"]
                    p = json.loads(raw_p, parse_float=Decimal) if isinstance(raw_p, str) else raw_p
                    if isinstance(p, dict):
                        wb_rrd_id = str(p.get("rrd_id") or "").strip()
                        if wb_rrd_id:
                            wb_seen_rrd_ids[aid_val].add(wb_rrd_id)
                        op_model = _resolve_wb_op_model(aid_val, p)
                        nm_id_raw = str(p.get("nm_id") or p.get("nmId") or "").strip()
                        if nm_id_raw and nm_id_raw != "0" and op_model:
                            sku_models[("wb", aid_val, nm_id_raw)].add(op_model)
                        if allowed_models and op_model not in allowed_models:
                            if not op_model:
                                u_eng = wb_unattr_engines[aid_val]
                                u_before = u_eng.raw_total
                                u_eng.add_wb_realization_row(p, default_day=day_val.isoformat())
                                excluded_unattributed_rub += u_eng.raw_total - u_before
                            continue
                        wb_srid = str(p.get("srid") or "").strip()
                        if wb_srid:
                            dt_l = (
                                str(
                                    p.get("doc_type_name")
                                    or p.get("docTypeName")
                                    or p.get("doc_type")
                                    or ""
                                )
                                .strip()
                                .lower()
                            )
                            on_l = (
                                str(
                                    p.get("supplier_oper_name")
                                    or p.get("sellerOperName")
                                    or p.get("oper_name")
                                    or ""
                                )
                                .strip()
                                .lower()
                            )
                            if (
                                ("продаж" in dt_l or "продаж" in on_l)
                                and "возврат" not in dt_l
                                and "возврат" not in on_l
                            ):
                                wb_sale_srids[aid_val].add(wb_srid)
                        eng_wb = engines[("wb", aid_val)]
                        raw_before = eng_wb.raw_total
                        eng_wb.add_wb_realization_row(p, default_day=day_val.isoformat())
                        if not nm_id_raw or nm_id_raw == "0":
                            unalloc_impact = raw_before - eng_wb.raw_total
                            if unalloc_impact != ZERO:
                                oper_name = str(
                                    p.get("supplier_oper_name")
                                    or p.get("sellerOperName")
                                    or p.get("doc_type_name")
                                    or p.get("docTypeName")
                                    or "Прочая операция WB"
                                ).strip()
                                unattributed_ops[("wb", aid_val)][
                                    f"{oper_name} ({day_val.isoformat()})"
                                ] += unalloc_impact
            except Exception:
                LOGGER.exception(
                    "article_economics_wb_sales_report_failed",
                    organization_id=self.org,
                    accounts=wb_accounts,
                )
                warnings.append("Не удалось загрузить отчёт реализации WB из ClickHouse.")

            if recognition_mode == "delivery":
                all_wb_srids = sorted({s for a in wb_accounts for s in wb_sale_srids.get(a, set())})
                if all_wb_srids:
                    try:
                        wb_ext_sql = (
                            "SELECT day, account_id, payload FROM raw_wb_sales_report FINAL"
                            " WHERE account_id IN {wb_accounts:Array(String)}"
                            " AND day BETWEEN addDays({stop:Date}, 1) AND addDays({stop:Date}, 35)"
                            " AND JSONExtractString(payload, 'srid') IN {wb_srids:Array(String)}"
                        )
                        delivery_cutoff = date_to + timedelta(days=35)
                        for r in self.ch.query(
                            wb_ext_sql,
                            parameters={**wb_params, "wb_srids": all_wb_srids},
                        ).named_results():
                            ext_day_val = _parse_event_date(r.get("day"))
                            if (
                                ext_day_val is None
                                or ext_day_val <= date_to
                                or ext_day_val > delivery_cutoff
                            ):
                                continue
                            day_val = ext_day_val
                            aid_val = str(r["account_id"])
                            raw_p = r["payload"]
                            p = (
                                json.loads(raw_p, parse_float=Decimal)
                                if isinstance(raw_p, str)
                                else raw_p
                            )
                            if not isinstance(p, dict):
                                continue
                            wb_srid = str(p.get("srid") or "").strip()
                            if not wb_srid or wb_srid not in wb_sale_srids.get(aid_val, set()):
                                continue
                            wb_rrd_id = str(p.get("rrd_id") or "").strip()
                            if wb_rrd_id and wb_rrd_id in wb_seen_rrd_ids[aid_val]:
                                continue
                            if wb_rrd_id:
                                wb_seen_rrd_ids[aid_val].add(wb_rrd_id)
                            op_model = _resolve_wb_op_model(aid_val, p)
                            nm_id_raw = str(p.get("nm_id") or p.get("nmId") or "").strip()
                            if nm_id_raw and nm_id_raw != "0" and op_model:
                                sku_models[("wb", aid_val, nm_id_raw)].add(op_model)
                            if allowed_models and op_model not in allowed_models:
                                continue
                            eng_wb = engines[("wb", aid_val)]
                            raw_before = eng_wb.raw_total
                            eng_wb.add_wb_realization_row(p, default_day=ext_day_val.isoformat())
                            if not nm_id_raw or nm_id_raw == "0":
                                unalloc_impact = raw_before - eng_wb.raw_total
                                if unalloc_impact != ZERO:
                                    oper_name = str(
                                        p.get("supplier_oper_name")
                                        or p.get("sellerOperName")
                                        or p.get("doc_type_name")
                                        or p.get("docTypeName")
                                        or "Прочая операция WB"
                                    ).strip()
                                    unattributed_ops[("wb", aid_val)][
                                        f"{oper_name} ({ext_day_val.isoformat()})"
                                    ] += unalloc_impact
                        wb_delivery_applied = True
                    except Exception:
                        LOGGER.debug(
                            "article_economics_wb_delivery_mode_skipped",
                            organization_id=self.org,
                            accounts=wb_accounts,
                        )
            recognition_mode_applied["wb"] = "delivery" if wb_delivery_applied else "operations"

            # Check missing days for fallback from stg_sales + mrt_price_current
            all_days = [
                date_from + timedelta(days=i) for i in range((date_to - date_from).days + 1)
            ]
            missing_wb_days = sorted(
                {d for aid in wb_accounts for d in all_days if d not in wb_report_days[aid]}
            )
            if missing_wb_days:
                wb_sales_sql = (
                    """SELECT
                  s.day AS day,
                  s.account_id AS account_id,
                  s.product_id AS product_id,
                  s.fulfillment_model AS fulfillment_model,
                  sumIf(s.qty, s.is_return = 0) AS sales_qty,
                  sumIf(s.price_gross * s.qty, s.is_return = 0) AS sales_rub,
                  sumIf(
                    s.buyer_price * s.qty,
                    s.is_return = 0 AND s.buyer_price IS NOT NULL
                  ) AS buyer_sales_rub,
                  countIf(s.is_return = 0 AND s.buyer_price IS NULL) AS missing_buyer_sales,
                  sumIf(abs(s.qty), s.is_return = 1) AS returns_qty,
                  sumIf(s.price_gross * abs(s.qty), s.is_return = 1) AS returns_rub,
                  sumIf(
                    s.buyer_price * abs(s.qty),
                    s.is_return = 1 AND s.buyer_price IS NOT NULL
                  ) AS buyer_returns_rub,
                  countIf(s.is_return = 1 AND s.buyer_price IS NULL) AS missing_buyer_returns,
                  any(p.commission_pct) AS commission_pct,
                  any(p.acquiring_rub) AS acquiring_rub,
                  any(p.logistics_rub) AS logistics_rub
                FROM stg_sales AS s FINAL
                LEFT JOIN (
                  SELECT
                    account_id,
                    product_id,
                    any(commission_pct) AS commission_pct,
                    any(acquiring_rub) AS acquiring_rub,
                    any(logistics_rub) AS logistics_rub
                  FROM mrt_price_current FINAL
                  WHERE marketplace = 'wb'
                  GROUP BY account_id, product_id
                ) AS p
                  ON s.account_id = p.account_id
                  AND s.product_id = p.product_id
                WHERE s.marketplace = 'wb'
                  AND s.account_id IN {wb_accounts:Array(String)}
                  AND s.day IN {missing_days:Array(Date)}
                  """
                    + (
                        " AND s.fulfillment_model IN {allowed_models:Array(String)} "
                        if allowed_models
                        else ""
                    )
                    + """GROUP BY s.day, s.account_id, s.product_id, s.fulfillment_model"""
                )
                try:
                    for r in self.ch.query(
                        wb_sales_sql,
                        parameters={**wb_params, "missing_days": missing_wb_days},
                    ).named_results():
                        aid_val = str(r["account_id"])
                        wb_sales_loaded_by_acc.add(aid_val)
                        day_val = r["day"]
                        if isinstance(day_val, str):
                            day_val = date.fromisoformat(day_val[:10])
                        if day_val in wb_report_days[aid_val]:
                            continue
                        comm_p = Decimal(str(r.get("commission_pct") or 0))
                        acq_unit = Decimal(str(r.get("acquiring_rub") or 0))
                        log_unit = Decimal(str(r.get("logistics_rub") or 0))
                        if "sales_qty" in r or "returns_qty" in r:
                            sales_q = Decimal(str(r.get("sales_qty") or 0))
                            sales_rev = Decimal(str(r.get("sales_rub") or 0))
                            buyer_sales_rev: Decimal | None = (
                                Decimal(str(r.get("buyer_sales_rub") or 0))
                                if int(r.get("missing_buyer_sales") or 0) == 0
                                else None
                            )
                            returns_q = Decimal(str(r.get("returns_qty") or 0))
                            returns_rev = Decimal(str(r.get("returns_rub") or 0))
                            buyer_returns_rev: Decimal | None = (
                                Decimal(str(r.get("buyer_returns_rub") or 0))
                                if int(r.get("missing_buyer_returns") or 0) == 0
                                else None
                            )
                        else:
                            raw_q = Decimal(str(r.get("qty") or 0))
                            raw_rev = Decimal(str(r.get("sales_rub") or 0))
                            sales_q = raw_q if raw_q >= ZERO else ZERO
                            sales_rev = raw_rev if raw_q >= ZERO else ZERO
                            buyer_sales_rev = None
                            returns_q = abs(raw_q) if raw_q < ZERO else ZERO
                            returns_rev = abs(raw_rev) if raw_q < ZERO else ZERO
                            buyer_returns_rev = None
                        eng_wb = engines[("wb", aid_val)]
                        raw_before = eng_wb.raw_total
                        wb_sku_key = str(r["product_id"])
                        wb_fm = str(r.get("fulfillment_model") or "").upper()
                        if wb_fm:
                            sku_models[("wb", aid_val, wb_sku_key)].add(wb_fm)
                        wb_day_s = str(r.get("day") or "")[:10]
                        wb_off_s = cards.get(("wb", aid_val, wb_sku_key), {}).get("offer_id", "")
                        if sales_q > ZERO or sales_rev != ZERO:
                            eng_wb.add_standardized_sale(
                                sku=wb_sku_key,
                                qty=sales_q,
                                revenue=sales_rev,
                                buyer_revenue=buyer_sales_rev,
                                commission=sales_rev * comm_p / Decimal(100),
                                acquiring=acq_unit * sales_q,
                                logistics=log_unit * sales_q,
                                day=wb_day_s,
                                offer_id=wb_off_s,
                                source="wb_sales_fallback",
                            )
                            wb_sku_estimated[(aid_val, wb_sku_key)] = True
                            wb_sku_status_reason.setdefault(
                                (aid_val, wb_sku_key), "Оценка по продажам и тарифам WB"
                            )
                        if returns_q > ZERO or returns_rev != ZERO:
                            eng_wb.add_standardized_sale(
                                sku=wb_sku_key,
                                qty=-returns_q,
                                revenue=-returns_rev,
                                buyer_revenue=-buyer_returns_rev
                                if buyer_returns_rev is not None
                                else None,
                                commission=-(returns_rev * comm_p / Decimal(100)),
                                acquiring=ZERO,
                                logistics=ZERO,
                                day=wb_day_s,
                                offer_id=wb_off_s,
                                source="wb_sales_fallback",
                            )
                            wb_sku_estimated[(aid_val, wb_sku_key)] = True
                            wb_sku_status_reason.setdefault(
                                (aid_val, wb_sku_key), "Оценка по продажам и тарифам WB"
                            )
                        wb_fallback_net_by_acc[aid_val] += eng_wb.raw_total - raw_before
                except Exception:
                    LOGGER.exception(
                        "article_economics_wb_fallback_failed",
                        organization_id=self.org,
                        accounts=wb_accounts,
                    )
                    msg = "Не удалось загрузить продажи WB (fallback) из ClickHouse."
                    warnings.append(msg)
                    errors.append(msg)

            # Reconcile with mrt_finance_daily.net_accrued per account
            # (never dump fallback delta into other_accruals)
            reconciled_wb: set[str] = set()
            wb_finance_status = "complete"
            wb_last_finance_at: str | None = None
            wb_finance_error_msg: str | None = None
            wb_fin_by_acc: dict[str, dict[str, Any]] = {}
            wb_fin_sql = (
                "SELECT account_id, sum(net_accrued) AS total_net_accrued,"
                " count() AS fin_days, maxOrNull(day) AS last_day "
                "FROM mrt_finance_daily FINAL "
                "WHERE marketplace = 'wb' AND account_id IN {wb_accounts:Array(String)} "
                "AND day BETWEEN {start:Date} AND {stop:Date} "
                + (
                    "AND fulfillment_model IN {allowed_models:Array(String)} "
                    if allowed_models
                    else ""
                )
                + "GROUP BY account_id"
            )
            try:
                for fin_row in self.ch.query(wb_fin_sql, parameters=wb_params).named_results():
                    if fin_row.get("total_net_accrued") is None:
                        continue
                    aid_val = str(fin_row.get("account_id") or wb_accounts[0])
                    wb_fin_by_acc[aid_val] = fin_row
                    if fin_row.get("last_day"):
                        wb_last_finance_at = str(fin_row["last_day"])
            except Exception:
                LOGGER.exception(
                    "article_economics_wb_finance_reconcile_failed",
                    organization_id=self.org,
                    accounts=wb_accounts,
                )
                warnings.append("Не удалось сверить начисления WB с mrt_finance_daily.")

            rl_status, rl_msg = _inspect_task_rate_limit(
                "tasks.wb_collect.wb_finance",
                "Финансовый отчёт реализации Wildberries ожидает лимита API (HTTP 429); "
                "данные за период неполные.",
                "Ошибка загрузки отчёта реализации Wildberries.",
            )
            if rl_status:
                wb_finance_status = rl_status
                wb_finance_error_msg = rl_msg
            elif rl_msg:
                wb_finance_error_msg = rl_msg

            for aid_val in wb_accounts:
                eng = engines[("wb", aid_val)]
                fin_row = wb_fin_by_acc.get(aid_val)
                fin_days = int((fin_row or {}).get("fin_days") or 0)
                target_net = (
                    Decimal(str(fin_row["total_net_accrued"]))
                    if fin_row and fin_row.get("total_net_accrued") is not None
                    else ZERO
                )
                covered_days_count = len(wb_report_days.get(aid_val, set()))
                # Rule 1: Missing realization report -> never reconcile against 0
                if covered_days_count == 0 and fin_days == 0:
                    if eng.raw_total != ZERO or aid_val in wb_sales_loaded_by_acc:
                        reconciliation_unavailable_accounts.append(f"wb:{aid_val}")
                        if wb_finance_status == "complete":
                            wb_finance_status = "missing"
                        if not wb_finance_error_msg:
                            wb_finance_error_msg = (
                                "Отчёт реализации Wildberries (reportDetailByPeriod) за выбранный "
                                "период не загружен. Показаны расчётные данные по продажам и "
                                "тарифам."
                            )
                    continue
                # Rule 2: Partial weekly realization report + fallback days
                if (
                    not allowed_models
                    and covered_days_count < total_req_days
                    and (wb_fallback_net_by_acc[aid_val] != ZERO or fin_days < total_req_days)
                ):
                    if wb_finance_status == "complete":
                        wb_finance_status = "partial"
                    if not wb_finance_error_msg:
                        wb_finance_error_msg = (
                            f"Отчёт реализации Wildberries покрывает {covered_days_count} из "
                            f"{total_req_days} дн. периода; за незакрытые дни показаны расчётные "
                            f"данные по продажам и тарифам."
                        )
                # Rule 3: Compare target_net ONLY against realization part (exclude fallback sales!)
                realization_net = eng.raw_total - wb_fallback_net_by_acc[aid_val]
                delta = target_net - realization_net
                if abs(delta) > Decimal("0.01"):
                    unreconciled_delta_total += delta
                    unreconciled_breakdown[f"wb:{aid_val}"] = float(delta)
                reconciled_wb.add(aid_val)

            mp_finance_status["wb"] = wb_finance_status
            mp_last_finance_at["wb"] = wb_last_finance_at
            mp_finance_error_msg["wb"] = wb_finance_error_msg

            # WB Ads linking (mrt_ad_performance_daily is campaign-level; use mrt_ads_daily)
            wb_ads_linked_by_acc: dict[str, Decimal] = defaultdict(lambda: ZERO)
            wb_fin_marketing_by_acc: dict[str, Decimal] = {
                aid: sum(
                    (row.get("marketing", ZERO) for row in engines[("wb", aid)].rows.values()),
                    ZERO,
                )
                for aid in wb_accounts
            }
            wb_tot_ads_by_acc: dict[str, Decimal] = defaultdict(lambda: ZERO)
            try:
                wb_total_ads_sql = (
                    "SELECT account_id, sum(cost) AS total_cost FROM mrt_ads_daily FINAL "
                    "WHERE marketplace = 'wb' AND account_id IN {wb_accounts:Array(String)} "
                    "AND day BETWEEN {start:Date} AND {stop:Date} "
                    "GROUP BY account_id"
                )
                wb_ads_rows = list(
                    self.ch.query(wb_total_ads_sql, parameters=wb_params).named_results()
                )
                for r in wb_ads_rows:
                    if r.get("total_cost") is None:
                        continue
                    aid_val = str(r.get("account_id") or wb_accounts[0])
                    tot_ads = number(r["total_cost"])
                    if allowed_models:
                        already_recorded = wb_fin_marketing_by_acc.get(aid_val, ZERO)
                        excluded_unattributed_rub -= max(ZERO, tot_ads - already_recorded)
                        continue
                    wb_ads_loaded = True
                    wb_tot_ads_by_acc[aid_val] = tot_ads
                    linked = wb_ads_linked_by_acc[aid_val]
                    already_recorded = wb_fin_marketing_by_acc.get(aid_val, ZERO)
                    eng_wb_ad = engines[("wb", aid_val)]
                    if aid_val in reconciled_wb:
                        if linked and ad_mode != "disabled":
                            eng_wb_ad.rows["unallocated"]["marketing"] = max(
                                ZERO,
                                eng_wb_ad.rows["unallocated"]["marketing"] - linked,
                            )
                        uncovered_ads = max(ZERO, tot_ads - max(already_recorded, linked))
                        if uncovered_ads:
                            eng_wb_ad.rows["unallocated"]["marketing"] += uncovered_ads
                            eng_wb_ad.raw_total -= uncovered_ads
                            if eng_wb_ad.collect_operations:
                                eng_wb_ad._log_op(
                                    source="wb_mrt_ads_daily",
                                    day=date_to.isoformat(),
                                    operation_id=f"wb_ads:{aid_val}",
                                    operation_type="Нераспределённая реклама WB",
                                    sku="unallocated",
                                    offer_id="",
                                    qty_contribution=0,
                                    amount=-uncovered_ads,
                                    bucket="unallocated",
                                    event_pk=f"wb_ads:{aid_val}",
                                    binding_basis="Без привязки",
                                )
                    else:
                        unalloc_ads = max(ZERO, tot_ads - linked)
                        if unalloc_ads:
                            eng_wb_ad.rows["unallocated"]["marketing"] += unalloc_ads
                            eng_wb_ad.raw_total -= unalloc_ads
                            if eng_wb_ad.collect_operations:
                                eng_wb_ad._log_op(
                                    source="wb_mrt_ads_daily",
                                    day=date_to.isoformat(),
                                    operation_id=f"wb_ads:{aid_val}",
                                    operation_type="Нераспределённая реклама WB",
                                    sku="unallocated",
                                    offer_id="",
                                    qty_contribution=0,
                                    amount=-unalloc_ads,
                                    bucket="unallocated",
                                    event_pk=f"wb_ads:{aid_val}",
                                    binding_basis="Без привязки",
                                )
            except Exception:
                LOGGER.exception(
                    "article_economics_wb_ads_failed",
                    organization_id=self.org,
                    accounts=wb_accounts,
                )
                warnings.append("Не удалось загрузить расходы на рекламу WB из ClickHouse.")

            for aid in wb_accounts:
                eng_wb_ad = engines[("wb", aid)]
                allocated_by_key[("wb", aid)] = eng_wb_ad.allocate()
                tot_ads_w = max(wb_tot_ads_by_acc[aid], wb_fin_marketing_by_acc.get(aid, ZERO))
                linked_w = wb_ads_linked_by_acc[aid]
                unalloc_w = eng_wb_ad.rows.get("unallocated", {}).get("marketing", ZERO)
                eng_wb_ad.ad_pool_original = -tot_ads_w
                eng_wb_ad.ad_allocated_to_skus = -linked_w
                eng_wb_ad.ad_discrepancy = ZERO
                if ad_mode == "disabled":
                    eng_wb_ad.ad_allocation_status = "disabled"
                elif (tot_ads_w == ZERO and unalloc_w == ZERO) or (
                    linked_w > ZERO and unalloc_w <= CENT
                ):
                    eng_wb_ad.ad_allocation_status = "full"
                elif linked_w > ZERO and unalloc_w > CENT:
                    eng_wb_ad.ad_allocation_status = "partial"
                else:
                    eng_wb_ad.ad_allocation_status = "unallocated"

            for aid in wb_accounts:
                linked_ads_by_key[("wb", aid)] = wb_ads_linked_by_acc[aid]
            wb_orders_loaded = bool(wb_sales_loaded_by_acc) or any(wb_report_days.values())
            source_coverage["wb"] = {
                "orders": "loaded" if wb_orders_loaded else "missing",
                "finance": wb_finance_status,
                "ads": "loaded" if wb_ads_loaded else "missing",
            }

        # YM branch
        ym_accounts = [aid for mp, aid in accounts if mp == "ym"]
        ym_campaign_models: dict[str, str] = {}
        if ym_accounts:
            with contextlib.suppress(Exception):
                for c_aid, c_type in self.ch.query(
                    "SELECT account_id, campaign_type FROM raw_ym_campaigns FINAL"
                    " WHERE account_id IN {ym_aids:Array(String)}",
                    parameters={"ym_aids": ym_accounts},
                ).result_rows:
                    ym_campaign_models[str(c_aid)] = (
                        normalize_fulfillment_model(c_type, marketplace="ym") or "FBY"
                    )
        if ym_accounts and allowed_models:
            ym_accounts = [
                aid for aid in ym_accounts if ym_campaign_models.get(aid, "FBY") in allowed_models
            ]
        ym_finance_status = "complete"
        ym_last_finance_at: str | None = None
        ym_finance_error_msg: str | None = None
        ym_ads_loaded = False
        ym_orders_loaded = False
        ym_orders_loaded_by_acc: set[str] = set()
        ym_unattributed_ops: dict[str, dict[str, Decimal]] = defaultdict(
            lambda: defaultdict(lambda: ZERO)
        )
        ym_sku_bonus_accrued: dict[tuple[str, str], Decimal] = defaultdict(lambda: ZERO)
        ym_sku_bonus_netted: dict[tuple[str, str], Decimal] = defaultdict(lambda: ZERO)
        ym_unalloc_bonus_netted: dict[str, Decimal] = defaultdict(lambda: ZERO)
        ym_bonuses_loaded_by_acc: set[str] = set()
        ym_services_loaded_by_acc: set[str] = set()
        ym_period_money_net: dict[str, Decimal] = defaultdict(lambda: ZERO)
        ym_sku_estimated: dict[tuple[str, str], bool] = defaultdict(bool)
        ym_sku_status_reason: dict[tuple[str, str], str] = {}
        ym_sku_has_netting_coverage: dict[tuple[str, str], bool] = defaultdict(bool)
        ym_sku_has_after_netting_fin: dict[tuple[str, str], bool] = defaultdict(bool)
        ym_sku_unconfirmed_netting: dict[tuple[str, str], bool] = defaultdict(bool)
        ym_non_sale_breakdown: dict[str, dict[str, float]] = defaultdict(
            lambda: {"unredeemed": 0.0, "cancelled": 0.0, "open": 0.0, "ads_no_order": 0.0}
        )
        ym_order_status: dict[tuple[str, str], str] = {}
        ym_order_substatus: dict[tuple[str, str], str] = {}
        ym_svc_negative_netted: dict[tuple[str, str, str], Decimal] = defaultdict(lambda: ZERO)
        ym_svc_non_sale_subtypes: dict[tuple[str, str], set[str]] = defaultdict(set)

        if ym_accounts:
            ym_params = {**params, "ym_accounts": ym_accounts}

            # A blank or conflicting line makes the order ambiguous for SKU fallback.
            single_offer: dict[tuple[str, str], str] = {}
            # Load YM order statuses for ALL orders (not only stg_sales)
            try:
                for o_row in self.ch.query(
                    "SELECT account_id, order_id, status, substatus, offer_id"
                    " FROM raw_ym_orders FINAL"
                    " WHERE account_id IN {ym_accounts:Array(String)}",
                    parameters=ym_params,
                ).named_results():
                    oid_k = str(o_row.get("order_id") or "").strip()
                    if oid_k and oid_k != "0":
                        o_key = (str(o_row["account_id"]), oid_k)
                        line_offer = str(o_row.get("offer_id") or "").strip()
                        if single_offer.setdefault(o_key, line_offer) != line_offer:
                            single_offer[o_key] = ""
                        if o_row.get("status"):
                            ym_order_status[o_key] = str(o_row["status"]).strip().upper()
                        if o_row.get("substatus"):
                            ym_order_substatus[o_key] = str(o_row["substatus"]).strip().upper()
            except Exception:
                LOGGER.debug(
                    "article_economics_ym_order_statuses_unavailable", accounts=ym_accounts
                )
                single_offer.clear()

            # Build canonical offer_id <-> sku_key lookup for YM (merges duplicate pids like AS801)
            ym_offer_to_sku: dict[tuple[str, str], str] = {}
            ym_pid_to_sku: dict[tuple[str, str], str] = {}
            for (c_mp, c_aid, c_pid), card in cards.items():
                if c_mp == "ym" and card.get("offer_id"):
                    off = str(card["offer_id"]).strip()
                    ym_offer_to_sku[(c_aid, off)] = str(c_pid)
                    ym_pid_to_sku[(c_aid, str(c_pid))] = str(c_pid)
            try:
                map_rows = self.ch.query(
                    "SELECT account_id, offer_id, market_sku FROM raw_ym_offer_mappings FINAL"
                    " WHERE account_id IN {ym_accounts:Array(String)}",
                    parameters=ym_params,
                ).result_rows
                for m_aid, m_offer, m_sku in map_rows:
                    if m_offer and m_sku and int(m_sku or 0) > 0:
                        aid_s, off_s, pid_s = str(m_aid), str(m_offer).strip(), str(m_sku)
                        ym_offer_to_sku.setdefault((aid_s, off_s), pid_s)
                        ym_pid_to_sku.setdefault((aid_s, pid_s), ym_offer_to_sku[(aid_s, off_s)])
            except Exception:
                LOGGER.debug(
                    "article_economics_ym_offer_mappings_unavailable", accounts=ym_accounts
                )

            def _canon_ym_sku(aid_v: str, offer_v: str | None, pid_v: str | None) -> str:
                off_s = str(offer_v or "").strip()
                pid_s = str(pid_v or "").strip()
                if off_s:
                    canon = ym_offer_to_sku.get((aid_v, off_s))
                    if canon:
                        if pid_s:
                            ym_pid_to_sku.setdefault((aid_v, pid_s), canon)
                        return canon
                    canon = pid_s or off_s
                    ym_offer_to_sku[(aid_v, off_s)] = canon
                    if pid_s:
                        ym_pid_to_sku[(aid_v, pid_s)] = canon
                    cards.setdefault(
                        ("ym", aid_v, canon),
                        {
                            "marketplace": "ym",
                            "account_id": aid_v,
                            "product_id": canon,
                            "offer_id": off_s,
                            "title": off_s,
                            "image_url": None,
                        },
                    )
                    return canon
                if pid_s:
                    return ym_pid_to_sku.get((aid_v, pid_s), pid_s)
                return "unallocated"

            # 1. Load order-level YM sales without collapsing order_id before coverage checks
            ym_sales_sql = """WITH ym_os_rows AS (
              SELECT
                s.account_id AS account_id,
                s.order_id AS order_id,
                s.offer_id AS offer_id,
                s.qty AS os_qty,
                coalesce(
                  nullIf(s.buyer_price, 0),
                  nullIf(
                    arraySum(
                      pr -> if(
                        upperUTF8(JSONExtractString(pr, 'type')) = 'BUYER',
                        if(
                          JSONExtract(pr, 'costPerItem', 'Nullable(Float64)') IS NOT NULL,
                          JSONExtractFloat(pr, 'costPerItem'),
                          JSONExtractFloat(pr, 'total') / greatest(s.qty, 1)
                        ),
                        0
                      ),
                      JSONExtractArrayRaw(s.payload, 'item', 'prices')
                    ),
                    0
                  ),
                  nullIf(JSONExtractFloat(s.payload, 'item', 'buyerPrice'), 0)
                ) AS eff_buyer_price,
                if(
                  o.seller_price > 0,
                  o.seller_price * s.qty,
                  greatest(
                    if(
                      coalesce(s.buyer_price, 0) > 0,
                      s.buyer_price * s.qty
                        + coalesce(s.cashback, 0)
                        + coalesce(s.marketplace_discount, 0),
                      0
                    ),
                    arraySum(
                      pr -> if(
                        upperUTF8(JSONExtractString(pr, 'type'))
                          IN ('BUYER', 'MARKETPLACE', 'CASHBACK', 'SUBSIDY'),
                        if(
                          JSONExtract(pr, 'total', 'Nullable(Float64)') IS NOT NULL,
                          JSONExtractFloat(pr, 'total'),
                          JSONExtractFloat(pr, 'costPerItem') * s.qty
                        ),
                        0
                      ),
                      JSONExtractArrayRaw(s.payload, 'item', 'prices')
                    )
                  )
                ) AS item_rev,
                sum(item_rev) OVER (PARTITION BY s.account_id, s.order_id) AS order_rev,
                sum(s.qty) OVER (PARTITION BY s.account_id, s.order_id) AS order_qty,
                if(order_rev > 0, item_rev / order_rev, s.qty / nullIf(order_qty, 0)) AS rev_share,
                if(
                  JSONLength(s.payload, 'order', 'commissions') > 0,
                  JSONExtractArrayRaw(s.payload, 'order', 'commissions'),
                  JSONExtractArrayRaw(s.payload, 'commissions')
                ) AS comm_arr,
                if(
                  s.fee IS NOT NULL,
                  s.fee,
                  if(
                    arrayExists(c -> JSONExtractString(c, 'type') = 'FEE', comm_arr),
                    arraySum(
                      c -> if(
                        JSONExtractString(c, 'type') = 'FEE',
                        if(
                          JSONExtract(c, 'actual', 'Nullable(Float64)') IS NOT NULL,
                          JSONExtractFloat(c, 'actual'),
                          JSONExtractFloat(c, 'predicted')
                        ),
                        0
                      ),
                      comm_arr
                    ) * rev_share,
                    CAST(NULL AS Nullable(Float64))
                  )
                ) AS eff_fee,
                if(
                  s.acquiring IS NOT NULL,
                  s.acquiring,
                  if(
                    arrayExists(
                      c -> JSONExtractString(c, 'type') IN ('AGENCY', 'PAYMENT_TRANSFER'),
                      comm_arr
                    ),
                    arraySum(
                      c -> if(
                        JSONExtractString(c, 'type') IN ('AGENCY', 'PAYMENT_TRANSFER'),
                        if(
                          JSONExtract(c, 'actual', 'Nullable(Float64)') IS NOT NULL,
                          JSONExtractFloat(c, 'actual'),
                          JSONExtractFloat(c, 'predicted')
                        ),
                        0
                      ),
                      comm_arr
                    ) * rev_share,
                    CAST(NULL AS Nullable(Float64))
                  )
                ) AS eff_acquiring,
                if(
                  s.logistics IS NOT NULL,
                  s.logistics,
                  if(
                    arrayExists(
                      c -> JSONExtractString(c, 'type') IN (
                        'DELIVERY_TO_CUSTOMER',
                        'EXPRESS_DELIVERY_TO_CUSTOMER',
                        'SORTING',
                        'INTAKE_SORTING',
                        'CROSSREGIONAL_DELIVERY',
                        'AGENCY_COMMISSION_3PL'
                      ),
                      comm_arr
                    ),
                    arraySum(
                      c -> if(
                        JSONExtractString(c, 'type') IN (
                          'DELIVERY_TO_CUSTOMER',
                          'EXPRESS_DELIVERY_TO_CUSTOMER',
                          'SORTING',
                          'INTAKE_SORTING',
                          'CROSSREGIONAL_DELIVERY',
                          'AGENCY_COMMISSION_3PL'
                        ),
                        if(
                          JSONExtract(c, 'actual', 'Nullable(Float64)') IS NOT NULL,
                          JSONExtractFloat(c, 'actual'),
                          JSONExtractFloat(c, 'predicted')
                        ),
                        0
                      ),
                      comm_arr
                    ) * rev_share,
                    CAST(NULL AS Nullable(Float64))
                  )
                ) AS eff_logistics,
                s.payload AS os_payload
              FROM raw_ym_order_stats AS s FINAL
              LEFT JOIN raw_ym_orders AS o FINAL
                ON o.account_id = s.account_id
                AND o.order_id = s.order_id
                AND o.offer_id = s.offer_id
              WHERE s.account_id IN {ym_accounts:Array(String)}
            )
            SELECT
              s.day AS day,
              s.account_id AS account_id,
              ifNull(s.order_id, '') AS order_id,
              ifNull(s.offer_id, '') AS offer_id,
              toString(s.product_id) AS product_id,
              s.is_return AS is_return,
              s.qty AS qty,
              s.price_gross AS price_gross,
              coalesce(
                nullIf(s.buyer_price, 0),
                nullIf(os.buyer_price, 0),
                nullIf(JSONExtractFloat(s.meta_json, 'item', 'buyerPrice'), 0),
                nullIf(JSONExtractFloat(s.meta_json, 'raw', 'item', 'buyerPrice'), 0),
                nullIf(
                  arraySum(
                    pr -> if(
                      upperUTF8(JSONExtractString(pr, 'type')) = 'BUYER',
                      if(
                        JSONExtract(pr, 'costPerItem', 'Nullable(Float64)') IS NOT NULL,
                        JSONExtractFloat(pr, 'costPerItem'),
                        JSONExtractFloat(pr, 'total') / greatest(abs(s.qty), 1)
                      ),
                      0
                    ),
                    if(
                      JSONLength(s.meta_json, 'item', 'prices') > 0,
                      JSONExtractArrayRaw(s.meta_json, 'item', 'prices'),
                      JSONExtractArrayRaw(s.meta_json, 'raw', 'item', 'prices')
                    )
                  ),
                  0
                ),
                nullIf(o.buyer_price, 0)
              ) AS eff_buyer_price,
              os.os_qty AS os_qty,
              os.rev_share AS os_rev_share,
              os.fee AS os_fee,
              os.acquiring AS os_acquiring,
              os.logistics AS os_logistics,
              os.comm_arr AS os_comm_arr,
              p.commission_pct AS commission_pct,
              p.acquiring_rub AS acquiring_rub,
              p.logistics_rub AS logistics_rub
            FROM stg_sales AS s FINAL
            LEFT JOIN (
              SELECT
                account_id,
                order_id,
                offer_id,
                any(os_qty) AS os_qty,
                any(rev_share) AS rev_share,
                any(eff_buyer_price) AS buyer_price,
                any(eff_fee) AS fee,
                any(eff_acquiring) AS acquiring,
                any(eff_logistics) AS logistics,
                any(comm_arr) AS comm_arr
              FROM ym_os_rows
              GROUP BY account_id, order_id, offer_id
            ) AS os
              ON s.is_return = 0
              AND s.account_id = os.account_id
              AND toUInt64OrZero(ifNull(s.order_id, '')) = os.order_id
              AND ifNull(s.offer_id, '') = os.offer_id
            LEFT JOIN (
              SELECT
                account_id,
                order_id,
                offer_id,
                any(buyer_price) AS buyer_price
              FROM raw_ym_orders FINAL
              WHERE account_id IN {ym_accounts:Array(String)}
              GROUP BY account_id, order_id, offer_id
            ) AS o
              ON s.account_id = o.account_id
              AND toUInt64OrZero(ifNull(s.order_id, '')) = o.order_id
              AND ifNull(s.offer_id, '') = o.offer_id
            LEFT JOIN (
              SELECT
                account_id,
                product_id,
                any(commission_pct) AS commission_pct,
                any(acquiring_rub) AS acquiring_rub,
                any(logistics_rub) AS logistics_rub
              FROM mrt_price_current FINAL
              WHERE marketplace = 'ym'
              GROUP BY account_id, product_id
            ) AS p
              ON s.account_id = p.account_id
              AND s.product_id = p.product_id
            WHERE s.marketplace = 'ym'
              AND s.account_id IN {ym_accounts:Array(String)}
              AND s.day BETWEEN {start:Date} AND {stop:Date}"""

            ym_sale_rows: list[dict[str, Any]] = []
            ym_sale_orders: set[tuple[str, str]] = set()
            ym_order_items: dict[tuple[str, str], list[tuple[str, Decimal]]] = defaultdict(list)
            ym_period_order_ids: set[str] = set()
            try:
                for r in self.ch.query(ym_sales_sql, parameters=ym_params).named_results():
                    aid_val = str(r["account_id"])
                    ym_orders_loaded_by_acc.add(aid_val)
                    oid_val = str(r.get("order_id") or "").strip()
                    off_val = str(r.get("offer_id") or "").strip()
                    pid_val = str(r.get("product_id") or "").strip()
                    sku_key = _canon_ym_sku(aid_val, off_val, pid_val)
                    r["_sku_key"] = sku_key
                    ym_sale_rows.append(r)
                    if oid_val and oid_val != "0":
                        ym_sale_orders.add((aid_val, oid_val))
                        ym_period_order_ids.add(oid_val)
                        if int(r.get("is_return") or 0) == 0:
                            rev_w = Decimal(str(r.get("price_gross") or 0)) * Decimal(
                                str(r.get("qty") or 0)
                            )
                            ym_order_items[(aid_val, oid_val)].append((sku_key, rev_w))
            except Exception:
                LOGGER.exception(
                    "article_economics_ym_sales_failed",
                    organization_id=self.org,
                    accounts=ym_accounts,
                )
                msg = "Не удалось загрузить продажи Яндекс Маркета из ClickHouse."
                warnings.append(msg)
                errors.append(msg)

            # Fallback order_items map for legacy tests without order_id in ym_sales_sql
            if not ym_order_items:
                try:
                    oi_rows = self.ch.query(
                        "SELECT account_id, order_id, offer_id, product_id,"
                        " sum(price_gross * qty) AS rev"
                        " FROM stg_sales FINAL"
                        " WHERE marketplace = 'ym' AND account_id IN {ym_accounts:Array(String)}"
                        " AND is_return = 0 AND order_id IS NOT NULL"
                        " GROUP BY account_id, order_id, offer_id, product_id",
                        parameters=ym_params,
                    ).result_rows
                    for oi_aid, oi_oid, oi_off, oi_pid, oi_rev in oi_rows:
                        sku_k = _canon_ym_sku(str(oi_aid), str(oi_off or ""), str(oi_pid or ""))
                        ym_order_items[(str(oi_aid), str(oi_oid))].append(
                            (sku_k, Decimal(str(oi_rev or 0)))
                        )
                except Exception:
                    LOGGER.debug(
                        "article_economics_ym_order_items_unavailable", accounts=ym_accounts
                    )

            ym_orders_loaded = bool(ym_orders_loaded_by_acc)
            ym_params["period_order_ids"] = (
                sorted(ym_period_order_ids) if ym_period_order_ids else [""]
            )

            # Per-(account, order, sku) independent coverage tracker by sub-type
            # Sub-types: commission, acquiring_acceptance, acquiring_transfer,
            #            logistics_delivery, logistics_middle_mile, reverse_logistics, storage
            ym_covered_subtypes: dict[tuple[str, str, str], set[str]] = defaultdict(set)
            ym_svc_covered_orders: set[tuple[str, str]] = set()

            prior_acceptance: dict[tuple[str, str, str], Decimal] = defaultdict(lambda: ZERO)
            ym_services_loaded = False
            ym_boost_impressions_from_services: set[str] = set()

            def _bind_order_skus(
                aid_v: str, oid_v: str | None, off_v: str | None, amount_v: Decimal
            ) -> list[tuple[str, Decimal]]:
                off_s = str(off_v or "").strip()
                if off_s:
                    return [(_canon_ym_sku(aid_v, off_s, None), amount_v)]
                if oid_v and (order_skus := ym_order_items.get((aid_v, oid_v))):
                    if len(order_skus) == 1:
                        return [(order_skus[0][0], amount_v)]
                    weights = [w for _, w in order_skus]
                    return [
                        (sku_k, part)
                        for (sku_k, _), part in zip(
                            order_skus, allocate(amount_v, weights), strict=True
                        )
                    ]
                return []

            # 2. Load united-marketplace-services (pre-netting service details, if available)
            ym_fin_sku_marketing: dict[str, Decimal] = defaultdict(lambda: ZERO)
            ym_fin_unalloc_marketing: dict[str, Decimal] = defaultdict(lambda: ZERO)

            def _post_non_sale(
                aid: str,
                oid: str,
                offer: str,
                field: str,
                cost: Decimal,
                category: str,
                label: str,
                netted_amount: Decimal = ZERO,
            ) -> tuple[str, str, str]:
                # Attribute expenses without creating a sale or changing its recognition date.
                resolved = offer or single_offer.get((aid, oid), "")
                sku = "unallocated"
                basis = "Заказ вне продаж"
                if resolved and not (field == "marketing" and ad_mode == "disabled"):
                    sku = _canon_ym_sku(aid, resolved, None)
                    basis = "Артикул в начислении" if offer else "Единственный артикул заказа"
                eng = engines[("ym", aid)]
                eng.rows[sku][field] += cost
                if field == "commission":
                    eng.rows[sku]["commission_rf"] += cost
                eng.raw_total -= cost
                ym_non_sale_breakdown[aid][category] += float(cost)
                if sku == "unallocated":
                    ym_unattributed_ops[aid][label] += cost
                    ym_unalloc_bonus_netted[aid] += netted_amount
                    if field == "marketing":
                        ym_fin_unalloc_marketing[aid] += cost
                else:
                    ym_sku_bonus_netted[(aid, sku)] += netted_amount
                    if field == "marketing":
                        ym_fin_sku_marketing[aid] += cost
                return sku, resolved, basis

            # Offer costs are weights only. Never sum overlapping report windows.
            boost_windows: dict[
                tuple[str, str, str], dict[tuple[date, date], dict[str, Decimal]]
            ] = defaultdict(lambda: defaultdict(dict))
            if ad_mode != "disabled":
                try:
                    weights_sql = (
                        "SELECT account_id,business_id,sales_campaign_ids,date_from,date_to,"
                        " offer_id,calculated_cost FROM raw_ym_ads_offers FINAL"
                        " WHERE account_id IN {ym_accounts:Array(String)}"
                        " AND attribution_type='CLICKS' AND calculated_cost>0 AND offer_id!=''"
                        " AND date_from <= {stop:Date} AND date_to >= {start:Date}"
                    )
                    for weight_row in self.ch.query(
                        weights_sql, parameters=ym_params
                    ).named_results():
                        campaign = str(weight_row["sales_campaign_ids"])
                        if not campaign.isdigit():
                            continue
                        group = (
                            str(weight_row["account_id"]),
                            str(weight_row["business_id"]),
                            campaign,
                        )
                        w_from = _parse_event_date(weight_row["date_from"])
                        w_to = _parse_event_date(weight_row["date_to"])
                        if w_from is None or w_to is None:
                            continue
                        window = (w_from, w_to)
                        boost_windows[group][window][str(weight_row["offer_id"])] = number(
                            weight_row["calculated_cost"]
                        )
                except Exception:
                    boost_windows.clear()
                    LOGGER.debug("ym_boost_weights_unavailable", exc_info=True)

            ym_svc_sql = (
                "SELECT account_id, service_row_id, service_sheet, service_category, event_date,"
                " order_id, offer_id, campaign_id, cost_after_netting, netted_bonuses,"
                " promo_bonuses, cost_before_netting, record_type, ad_campaign_id, business_id"
                " FROM raw_ym_marketplace_services FINAL"
                " WHERE account_id IN {ym_accounts:Array(String)}"
                " AND (event_date BETWEEN {start:Date} AND {stop:Date}"
                "      OR toString(ifNull(order_id, 0)) IN {period_order_ids:Array(String)})"
            )
            try:
                for r in self.ch.query(ym_svc_sql, parameters=ym_params).named_results():
                    ym_services_loaded = True
                    aid_val = str(r["account_id"])
                    ym_services_loaded_by_acc.add(aid_val)
                    row_pk = str(r.get("service_row_id") or "")
                    sheet = str(r["service_sheet"])
                    svc_cat = str(r["service_category"])
                    oid_raw = r.get("order_id")
                    oid_str = str(oid_raw).strip() if oid_raw not in (None, "", 0, "0") else ""
                    off_str = str(r.get("offer_id") or "").strip()
                    cost_after = Decimal(str(r.get("cost_after_netting") or 0))
                    netted = Decimal(str(r.get("netted_bonuses") or 0))
                    cost_before = Decimal(str(r.get("cost_before_netting") or 0))
                    ev_d = _parse_event_date(r.get("event_date"))

                    if (
                        ev_d is not None
                        and date_from <= ev_d <= date_to
                        and sheet in ("boost_sales", "boost_impressions")
                    ):
                        ym_ads_loaded = True
                    if oid_str:
                        # Payment can precede delivery. Confirm coverage without moving
                        # the charge into the sales period or adding a tariff estimate.
                        if (
                            recognition_mode == "operations"
                            and sheet == "payment_acceptance"
                            and ev_d is not None
                            and ev_d < date_from
                            and (aid_val, oid_str) in ym_sale_orders
                        ):
                            for sku_k, part in _bind_order_skus(
                                aid_val, oid_str, off_str, cost_after + netted
                            ):
                                prior_acceptance[(aid_val, oid_str, sku_k)] += part
                            continue
                        if (
                            (aid_val, oid_str) not in ym_sale_orders
                            or recognition_mode == "operations"
                        ) and (ev_d is None or not (date_from <= ev_d <= date_to)):
                            continue
                        exp_f, sub_t, tot_cost = _ym_service_mapping(
                            sheet, svc_cat, cost_after, netted
                        )
                        if netted < ZERO:
                            ym_svc_negative_netted[(aid_val, oid_str, exp_f)] += abs(netted)
                        ord_status = ym_order_status.get((aid_val, oid_str), "")
                        ord_substatus = ym_order_substatus.get((aid_val, oid_str), "")

                        if (aid_val, oid_str) not in ym_sale_orders:
                            if ev_d is None:
                                continue
                            ns_cat = _classify_ym_non_sale_category(
                                ord_status, ord_substatus, f"{sheet} {svc_cat}"
                            )
                            eng_ym = engines[("ym", aid_val)]
                            ym_svc_non_sale_subtypes[(aid_val, oid_str)].add(sub_t)
                            ym_svc_covered_orders.add((aid_val, oid_str))
                            op_t = str(r.get("service_category") or sheet or "Услуга ЯМ")
                            op_label = f"{op_t} [вне продаж: {oid_str}] ({ev_d.isoformat()})"
                            ns_sku, ns_offer, ns_basis = _post_non_sale(
                                aid_val,
                                oid_str,
                                off_str,
                                exp_f,
                                tot_cost,
                                ns_cat,
                                op_label,
                                netted,
                            )
                            ns_bucket = "A" if exp_f == "marketing" else "F"
                            if ns_sku == "unallocated":
                                ns_bucket = "unallocated"
                            if eng_ym.collect_operations and tot_cost:
                                eng_ym._log_op(
                                    source="raw_ym_marketplace_services",
                                    day=ev_d.isoformat(),
                                    operation_id=oid_str or row_pk,
                                    operation_type=op_t,
                                    sku=ns_sku,
                                    offer_id=ns_offer,
                                    qty_contribution=0,
                                    amount=-tot_cost,
                                    bucket=ns_bucket,
                                    order_id=oid_str,
                                    event_pk=row_pk,
                                    order_status=ord_status,
                                    participates_in_profit=True,
                                    binding_basis=ns_basis,
                                )
                            continue

                        targets = _bind_order_skus(aid_val, oid_str, off_str, tot_cost)
                        net_targets = (
                            _bind_order_skus(aid_val, oid_str, off_str, netted)
                            if netted != ZERO
                            else []
                        )
                        sale_basis = "Заказ и SKU" if off_str else "Заказ (без SKU)"
                        for sku_k, part in targets:
                            eng_ym = engines[("ym", aid_val)]
                            target_sku = (
                                "unallocated"
                                if (exp_f == "marketing" and ad_mode == "disabled")
                                else sku_k
                            )
                            eng_ym.rows[target_sku][exp_f] += part
                            if exp_f == "commission":
                                eng_ym.rows[target_sku]["commission_rf"] += part
                            eng_ym.raw_total -= part
                            ym_covered_subtypes[(aid_val, oid_str, sku_k)].add(sub_t)
                            ym_sku_has_netting_coverage[(aid_val, sku_k)] = True
                            if exp_f == "marketing":
                                if target_sku == "unallocated":
                                    ym_fin_unalloc_marketing[aid_val] += part
                                else:
                                    ym_fin_sku_marketing[aid_val] += part
                            if eng_ym.collect_operations and part:
                                op_t = str(r.get("service_category") or sheet or "Услуга ЯМ")
                                bkt = (
                                    "unallocated"
                                    if target_sku == "unallocated"
                                    else ("A" if exp_f == "marketing" else "F")
                                )
                                eng_ym._log_op(
                                    source="raw_ym_marketplace_services",
                                    day=ev_d.isoformat()
                                    if ev_d is not None
                                    else str(r.get("event_date") or "")[:10],
                                    operation_id=oid_str or row_pk,
                                    operation_type=op_t,
                                    sku=target_sku,
                                    offer_id=off_str,
                                    qty_contribution=0,
                                    amount=-part,
                                    bucket=bkt,
                                    order_id=oid_str,
                                    event_pk=row_pk,
                                    order_status=ord_status,
                                    binding_basis=sale_basis,
                                )
                        for sku_k, net_part in net_targets:
                            ym_sku_bonus_netted[(aid_val, sku_k)] += net_part
                        ym_svc_covered_orders.add((aid_val, oid_str))
                    else:
                        if ev_d is None or not (date_from <= ev_d <= date_to):
                            continue
                        tot_cost = (
                            cost_before if sheet == "boost_impressions" else (cost_after + netted)
                        )
                        eng_ym = engines[("ym", aid_val)]
                        weights = {}
                        if sheet == "boost_impressions":
                            ym_boost_impressions_from_services.add(aid_val)
                            group = (
                                aid_val,
                                str(r.get("business_id") or ""),
                                str(r.get("ad_campaign_id") or ""),
                            )
                            windows = boost_windows.get(group, {})
                            best = min(
                                (w for w in windows if w[0] <= ev_d <= w[1]),
                                key=lambda w: (w[1] - w[0], w[0]),
                                default=None,
                            )
                            if best:
                                weights = windows[best]
                        if off_str and ad_mode != "disabled":
                            weights = {off_str: Decimal(1)}
                        shares = _boost_shares(tot_cost, weights)
                        if shares:
                            bonus_shares = _boost_shares(netted, weights)
                            for offer, part in shares.items():
                                sku_k = _canon_ym_sku(aid_val, offer, None)
                                eng_ym.rows[sku_k]["marketing"] += part
                                eng_ym.raw_total -= part
                                ym_fin_sku_marketing[aid_val] += part
                                ym_sku_bonus_netted[(aid_val, sku_k)] += bonus_shares[offer]
                                if eng_ym.collect_operations and part:
                                    eng_ym._log_op(
                                        source="raw_ym_marketplace_services",
                                        day=ev_d.isoformat(),
                                        operation_id=row_pk or offer,
                                        operation_type=str(r.get("service_category") or sheet),
                                        sku=sku_k,
                                        offer_id=offer,
                                        qty_contribution=0,
                                        amount=-part,
                                        bucket="A",
                                        event_pk=row_pk,
                                        binding_basis=(
                                            "Только SKU" if off_str else "По доле затрат в кампании"
                                        ),
                                    )
                        else:
                            eng_ym.rows["unallocated"]["marketing"] += tot_cost
                            eng_ym.raw_total -= tot_cost
                            ym_fin_unalloc_marketing[aid_val] += tot_cost
                            ym_non_sale_breakdown[aid_val]["ads_no_order"] += float(tot_cost)
                            if netted != ZERO:
                                ym_unalloc_bonus_netted[aid_val] += netted
                            if eng_ym.collect_operations and tot_cost:
                                op_t = str(r.get("service_category") or sheet or "Продвижение ЯМ")
                                eng_ym._log_op(
                                    source="raw_ym_marketplace_services",
                                    day=ev_d.isoformat(),
                                    operation_id=row_pk or "ym_svc",
                                    operation_type=op_t,
                                    sku="unallocated",
                                    offer_id=off_str,
                                    qty_contribution=0,
                                    amount=-tot_cost,
                                    bucket="unallocated",
                                    event_pk=row_pk,
                                    binding_basis="Без привязки",
                                )
            except Exception:
                LOGGER.debug("article_economics_ym_services_unavailable", accounts=ym_accounts)

            # 3. Load raw_ym_netting_bonuses (bonus accruals, netting fallback & restorations)
            seen_bonus_restorations: set[tuple[str, str, str, str, Decimal]] = set()
            ym_bonus_sql = (
                "SELECT account_id, transaction_id, event_date, order_id, offer_id,"
                " transaction_type, transaction_source, payment_status, bonus_status,"
                " service_name, amount, payload, bonus_account_year_month"
                " FROM raw_ym_netting_bonuses FINAL"
                " WHERE account_id IN {ym_accounts:Array(String)}"
                " AND (event_date BETWEEN {start:Date} AND {stop:Date}"
                "      OR toString(ifNull(order_id, 0)) IN {period_order_ids:Array(String)})"
            )
            try:
                bonus_rows = self.ch.query(ym_bonus_sql, parameters=ym_params).named_results()
                for r in distinct_bonus_rows(bonus_rows):
                    aid_val = str(r["account_id"])
                    ym_bonuses_loaded_by_acc.add(aid_val)
                    oid_raw = r.get("order_id")
                    oid_str = str(oid_raw).strip() if oid_raw not in (None, "", 0, "0") else ""
                    if not oid_str or (ym_sale_orders and (aid_val, oid_str) not in ym_sale_orders):
                        continue
                    off_str = str(r.get("offer_id") or "").strip()
                    amt = Decimal(str(r.get("amount") or 0))
                    tx_pk = str(r.get("transaction_id") or "")
                    ev_d = _parse_event_date(r.get("event_date"))
                    ev_d_str = ev_d.isoformat() if ev_d is not None else ""
                    ord_status = ym_order_status.get((aid_val, oid_str), "")
                    tx_type = str(r.get("transaction_type") or "").strip()
                    tx_src = str(r.get("transaction_source") or "").strip().lower()
                    b_status = str(r.get("bonus_status") or "").strip()
                    b_svc = str(r.get("service_name") or "").strip().lower()
                    has_svc_for_order = (aid_val, oid_str) in ym_svc_covered_orders

                    if b_status == "confirmed_accrual" and any(
                        tok in tx_src
                        for tok in (
                            "баллы за скидку маркета",
                            "баллы за скидку яндекс плюс",
                            "возврат баллов за скидку маркета",
                            "возврат баллов за скидку яндекс плюс",
                        )
                    ):
                        for sku_k, part in _bind_order_skus(aid_val, oid_str, off_str, amt):
                            ym_sku_bonus_accrued[(aid_val, sku_k)] += part
                    elif (
                        (tx_type == "Возврат списания" or "возврат скидки" in tx_src or amt > ZERO)
                        and "совместных акциях" in tx_src
                        and b_status != "cancelled"
                    ):
                        if recognition_mode == "operations" and (
                            ev_d is None or not (date_from <= ev_d <= date_to)
                        ):
                            continue
                        restore_amt = abs(amt)
                        if any(t in b_svc for t in ("невыкуп", "возврат")):
                            rest_exp = "reverse_logistics"
                        elif any(t in b_svc for t in ("средняя миля", "достав")):
                            rest_exp = "logistics"
                        elif any(t in b_svc for t in ("буст", "продвиж", "маркетинг")):
                            rest_exp = "marketing"
                        else:
                            rest_exp = "commission"
                        rest_key = (aid_val, oid_str, ev_d_str, rest_exp, restore_amt)
                        if rest_key in seen_bonus_restorations:
                            continue
                        seen_bonus_restorations.add(rest_key)
                        if ym_svc_negative_netted[(aid_val, oid_str, rest_exp)] >= restore_amt:
                            continue
                        eng_ym = engines[("ym", aid_val)]
                        for sku_k, part in _bind_order_skus(aid_val, oid_str, off_str, restore_amt):
                            eng_ym.rows[sku_k][rest_exp] -= part
                            if rest_exp == "commission":
                                eng_ym.rows[sku_k]["commission_rf"] -= part
                            eng_ym.raw_total += part
                            ym_sku_bonus_netted[(aid_val, sku_k)] -= part
                            ym_sku_has_netting_coverage[(aid_val, sku_k)] = True
                            if eng_ym.collect_operations and part:
                                eng_ym._log_op(
                                    source="raw_ym_netting_bonuses",
                                    day=ev_d_str,
                                    operation_id=oid_str,
                                    event_pk=tx_pk,
                                    operation_type="Восстановление баллов",
                                    sku=sku_k,
                                    offer_id=off_str,
                                    qty_contribution=0,
                                    amount=part,
                                    bucket="F",
                                    order_id=oid_str,
                                    order_status=ord_status,
                                    binding_basis="Заказ и SKU",
                                    storno_ref=oid_str,
                                    participates_in_profit=True,
                                )
                    elif (
                        b_status == "confirmed_netting"
                        and "совместных акциях" in tx_src
                        and not has_svc_for_order
                    ):
                        net_cost = abs(amt)
                        if any(t in b_svc for t in ("невыкуп", "возврат")):
                            net_exp = "reverse_logistics"
                        elif any(t in b_svc for t in ("средняя миля", "достав")):
                            net_exp = "logistics"
                        elif any(t in b_svc for t in ("буст", "продвиж", "маркетинг")):
                            net_exp = "marketing"
                        else:
                            net_exp = "commission"
                        for sku_k, part in _bind_order_skus(aid_val, oid_str, off_str, net_cost):
                            engines[("ym", aid_val)].rows[sku_k][net_exp] += part
                            if net_exp == "commission":
                                engines[("ym", aid_val)].rows[sku_k]["commission_rf"] += part
                            engines[("ym", aid_val)].raw_total -= part
                            ym_sku_bonus_netted[(aid_val, sku_k)] += part
                            ym_sku_has_netting_coverage[(aid_val, sku_k)] = True
            except Exception:
                LOGGER.debug("article_economics_ym_bonuses_unavailable", accounts=ym_accounts)

            # 4. Load raw_ym_finance (money contour; skip Premia & covered order services)
            ym_finance_days: dict[str, set[date]] = defaultdict(set)
            ym_finance_rows_by_acc: dict[str, int] = defaultdict(int)
            # Verified act settlements remain in cash reconciliation. Their service
            # lines have already been recognized on the dates they were provided.
            settlements = set()
            try:
                settlements = set(
                    self.ch.query(
                        "SELECT account_id,transaction_id,event_date,act_id,amount"
                        " FROM ym_verified_service_settlements"
                        " WHERE account_id IN {ym_accounts:Array(String)}"
                        " AND event_date BETWEEN {start:Date} AND {stop:Date}",
                        parameters=ym_params,
                    ).result_rows
                )
            except Exception:
                LOGGER.debug("ym_settlements_unavailable", exc_info=True)
            ym_fin_ops_sql = (
                "SELECT account_id, transaction_id, event_date, order_id, offer_id,"
                " transaction_type, service_type, transaction_source, payment_status,"
                " service_name, amount, payout"
                " FROM raw_ym_finance FINAL"
                " WHERE account_id IN {ym_accounts:Array(String)}"
                " AND (event_date BETWEEN {start:Date} AND {stop:Date}"
                "      OR toString(ifNull(order_id, 0)) IN {period_order_ids:Array(String)})"
            )
            ym_fin_cat_map = {
                "commission": "commission",
                "acquiring": "acquiring",
                "logistics": "logistics",
                "reverse_logistics": "reverse_logistics",
                "storage": "storage",
                "acceptance": "other_services",
                "penalties": "other_services",
            }
            try:
                for r in self.ch.query(ym_fin_ops_sql, parameters=ym_params).named_results():
                    aid_val = str(r["account_id"])
                    ev_d = r["event_date"]
                    if isinstance(ev_d, str):
                        ev_d = date.fromisoformat(ev_d[:10])

                    tx_type = str(r.get("transaction_type") or "")
                    svc_type = str(r.get("service_type") or "")
                    svc_name = str(r.get("service_name") or "")
                    svc_full = f"{svc_type} {svc_name}".strip()
                    tx_src = str(r.get("transaction_source") or "")
                    pay_st = str(r.get("payment_status") or "")

                    # Never mix bonus contour or monthly Премия into SKU profit / other_accruals
                    if classify_ym_netting_contour(tx_src, pay_st)[0] != "money":
                        continue
                    if tx_src.strip().lower() == "премия" or svc_type.strip().lower() == "премия":
                        continue

                    if date_from <= ev_d <= date_to:
                        ym_finance_days[aid_val].add(ev_d)
                        ym_finance_rows_by_acc[aid_val] += 1

                    cat = classify_ym_finance(tx_type, svc_full)
                    if cat == "payouts":
                        continue
                    amt = Decimal(str(r.get("amount") or 0))
                    oid_raw = r.get("order_id")
                    oid_str = str(oid_raw).strip() if oid_raw not in (None, "", 0, "0") else ""
                    if (
                        oid_str
                        and recognition_mode == "operations"
                        and not (date_from <= ev_d <= date_to)
                    ):
                        continue
                    engines[("ym", aid_val)].operations += 1
                    if oid_str:
                        if not ym_sale_orders or (aid_val, oid_str) in ym_sale_orders:
                            ym_period_money_net[aid_val] += amt
                    elif date_from <= ev_d <= date_to:
                        ym_period_money_net[aid_val] += amt
                    if cat in {"sales", "returns"}:
                        continue

                    if _verified_ym_settlement(r, aid_val, ev_d, amt, settlements):
                        continue
                    exp_field = ym_fin_cat_map.get(cat)
                    if exp_field is None:
                        lower_txt = f"{svc_full} {tx_type}".lower()
                        if any(
                            tok in lower_txt
                            for tok in ("boost", "буст", "продвиж", "маркетинг", "отзыв", "реклам")
                        ):
                            exp_field = "marketing"
                        elif "компенс" in lower_txt or "compensation" in lower_txt:
                            exp_field = "compensation"
                        else:
                            exp_field = "other_accruals"

                    oid_raw = r.get("order_id")
                    oid_str = str(oid_raw).strip() if oid_raw not in (None, "", 0, "0") else ""
                    offer_str = str(r.get("offer_id") or "").strip()
                    signed_expense = -amt

                    if oid_str:
                        lower_svc = svc_full.lower()
                        if exp_field == "acquiring":
                            sub_t = (
                                "acquiring_acceptance"
                                if "приём" in lower_svc
                                or "прием" in lower_svc
                                or "agency" in lower_svc
                                else "acquiring_transfer"
                            )
                        elif exp_field == "logistics":
                            sub_t = (
                                "logistics_middle_mile"
                                if any(
                                    t in lower_svc
                                    for t in ("средняя миля", "сортир", "сц", "пвз", "sorting")
                                )
                                else "logistics_delivery"
                            )
                        else:
                            sub_t = exp_field

                        if ym_sale_orders and (aid_val, oid_str) not in ym_sale_orders:
                            if not (date_from <= ev_d <= date_to):
                                continue
                            ym_period_money_net[aid_val] += amt
                            if ym_services_loaded and sub_t in ym_svc_non_sale_subtypes.get(
                                (aid_val, oid_str), set()
                            ):
                                continue
                            ord_status = ym_order_status.get((aid_val, oid_str), "")
                            ord_substatus = ym_order_substatus.get((aid_val, oid_str), "")
                            ns_cat = _classify_ym_non_sale_category(
                                ord_status, ord_substatus, f"{svc_full} {tx_type}"
                            )
                            eng_ym = engines[("ym", aid_val)]
                            op_label = (
                                f"{svc_type or tx_type or 'Прочее'} "
                                f"[вне продаж: {oid_str}] ({ev_d.isoformat()})"
                            )
                            ns_sku, ns_offer, ns_basis = _post_non_sale(
                                aid_val,
                                oid_str,
                                offer_str,
                                exp_field,
                                signed_expense,
                                ns_cat,
                                op_label,
                            )
                            ns_bucket = "A" if exp_field == "marketing" else "F"
                            if ns_sku == "unallocated":
                                ns_bucket = "unallocated"
                            if eng_ym.collect_operations and signed_expense:
                                tx_pk = str(r.get("transaction_id") or "")
                                eng_ym._log_op(
                                    source="raw_ym_finance",
                                    day=ev_d.isoformat(),
                                    operation_id=tx_pk or oid_str,
                                    operation_type=str(svc_type or tx_type or "Операция ЯМ"),
                                    sku=ns_sku,
                                    offer_id=ns_offer,
                                    qty_contribution=0,
                                    amount=amt,
                                    bucket=ns_bucket,
                                    order_id=oid_str,
                                    event_pk=tx_pk,
                                    order_status=ord_status,
                                    participates_in_profit=True,
                                    binding_basis=ns_basis,
                                )
                            continue

                        targets = _bind_order_skus(aid_val, oid_str, offer_str, signed_expense)
                        if targets:
                            added_any = False
                            for sku_k, part in targets:
                                cov_set = ym_covered_subtypes[(aid_val, oid_str, sku_k)]
                                if ym_services_loaded and sub_t in cov_set:
                                    continue
                                engines[("ym", aid_val)].rows[sku_k][exp_field] += part
                                if exp_field == "commission":
                                    engines[("ym", aid_val)].rows[sku_k]["commission_rf"] += part
                                cov_set.add(sub_t)
                                added_any = True
                                if (aid_val, oid_str) not in ym_svc_covered_orders:
                                    ym_sku_has_after_netting_fin[(aid_val, sku_k)] = True
                                if exp_field == "marketing":
                                    ym_fin_sku_marketing[aid_val] += part
                            if added_any:
                                engines[("ym", aid_val)].raw_total += amt
                        else:
                            engines[("ym", aid_val)].rows["unallocated"][exp_field] += (
                                signed_expense
                            )
                            if exp_field == "commission":
                                engines[("ym", aid_val)].rows["unallocated"]["commission_rf"] += (
                                    signed_expense
                                )
                            engines[("ym", aid_val)].raw_total += amt
                    else:
                        if not (date_from <= ev_d <= date_to):
                            continue
                        if (
                            exp_field == "marketing"
                            and aid_val in ym_boost_impressions_from_services
                            and "показ" in svc_full.lower()
                        ):
                            continue
                        eng_ym = engines[("ym", aid_val)]
                        if offer_str and not (exp_field == "marketing" and ad_mode == "disabled"):
                            sku_key = _canon_ym_sku(aid_val, offer_str, None)
                            eng_ym.rows[sku_key][exp_field] += signed_expense
                            if exp_field == "commission":
                                eng_ym.rows[sku_key]["commission_rf"] += signed_expense
                            eng_ym.raw_total += amt
                            if exp_field == "marketing":
                                ym_fin_sku_marketing[aid_val] += signed_expense
                            if eng_ym.collect_operations and signed_expense:
                                tx_pk = str(r.get("transaction_id") or "")
                                op_id = tx_pk or oid_str or "ym_fin"
                                eng_ym._log_op(
                                    source="raw_ym_finance",
                                    day=ev_d.isoformat(),
                                    operation_id=op_id,
                                    operation_type=str(svc_type or tx_type or "Операция ЯМ"),
                                    sku=sku_key,
                                    offer_id=offer_str,
                                    qty_contribution=0,
                                    amount=amt,
                                    bucket="A" if exp_field == "marketing" else "F",
                                    event_pk=tx_pk,
                                    binding_basis="Только SKU",
                                )
                        else:
                            eng_ym.rows["unallocated"][exp_field] += signed_expense
                            if exp_field == "commission":
                                eng_ym.rows["unallocated"]["commission_rf"] += signed_expense
                            eng_ym.raw_total += amt
                            if exp_field == "marketing":
                                ym_fin_unalloc_marketing[aid_val] += signed_expense
                                ym_non_sale_breakdown[aid_val]["ads_no_order"] += float(
                                    signed_expense
                                )
                            op_label = f"{svc_type or tx_type or 'Прочее'} ({ev_d.isoformat()})"
                            ym_unattributed_ops[aid_val][op_label] += signed_expense
                            if eng_ym.collect_operations and signed_expense:
                                tx_pk = str(r.get("transaction_id") or "")
                                eng_ym._log_op(
                                    source="raw_ym_finance",
                                    day=ev_d.isoformat(),
                                    operation_id=tx_pk or "ym_fin",
                                    operation_type=str(svc_type or tx_type or "Операция ЯМ"),
                                    sku="unallocated",
                                    offer_id=offer_str,
                                    qty_contribution=0,
                                    amount=amt,
                                    bucket="unallocated",
                                    event_pk=tx_pk,
                                    binding_basis="Без привязки",
                                )
            except Exception:
                LOGGER.exception(
                    "article_economics_ym_finance_ops_failed",
                    organization_id=self.org,
                    accounts=ym_accounts,
                )
                msg = "Не удалось загрузить финансовые операции Яндекс Маркета (raw_ym_finance)."
                warnings.append(msg)
                errors.append(msg)

            # 5. Apply order-item sales & fill ONLY uncovered sub-types from order_stats / tariffs
            for r in ym_sale_rows:
                aid_val = str(r["account_id"])
                oid_val = str(r.get("order_id") or "").strip()
                sku_key = str(r["_sku_key"])
                if "sales_qty" in r or "returns_qty" in r:
                    sales_q = Decimal(str(r.get("sales_qty") or 0))
                    sales_rev = Decimal(str(r.get("sales_rub") or 0))
                    returns_q = Decimal(str(r.get("returns_qty") or 0))
                    returns_rev = Decimal(str(r.get("returns_rub") or 0))
                    ym_buyer_s: Decimal | None = (
                        Decimal(str(r["buyer_sales_rub"]))
                        if r.get("buyer_sales_rub") is not None
                        and int(r.get("missing_buyer_sales") or 0) == 0
                        else None
                    )
                    ym_buyer_r: Decimal | None = (
                        Decimal(str(r["buyer_returns_rub"]))
                        if r.get("buyer_returns_rub") is not None
                        and int(r.get("missing_buyer_returns") or 0) == 0
                        else None
                    )
                    covered = ym_covered_subtypes.get((aid_val, oid_val, sku_key), set())
                    s_comm = (
                        ZERO
                        if "commission" in covered
                        else Decimal(str(r.get("est_commission") or 0))
                    )
                    s_acq = (
                        ZERO
                        if ("acquiring_acceptance" in covered and "acquiring_transfer" in covered)
                        or "acquiring" in covered
                        else Decimal(str(r.get("est_acquiring") or 0))
                    )
                    s_log = (
                        ZERO
                        if ("logistics_delivery" in covered and "logistics_middle_mile" in covered)
                        or "logistics" in covered
                        else Decimal(str(r.get("est_logistics") or 0))
                    )
                    ym_day_s = str(r.get("day") or "")[:10]
                    ym_off_s = str(r.get("offer_id") or "")
                    if sales_q > ZERO or sales_rev != ZERO:
                        engines[("ym", aid_val)].add_standardized_sale(
                            sku=sku_key,
                            qty=sales_q,
                            revenue=sales_rev,
                            buyer_revenue=ym_buyer_s,
                            commission=s_comm,
                            acquiring=s_acq,
                            logistics=s_log,
                            day=ym_day_s,
                            order_id=oid_val,
                            offer_id=ym_off_s,
                            source="ym_sales",
                        )
                    if returns_q > ZERO or returns_rev != ZERO:
                        engines[("ym", aid_val)].add_standardized_sale(
                            sku=sku_key,
                            qty=-returns_q,
                            revenue=-returns_rev,
                            buyer_revenue=-ym_buyer_r if ym_buyer_r is not None else None,
                            commission=ZERO,
                            acquiring=ZERO,
                            logistics=ZERO,
                            day=ym_day_s,
                            order_id=oid_val,
                            offer_id=ym_off_s,
                            source="ym_sales",
                        )
                    continue

                is_ret = int(r.get("is_return") or 0) == 1
                qty_val = abs(Decimal(str(r.get("qty") or 0)))
                price_g = Decimal(str(r.get("price_gross") or 0))
                rev_val = price_g * qty_val
                eff_bp = r.get("eff_buyer_price")
                buyer_rev_val: Decimal | None = (
                    Decimal(str(eff_bp)) * qty_val if eff_bp is not None else None
                )

                ym_day_s = str(r.get("day") or "")[:10]
                ym_off_s = str(r.get("offer_id") or "")
                if is_ret:
                    if qty_val > ZERO or rev_val != ZERO:
                        engines[("ym", aid_val)].add_standardized_sale(
                            sku=sku_key,
                            qty=-qty_val,
                            revenue=-rev_val,
                            buyer_revenue=-buyer_rev_val if buyer_rev_val is not None else None,
                            commission=ZERO,
                            acquiring=ZERO,
                            logistics=ZERO,
                            day=ym_day_s,
                            order_id=oid_val,
                            offer_id=ym_off_s,
                            source="ym_sales",
                        )
                    continue

                covered = ym_covered_subtypes.get((aid_val, oid_val, sku_key), set())
                if prior_acceptance.get((aid_val, oid_val, sku_key), ZERO) > ZERO:
                    covered = covered | {"acquiring_acceptance"}
                os_qty_raw = Decimal(str(r.get("os_qty") or 0))
                qty_ratio = (qty_val / os_qty_raw) if os_qty_raw > ZERO else Decimal(1)
                rev_share_raw = Decimal(str(r.get("os_rev_share") or 1))
                subtypes = _extract_ym_comm_subtypes(r.get("os_comm_arr"))

                # Commission (FEE)
                sale_comm = ZERO
                if "commission" not in covered:
                    if r.get("os_fee") is not None:
                        sale_comm = Decimal(str(r["os_fee"])) * qty_ratio
                        if "FEE" in subtypes and subtypes["FEE"][1]:
                            ym_sku_estimated[(aid_val, sku_key)] = True
                    elif "FEE" in subtypes:
                        amt_f, is_est_f = subtypes["FEE"]
                        sale_comm = amt_f * rev_share_raw * qty_ratio
                        if is_est_f:
                            ym_sku_estimated[(aid_val, sku_key)] = True
                    elif (
                        r.get("commission_pct") is not None
                        and Decimal(str(r["commission_pct"])) > ZERO
                    ):
                        sale_comm = rev_val * Decimal(str(r["commission_pct"])) / Decimal(100)
                        ym_sku_estimated[(aid_val, sku_key)] = True

                # Acquiring (AGENCY + PAYMENT_TRANSFER) — independent sub-types!
                sale_acq = ZERO
                acq_acc_cov = "acquiring_acceptance" in covered or "acquiring" in covered
                acq_trn_cov = "acquiring_transfer" in covered or "acquiring" in covered
                if not (acq_acc_cov and acq_trn_cov):
                    if acq_acc_cov or acq_trn_cov:
                        # Partial acquiring (e.g. 0.12 acceptance): never double-add tariff!
                        if not acq_trn_cov and "PAYMENT_TRANSFER" in subtypes:
                            amt_t, is_est_t = subtypes["PAYMENT_TRANSFER"]
                            sale_acq += amt_t * rev_share_raw * qty_ratio
                            if is_est_t:
                                ym_sku_estimated[(aid_val, sku_key)] = True
                        elif not acq_acc_cov and "AGENCY" in subtypes:
                            amt_a, is_est_a = subtypes["AGENCY"]
                            sale_acq += amt_a * rev_share_raw * qty_ratio
                            if is_est_a:
                                ym_sku_estimated[(aid_val, sku_key)] = True
                        ym_sku_estimated[(aid_val, sku_key)] = True
                        ym_sku_status_reason.setdefault(
                            (aid_val, sku_key), "Незавершённые начисления по заказу"
                        )
                    elif r.get("os_acquiring") is not None:
                        sale_acq = Decimal(str(r["os_acquiring"])) * qty_ratio
                        if any(
                            subtypes[k][1] for k in ("AGENCY", "PAYMENT_TRANSFER") if k in subtypes
                        ):
                            ym_sku_estimated[(aid_val, sku_key)] = True
                    elif (
                        r.get("acquiring_rub") is not None
                        and Decimal(str(r["acquiring_rub"])) > ZERO
                    ):
                        sale_acq = Decimal(str(r["acquiring_rub"])) * qty_val
                        ym_sku_estimated[(aid_val, sku_key)] = True

                # Logistics (DELIVERY_TO_CUSTOMER + SORTING/MIDDLE_MILE) — independent sub-types!
                sale_log = ZERO
                log_del_cov = "logistics_delivery" in covered or "logistics" in covered
                log_mid_cov = "logistics_middle_mile" in covered or "logistics" in covered
                if not (log_del_cov and log_mid_cov):
                    if log_del_cov or log_mid_cov:
                        # Partial logistics: estimate uncovered sub-types, never full tariff!
                        if not log_del_cov:
                            for k in ("DELIVERY_TO_CUSTOMER", "EXPRESS_DELIVERY_TO_CUSTOMER"):
                                if k in subtypes:
                                    sale_log += subtypes[k][0] * rev_share_raw * qty_ratio
                        if not log_mid_cov:
                            for k in (
                                "SORTING",
                                "INTAKE_SORTING",
                                "CROSSREGIONAL_DELIVERY",
                                "AGENCY_COMMISSION_3PL",
                            ):
                                if k in subtypes:
                                    sale_log += subtypes[k][0] * rev_share_raw * qty_ratio
                        ym_sku_estimated[(aid_val, sku_key)] = True
                        ym_sku_status_reason.setdefault(
                            (aid_val, sku_key), "Незавершённые начисления по заказу"
                        )
                    elif r.get("os_logistics") is not None:
                        sale_log = Decimal(str(r["os_logistics"])) * qty_ratio
                        if any(
                            subtypes[k][1]
                            for k in (
                                "DELIVERY_TO_CUSTOMER",
                                "EXPRESS_DELIVERY_TO_CUSTOMER",
                                "SORTING",
                                "INTAKE_SORTING",
                                "CROSSREGIONAL_DELIVERY",
                                "AGENCY_COMMISSION_3PL",
                            )
                            if k in subtypes
                        ):
                            ym_sku_estimated[(aid_val, sku_key)] = True
                    elif (
                        r.get("logistics_rub") is not None
                        and Decimal(str(r["logistics_rub"])) > ZERO
                    ):
                        sale_log = Decimal(str(r["logistics_rub"])) * qty_val
                        ym_sku_estimated[(aid_val, sku_key)] = True

                if covered and not (
                    "commission" in covered
                    and acq_acc_cov
                    and acq_trn_cov
                    and log_del_cov
                    and log_mid_cov
                ):
                    ym_sku_estimated[(aid_val, sku_key)] = True
                    ym_sku_status_reason.setdefault(
                        (aid_val, sku_key), "Незавершённые начисления по заказу"
                    )
                elif ym_sku_estimated.get((aid_val, sku_key)):
                    ym_sku_status_reason.setdefault(
                        (aid_val, sku_key), "Оценка по тарифам / stats/orders"
                    )

                if qty_val > ZERO or rev_val != ZERO:
                    engines[("ym", aid_val)].add_standardized_sale(
                        sku=sku_key,
                        qty=qty_val,
                        revenue=rev_val,
                        buyer_revenue=buyer_rev_val,
                        commission=sale_comm,
                        acquiring=sale_acq,
                        logistics=sale_log,
                        day=str(r.get("day") or "")[:10],
                        order_id=oid_val,
                        offer_id=str(r.get("offer_id") or ""),
                        source="ym_sales",
                    )

            # Check YM financial completeness & reconcile ONLY when report is genuinely loaded
            reconciled_ym: set[str] = set()
            ym_fin_sql = (
                "SELECT account_id, sum(net_accrued) AS total_net_accrued,"
                " count() AS fin_days, maxOrNull(day) AS last_day"
                " FROM mrt_finance_daily FINAL"
                " WHERE marketplace = 'ym' AND account_id IN {ym_accounts:Array(String)}"
                " AND day BETWEEN {start:Date} AND {stop:Date}"
                " GROUP BY account_id"
            )
            fin_by_acc: dict[str, dict[str, Any]] = {}
            try:
                for fin_row in self.ch.query(ym_fin_sql, parameters=ym_params).named_results():
                    aid_val = str(fin_row.get("account_id") or ym_accounts[0])
                    fin_by_acc[aid_val] = fin_row
                    if fin_row.get("last_day"):
                        ym_last_finance_at = str(fin_row["last_day"])
            except Exception:
                LOGGER.exception(
                    "article_economics_ym_finance_reconcile_failed",
                    organization_id=self.org,
                    accounts=ym_accounts,
                )
                msg = "Не удалось сверить начисления Яндекс Маркета с mrt_finance_daily."
                warnings.append(msg)
                errors.append(msg)

            # Inspect latest ym_finance task run status for rate-limit diagnostics
            ym_rl_status, ym_rl_msg = _inspect_task_rate_limit(
                "tasks.ym_collect.ym_finance",
                "Финансовый отчёт Яндекс Маркета (united-netting) ожидает лимита API "
                "(HTTP 420); данные за период неполные.",
                "Ошибка загрузки финансового отчёта ЯМ.",
            )
            if ym_rl_status:
                ym_finance_status = ym_rl_status
                ym_finance_error_msg = ym_rl_msg
            elif ym_rl_msg:
                ym_finance_error_msg = ym_rl_msg

            total_req_days = max(1, (date_to - date_from).days + 1)
            for aid_val in ym_accounts:
                eng = engines[("ym", aid_val)]
                fin_row = fin_by_acc.get(aid_val)
                fin_days = int((fin_row or {}).get("fin_days") or 0)
                target_net = (
                    Decimal(str(fin_row["total_net_accrued"]))
                    if fin_row and fin_row.get("total_net_accrued") is not None
                    else ZERO
                )
                raw_fin_rows = ym_finance_rows_by_acc.get(aid_val, 0)

                # Rule 1: Never reconcile against 0 / missing finance report!
                # Presence of united-marketplace-services alone does NOT populate
                # raw_ym_finance / mrt_finance_daily, so reconciliation must stay unavailable.
                if raw_fin_rows == 0 and fin_days == 0:
                    if (
                        eng.raw_total != ZERO
                        or aid_val in ym_orders_loaded_by_acc
                        or aid_val in ym_services_loaded_by_acc
                    ):
                        reconciliation_unavailable_accounts.append(f"ym:{aid_val}")
                        if aid_val not in ym_services_loaded_by_acc:
                            if ym_finance_status == "complete":
                                ym_finance_status = "missing"
                            if not ym_finance_error_msg:
                                ym_finance_error_msg = (
                                    "Финансовый отчёт Яндекс Маркета (united-netting) за "
                                    "выбранный период не загружен. Показаны расчётные данные "
                                    "по заказам и тарифам."
                                )
                    continue

                acc_has_estimated_sku = any(
                    est for (a_k, _), est in ym_sku_estimated.items() if a_k == aid_val
                )
                if ym_finance_status == "complete" and (
                    (
                        not ym_services_loaded
                        and len(ym_finance_days.get(aid_val, set())) < total_req_days
                        and fin_days < total_req_days
                    )
                    or (ym_services_loaded and acc_has_estimated_sku)
                ):
                    ym_finance_status = "partial"

                # Rule 2: Reconcile on comparable money-contour base (exclude bonus delta
                # between accrued points and netted services) and track separately.
                acc_bonus_accrued = sum(
                    (v for (a_k, _), v in ym_sku_bonus_accrued.items() if a_k == aid_val),
                    ZERO,
                )
                acc_bonus_netted = (
                    sum(
                        (v for (a_k, _), v in ym_sku_bonus_netted.items() if a_k == aid_val),
                        ZERO,
                    )
                    + ym_unalloc_bonus_netted[aid_val]
                )
                eng_money_total = eng.raw_total - acc_bonus_accrued + acc_bonus_netted
                money_target = ym_period_money_net[aid_val] if raw_fin_rows > 0 else target_net
                delta = money_target - eng_money_total
                if abs(delta) > Decimal("0.01"):
                    unreconciled_delta_total += delta
                    unreconciled_breakdown[f"ym:{aid_val}"] = float(delta)
                reconciled_ym.add(aid_val)

            # YM Ads linking (per-SKU from raw_ym_ads; avoid double-counting with finance)
            ym_ads_linked_by_acc: dict[str, Decimal] = defaultdict(lambda: ZERO)
            ym_tot_ads_by_acc: dict[str, Decimal] = defaultdict(lambda: ZERO)
            try:
                ym_perf_sql = (
                    "SELECT a.account_id AS account_id, "
                    "toString(if(m.mapped_market_sku > 0, m.mapped_market_sku, a.product_id)) "
                    "AS sku, "
                    "sum(if(a.cost_cash_rub > 0 OR a.cost_bonuses > 0, a.cost_cash_rub, a.cost)) "
                    "AS cost "
                    "FROM raw_ym_ads AS a FINAL "
                    "LEFT JOIN (SELECT account_id, offer_id, "
                    "max(market_sku) AS mapped_market_sku "
                    "FROM raw_ym_offer_mappings FINAL WHERE market_sku > 0 "
                    "GROUP BY account_id, offer_id) AS m "
                    "ON m.account_id = a.account_id AND m.offer_id = a.offer_id "
                    "WHERE a.account_id IN {ym_accounts:Array(String)} "
                    "AND a.day BETWEEN {start:Date} AND {stop:Date} "
                    "GROUP BY a.account_id, sku"
                )
                for r in self.ch.query(ym_perf_sql, parameters=ym_params).named_results():
                    ym_ads_loaded = True
                    aid_val = str(r.get("account_id") or ym_accounts[0])
                    amt = number(r["cost"])
                    if (
                        amt
                        and aid_val not in ym_boost_impressions_from_services
                        and ym_fin_sku_marketing[aid_val] == ZERO
                        and ad_mode != "disabled"
                    ):
                        eng_ym = engines[("ym", aid_val)]
                        sku_ad = str(r["sku"])
                        eng_ym.rows[sku_ad]["marketing"] += amt
                        eng_ym.raw_total -= amt
                        ym_ads_linked_by_acc[aid_val] += amt
                        if eng_ym.collect_operations:
                            eng_ym._log_op(
                                source="raw_ym_ads",
                                day=date_to.isoformat(),
                                operation_id=f"ym_ad:{sku_ad}",
                                operation_type="Реклама ЯМ по SKU",
                                sku=sku_ad,
                                offer_id="",
                                qty_contribution=0,
                                amount=-amt,
                                bucket="A",
                                event_pk=f"ym_ad:{sku_ad}",
                                binding_basis="Только SKU",
                            )
                    elif (
                        amt
                        and ad_mode == "disabled"
                        and aid_val not in ym_boost_impressions_from_services
                        and ym_fin_unalloc_marketing[aid_val] == ZERO
                    ):
                        eng_ym = engines[("ym", aid_val)]
                        eng_ym.rows["unallocated"]["marketing"] += amt
                        eng_ym.raw_total -= amt
                        ym_fin_unalloc_marketing[aid_val] += amt
                        if eng_ym.collect_operations:
                            eng_ym._log_op(
                                source="raw_ym_ads",
                                day=date_to.isoformat(),
                                operation_id=f"ym_ad:{aid_val}",
                                operation_type="Реклама ЯМ (до распределения)",
                                sku="unallocated",
                                offer_id="",
                                qty_contribution=0,
                                amount=-amt,
                                bucket="unallocated",
                                event_pk=f"ym_ad:{aid_val}",
                                binding_basis="Без привязки",
                            )

                for aid_val in ym_accounts:
                    linked = ym_ads_linked_by_acc[aid_val]
                    if (ym_services_loaded or aid_val in reconciled_ym) and linked:
                        reclass = min(
                            max(
                                ZERO,
                                engines[("ym", aid_val)].rows["unallocated"]["marketing"],
                            ),
                            linked,
                        )
                        engines[("ym", aid_val)].rows["unallocated"]["marketing"] -= reclass
                        engines[("ym", aid_val)].raw_total += reclass

                ym_total_ads_sql = (
                    "SELECT account_id, sum(cost) AS total_cost FROM mrt_ads_daily FINAL "
                    "WHERE marketplace = 'ym' AND account_id IN {ym_accounts:Array(String)} "
                    "AND day BETWEEN {start:Date} AND {stop:Date} "
                    "GROUP BY account_id"
                )
                ym_ads_rows = list(
                    self.ch.query(ym_total_ads_sql, parameters=ym_params).named_results()
                )
                for r in ym_ads_rows:
                    if r.get("total_cost") is None:
                        continue
                    aid_val = str(r.get("account_id") or ym_accounts[0])
                    if aid_val in ym_boost_impressions_from_services:
                        continue
                    tot_ads = number(r["total_cost"])
                    if allowed_models:
                        fin_ads = ym_fin_sku_marketing[aid_val] + ym_fin_unalloc_marketing[aid_val]
                        excluded_unattributed_rub -= max(ZERO, tot_ads - fin_ads)
                        continue
                    ym_ads_loaded = True
                    ym_tot_ads_by_acc[aid_val] = tot_ads
                    fin_sku_mkt = ym_fin_sku_marketing[aid_val]
                    fin_unalloc_mkt = ym_fin_unalloc_marketing[aid_val]
                    linked = ym_ads_linked_by_acc[aid_val]
                    ads_covered = fin_sku_mkt + max(fin_unalloc_mkt, linked)
                    unalloc_ads = max(ZERO, tot_ads - ads_covered)
                    if unalloc_ads:
                        eng_ym = engines[("ym", aid_val)]
                        eng_ym.rows["unallocated"]["marketing"] += unalloc_ads
                        eng_ym.raw_total -= unalloc_ads
                        if eng_ym.collect_operations:
                            eng_ym._log_op(
                                source="ym_mrt_ads_daily",
                                day=date_to.isoformat(),
                                operation_id=f"ym_ads_unalloc:{aid_val}",
                                operation_type="Нераспределённая реклама ЯМ",
                                sku="unallocated",
                                offer_id="",
                                qty_contribution=0,
                                amount=-unalloc_ads,
                                bucket="unallocated",
                                event_pk=f"ym_ads_unalloc:{aid_val}",
                                binding_basis="Без привязки",
                            )
            except Exception:
                LOGGER.exception(
                    "article_economics_ym_ads_failed",
                    organization_id=self.org,
                    accounts=ym_accounts,
                )
                warnings.append("Не удалось загрузить расходы на рекламу ЯМ из ClickHouse.")

            for aid in ym_accounts:
                eng_ym = engines[("ym", aid)]
                allocated_by_key[("ym", aid)] = eng_ym.allocate()
                tot_ads_y = max(
                    ym_tot_ads_by_acc[aid],
                    ym_fin_sku_marketing[aid] + ym_fin_unalloc_marketing[aid],
                    ym_ads_linked_by_acc[aid],
                )
                linked_y = ym_fin_sku_marketing[aid] + ym_ads_linked_by_acc[aid]
                unalloc_y = eng_ym.rows.get("unallocated", {}).get("marketing", ZERO)
                eng_ym.ad_pool_original = -tot_ads_y
                eng_ym.ad_allocated_to_skus = -linked_y
                eng_ym.ad_discrepancy = ZERO
                if ad_mode == "disabled":
                    eng_ym.ad_allocation_status = "disabled"
                elif (tot_ads_y == ZERO and unalloc_y == ZERO) or (
                    linked_y > ZERO and unalloc_y <= CENT
                ):
                    eng_ym.ad_allocation_status = "full"
                elif linked_y > ZERO and unalloc_y > CENT:
                    eng_ym.ad_allocation_status = "partial"
                else:
                    eng_ym.ad_allocation_status = "unallocated"

            for aid in ym_accounts:
                linked_ads_by_key[("ym", aid)] = ym_ads_linked_by_acc[aid]
            mp_finance_status["ym"] = ym_finance_status
            mp_last_finance_at["ym"] = ym_last_finance_at
            mp_finance_error_msg["ym"] = ym_finance_error_msg
            recognition_mode_applied["ym"] = (
                "delivery" if recognition_mode == "delivery" else "operations"
            )
            source_coverage["ym"] = {
                "orders": "loaded" if ym_orders_loaded else "missing",
                "finance": ym_finance_status,
                "ads": "loaded" if ym_ads_loaded else "missing",
            }

        # 6. Taxes: scoped per marketplace/account using unified TaxSettingsService
        tax_profiles = TaxSettingsService(self.ch, self.org).resolve_many(accounts)
        taxes: dict[tuple[str, str, str], Decimal] = {}
        open_profit_tax_targets: dict[tuple[str, str], tuple[Any, Decimal, dict[str, Decimal]]] = {}
        tax_estimate = False
        tax_failed = False
        tax_errors: list[str] = []
        any_tax_enabled = False
        active_tax_profiles: list[TaxProfile] = []
        tax_profiles_summary: list[dict[str, Any]] = []

        first_month = date_from.replace(day=1)
        last_month = date_to.replace(day=calendar.monthrange(date_to.year, date_to.month)[1])
        period_months: list[tuple[str, int, int]] = []
        cur_m = first_month
        while cur_m <= last_month:
            m_days = calendar.monthrange(cur_m.year, cur_m.month)[1]
            m_start = max(date_from, cur_m)
            m_end = min(date_to, cur_m.replace(day=m_days))
            overlap_days = (m_end - m_start).days + 1 if m_end >= m_start else 0
            period_months.append((cur_m.isoformat()[:7], overlap_days, m_days))
            cur_m = (cur_m.replace(day=28) + timedelta(days=4)).replace(day=1)

        for mp, aid in accounts:
            profile = tax_profiles.get((mp, aid))
            if profile is None or not profile.is_active:
                continue
            any_tax_enabled = True
            active_tax_profiles.append(profile)
            tax_profiles_summary.append(
                {
                    "marketplace": mp,
                    "account_id": aid,
                    "tax_regime": profile.regime,
                    "tax_rate_pct": float(profile.tax_rate_pct),
                    "vat_enabled": profile.vat_enabled,
                    "vat_rate_pct": float(profile.vat_rate_pct),
                    "vat_mode": profile.vat_mode,
                    "summary_label": profile.summary_label(),
                }
            )
            try:
                mp_engine = engines[(mp, aid)]
                monthly_rows = {
                    r.month[:7]: r
                    for r in PnlService(self.ch, self.org).get_pnl(
                        first_month,
                        last_month,
                        mp,
                        aid,
                        fulfillment_model=fulfillment_model,
                        cogs_method=resolved_cogs_method,
                    )
                    if r.marketplace == mp and r.account_id == aid
                }
                all_months_confirmed = bool(period_months) and all(
                    (
                        (m_key in monthly_rows)
                        and monthly_rows[m_key].tax_status == "confirmed"
                        and monthly_rows[m_key].tax_rub is not None
                    )
                    for m_key, _ov, _tot in period_months
                )
                is_full_months = all(ov == tot for _mk, ov, tot in period_months)
                if all_months_confirmed:
                    target_tax = ZERO
                    for m_key, ov, tot in period_months:
                        m_tax = number(monthly_rows[m_key].tax_rub)
                        if ov == tot:
                            target_tax += m_tax
                        else:
                            target_tax += (m_tax * Decimal(ov) / Decimal(tot)).quantize(CENT)
                            tax_estimate = True
                    if not is_full_months:
                        tax_estimate = True
                else:
                    tax_estimate = True
                    for m_row in monthly_rows.values():
                        if m_row.tax_error_reason and m_row.tax_error_reason not in warnings:
                            warnings.append(m_row.tax_error_reason)
                    mp_buyer_rev = sum(
                        (
                            row["buyer_revenue"] + row.get("buyer_cis", ZERO)
                            for sku, row in mp_engine.rows.items()
                            if sku != "unallocated"
                        ),
                        ZERO,
                    )
                    if mp_buyer_rev <= ZERO:
                        mp_buyer_rev = sum(
                            (
                                row.get("revenue", ZERO)
                                for sku, row in mp_engine.rows.items()
                                if sku != "unallocated"
                            ),
                            ZERO,
                        )
                    mp_profit_before = sum(
                        (
                            row.get("net_accrued", ZERO) - row.get("marketing", ZERO)
                            for row in mp_engine.rows.values()
                        ),
                        ZERO,
                    )
                    target_tax = calculate_tax(
                        profile,
                        revenue_base=mp_buyer_rev,
                        profit_before_tax=mp_profit_before,
                    ).total_tax_rub
                sku_weights = {
                    sku: row["buyer_revenue"] + row.get("buyer_cis", ZERO)
                    for sku, row in mp_engine.rows.items()
                    if (row["buyer_revenue"] + row.get("buyer_cis", ZERO)) > ZERO
                    and sku != "unallocated"
                }
                if not sku_weights:
                    sku_weights = {
                        sku: row.get("revenue", ZERO)
                        for sku, row in mp_engine.rows.items()
                        if row.get("revenue", ZERO) > ZERO and sku != "unallocated"
                    }
                if not all_months_confirmed and profile.regime in ("usn_income_expense", "osno"):
                    open_profit_tax_targets[(mp, aid)] = (profile, mp_buyer_rev, sku_weights)
                skus = list(sku_weights)
                if not skus and target_tax > ZERO:
                    taxes[(mp, aid, "unallocated")] = (
                        taxes.get((mp, aid, "unallocated"), ZERO) + target_tax
                    )
                elif skus:
                    allocated_taxes = allocate(target_tax, [sku_weights[s] for s in skus])
                    for s, t in zip(skus, allocated_taxes, strict=True):
                        taxes[(mp, aid, s)] = taxes.get((mp, aid, s), ZERO) + t
            except Exception as exc:
                LOGGER.exception(
                    "article_economics_tax_failed",
                    organization_id=self.org,
                    marketplace=mp,
                    account_id=aid,
                )
                tax_failed = True
                tax_estimate = True
                err_detail = str(exc).strip()
                short_detail = (
                    f"{type(exc).__name__}: {err_detail[:180]}"
                    if err_detail
                    else type(exc).__name__
                )
                err_msg = (
                    f"Не удалось рассчитать налог для {mp.upper()} ({aid}): "
                    f"{short_detail}. Прибыль показана предварительно (без налога)."
                )
                tax_errors.append(err_msg)
                warnings.append(err_msg)

        primary_profile = active_tax_profiles[0] if active_tax_profiles else None
        rate = primary_profile.tax_rate_pct if primary_profile is not None else ZERO
        unique_labels = list(dict.fromkeys(p.summary_label() for p in active_tax_profiles))
        combined_tax_label = (
            "Без налога"
            if not any_tax_enabled
            else (
                unique_labels[0]
                if len(unique_labels) == 1
                else "Смешанные режимы (" + ", ".join(unique_labels[:3]) + ")"
            )
        )
        tax_error_reason = "; ".join(tax_errors) if tax_errors else None

        # 7. Additional external expenses
        external = ZERO
        external_unknown = False
        expense_sql = (
            "SELECT month, expense_date, amount_rub FROM dim_additional_expense FINAL"
            " WHERE organization_id={oid:String}"
            " AND month >= toStartOfMonth({start:Date}) AND month <= toStartOfMonth({stop:Date})"
        )
        try:
            for month, expense_date, amount in self.ch.query(
                expense_sql, parameters=params
            ).result_rows:
                if expense_date is not None:
                    exp_d = (
                        date.fromisoformat(str(expense_date)[:10])
                        if not isinstance(expense_date, date)
                        else expense_date
                    )
                    if date_from <= exp_d <= date_to:
                        external += number(amount)
                    continue
                m_date = (
                    date.fromisoformat(str(month)[:10]) if not isinstance(month, date) else month
                )
                last = m_date.replace(day=calendar.monthrange(m_date.year, m_date.month)[1])
                if date_from <= m_date and date_to >= last:
                    external += number(amount)
                elif number(amount):
                    external_unknown = True
                    count = calendar.monthrange(m_date.year, m_date.month)[1]
                    portions = allocate(number(amount), [Decimal(1)] * count)
                    external += sum(
                        (
                            part
                            for i, part in enumerate(portions)
                            if date_from <= m_date + timedelta(days=i) <= date_to
                        ),
                        ZERO,
                    )
        except Exception:
            LOGGER.exception("article_economics_external_failed", organization_id=self.org)
            external_unknown = True
            warnings.append("Не удалось загрузить внешние расходы из ClickHouse.")

        if allowed_models:
            excluded_unattributed_rub -= external
            external = ZERO

        # 7b. SKU adjustments (external ads & self-buyouts)
        sku_adj: dict[tuple[str, str, str], dict[str, Decimal]] = defaultdict(
            lambda: {
                "external_ad_rub": ZERO,
                "self_buyout_qty": ZERO,
                "self_buyout_revenue_rub": ZERO,
                "self_buyout_extra_cost_rub": ZERO,
            }
        )
        sku_adj_events: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
        excluded_adj_keys: set[tuple[str, str, str]] = set()
        offer_to_pid: dict[tuple[str, str, str], str] = {}
        for (c_mp, c_aid, c_pid), card_row in cards.items():
            c_off = str(card_row.get("offer_id") or "").strip()
            if c_off:
                offer_to_pid[(c_mp, c_aid, c_off)] = str(c_pid)
        for (e_mp, e_aid), e_eng in engines.items():
            for e_off, e_skus in e_eng.offer_to_skus.items():
                if len(e_skus) == 1:
                    offer_to_pid.setdefault((e_mp, e_aid, e_off), next(iter(e_skus)))

        try:
            adj_sql = (
                "SELECT adjustment_id, marketplace, account_id, product_id, offer_id,"
                " event_date, kind, channel, qty, unit_buyout_rub, extra_cost_rub,"
                " total_amount_rub"
                " FROM dim_sku_adjustment FINAL"
                " WHERE organization_id = {oid:String} AND is_deleted = 0"
                " AND event_date BETWEEN {start:Date} AND {stop:Date}"
                " AND (marketplace, account_id) IN {accounts:Array(Tuple(String, String))}"
            )
            for adj_r in self.ch.query(adj_sql, parameters=params).named_results():
                a_mp = str(adj_r.get("marketplace") or "")
                a_aid = str(adj_r.get("account_id") or "")
                if (a_mp, a_aid) not in engines:
                    continue
                raw_pid = str(adj_r.get("product_id") or "").strip()
                raw_off = str(adj_r.get("offer_id") or "").strip()
                if (a_mp, a_aid, raw_pid) in cards or raw_pid in engines[(a_mp, a_aid)].rows:
                    resolved_sku = raw_pid
                elif a_mp == "ym":
                    if (a_aid, raw_pid) in ym_pid_to_sku:
                        resolved_sku = ym_pid_to_sku[(a_aid, raw_pid)]
                    elif (a_aid, raw_pid) in ym_offer_to_sku:
                        resolved_sku = ym_offer_to_sku[(a_aid, raw_pid)]
                    elif raw_off and (a_aid, raw_off) in ym_offer_to_sku:
                        resolved_sku = ym_offer_to_sku[(a_aid, raw_off)]
                    else:
                        resolved_sku = raw_pid or raw_off
                elif (a_mp, a_aid, raw_pid) in offer_to_pid:
                    resolved_sku = offer_to_pid[(a_mp, a_aid, raw_pid)]
                elif raw_off and (a_mp, a_aid, raw_off) in offer_to_pid:
                    resolved_sku = offer_to_pid[(a_mp, a_aid, raw_off)]
                else:
                    resolved_sku = raw_pid or raw_off
                if not resolved_sku:
                    continue
                if raw_off and (a_mp, a_aid, resolved_sku) not in cards:
                    cards[(a_mp, a_aid, resolved_sku)] = {
                        "marketplace": a_mp,
                        "account_id": a_aid,
                        "product_id": resolved_sku,
                        "offer_id": raw_off,
                        "title": raw_off,
                        "image_url": None,
                    }
                adj_key = (a_mp, a_aid, resolved_sku)
                a_kind = str(adj_r.get("kind") or "")
                a_day = str(adj_r.get("event_date") or "")[:10]
                a_id = str(adj_r.get("adjustment_id") or "")
                a_chan = str(adj_r.get("channel") or "").strip()
                a_off = raw_off or cards.get(adj_key, {}).get("offer_id", "")
                if a_kind == "external_ad":
                    ext_amt = number(adj_r.get("total_amount_rub"))
                    sku_adj[adj_key]["external_ad_rub"] += ext_amt
                    sku_adj_events[adj_key].append(
                        {
                            "adjustment_id": a_id,
                            "day": a_day,
                            "kind": a_kind,
                            "channel": a_chan,
                            "offer_id": a_off,
                            "amount": ext_amt,
                            "qty": 0,
                        }
                    )
                elif a_kind == "self_buyout":
                    b_qty = number(adj_r.get("qty"))
                    b_unit = number(adj_r.get("unit_buyout_rub"))
                    b_extra = number(adj_r.get("extra_cost_rub"))
                    b_tot = number(adj_r.get("total_amount_rub"))
                    b_rev = b_qty * b_unit
                    if b_extra == ZERO and b_tot > b_rev:
                        b_extra = b_tot - b_rev
                    sku_adj[adj_key]["self_buyout_qty"] += b_qty
                    sku_adj[adj_key]["self_buyout_revenue_rub"] += b_rev
                    sku_adj[adj_key]["self_buyout_extra_cost_rub"] += b_extra
                    sku_adj_events[adj_key].append(
                        {
                            "adjustment_id": a_id,
                            "day": a_day,
                            "kind": a_kind,
                            "channel": a_chan,
                            "offer_id": a_off,
                            "amount": b_extra,
                            "qty": int(b_qty),
                        }
                    )
        except Exception:
            LOGGER.debug("article_economics_sku_adjustments_skipped", organization_id=self.org)

        for adj_key, adj_vals in sku_adj.items():
            a_mp, a_aid, a_sku = adj_key
            if allowed_models:
                if a_mp == "ym":
                    in_scope = ym_campaign_models.get(a_aid, "FBY") in allowed_models
                else:
                    in_scope = any(m in allowed_models for m in sku_models.get(adj_key, set()))
                if not in_scope:
                    excluded_adj_keys.add(adj_key)
                    excluded_unattributed_rub -= (
                        adj_vals["external_ad_rub"] + adj_vals["self_buyout_extra_cost_rub"]
                    )
                    continue
            _ = engines[(a_mp, a_aid)].rows[a_sku]

        # 8. Assemble result rows
        batch_results: dict[Any, CogsResolutionResult] = {}
        has_supply_lots = False
        if resolved_cogs_method in ("fifo", "weighted_avg"):
            supply_lots = SupplyBatchService(self.ch, self.org).load_lots_for_period(date_to)
            has_supply_lots = bool(supply_lots)
            if has_supply_lots:
                events_with_keys: list[tuple[Any, InventoryEvent]] = []
                flat_costs_map: dict[Any, Decimal | None] = {}
                # FIN-04: replay FIFO/WA chronologically from min(batch_date) to date_from - 1
                # so lot consumption before date_from is invariant to the requested window.
                replay_start = min(lot.batch_date for lot in supply_lots)
                if replay_start < date_from and accounts:
                    try:
                        prior_rows = self.ch.query(
                            "SELECT s.day AS day, s.marketplace AS marketplace,"
                            " s.account_id AS account_id, s.product_id AS product_id,"
                            " coalesce(nullIf(s.offer_id, ''), p.offer_id, '') AS offer_id,"
                            " s.qty AS qty, s.is_return AS is_return, s.order_id AS order_id"
                            " FROM stg_sales AS s FINAL"
                            " LEFT JOIN ("
                            "   SELECT marketplace, account_id, product_id,"
                            "          anyLast(offer_id) AS offer_id"
                            "   FROM dim_product FINAL"
                            "   GROUP BY marketplace, account_id, product_id"
                            " ) AS p ON s.marketplace = p.marketplace"
                            "   AND s.account_id = p.account_id"
                            "   AND s.product_id = p.product_id"
                            " WHERE (s.marketplace, s.account_id)"
                            "   IN {accts:Array(Tuple(String, String))}"
                            "   AND s.day >= {rstart:Date} AND s.day < {dfrom:Date}"
                            " ORDER BY s.day ASC",
                            parameters={
                                "accts": list(accounts),
                                "rstart": replay_start,
                                "dfrom": date_from,
                            },
                        ).named_results()
                        for pr in prior_rows:
                            p_qty = number(pr.get("qty") or 0)
                            if p_qty == ZERO:
                                continue
                            p_day_raw = pr.get("day")
                            p_day = (
                                p_day_raw
                                if isinstance(p_day_raw, date)
                                else date.fromisoformat(str(p_day_raw)[:10])
                            )
                            p_mp = str(pr.get("marketplace") or "")
                            p_aid = str(pr.get("account_id") or "")
                            p_sku = str(pr.get("product_id") or "")
                            p_off = str(pr.get("offer_id") or f"SKU {p_sku}")
                            p_is_ret = bool(int(pr.get("is_return") or 0)) or p_qty < ZERO
                            prior_key = ("__prior__", p_mp, p_aid, p_sku)
                            flat_costs_map.setdefault(prior_key, None)
                            events_with_keys.append(
                                (
                                    prior_key,
                                    InventoryEvent(
                                        event_date=p_day,
                                        marketplace=p_mp,
                                        account_id=p_aid,
                                        product_id=p_sku,
                                        offer_id=p_off,
                                        qty=abs(p_qty),
                                        is_return=p_is_ret,
                                        order_id=str(pr.get("order_id") or ""),
                                    ),
                                )
                            )
                    except Exception:
                        LOGGER.debug("article_economics_prior_fifo_replay_skipped")
                for mp_k, aid_k in accounts:
                    eng_k = engines[(mp_k, aid_k)]
                    for sku_k, src_k in eng_k.rows.items():
                        if sku_k == "unallocated":
                            continue
                        card_k = (
                            cards.get((mp_k, aid_k, sku_k))
                            or sku_cards_fallback.get((mp_k, sku_k))
                            or all_cards_fallback.get(sku_k, {})
                        )
                        offer_k = card_k.get("offer_id") or f"SKU {sku_k}"
                        flat_c = resolve_cost(mp_k, aid_k, offer_k, sku_k, on_day=date_to)
                        if (
                            flat_c == ZERO
                            and offer_k not in confirmed_zero_offers
                            and calc_version == "v2"
                        ):
                            flat_c = None
                        dom_key = (mp_k, aid_k, sku_k, "dom")
                        cis_key = (mp_k, aid_k, sku_k, "cis")
                        flat_costs_map[dom_key] = flat_c
                        flat_costs_map[cis_key] = flat_c

                        dom_added = False
                        for s_day_str, p_num, s_sku, s_qty in eng_k.sale_events:
                            if s_sku != sku_k or s_qty == ZERO:
                                continue
                            ev_d = (
                                date.fromisoformat(s_day_str) if len(s_day_str) == 10 else date_to
                            )
                            events_with_keys.append(
                                (
                                    dom_key,
                                    InventoryEvent(
                                        event_date=ev_d,
                                        marketplace=mp_k,
                                        account_id=aid_k,
                                        product_id=sku_k,
                                        offer_id=offer_k,
                                        qty=s_qty,
                                        is_return=False,
                                        order_id=p_num,
                                    ),
                                )
                            )
                            dom_added = True
                        for r_day_str, r_posting, r_sku, r_qty in eng_k.return_events:
                            if r_sku != sku_k or r_qty == ZERO:
                                continue
                            ev_d = (
                                date.fromisoformat(r_day_str) if len(r_day_str) == 10 else date_to
                            )
                            events_with_keys.append(
                                (
                                    dom_key,
                                    InventoryEvent(
                                        event_date=ev_d,
                                        marketplace=mp_k,
                                        account_id=aid_k,
                                        product_id=sku_k,
                                        offer_id=offer_k,
                                        qty=abs(r_qty),
                                        is_return=True,
                                        order_id=r_posting,
                                    ),
                                )
                            )
                            dom_added = True

                        cis_q_k = src_k.get("sales_cis", ZERO)
                        cis_added = False
                        if mp_k == "ozon" and cis_q_k != ZERO:
                            cis_evs = ozon_cis_events.get((aid_k, sku_k), [])
                            if cis_evs:
                                for c_day, c_post, c_qty in cis_evs:
                                    events_with_keys.append(
                                        (
                                            cis_key,
                                            InventoryEvent(
                                                event_date=c_day,
                                                marketplace=mp_k,
                                                account_id=aid_k,
                                                product_id=sku_k,
                                                offer_id=offer_k,
                                                qty=abs(c_qty),
                                                is_return=(c_qty < ZERO),
                                                order_id=c_post,
                                            ),
                                        )
                                    )
                                    cis_added = True
                            else:
                                events_with_keys.append(
                                    (
                                        cis_key,
                                        InventoryEvent(
                                            event_date=date_to,
                                            marketplace=mp_k,
                                            account_id=aid_k,
                                            product_id=sku_k,
                                            offer_id=offer_k,
                                            qty=abs(cis_q_k),
                                            is_return=(cis_q_k < ZERO),
                                            order_id="",
                                        ),
                                    )
                                )
                                cis_added = True

                        units_k = (
                            src_k.get("sales_qty", ZERO) + src_k.get("returns_qty", ZERO) + cis_q_k
                        )
                        if units_k != ZERO and not dom_added and not cis_added:
                            events_with_keys.append(
                                (
                                    dom_key,
                                    InventoryEvent(
                                        event_date=date_to,
                                        marketplace=mp_k,
                                        account_id=aid_k,
                                        product_id=sku_k,
                                        offer_id=offer_k,
                                        qty=abs(units_k),
                                        is_return=(units_k < ZERO),
                                        order_id="",
                                    ),
                                )
                            )

                if events_with_keys:
                    batch_results = resolve_cogs_multi_sku(
                        events_with_keys,
                        supply_lots,
                        method=resolved_cogs_method,
                        flat_unit_costs=flat_costs_map,
                    )

        items: list[dict[str, Any]] = []
        missing: list[str] = []
        missing_by_mp: dict[str, list[str]] = defaultdict(list)
        period = (
            date_from.strftime("%d.%m")
            if date_from == date_to
            else f"{date_from:%d.%m.%Y} - {date_to:%d.%m.%Y}"
        )

        ext_parts = (
            allocate(external, [Decimal(1)] * len(accounts))
            if external != ZERO and accounts
            else [ZERO] * len(accounts)
        )
        mp_account_counts: dict[str, int] = defaultdict(int)
        for m, _ in accounts:
            mp_account_counts[m] += 1

        for (mp, aid), ext_part in zip(accounts, ext_parts, strict=True):
            mp_engine = engines[(mp, aid)]
            if ext_part != ZERO and "unallocated" not in mp_engine.rows:
                _ = mp_engine.rows["unallocated"]

            for sku, source in mp_engine.rows.items():
                r = {
                    key: source[key]
                    for key in (
                        *EXPENSES,
                        "sales_qty",
                        "returns_qty",
                        "revenue",
                        "buyer_revenue",
                        "commission",
                        "allocated_cost",
                        "sales_cis",
                        "revenue_rf",
                        "revenue_cis",
                        "buyer_rf",
                        "buyer_cis",
                        "commission_rf",
                        "commission_cis",
                        "recalculation_in_f",
                        "eaeu_net",
                        "ad_direct_in_f",
                        "ad_transferred",
                    )
                }
                r["cis_qty"] = r["sales_cis"]
                card = (
                    cards.get((mp, aid, sku))
                    or sku_cards_fallback.get((mp, sku))
                    or all_cards_fallback.get(sku, {})
                )
                if sku == "unallocated":
                    if len(accounts) == 1:
                        offer = "Расходы без привязки"
                    elif mp_account_counts[mp] == 1:
                        offer = f"Расходы без привязки ({mp.upper()})"
                    else:
                        offer = f"Расходы без привязки ({mp.upper()} / {aid})"
                else:
                    offer = card.get("offer_id") or f"SKU {sku}"

                def _find_historical_rate(
                    off_str: str,
                    ev_day: date | None,
                    *,
                    _mp: str = mp,
                    _aid: str = aid,
                    _sku: str = sku,
                ) -> tuple[Decimal | None, bool]:
                    if ev_day is not None and off_str in history_cost_series:
                        elig = [e for e in history_cost_series[off_str] if e[0] <= ev_day]
                        if elig:
                            return elig[-1][1], elig[-1][2]
                    c_val = resolve_cost(_mp, _aid, off_str, _sku, on_day=ev_day)
                    return c_val, (off_str in confirmed_zero_offers)

                cost = resolve_cost(mp, aid, offer, sku, on_day=date_to)
                units = r["sales_qty"] + r["returns_qty"] + r["cis_qty"]
                is_zero_confirmed = offer in confirmed_zero_offers
                sku_sales = [e for e in mp_engine.sale_events if e[2] == sku]
                sku_returns = [e for e in mp_engine.return_events if e[2] == sku]
                sku_cis_events = ozon_cis_events.get((aid, sku), []) if mp == "ozon" else []
                dated_cost_movements = bool(sku_sales or sku_returns or sku_cis_events)
                resolved_cost_events: list[tuple[str, str, Decimal, Decimal, str]] = []
                unlinked_return = False
                eaeu_cogs_override: Decimal | None = None

                if sku == "unallocated" or (units == ZERO and not dated_cost_movements):
                    r["cogs"] = cost * units if (cost is not None and units != ZERO) else ZERO
                    cost_status = "not_applicable" if units == ZERO else "confirmed"
                elif (
                    resolved_cogs_method in ("fifo", "weighted_avg")
                    and has_supply_lots
                    and (
                        (mp, aid, sku, "dom") in batch_results
                        or (mp, aid, sku, "cis") in batch_results
                    )
                ):
                    dom_res = batch_results.get((mp, aid, sku, "dom"))
                    cis_res = batch_results.get((mp, aid, sku, "cis"))
                    missing_dom = dom_res is not None and dom_res.total_cogs_rub is None
                    missing_cis = cis_res is not None and cis_res.total_cogs_rub is None
                    if missing_dom or missing_cis:
                        r["cogs"] = None
                        cost_status = (
                            "unconfirmed_zero"
                            if cost == ZERO and not is_zero_confirmed and calc_version == "v2"
                            else "missing"
                        )
                    else:
                        dom_c = (
                            dom_res.total_cogs_rub
                            if dom_res is not None and dom_res.total_cogs_rub is not None
                            else ZERO
                        )
                        cis_c = (
                            cis_res.total_cogs_rub
                            if cis_res is not None and cis_res.total_cogs_rub is not None
                            else ZERO
                        )
                        r["cogs"] = dom_c + cis_c
                        eaeu_cogs_override = cis_c if r["cis_qty"] != ZERO else ZERO
                        cost_status = "confirmed_zero" if r["cogs"] == ZERO else "confirmed"
                elif dated_cost_movements and offer in history_cost_series:
                    series = history_cost_series[offer]
                    distinct_rates = {entry[1] for entry in series}
                    sale_day_by_posting = {e[1]: e[0] for e in sku_sales if e[1]}
                    total_cogs = ZERO
                    missing_rate = False
                    unconf_zero_rate = False

                    for s_day_str, _p_num, _s_sku, s_qty in sku_sales:
                        s_day = date.fromisoformat(s_day_str) if len(s_day_str) == 10 else date_to
                        rate_val, rate_cz = _find_historical_rate(offer, s_day)
                        if rate_val is None:
                            missing_rate = True
                        elif rate_val == ZERO and not rate_cz and calc_version == "v2":
                            unconf_zero_rate = True
                        else:
                            total_cogs += rate_val * s_qty
                            resolved_cost_events.append(
                                (s_day_str, _p_num, s_qty, rate_val, "РФ продажа")
                            )

                    for _r_day_str, r_posting, _r_sku, r_qty in sku_returns:
                        orig_day_str = sale_day_by_posting.get(r_posting)
                        if not orig_day_str and r_posting and len(distinct_rates) > 1:
                            with contextlib.suppress(Exception):
                                if mp == "ozon":
                                    orig_sql = (
                                        "SELECT JSONExtractString(payload, 'date')"
                                        " FROM raw_ozon_finance_ops FINAL"
                                        " WHERE account_id = {aid_q:String}"
                                        "   AND JSONExtractString("
                                        "payload, 'unit_number') = {pq:String}"
                                        "   AND operation_ts < "
                                        "toDateTime({start:Date}, 'Europe/Moscow')"
                                        " LIMIT 1"
                                    )
                                    orig_rows = list(
                                        self.ch.query(
                                            orig_sql,
                                            parameters={
                                                "aid_q": aid,
                                                "pq": r_posting,
                                                "start": date_from,
                                            },
                                        ).result_rows
                                    )
                                elif mp == "wb":
                                    wb_orig_sql = (
                                        "SELECT day FROM stg_sales FINAL"
                                        " WHERE marketplace = 'wb' AND account_id = {aid_q:String}"
                                        "   AND order_id = {pq:String}"
                                        "   AND is_return = 0 AND day < {start:Date}"
                                        " LIMIT 1"
                                    )
                                    orig_rows = list(
                                        self.ch.query(
                                            wb_orig_sql,
                                            parameters={
                                                "aid_q": aid,
                                                "pq": r_posting,
                                                "start": date_from,
                                            },
                                        ).result_rows
                                    )
                                elif mp == "ym":
                                    ym_orig_sql = (
                                        "SELECT day FROM stg_sales FINAL"
                                        " WHERE marketplace = 'ym' AND account_id = {aid_q:String}"
                                        "   AND toString(order_id) = {pq:String}"
                                        "   AND is_return = 0 AND day < {start:Date}"
                                        " LIMIT 1"
                                    )
                                    orig_rows = list(
                                        self.ch.query(
                                            ym_orig_sql,
                                            parameters={
                                                "aid_q": aid,
                                                "pq": r_posting,
                                                "start": date_from,
                                            },
                                        ).result_rows
                                    )
                                else:
                                    orig_rows = []
                                if orig_rows and orig_rows[0][0]:
                                    orig_day_str = str(orig_rows[0][0])[:10]
                        if orig_day_str and len(orig_day_str) == 10:
                            orig_day = date.fromisoformat(orig_day_str)
                            rate_val, rate_cz = _find_historical_rate(offer, orig_day)
                        elif len(distinct_rates) == 1:
                            rate_val, rate_cz = series[0][1], series[0][2]
                        else:
                            unlinked_return = True
                            rate_val, rate_cz = None, False
                        if unlinked_return:
                            continue
                        if rate_val is None:
                            missing_rate = True
                        elif rate_val == ZERO and not rate_cz and calc_version == "v2":
                            unconf_zero_rate = True
                        else:
                            total_cogs -= rate_val * abs(r_qty)
                            resolved_cost_events.append(
                                (_r_day_str, r_posting, -abs(r_qty), rate_val, "РФ возврат")
                            )

                    cis_cogs = ZERO
                    if r["cis_qty"] != ZERO or sku_cis_events:
                        if sum((ev[2] for ev in sku_cis_events), ZERO) != r["cis_qty"]:
                            missing_rate = True
                        cis_sale_dates = {
                            posting: day for day, posting, qty in sku_cis_events if qty > ZERO
                        }
                        for c_day, c_posting, c_qty in sku_cis_events:
                            rate_day = c_day
                            if c_qty < ZERO:
                                if c_posting in cis_sale_dates:
                                    rate_day = cis_sale_dates[c_posting]
                                elif len(distinct_rates) != 1:
                                    unlinked_return = True
                                    continue
                            rate_val, rate_cz = _find_historical_rate(offer, rate_day)
                            if rate_val is None:
                                missing_rate = True
                            elif rate_val == ZERO and not rate_cz and calc_version == "v2":
                                unconf_zero_rate = True
                            else:
                                cis_cogs += rate_val * c_qty
                                resolved_cost_events.append(
                                    (c_day.isoformat(), c_posting, c_qty, rate_val, "ЕАЭС")
                                )
                        total_cogs += cis_cogs
                        eaeu_cogs_override = cis_cogs

                    if unlinked_return:
                        r["cogs"] = None
                        cost_status = "unlinked_return"
                    elif missing_rate:
                        r["cogs"] = None
                        cost_status = "missing"
                    elif unconf_zero_rate:
                        r["cogs"] = None
                        cost_status = "unconfirmed_zero"
                    else:
                        r["cogs"] = total_cogs
                        cost_status = "confirmed_zero" if total_cogs == ZERO else "confirmed"
                elif cost is None:
                    r["cogs"] = None
                    cost_status = "missing"
                elif cost == ZERO and not is_zero_confirmed and calc_version == "v2":
                    r["cogs"] = None
                    cost_status = "unconfirmed_zero"
                else:
                    r["cogs"] = cost * units
                    cost_status = "confirmed_zero" if cost == ZERO else "confirmed"

                if (
                    r["cogs"] is not None
                    and not resolved_cost_events
                    and cost is not None
                    and resolved_cogs_method == "flat"
                    and dated_cost_movements
                    and offer not in history_cost_series
                ):
                    candidate_costs = (
                        [
                            (day, posting, qty, cost, "РФ продажа")
                            for day, posting, _, qty in sku_sales
                        ]
                        + [
                            (day, posting, -abs(qty), cost, "РФ возврат")
                            for day, posting, _, qty in sku_returns
                        ]
                        + [
                            (day.isoformat(), posting, qty, cost, "ЕАЭС")
                            for day, posting, qty in sku_cis_events
                        ]
                    )
                    if (
                        sum((qty * rate for _, _, qty, rate, _ in candidate_costs), ZERO)
                        == r["cogs"]
                    ):
                        resolved_cost_events = candidate_costs
                if (
                    collect_operations
                    and mp == "ozon"
                    and r["cogs"] is not None
                    and resolved_cost_events
                    and sum((qty * rate for _, _, qty, rate, _ in resolved_cost_events), ZERO)
                    == r["cogs"]
                ):
                    for index, (ev_day, order, qty, unit_rate, region) in enumerate(
                        resolved_cost_events
                    ):
                        if qty * unit_rate == ZERO:
                            continue
                        key = f"cogs:{sku}:{order}:{ev_day}:{index}"
                        mp_engine._log_op(
                            source="cost_ledger",
                            day=ev_day,
                            operation_id=key,
                            operation_type=f"Себестоимость ({region}; {unit_rate} ₽/шт.)",
                            sku=sku,
                            offer_id=offer,
                            qty_contribution=0,
                            amount=-(qty * unit_rate),
                            bucket="C",
                            order_id=order,
                            event_pk=key,
                            binding_basis="Заказ и SKU" if order else "Только SKU",
                        )

                if r["cogs"] is None:
                    missing.append(offer)
                    missing_by_mp[mp].append(offer)

                if sku in mp_engine.missing_buyer_skus and sku != "unallocated":
                    r["buyer_revenue"] = None
                r["external"] = ext_part if sku == "unallocated" else ZERO
                r["tax"] = taxes.get((mp, aid, sku), ZERO) if any_tax_enabled else ZERO
                r["tax_main"] = r["tax"]
                row_adj: dict[str, Decimal] | None = (
                    sku_adj.get((mp, aid, sku)) if (mp, aid, sku) not in excluded_adj_keys else None
                )
                r["external_ad_rub"] = row_adj["external_ad_rub"] if row_adj else ZERO
                r["self_buyout_qty"] = row_adj["self_buyout_qty"] if row_adj else ZERO
                r["self_buyout_revenue_rub"] = (
                    row_adj["self_buyout_revenue_rub"] if row_adj else ZERO
                )
                r["self_buyout_extra_cost_rub"] = (
                    row_adj["self_buyout_extra_cost_rub"] if row_adj else ZERO
                )
                r["revenue_excludes_eaeu"] = mp == "ozon" and calc_version == "v2"
                if mp == "ozon":
                    regimes = mp_engine.ozon_finance_regimes.get(sku, set())
                    r["ozon_finance_regime"] = (
                        next(iter(regimes))
                        if len(regimes) == 1
                        else "mixed"
                        if regimes
                        else "unknown"
                    )
                    r["ozon_revenue_basis"] = (
                        "Сумма реализации из начислений; предельная цена не восстановлена"
                    )
                else:
                    r["ozon_finance_regime"] = None
                    r["ozon_revenue_basis"] = None
                r = metric_row(r)
                prelim_cogs = r["cogs"] if r["cogs"] is not None else ZERO
                prelim_operating = (
                    r["net_accrued"]
                    - prelim_cogs
                    - r.get("marketing", ZERO)
                    - r["external_ad_rub"]
                    - r["self_buyout_extra_cost_rub"]
                )
                r["preliminary_profit"] = prelim_operating - r["external"] - r["tax"]
                r["eaeu_qty"] = r["cis_qty"]
                r["eaeu_cogs"] = (
                    eaeu_cogs_override
                    if eaeu_cogs_override is not None
                    else (
                        (cost * r["cis_qty"])
                        if (cost is not None and r["cis_qty"] != ZERO)
                        else ZERO
                    )
                )
                r["cogs_c"] = r["cogs"]
                r["tax_amount"] = r["tax"]
                r["external_expenses"] = r["external"]
                r["cost_status"] = cost_status
                r["currency"] = "RUB"
                r["ad_allocation_status"] = mp_engine.ad_allocation_status
                ad_unassigned = mp_engine.rows.get("unallocated", {}).get("marketing", ZERO)
                ad_profit_preliminary = (
                    sku != "unallocated"
                    and mp_engine.ad_allocation_status != "full"
                    and (abs(ad_unassigned) > CENT or abs(mp_engine.ad_discrepancy) > CENT)
                )
                # Store-level finance completeness is independent of SKU allocation.
                r["sku_profit_status"] = (
                    "preliminary"
                    if ad_profit_preliminary
                    else "not_applicable"
                    if sku == "unallocated"
                    else "allocated"
                )
                r["sku_profit_reason"] = (
                    "Прибыль SKU предварительная: реклама распределена не полностью"
                    if ad_profit_preliminary
                    else None
                )
                has_points_discount = (
                    mp == "ym"
                    and sku != "unallocated"
                    and r["sales_qty"] > ZERO
                    and (
                        ym_sku_bonus_accrued.get((aid, sku), ZERO) > ZERO
                        or (
                            r["buyer_revenue"] is not None
                            and r["revenue"] - r["buyer_revenue"] > Decimal("1")
                        )
                    )
                )
                unconfirmed_netting = (
                    has_points_discount
                    and not ym_sku_has_netting_coverage.get((aid, sku), False)
                    and (
                        ym_sku_has_after_netting_fin.get((aid, sku), False)
                        or (
                            mp_finance_status.get("ym") == "missing"
                            and ym_sku_bonus_accrued.get((aid, sku), ZERO) > ZERO
                        )
                    )
                )
                if unconfirmed_netting:
                    ym_sku_unconfirmed_netting[(aid, sku)] = True
                    for k in (
                        "operating",
                        "operating_unit",
                        "operating_pct",
                        "profit",
                        "profit_unit",
                        "profit_pct",
                        "roi",
                    ):
                        r[k] = None
                row_is_est = (
                    (
                        unconfirmed_netting
                        or (mp == "ym" and ym_sku_estimated.get((aid, sku), False))
                        or (mp == "wb" and wb_sku_estimated.get((aid, sku), False))
                        or mp_finance_status.get(mp) != "complete"
                    )
                    if sku != "unallocated"
                    else False
                )
                row_reason: str | None = (
                    "Не подтверждён зачёт баллов по услугам"
                    if unconfirmed_netting
                    else ym_sku_status_reason.get((aid, sku))
                    if mp == "ym" and sku != "unallocated"
                    else wb_sku_status_reason.get((aid, sku))
                    if mp == "wb" and sku != "unallocated"
                    else None
                )
                if not row_reason and row_is_est:
                    if mp == "ym":
                        row_reason = (
                            "Отчёт united-netting не загружен"
                            if mp_finance_status.get("ym") == "missing"
                            else mp_finance_error_msg.get("ym")
                            or "Оценка по тарифам / stats/orders"
                        )
                    elif mp == "wb":
                        row_reason = (
                            "Отчёт реализации WB не загружен"
                            if mp_finance_status.get("wb") == "missing"
                            else mp_finance_error_msg.get("wb") or "Оценка по продажам и тарифам WB"
                        )
                    elif mp == "ozon":
                        row_reason = (
                            "Финансовые операции Ozon не загружены"
                            if mp_finance_status.get("ozon") == "missing"
                            else mp_finance_error_msg.get("ozon")
                            or "Неполные финансовые начисления Ozon"
                        )
                    else:
                        row_reason = mp_finance_error_msg.get(mp) or "Расчётная оценка"
                r.update(
                    sku=sku,
                    offer_id=offer,
                    title=card.get("title") or "",
                    image_url=card.get("image_url") or REFERENCE_IMAGES.get(offer),
                    period=period,
                    marketplace=mp,
                    account_id=aid,
                    is_estimated=row_is_est,
                    data_status_reason=row_reason,
                    bonus_accrued_rub=(
                        ym_sku_bonus_accrued.get((aid, sku), ZERO)
                        if mp == "ym" and aid in ym_bonuses_loaded_by_acc and sku != "unallocated"
                        else None
                    ),
                    bonus_netted_rub=(
                        ym_sku_bonus_netted.get((aid, sku), ZERO)
                        if mp == "ym"
                        and (aid in ym_services_loaded_by_acc or aid in ym_bonuses_loaded_by_acc)
                        and sku != "unallocated"
                        else None
                    ),
                )
                if mp == "ozon" and not cis_complete and calc_version == "legacy":
                    for key in ("revenue_cis", "buyer_cis", "commission_cis", "sales_cis"):
                        r[key] = None
                row_reasons: list[str] = []
                cis_unconfirmed_row = mp == "ozon" and (aid, sku) in cis_unconfirmed
                if cis_unconfirmed_row:
                    row_reasons.append("Не подтверждён идентификатор или количество выкупа ЕАЭС")
                    r["eaeu_unconfirmed_rub"] = cis_unconfirmed[(aid, sku)]
                    r["eaeu_unconfirmed_qty"] = cis_unconfirmed_qty.get((aid, sku), ZERO)
                if row_reason:
                    row_reasons.append(row_reason)
                if cost_status in ("missing", "unconfirmed_zero", "unlinked_return"):
                    row_reasons.append(
                        "Отсутствует себестоимость"
                        if cost_status == "missing"
                        else "Неподтверждённая нулевая себестоимость"
                        if cost_status == "unconfirmed_zero"
                        else "Не найдена исходная продажа для возврата"
                    )
                if sku != "unallocated" and len(mp_engine.offer_to_skus.get(offer, set())) > 1:
                    ambig_msg = (
                        f"Неоднозначное соответствие артикула {offer} нескольким SKU: "
                        + ", ".join(sorted(mp_engine.offer_to_skus[offer]))
                    )
                    if ambig_msg not in warnings:
                        warnings.append(ambig_msg)
                cost_incomplete = cost_status in ("missing", "unconfirmed_zero", "unlinked_return")
                row_incomplete = bool(row_is_est or cost_incomplete or cis_unconfirmed_row)
                if unconfirmed_netting or cost_incomplete or cis_unconfirmed_row:
                    for k in (
                        "operating",
                        "operating_unit",
                        "operating_pct",
                        "profit",
                        "profit_p",
                        "profit_unit",
                        "profit_per_unit",
                        "profit_pct",
                        "roi",
                    ):
                        r[k] = None
                r["completeness_status"] = "incomplete" if row_incomplete else "complete"
                r["completeness_reasons"] = row_reasons
                if mp == "ym" and sku != "unallocated":
                    sku_models[("ym", aid, str(sku))].add(ym_campaign_models.get(aid, "FBY"))
                row_models = sorted(m for m in sku_models.get((mp, aid, str(sku)), set()) if m)
                r["fulfillment_models"] = row_models
                r["fulfillment_model"] = (
                    row_models[0]
                    if len(row_models) == 1
                    else ("MIXED" if len(row_models) > 1 else "")
                )
                r.update(
                    self_purchases=(r["self_buyout_qty"] if r["self_buyout_qty"] > ZERO else None),
                    vat=None,
                )
                items.append(r)

        # Recompute open-month profit-based taxes (usn_income_expense / osno) after COGS resolution
        if open_profit_tax_targets and any_tax_enabled:
            for (t_mp, t_aid), (
                t_profile,
                t_buyer_rev,
                t_sku_weights,
            ) in open_profit_tax_targets.items():
                acc_items = [
                    it
                    for it in items
                    if it.get("marketplace") == t_mp and it.get("account_id") == t_aid
                ]
                if not acc_items:
                    continue
                acc_profit_before = sum(
                    (
                        it["net_accrued"]
                        - (it["cogs"] if it.get("cogs") is not None else ZERO)
                        - it.get("marketing", ZERO)
                        - it.get("external_ad_rub", ZERO)
                        - it.get("self_buyout_extra_cost_rub", ZERO)
                        - it.get("external", ZERO)
                        for it in acc_items
                    ),
                    ZERO,
                )
                recalc_tax = calculate_tax(
                    t_profile,
                    revenue_base=t_buyer_rev,
                    profit_before_tax=acc_profit_before,
                ).total_tax_rub
                recalc_map: dict[str, Decimal] = {}
                t_skus = list(t_sku_weights)
                if not t_skus and recalc_tax > ZERO:
                    recalc_map["unallocated"] = recalc_tax
                elif t_skus:
                    for s_k, t_part in zip(
                        t_skus,
                        allocate(recalc_tax, [t_sku_weights[s] for s in t_skus]),
                        strict=True,
                    ):
                        recalc_map[s_k] = t_part
                for it in acc_items:
                    new_tax = recalc_map.get(str(it.get("sku") or ""), ZERO)
                    it["tax"] = new_tax
                    it["tax_main"] = new_tax
                    it["tax_amount"] = new_tax
                    was_incomplete = it.get("completeness_status") == "incomplete"
                    updated = metric_row(it)
                    it.update(updated)
                    if was_incomplete:
                        for k in (
                            "operating",
                            "operating_unit",
                            "operating_pct",
                            "profit",
                            "profit_p",
                            "profit_unit",
                            "profit_per_unit",
                            "profit_pct",
                            "roi",
                        ):
                            it[k] = None
                    p_cogs = it["cogs"] if it.get("cogs") is not None else ZERO
                    p_oper = (
                        it["net_accrued"]
                        - p_cogs
                        - it.get("marketing", ZERO)
                        - it.get("external_ad_rub", ZERO)
                        - it.get("self_buyout_extra_cost_rub", ZERO)
                    )
                    it["preliminary_profit"] = p_oper - it.get("external", ZERO) - new_tax

        # 9. ABC classification
        for key, letter in [
            ("revenue", "revenue_abc"),
            ("operating", "operating_abc"),
            ("profit", "profit_abc"),
        ]:
            candidates = sorted(
                (r for r in items if r[key] is not None and r[key] > 0),
                key=lambda r: -r[key],
            )
            denom = sum(r[key] for r in candidates)
            running = ZERO
            for r in candidates:
                r[letter] = (
                    "A"
                    if running < denom * Decimal("0.8")
                    else "B"
                    if running < denom * Decimal("0.95")
                    else "C"
                )
                running += r[key]
            for r in items:
                r[letter] = r.get(letter, "—" if r[key] is None else "C")

        for r in items:
            if r.get("profit") is None:
                r["profit_abc"] = "—"
                r["abc_profit"] = None
            else:
                r["abc_profit"] = r["profit_abc"]
            r["abc"] = r["revenue_abc"] + r["operating_abc"] + r["profit_abc"]

        items.sort(key=lambda r: -r["revenue"])
        additive = (
            *EXPENSES,
            "sales_qty",
            "returns_qty",
            "revenue",
            "buyer_revenue",
            "commission",
            "net_accrued",
            "cogs",
            "external",
            "tax",
            "tax_main",
            "allocated_cost",
            "cis_qty",
            "sales_cis",
            "revenue_rf",
            "revenue_cis",
            "buyer_rf",
            "buyer_cis",
            "commission_rf",
            "commission_cis",
            "recalculation_in_f",
            "eaeu_net",
            "eaeu_cogs",
            "ad_direct_in_f",
            "ad_transferred",
            "direct_accruals_f",
            "external_ad_rub",
            "self_buyout_qty",
            "self_buyout_revenue_rub",
            "self_buyout_extra_cost_rub",
        )
        total = metric_row(
            {
                key: (
                    None
                    if any(r.get(key) is None for r in items)
                    else sum((r[key] for r in items), ZERO)
                )
                for key in additive
            }
            | {"revenue_excludes_eaeu": calc_version == "v2" and bool(ozon_accounts)}
        )
        total_mp = marketplaces[0] if len(marketplaces) == 1 else "mixed"
        any_row_estimated = any(bool(r.get("is_estimated")) for r in items)
        any_row_profit_none = any(r.get("profit") is None for r in items)
        total_incomplete = any(r.get("completeness_status") == "incomplete" for r in items)
        if any_row_profit_none or total_incomplete:
            for k in (
                "operating",
                "operating_unit",
                "operating_pct",
                "profit",
                "profit_p",
                "profit_unit",
                "profit_per_unit",
                "profit_pct",
                "roi",
            ):
                total[k] = None
        top_reason = next(
            (str(r["data_status_reason"]) for r in items if r.get("data_status_reason")),
            None,
        )
        total_prelim_profit = sum((r.get("preliminary_profit") or ZERO for r in items), ZERO)
        all_completeness_reasons = list(
            dict.fromkeys(
                reason for r in items for reason in (r.get("completeness_reasons") or []) if reason
            )
        )
        if tax_failed and tax_error_reason:
            any_row_estimated = True
            if not top_reason:
                top_reason = tax_error_reason
            if tax_error_reason not in all_completeness_reasons:
                all_completeness_reasons.append(tax_error_reason)
        total.update(
            offer_id="Итого",
            period="Итого",
            abc="—",
            sku="total",
            image_url=None,
            marketplace=total_mp,
            is_estimated=any_row_estimated,
            data_status_reason=top_reason,
            preliminary_profit=total_prelim_profit,
            completeness_status="incomplete" if (total_incomplete or tax_failed) else "complete",
            completeness_reasons=all_completeness_reasons,
            eaeu_qty=total.get("cis_qty", ZERO),
            cogs_c=total.get("cogs"),
            tax_amount=total.get("tax"),
            external_expenses=total.get("external"),
            self_purchases=(total["self_buyout_qty"] if total["self_buyout_qty"] > ZERO else None),
            currency="RUB",
            bonus_accrued_rub=(
                sum(
                    (
                        r["bonus_accrued_rub"]
                        for r in items
                        if r.get("bonus_accrued_rub") is not None
                    ),
                    ZERO,
                )
                if any(
                    r.get("marketplace") == "ym" and r.get("bonus_accrued_rub") is not None
                    for r in items
                )
                else None
            ),
            bonus_netted_rub=(
                sum(
                    (r["bonus_netted_rub"] for r in items if r.get("bonus_netted_rub") is not None),
                    ZERO,
                )
                if any(
                    r.get("marketplace") == "ym" and r.get("bonus_netted_rub") is not None
                    for r in items
                )
                else None
            ),
        )

        def serial(row: dict[str, Any]) -> dict[str, Any]:
            return {
                k: float(v.quantize(Decimal(".000001"))) if isinstance(v, Decimal) else v
                for k, v in row.items()
            }

        total_operations = sum(e.operations for e in engines.values())
        total_raw_net = sum(e.raw_total for e in engines.values())
        total_linked_ads = sum(linked_ads_by_key.values())
        combined_unattributed: dict[str, float] = {}
        for alloc in allocated_by_key.values():
            for k, v in alloc.items():
                combined_unattributed[k] = combined_unattributed.get(k, 0.0) + float(v)

        for mp_key in source_coverage:
            source_coverage[mp_key]["costs"] = (
                "complete" if not missing_by_mp[mp_key] else "partial"
            )
        ym_costs_status = "complete" if not missing_by_mp["ym"] else "partial"

        status_priority = {"rate_limited": 0, "missing": 1, "partial": 2, "complete": 3}
        active_statuses = [mp_finance_status[m] for m in marketplaces if m in mp_finance_status]
        combined_finance_status = (
            min(active_statuses, key=lambda s: status_priority.get(s, 99))
            if active_statuses
            else "complete"
        )
        combined_last_finance_at = next(
            (mp_last_finance_at[m] for m in marketplaces if mp_last_finance_at.get(m)),
            None,
        )
        combined_finance_error_msg = (
            " ".join(
                dict.fromkeys(
                    mp_err for m in marketplaces if (mp_err := mp_finance_error_msg.get(m))
                )
            )
            or None
        )

        overall_status = (
            "error" if errors else "incomplete" if combined_finance_status != "complete" else "ok"
        )
        unattributed_op_breakdown: dict[str, float] = {}
        for aid in ym_accounts:
            for op_label, op_amt in ym_unattributed_ops[aid].items():
                key = op_label if len(ym_accounts) == 1 else f"{aid}: {op_label}"
                unattributed_op_breakdown[key] = unattributed_op_breakdown.get(key, 0.0) + float(
                    op_amt
                )
        for (u_mp, u_aid), ops_dict in unattributed_ops.items():
            for op_label, op_amt in ops_dict.items():
                key = op_label if len(accounts) == 1 else f"{u_mp.upper()} {u_aid}: {op_label}"
                unattributed_op_breakdown[key] = unattributed_op_breakdown.get(key, 0.0) + float(
                    op_amt
                )

        all_engines = list(engines.values())
        ad_pool_original = sum((e.ad_pool_original for e in all_engines), ZERO)
        ad_allocated = sum((e.ad_allocated_to_skus for e in all_engines), ZERO)
        ad_discrepancy = sum((e.ad_discrepancy for e in all_engines), ZERO)
        ad_unallocated = ad_pool_original - ad_allocated
        if ad_mode == "disabled":
            combined_ad_status = "disabled"
        elif any(e.ad_allocation_status == "partial" for e in all_engines):
            combined_ad_status = "partial"
        elif any(e.ad_allocation_status == "unallocated" for e in all_engines):
            combined_ad_status = (
                "partial"
                if any(e.ad_allocation_status == "full" for e in all_engines)
                else "unallocated"
            )
        elif any(e.ad_allocation_status == "full" for e in all_engines):
            combined_ad_status = "full"
        else:
            combined_ad_status = "unallocated"

        engine_warnings = [w for e in engines.values() for w in e.warnings]

        non_sale_breakdown: dict[str, dict[str, dict[str, float]]] = {}
        for mp_k, aid_k in accounts:
            eng_k = engines[(mp_k, aid_k)]
            if mp_k == "ym":
                ym_cats = ym_non_sale_breakdown.get(aid_k, {})
                non_sale_breakdown.setdefault("ym", {})[aid_k] = {
                    "unredeemed": float(ym_cats.get("unredeemed", 0.0)),
                    "cancelled": float(ym_cats.get("cancelled", 0.0)),
                    "open": float(ym_cats.get("open", 0.0)),
                    "ads_no_order": float(ym_cats.get("ads_no_order", 0.0)),
                    "storage_and_other": 0.0,
                }
            elif mp_k == "wb":
                unalloc = eng_k.rows.get("unallocated") or {}
                non_sale_breakdown.setdefault("wb", {})[aid_k] = {
                    "unredeemed": float(
                        unalloc.get("reverse_logistics", ZERO) + unalloc.get("penalties", ZERO)
                    ),
                    "cancelled": 0.0,
                    "open": 0.0,
                    "ads_no_order": float(unalloc.get("marketing", ZERO)),
                    "storage_and_other": float(
                        unalloc.get("storage", ZERO)
                        + unalloc.get("other_services", ZERO)
                        + unalloc.get("other_accruals", ZERO)
                    ),
                }
            elif mp_k == "ozon":
                unalloc = eng_k.rows.get("unallocated") or {}
                non_sale_breakdown.setdefault("ozon", {})[aid_k] = {
                    "unredeemed": float(unalloc.get("reverse_logistics", ZERO)),
                    "cancelled": 0.0,
                    "open": 0.0,
                    "ads_no_order": float(unalloc.get("marketing", ZERO)),
                    "storage_and_other": float(
                        unalloc.get("storage", ZERO)
                        + unalloc.get("other_services", ZERO)
                        + unalloc.get("other_accruals", ZERO)
                    ),
                }

        result = {
            "status": overall_status,
            "calc_version": calc_version,
            "cogs_method": resolved_cogs_method,
            "eaeu_mode": eaeu_mode,
            "recognition_mode": recognition_mode,
            "recognition_mode_applied": recognition_mode_applied,
            "fulfillment_model": fulfillment_model,
            "non_sale_breakdown": non_sale_breakdown,
            "ym_non_sale_breakdown": {
                aid_k: dict(cats) for aid_k, cats in ym_non_sale_breakdown.items()
            },
            "excluded_unattributed_rub": float(excluded_unattributed_rub),
            "tax_mode": "До налога" if not any_tax_enabled else "С налогом",
            "ad_mode": ad_mode,
            "ad_allocation_status": combined_ad_status,
            "ad_pool_original": float(ad_pool_original),
            "ad_allocated": float(ad_allocated),
            "ad_unallocated": float(ad_unallocated),
            "ad_discrepancy": float(ad_discrepancy),
            "ad_reconciliation": {
                f"{mp}:{aid}": e.ad_reconciliation
                for (mp, aid), e in engines.items()
                if e.ad_reconciliation
            },
            "completeness_status": total.get("completeness_status", "complete"),
            "completeness_reasons": total.get("completeness_reasons", []),
            "updated_at": combined_last_finance_at,
            "is_estimated": combined_finance_status != "complete" or any_row_estimated,
            "data_status_reason": top_reason or combined_finance_error_msg,
            "errors": errors,
            "marketplaces": marketplaces,
            "finance_status": combined_finance_status,
            "last_finance_report_at": combined_last_finance_at,
            "finance_error_message": combined_finance_error_msg,
            "unreconciled_delta": float(unreconciled_delta_total),
            "unreconciled_breakdown": unreconciled_breakdown,
            "ozon_balance_reconciliation": ozon_balance_reconciliation,
            "ozon_cpo_reconciliation": {
                aid: e.cpo_reconciliation
                for (mp, aid), e in engines.items()
                if mp == "ozon" and e.cpo_reconciliation
            },
            "ozon_fee_classification": {
                aid: [
                    {
                        "type_id": t,
                        "name": name,
                        "category": cat,
                        "rule": rule,
                        "label_source": label_source,
                        "count": int(vals[0]),
                        "signed_rub": float(vals[1]),
                    }
                    for (t, name, cat, rule, label_source), vals in sorted(
                        e.ozon_fee_classification.items()
                    )
                ]
                for (mp, aid), e in engines.items()
                if mp == "ozon"
            },
            "reconciliation_status": (
                "unavailable" if reconciliation_unavailable_accounts else "available"
            ),
            "reconciliation_message": (
                "Сверка недоступна — нет финансовых данных"
                if reconciliation_unavailable_accounts
                else None
            ),
            "unattributed_breakdown": unattributed_op_breakdown,
            "source_coverage": source_coverage,
            "ym_sources": (
                {
                    "orders": "loaded" if ym_orders_loaded else "missing",
                    "finance": ym_finance_status,
                    "ads": "loaded" if ym_ads_loaded else "missing",
                    "costs": ym_costs_status,
                }
                if ym_accounts
                else None
            ),
            "items": [serial(r) for r in items],
            "total": serial(total),
            "from": date_from.isoformat(),
            "to": date_to.isoformat(),
            "tax_rate_pct": float(rate),
            "tax_enabled": any_tax_enabled,
            "tax_regime": primary_profile.regime if primary_profile is not None else "none",
            "tax_label": combined_tax_label,
            "vat_enabled": any(p.vat_enabled for p in active_tax_profiles),
            "vat_rate_pct": (
                float(primary_profile.vat_rate_pct)
                if primary_profile is not None and primary_profile.vat_enabled
                else 0.0
            ),
            "tax_profiles": tax_profiles_summary,
            "tax_estimate": any_tax_enabled and (tax_estimate or tax_failed),
            "tax_status": (
                "disabled"
                if not any_tax_enabled
                else ("error" if tax_failed else ("estimated" if tax_estimate else "confirmed"))
            ),
            "tax_error_reason": tax_error_reason,
            "missing_costs": missing,
            "operations": total_operations,
            "source_net_accrued": float(total_raw_net),
            "source_finance_accruals": (
                float(sum((e.raw_total for (m, _), e in engines.items() if m == "ozon"), ZERO))
                if ozon_accounts
                else None
            ),
            "cis_buyout_receipts": (
                float(
                    sum((e.buyout_receipts for (m, _), e in engines.items() if m == "ozon"), ZERO)
                )
                if ozon_accounts
                else None
            ),
            "cis_coverage_complete": cis_complete if ozon_accounts else None,
            "cis_unconfirmed_rows": [
                {
                    "account_id": aid,
                    "sku": sku,
                    "amount": float(amt),
                    "quantity": float(cis_unconfirmed_qty.get((aid, sku), ZERO)),
                }
                for (aid, sku), amt in cis_unconfirmed.items()
            ],
            "cis_missing_days": cis_missing_days if ozon_accounts else [],
            "cis_days_loaded": len(covered_cis) if ozon_accounts else 0,
            "cis_overlap_prevented": (
                sum(e.buyout_overlap_count for (m, _), e in engines.items() if m == "ozon")
                if ozon_accounts
                else 0
            ),
            "unattributed_costs": combined_unattributed,
            "ads_sku_linked": float(total_linked_ads),
            "ads_campaign_days_linked": sum(matched_campaigns_by_key.values()),
            "external_period_incomplete": external_unknown,
            "notes": [
                "Расходы без подтверждённого SKU сохранены в строке «Расходы без привязки». "
                "Пропорционального распределения между артикулами нет.",
                *(
                    [
                        "СНГ/ЕАЭС: отдельный отчёт /v1/finance/products/buyout; подтверждённое "
                        "нетто-начисление E добавляется отдельно без раздутия выручки "
                        "и повторного списания комиссии.",
                        "Нет загруженного отчёта СНГ за день — это отсутствие данных, не ноль.",
                    ]
                    if ozon_accounts
                    else []
                ),
                "Самовыкупы и внешняя реклама по SKU учитываются из журнала корректировок; "
                "система налогообложения, ставки и НДС настраиваются по кабинетам "
                "в разделе «Налоги».",
                "ABC: выручка / операционная прибыль / чистая прибыль; границы 80% и 95%.",
                "Реклама: фактический расход по SKU из Performance API. Сопоставление "
                "с начислениями по дню и кампании; остаток и разница сумм сохранены "
                "в строке «Расходы без привязки», повторно не вычитаются.",
                "Внешние расходы с датой учитываются в указанный день в строке без привязки. "
                "Старые месячные расходы учитываются целиком за полный месяц; за фрагмент "
                "месяца распределяются по календарным дням, как в P&L.",
                "Налог за полный закрытый месяц — по реализации; за отдельные дни "
                "используется календарное распределение месячного налога, как в P&L; "
                "открытые месяцы предварительные.",
                *dict.fromkeys([*warnings, *engine_warnings]),
            ],
        }
        self._last_engines = engines
        self._last_sku_adj_events = sku_adj_events
        self._last_excluded_adj_keys = excluded_adj_keys
        return result

    def operations(
        self,
        date_from: date,
        date_to: date,
        *,
        account_id: str | None = None,
        marketplace: str | None = None,
        sku: str | None = None,
        bucket: str = "all",
        eaeu_mode: str = "confirmed",
        ad_mode: str = "strict",
        fulfillment_model: str = "",
        recognition_mode: str = "operations",
        cogs_method: str | None = None,
    ) -> dict[str, Any]:
        """Return drill-down operations for a SKU/bucket across Ozon, WB, and YM."""
        allowed_models = expand_fulfillment_filter(fulfillment_model)
        report = self.build(
            date_from,
            date_to,
            account_id=account_id,
            marketplace=marketplace,
            calc_version="v2",
            eaeu_mode=eaeu_mode,
            ad_mode=ad_mode,
            collect_operations=True,
            fulfillment_model=fulfillment_model,
            recognition_mode=recognition_mode,
            cogs_method=cogs_method,
        )
        engines = getattr(self, "_last_engines", {})
        ops: list[dict[str, Any]] = []
        for (mp, aid), eng in engines.items():
            if eng.operation_log:
                for entry in eng.operation_log:
                    if sku and entry["sku"] != sku:
                        continue
                    if bucket != "all":
                        if bucket == "F" and entry["bucket"] not in ("F", "recalculation"):
                            continue
                        if bucket != "F" and entry["bucket"] != bucket:
                            continue
                    op_sku = str(entry["sku"])
                    op_oid = str(entry.get("order_id") or "")
                    default_basis = (
                        "Без привязки"
                        if op_sku == "unallocated"
                        else ("Заказ и SKU" if op_oid else "Только SKU")
                    )
                    ops.append(
                        {
                            "marketplace": mp,
                            "account_id": aid,
                            "source": entry["source"],
                            "day": entry["day"],
                            "operation_id": entry["operation_id"],
                            "operation_type": entry["operation_type"],
                            "sku": op_sku,
                            "offer_id": entry["offer_id"],
                            "qty_contribution": entry["qty_contribution"],
                            "amount": float(entry["amount"]),
                            "sign": entry["sign"],
                            "bucket": entry["bucket"],
                            "currency": entry["currency"],
                            "order_id": op_oid,
                            "item_id": str(entry.get("item_id") or ""),
                            "event_pk": str(entry.get("event_pk") or entry["operation_id"] or ""),
                            "order_status": str(entry.get("order_status") or ""),
                            "storno_ref": str(entry.get("storno_ref") or ""),
                            "order_created_at": str(entry.get("order_created_at") or ""),
                            "finance_regime": str(entry.get("finance_regime") or ""),
                            "fee_type_id": str(entry.get("fee_type_id") or ""),
                            "fee_label_source": str(entry.get("fee_label_source") or ""),
                            "participates_in_profit": bool(
                                entry.get("participates_in_profit", True)
                            ),
                            "binding_basis": str(entry.get("binding_basis") or default_basis),
                        }
                    )
        # Fallback synthetic drill-down entries for WB/YM rows or tax/external/COGS buckets
        adj_events_map: dict[tuple[str, str, str], list[dict[str, Any]]] = getattr(
            self, "_last_sku_adj_events", {}
        )
        adj_excluded: set[tuple[str, str, str]] = getattr(self, "_last_excluded_adj_keys", set())
        for (adj_mp, adj_aid, adj_sku), ev_list in adj_events_map.items():
            if (adj_mp, adj_aid, adj_sku) in adj_excluded:
                continue
            if sku and adj_sku != sku:
                continue
            for ev in ev_list:
                ev_kind = ev["kind"]
                ev_amt = ev["amount"]
                if ev_kind == "external_ad" and bucket in ("all", "A", "external"):
                    chan = ev.get("channel") or ""
                    op_name = f"Внешняя реклама ({chan})" if chan else "Внешняя реклама"
                    ops.append(
                        {
                            "marketplace": adj_mp,
                            "account_id": adj_aid,
                            "source": "sku_adjustments",
                            "day": ev["day"],
                            "operation_id": f"adj:{ev['adjustment_id']}",
                            "operation_type": op_name,
                            "sku": adj_sku,
                            "offer_id": ev.get("offer_id") or "",
                            "qty_contribution": 0,
                            "amount": -float(ev_amt),
                            "sign": "-" if ev_amt > ZERO else "0",
                            "bucket": "A",
                            "currency": "RUB",
                            "order_id": "",
                            "item_id": "",
                            "event_pk": ev["adjustment_id"],
                            "order_status": "",
                            "storno_ref": "",
                            "participates_in_profit": True,
                            "binding_basis": "Только SKU",
                        }
                    )
                elif ev_kind == "self_buyout" and ev_amt != ZERO and bucket in ("all", "external"):
                    ops.append(
                        {
                            "marketplace": adj_mp,
                            "account_id": adj_aid,
                            "source": "sku_adjustments",
                            "day": ev["day"],
                            "operation_id": f"adj:{ev['adjustment_id']}",
                            "operation_type": "Доп. расходы самовыкупа",
                            "sku": adj_sku,
                            "offer_id": ev.get("offer_id") or "",
                            "qty_contribution": 0,
                            "amount": -float(ev_amt),
                            "sign": "-" if ev_amt > ZERO else "0",
                            "bucket": "external",
                            "currency": "RUB",
                            "order_id": "",
                            "item_id": "",
                            "event_pk": ev["adjustment_id"],
                            "order_status": "",
                            "storno_ref": "",
                            "participates_in_profit": True,
                            "binding_basis": "Только SKU",
                        }
                    )

        dated_cogs_keys = {
            (mp, aid, entry["sku"])
            for (mp, aid), engine in engines.items()
            for entry in engine.operation_log
            if entry["bucket"] == "C"
        }
        for item in report.get("items", []):
            item_sku = str(item.get("sku") or "")
            if sku and item_sku != sku:
                continue
            item_mp = str(item.get("marketplace") or "")
            item_aid = str(item.get("account_id") or "")
            synth_basis = "Без привязки" if item_sku == "unallocated" else "Только SKU"
            has_dated_cogs = (item_mp, item_aid, item_sku) in dated_cogs_keys
            if (
                bucket in ("all", "C")
                and item.get("cogs") not in (None, 0, 0.0)
                and not has_dated_cogs
            ):
                ops.append(
                    {
                        "marketplace": item_mp,
                        "account_id": item_aid,
                        "source": "cost_ledger",
                        "day": date_to.isoformat(),
                        "operation_id": f"cogs:{item_sku}",
                        "operation_type": "Себестоимость за период (без даты товара)",
                        "sku": item_sku,
                        "offer_id": item.get("offer_id") or "",
                        "qty_contribution": 0,
                        "amount": -float(item["cogs"]),
                        "sign": "-" if item["cogs"] > 0 else "+",
                        "bucket": "C",
                        "currency": "RUB",
                        "order_id": "",
                        "item_id": "",
                        "event_pk": f"cogs:{item_sku}",
                        "order_status": "",
                        "storno_ref": "",
                        "participates_in_profit": True,
                        "binding_basis": synth_basis,
                    }
                )
            if bucket in ("all", "tax") and item.get("tax") not in (None, 0, 0.0):
                ops.append(
                    {
                        "marketplace": item_mp,
                        "account_id": item_aid,
                        "source": "tax_engine",
                        "day": date_to.isoformat(),
                        "operation_id": f"tax:{item_sku}",
                        "operation_type": "Налог",
                        "sku": item_sku,
                        "offer_id": item.get("offer_id") or "",
                        "qty_contribution": 0,
                        "amount": -float(item["tax"]),
                        "sign": "-",
                        "bucket": "tax",
                        "currency": "RUB",
                        "order_id": "",
                        "item_id": "",
                        "event_pk": f"tax:{item_sku}",
                        "order_status": "",
                        "storno_ref": "",
                        "participates_in_profit": True,
                        "binding_basis": synth_basis,
                    }
                )
            if bucket in ("all", "external") and item.get("external") not in (None, 0, 0.0):
                ops.append(
                    {
                        "marketplace": item_mp,
                        "account_id": item_aid,
                        "source": "external_expenses",
                        "day": date_to.isoformat(),
                        "operation_id": f"external:{item_sku}",
                        "operation_type": "Внешние расходы",
                        "sku": item_sku,
                        "offer_id": item.get("offer_id") or "",
                        "qty_contribution": 0,
                        "amount": -float(item["external"]),
                        "sign": "-",
                        "bucket": "external",
                        "currency": "RUB",
                        "order_id": "",
                        "item_id": "",
                        "event_pk": f"external:{item_sku}",
                        "order_status": "",
                        "storno_ref": "",
                        "participates_in_profit": True,
                        "binding_basis": synth_basis,
                    }
                )
            if item_mp in ("wb", "ym") and bucket in ("all", "F"):
                eng_for_item = engines.get((item_mp, item_aid))
                if eng_for_item and eng_for_item.operation_log:
                    continue
                added_primary = False
                if item_mp == "wb" and item_sku != "unallocated":
                    with contextlib.suppress(Exception):
                        wb_ops = list(
                            self.ch.query(
                                "SELECT day, payload FROM raw_wb_sales_report FINAL"
                                " WHERE account_id = {aid_q:String}"
                                " AND day BETWEEN {start:Date} AND {stop:Date}"
                                " AND (toString(JSONExtractInt(payload, 'nm_id')) = {sku_q:String}"
                                "   OR toString(JSONExtractInt(payload, 'nmId')) = {sku_q:String})",
                                parameters={
                                    "aid_q": item_aid,
                                    "start": date_from,
                                    "stop": date_to,
                                    "sku_q": item_sku,
                                },
                            ).result_rows
                        )
                        for op_d, raw_p in wb_ops:
                            p_obj = (
                                json.loads(raw_p, parse_float=Decimal)
                                if isinstance(raw_p, str)
                                else raw_p
                            )
                            if not isinstance(p_obj, dict):
                                continue
                            if allowed_models:
                                wb_resolver = getattr(self, "_last_wb_op_resolver", None)
                                if wb_resolver is not None:
                                    op_fm = wb_resolver(item_aid, p_obj)
                                else:
                                    raw_wt = (
                                        p_obj.get("warehouseType")
                                        or p_obj.get("warehouse_type")
                                        or p_obj.get("delivery_method")
                                    )
                                    op_fm = normalize_fulfillment_model(raw_wt, marketplace="wb")
                                if op_fm not in allowed_models:
                                    continue
                            added_primary = True
                            amt_wb = float(p_obj.get("ppvz_for_pay") or p_obj.get("forPay") or 0)
                            qty_wb = int(p_obj.get("quantity") or 0)
                            doc_t = str(
                                p_obj.get("doc_type_name") or p_obj.get("docTypeName") or ""
                            )
                            if "возврат" in doc_t.lower():
                                qty_wb = -abs(qty_wb)
                                amt_wb = -abs(amt_wb)
                            wb_rrd = str(p_obj.get("rrd_id") or "")
                            wb_srid = str(p_obj.get("srid") or "")
                            wb_oid = str(wb_srid or wb_rrd)
                            wb_pk = str(wb_rrd or wb_srid)
                            ops.append(
                                {
                                    "marketplace": "wb",
                                    "account_id": item_aid,
                                    "source": "raw_wb_sales_report",
                                    "day": str(op_d)[:10],
                                    "operation_id": wb_pk or f"wb:{item_sku}",
                                    "operation_type": str(
                                        p_obj.get("supplier_oper_name")
                                        or p_obj.get("sellerOperName")
                                        or doc_t
                                        or "Операция WB"
                                    ),
                                    "sku": item_sku,
                                    "offer_id": item.get("offer_id") or "",
                                    "qty_contribution": qty_wb,
                                    "amount": amt_wb,
                                    "sign": "+" if amt_wb > 0 else ("-" if amt_wb < 0 else "0"),
                                    "bucket": "F",
                                    "currency": "RUB",
                                    "order_id": wb_oid,
                                    "item_id": "",
                                    "event_pk": wb_pk,
                                    "order_status": "",
                                    "storno_ref": "",
                                    "participates_in_profit": True,
                                    "binding_basis": (
                                        "Без привязки"
                                        if item_sku == "unallocated"
                                        else "Заказ и SKU"
                                    ),
                                }
                            )
                elif item_mp == "ym" and item_sku != "unallocated":
                    with contextlib.suppress(Exception):
                        ym_ops = list(
                            self.ch.query(
                                "SELECT event_date, transaction_id, transaction_type, amount,"
                                " order_id"
                                " FROM raw_ym_finance FINAL"
                                " WHERE account_id = {aid_q:String}"
                                " AND event_date BETWEEN {start:Date} AND {stop:Date}"
                                " AND offer_id = {off_q:String}",
                                parameters={
                                    "aid_q": item_aid,
                                    "start": date_from,
                                    "stop": date_to,
                                    "off_q": item.get("offer_id") or item_sku,
                                },
                            ).result_rows
                        )
                        for ym_row in ym_ops:
                            op_d, tx_id, tx_type, tx_amt = ym_row[:4]
                            raw_oid = ym_row[4] if len(ym_row) > 4 else None
                            ym_oid = (
                                str(raw_oid).strip() if raw_oid not in (None, "", 0, "0") else ""
                            )
                            added_primary = True
                            amt_ym = float(tx_amt or 0)
                            ops.append(
                                {
                                    "marketplace": "ym",
                                    "account_id": item_aid,
                                    "source": "raw_ym_finance",
                                    "day": str(op_d)[:10],
                                    "operation_id": str(tx_id),
                                    "operation_type": str(tx_type or "Операция ЯМ"),
                                    "sku": item_sku,
                                    "offer_id": item.get("offer_id") or "",
                                    "qty_contribution": 0,
                                    "amount": amt_ym,
                                    "sign": "+" if amt_ym > 0 else ("-" if amt_ym < 0 else "0"),
                                    "bucket": "F",
                                    "currency": "RUB",
                                    "order_id": ym_oid,
                                    "item_id": "",
                                    "event_pk": str(tx_id),
                                    "order_status": "",
                                    "storno_ref": "",
                                    "participates_in_profit": True,
                                    "binding_basis": "Заказ и SKU" if ym_oid else "Только SKU",
                                }
                            )
                if not added_primary:
                    f_val = float(item.get("direct_accruals_f") or 0.0)
                    if f_val != 0.0:
                        ops.append(
                            {
                                "marketplace": item_mp,
                                "account_id": item_aid,
                                "source": f"{item_mp}_finance",
                                "day": date_to.isoformat(),
                                "operation_id": f"{item_mp}:{item_sku}",
                                "operation_type": "Начисления площадки",
                                "sku": item_sku,
                                "offer_id": item.get("offer_id") or "",
                                "qty_contribution": int(item.get("qty") or 0),
                                "amount": f_val,
                                "sign": "+" if f_val > 0 else "-",
                                "bucket": "F",
                                "currency": "RUB",
                                "order_id": "",
                                "item_id": "",
                                "event_pk": f"{item_mp}:{item_sku}",
                                "order_status": "",
                                "storno_ref": "",
                                "participates_in_profit": True,
                                "binding_basis": synth_basis,
                            }
                        )
        return {
            "from": date_from.isoformat(),
            "to": date_to.isoformat(),
            "recognition_mode": recognition_mode,
            "fulfillment_model": fulfillment_model,
            "updated_at": report.get("updated_at"),
            "completeness_status": report.get("completeness_status", "complete"),
            "sku": sku,
            "bucket": bucket,
            "operations": ops,
        }
