"""Per-article unit economics, independently reconcilable to financial accruals."""

from __future__ import annotations

import calendar
import contextlib
import json
import os
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import structlog
from app.services.daily_pnl_service import DailyPnlService, allocate
from app.services.tenancy import filter_active_accounts
from clickhouse_connect.driver import Client

from common.article_economics import (
    EXPENSES,
    ZERO,
    AccrualEconomics,
    metric_row,
    number,
)
from common.finance import classify_ym_finance
from common.ozon_buyouts import parse_buyouts
from common.pnl_tax import is_tax_applicable

LOGGER = structlog.get_logger(__name__)

_REF_IMG_PATH = Path(__file__).resolve().parents[3] / "common" / "economics_reference_images.json"
REFERENCE_IMAGES: dict[str, str] = (
    json.loads(_REF_IMG_PATH.read_text(encoding="utf-8")) if _REF_IMG_PATH.is_file() else {}
)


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
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "oid": self.org,
            "start": date_from,
            "stop": date_to,
            "mp": marketplace or "",
            "aid": account_id or "",
        }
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
        try:
            for r in self.ch.query(
                "SELECT offer_id, cost_price_rub FROM dim_offer_cost FINAL"
                " WHERE organization_id = {oid:String}",
                parameters=params,
            ).result_rows:
                if r[1] is not None:
                    dim_offer_costs[str(r[0])] = number(r[1])
        except Exception:
            LOGGER.exception("article_economics_dim_offer_costs_failed", organization_id=self.org)
            warnings.append("Не удалось загрузить себестоимость артикулов из ClickHouse.")

        history_offer_costs: dict[str, Decimal] = {}
        try:
            for r in self.ch.query(
                "SELECT offer_id, argMax(cost_price_rub, effective_day)"
                " FROM dim_offer_cost_history FINAL"
                " WHERE organization_id = {oid:String}"
                " AND effective_day >= {start:Date} AND effective_day <= {stop:Date}"
                " GROUP BY offer_id",
                parameters=params,
            ).result_rows:
                if r[1] is not None:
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

        def resolve_cost(mp: str, acc: str, offer: str, sku: str) -> Decimal | None:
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
            (mp, aid): AccrualEconomics() for mp, aid in accounts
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
        unattributed_ops: dict[tuple[str, str], dict[str, Decimal]] = defaultdict(
            lambda: defaultdict(lambda: ZERO)
        )
        mp_finance_status: dict[str, str] = {}
        mp_last_finance_at: dict[str, str | None] = {}
        mp_finance_error_msg: dict[str, str | None] = {}
        source_coverage: dict[str, dict[str, str]] = {}

        def _inspect_task_rate_limit(
            task_prefix: str, rate_limit_msg: str, default_fail_msg: str
        ) -> tuple[str | None, str | None]:
            try:
                run_rows = self.ch.query(
                    "SELECT status, finished_at, meta_json, message FROM sys_task_runs"
                    " WHERE startsWith(task_name, {prefix:String})"
                    " ORDER BY finished_at DESC LIMIT 1",
                    parameters={"prefix": task_prefix},
                ).result_rows
                if run_rows:
                    r_status, _r_finished, _r_meta, r_msg = run_rows[0]
                    if str(r_status) in {"rate_limited", "partial"}:
                        return str(r_status), rate_limit_msg
                    if str(r_status) == "failed":
                        return None, str(r_msg or default_fail_msg)
            except Exception:
                pass
            return None, None

        # Ozon branch
        ozon_accounts = [aid for mp, aid in accounts if mp == "ozon"]
        ozon_finance_days: dict[str, set[date]] = defaultdict(set)
        ozon_finance_rows_by_acc: dict[str, int] = defaultdict(int)
        ozon_sales_loaded = False
        ozon_ads_loaded = False
        if ozon_accounts:
            ozon_params = {**params, "ozon_accounts": ozon_accounts}
            ops_sql = """SELECT account_id, payload FROM raw_ozon_finance_ops FINAL
              WHERE account_id IN {ozon_accounts:Array(String)} AND source='accrual_by_day'
              AND operation_ts >= toDateTime({start:Date}, 'Europe/Moscow')
              AND operation_ts < toDateTime(addDays({stop:Date},1), 'Europe/Moscow')"""
            try:
                stream = self.ch.query_row_block_stream(
                    ops_sql, parameters=ozon_params, settings={"max_block_size": 1024}
                )
                with stream:
                    for block in stream:
                        for acc_id, raw in block:
                            acc_str = str(acc_id)
                            payload = json.loads(raw, parse_float=Decimal)
                            engines[("ozon", acc_str)].add(payload)
                            ozon_finance_rows_by_acc[acc_str] += 1
                            op_date_raw = str(payload.get("date") or "")[:10]
                            if len(op_date_raw) == 10:
                                with contextlib.suppress(ValueError):
                                    ozon_finance_days[acc_str].add(date.fromisoformat(op_date_raw))
                            posting = payload.get("posting") or {}
                            has_sku = any(
                                str(p.get("sku") or "").strip()
                                for p in (posting.get("products") or [])
                            )
                            non_item = payload.get("non_item_fee")
                            if non_item:
                                amt = -number(non_item.get("accrued"))
                                if amt != ZERO:
                                    op_name = str(
                                        non_item.get("type_name")
                                        or non_item.get("title")
                                        or payload.get("operation_type_name")
                                        or payload.get("operation_type")
                                        or "Услуга Ozon"
                                    )
                                    lbl = f"{op_name} ({op_date_raw})" if op_date_raw else op_name
                                    unattributed_ops[("ozon", acc_str)][lbl] += amt
                            for fee in (payload.get("container_fees") or {}).get("fees") or []:
                                amt = -number(fee.get("accrued"))
                                if amt != ZERO:
                                    op_name = str(
                                        fee.get("type_name")
                                        or fee.get("title")
                                        or payload.get("operation_type_name")
                                        or "Услуга Ozon"
                                    )
                                    lbl = f"{op_name} ({op_date_raw})" if op_date_raw else op_name
                                    unattributed_ops[("ozon", acc_str)][lbl] += amt
                            if (
                                not has_sku
                                and not non_item
                                and not ((payload.get("container_fees") or {}).get("fees") or [])
                                and not ((payload.get("item_fees") or {}).get("fees") or [])
                            ):
                                amt = -number(payload.get("total_amount"))
                                if amt != ZERO:
                                    op_name = str(
                                        payload.get("operation_type_name")
                                        or payload.get("operation_type")
                                        or "Прочее начисление Ozon"
                                    )
                                    lbl = f"{op_name} ({op_date_raw})" if op_date_raw else op_name
                                    unattributed_ops[("ozon", acc_str)][lbl] += amt
            except Exception:
                LOGGER.exception(
                    "article_economics_ozon_ops_failed",
                    organization_id=self.org,
                    accounts=ozon_accounts,
                )
                warnings.append("Не удалось загрузить финансовые операции Ozon из ClickHouse.")

            # CIS Buyouts
            snapshots: list[tuple[Any, ...]] = []
            cis_sql = (
                "SELECT account_id, day, sku, offer_id, product_name AS title,"
                " seller_price AS price, quantity, amount, payload "
                "FROM raw_ozon_cis_buyouts FINAL"
                " WHERE account_id IN {ozon_accounts:Array(String)}"
                " AND day >= {start:Date} AND day <= {stop:Date}"
            )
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
                if len(row) >= 9:
                    (
                        account,
                        day,
                        sku_col,
                        offer_col,
                        title_col,
                        price_col,
                        qty_col,
                        amt_col,
                        raw,
                    ) = row[:9]
                    acc_str = str(account)
                    day_val = (
                        date.fromisoformat(str(day)[:10]) if not isinstance(day, date) else day
                    )
                    covered_cis.add((acc_str, day_val))
                    if (sku_col or offer_col or qty_col or amt_col) and (
                        not (raw and isinstance(raw, str) and raw.strip().startswith("{"))
                        or '"products"' not in str(raw)
                    ):
                        qty = number(qty_col or 1)
                        price = number(price_col or 0)
                        amt = number(amt_col or 0)
                        p_line = {
                            "products": [
                                {
                                    "sku": str(sku_col).strip(),
                                    "posting_number": str(offer_col or sku_col).strip(),
                                    "offer_id": str(offer_col or "").strip(),
                                    "name": str(title_col or ""),
                                    "quantity": qty,
                                    "seller_price_per_instance": price,
                                    "amount": amt,
                                }
                            ]
                        }
                        engines[("ozon", acc_str)].add_buyouts(day_val, p_line)
                        sku_cards_fallback.setdefault(
                            ("ozon", str(sku_col).strip()),
                            {"offer_id": str(offer_col or ""), "title": str(title_col or "")},
                        )
                        continue
                else:
                    account, day, raw = row[0], row[1], row[2]
                    acc_str = str(account)
                    day_val = (
                        date.fromisoformat(str(day)[:10]) if not isinstance(day, date) else day
                    )
                    covered_cis.add((acc_str, day_val))

                payload = (
                    json.loads(raw, parse_float=Decimal) if isinstance(raw, str) else (raw or {})
                )
                if isinstance(payload, dict):
                    engines[("ozon", acc_str)].add_buyouts(day_val, payload)
                    for record in parse_buyouts(payload):
                        sku_str = str(record["sku"])
                        sku_cards_fallback.setdefault(
                            ("ozon", sku_str),
                            {"offer_id": record["offer_id"], "title": record["title"]},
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
            cis_complete = not cis_missing_days

            sku_ads_by_acc: dict[str, list[tuple[Any, ...]]] = defaultdict(list)
            ad_sql = (
                "SELECT account_id, day, campaign_id, toString(sku) AS sku, cost"
                " FROM raw_ozon_sku_ad_reports FINAL"
                " WHERE account_id IN {ozon_accounts:Array(String)}"
                " AND day >= {start:Date} AND day <= {stop:Date}"
            )
            try:
                for row in self.ch.query(ad_sql, parameters=ozon_params).result_rows:
                    ozon_ads_loaded = True
                    sku_ads_by_acc[str(row[0])].append(row[1:])
            except Exception:
                LOGGER.exception(
                    "article_economics_ozon_ads_failed",
                    organization_id=self.org,
                    accounts=ozon_accounts,
                )
                warnings.append("Не удалось загрузить рекламные отчёты Ozon из ClickHouse.")

            for aid in ozon_accounts:
                eng = engines[("ozon", aid)]
                allocated_by_key[("ozon", aid)] = eng.allocate()
                linked_ads, matched_campaigns = eng.bind_ad_costs(sku_ads_by_acc.get(aid, []))
                if linked_ads:
                    allocated_by_key[("ozon", aid)]["marketing"] = (
                        allocated_by_key[("ozon", aid)].get("marketing", ZERO) - linked_ads
                    )
                linked_ads_by_key[("ozon", aid)] = linked_ads
                matched_campaigns_by_key[("ozon", aid)] = matched_campaigns

            # Check Ozon sales presence (for missing finance diagnostics)
            try:
                ozon_sales_cnt = self.ch.query(
                    "SELECT count() FROM stg_sales FINAL"
                    " WHERE marketplace = 'ozon' AND account_id IN {ozon_accounts:Array(String)}"
                    " AND day BETWEEN {start:Date} AND {stop:Date}",
                    parameters=ozon_params,
                ).result_rows
                if ozon_sales_cnt and int(ozon_sales_cnt[0][0] or 0) > 0:
                    ozon_sales_loaded = True
            except Exception:
                pass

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
                    " GROUP BY account_id"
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
                if raw_fin_rows == 0 and (fin_days == 0 or target_net == ZERO):
                    if eng.raw_total != ZERO or ozon_sales_loaded:
                        if ozon_finance_status == "complete":
                            ozon_finance_status = "missing"
                        if not ozon_finance_error_msg:
                            ozon_finance_error_msg = (
                                "Финансовые транзакции Ozon за выбранный период не загружены."
                            )
                    continue
                if (
                    len(ozon_finance_days.get(aid_val, set())) < total_req_days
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
                if fin_days > 0 or target_net != ZERO:
                    delta = target_net - eng.raw_total
                    if abs(delta) > Decimal("0.01"):
                        unreconciled_delta_total += delta
                        unreconciled_breakdown[f"ozon:{aid_val}"] = float(delta)

            mp_finance_status["ozon"] = ozon_finance_status
            mp_last_finance_at["ozon"] = ozon_last_finance_at
            mp_finance_error_msg["ozon"] = ozon_finance_error_msg
            source_coverage["ozon"] = {
                "orders": "loaded"
                if (ozon_sales_loaded or any(ozon_finance_rows_by_acc.values()))
                else "missing",
                "finance": ozon_finance_status,
                "cis": "loaded" if cis_complete else "partial",
                "ads": "loaded" if ozon_ads_loaded else "missing",
            }

        # WB branch
        wb_accounts = [aid for mp, aid in accounts if mp == "wb"]
        if wb_accounts:
            wb_params = {**params, "wb_accounts": wb_accounts}
            wb_report_days: dict[str, set[date]] = defaultdict(set)
            wb_fallback_net_by_acc: dict[str, Decimal] = defaultdict(lambda: ZERO)
            wb_sales_loaded = False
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
                        eng_wb = engines[("wb", aid_val)]
                        raw_before = eng_wb.raw_total
                        eng_wb.add_wb_realization_row(p)
                        nm_id_raw = str(p.get("nm_id") or p.get("nmId") or "").strip()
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

            # Check missing days for fallback from stg_sales + mrt_price_current
            all_days = [
                date_from + timedelta(days=i) for i in range((date_to - date_from).days + 1)
            ]
            missing_wb_days = sorted(
                {d for aid in wb_accounts for d in all_days if d not in wb_report_days[aid]}
            )
            if missing_wb_days:
                wb_sales_sql = """SELECT
                  s.day AS day,
                  s.account_id AS account_id,
                  s.product_id AS product_id,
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
                GROUP BY s.day, s.account_id, s.product_id"""
                try:
                    for r in self.ch.query(
                        wb_sales_sql,
                        parameters={**wb_params, "missing_days": missing_wb_days},
                    ).named_results():
                        wb_sales_loaded = True
                        aid_val = str(r["account_id"])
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
                        if sales_q > ZERO or sales_rev != ZERO:
                            eng_wb.add_standardized_sale(
                                sku=str(r["product_id"]),
                                qty=sales_q,
                                revenue=sales_rev,
                                buyer_revenue=buyer_sales_rev,
                                commission=sales_rev * comm_p / Decimal(100),
                                acquiring=acq_unit * sales_q,
                                logistics=log_unit * sales_q,
                            )
                        if returns_q > ZERO or returns_rev != ZERO:
                            eng_wb.add_standardized_sale(
                                sku=str(r["product_id"]),
                                qty=-returns_q,
                                revenue=-returns_rev,
                                buyer_revenue=-buyer_returns_rev
                                if buyer_returns_rev is not None
                                else None,
                                commission=-(returns_rev * comm_p / Decimal(100)),
                                acquiring=ZERO,
                                logistics=ZERO,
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
                "GROUP BY account_id"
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
                if covered_days_count == 0 and (fin_days == 0 or target_net == ZERO):
                    if eng.raw_total != ZERO or wb_sales_loaded:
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
                if covered_days_count < total_req_days and (
                    wb_fallback_net_by_acc[aid_val] != ZERO or fin_days < total_req_days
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
            try:
                wb_total_ads_sql = (
                    "SELECT account_id, sum(cost) AS total_cost FROM mrt_ads_daily FINAL "
                    "WHERE marketplace = 'wb' AND account_id IN {wb_accounts:Array(String)} "
                    "AND day BETWEEN {start:Date} AND {stop:Date} "
                    "GROUP BY account_id"
                )
                for r in self.ch.query(wb_total_ads_sql, parameters=wb_params).named_results():
                    if r.get("total_cost") is None:
                        continue
                    wb_ads_loaded = True
                    aid_val = str(r.get("account_id") or wb_accounts[0])
                    tot_ads = number(r["total_cost"])
                    linked = wb_ads_linked_by_acc[aid_val]
                    already_recorded = wb_fin_marketing_by_acc.get(aid_val, ZERO)
                    if aid_val in reconciled_wb:
                        if linked:
                            engines[("wb", aid_val)].rows["unallocated"]["marketing"] = max(
                                ZERO,
                                engines[("wb", aid_val)].rows["unallocated"]["marketing"] - linked,
                            )
                        uncovered_ads = max(ZERO, tot_ads - max(already_recorded, linked))
                        if uncovered_ads:
                            engines[("wb", aid_val)].rows["unallocated"]["marketing"] += (
                                uncovered_ads
                            )
                            engines[("wb", aid_val)].raw_total -= uncovered_ads
                    else:
                        unalloc_ads = max(ZERO, tot_ads - linked)
                        if unalloc_ads:
                            engines[("wb", aid_val)].rows["unallocated"]["marketing"] += unalloc_ads
                            engines[("wb", aid_val)].raw_total -= unalloc_ads
            except Exception:
                LOGGER.exception(
                    "article_economics_wb_ads_failed",
                    organization_id=self.org,
                    accounts=wb_accounts,
                )
                warnings.append("Не удалось загрузить расходы на рекламу WB из ClickHouse.")

            for aid in wb_accounts:
                allocated_by_key[("wb", aid)] = engines[("wb", aid)].allocate()

            for aid in wb_accounts:
                linked_ads_by_key[("wb", aid)] = wb_ads_linked_by_acc[aid]
            wb_orders_loaded = wb_sales_loaded or any(wb_report_days.values())
            source_coverage["wb"] = {
                "orders": "loaded" if wb_orders_loaded else "missing",
                "finance": wb_finance_status,
                "ads": "loaded" if wb_ads_loaded else "missing",
            }

        # YM branch
        ym_accounts = [aid for mp, aid in accounts if mp == "ym"]
        ym_finance_status = "complete"
        ym_last_finance_at: str | None = None
        ym_finance_error_msg: str | None = None
        ym_ads_loaded = False
        ym_orders_loaded = False
        ym_unattributed_ops: dict[str, dict[str, Decimal]] = defaultdict(
            lambda: defaultdict(lambda: ZERO)
        )

        if ym_accounts:
            ym_params = {**params, "ym_accounts": ym_accounts}

            # Build offer_id -> product_id lookup for YM finance attribution
            ym_offer_to_sku: dict[tuple[str, str], str] = {}
            for (c_mp, c_aid, c_pid), card in cards.items():
                if c_mp == "ym" and card.get("offer_id"):
                    ym_offer_to_sku[(c_aid, str(card["offer_id"]).strip())] = str(c_pid)
            try:
                map_rows = self.ch.query(
                    "SELECT account_id, offer_id, market_sku FROM raw_ym_offer_mappings FINAL"
                    " WHERE account_id IN {ym_accounts:Array(String)}",
                    parameters=ym_params,
                ).result_rows
                for m_aid, m_offer, m_sku in map_rows:
                    if m_offer and m_sku and int(m_sku or 0) > 0:
                        ym_offer_to_sku.setdefault((str(m_aid), str(m_offer).strip()), str(m_sku))
            except Exception:
                LOGGER.debug(
                    "article_economics_ym_offer_mappings_unavailable", accounts=ym_accounts
                )

            # Build order_id -> [(sku, seller_rev)] lookup for order-level YM finance attribution
            ym_order_items: dict[tuple[str, str], list[tuple[str, Decimal]]] = defaultdict(list)
            try:
                oi_rows = self.ch.query(
                    "SELECT account_id, order_id, product_id,"
                    " sum(price_gross * qty) AS rev"
                    " FROM stg_sales FINAL"
                    " WHERE marketplace = 'ym' AND account_id IN {ym_accounts:Array(String)}"
                    " AND is_return = 0 AND order_id IS NOT NULL"
                    " GROUP BY account_id, order_id, product_id",
                    parameters=ym_params,
                ).result_rows
                for oi_aid, oi_oid, oi_pid, oi_rev in oi_rows:
                    ym_order_items[(str(oi_aid), str(oi_oid))].append(
                        (str(oi_pid), Decimal(str(oi_rev or 0)))
                    )
            except Exception:
                LOGGER.debug("article_economics_ym_order_items_unavailable", accounts=ym_accounts)

            # Load raw_ym_finance operations directly for covered days
            ym_finance_days: dict[str, set[date]] = defaultdict(set)
            ym_finance_fee_days: dict[str, set[date]] = defaultdict(set)
            ym_finance_fee_skus: dict[tuple[str, date], set[str]] = defaultdict(set)
            ym_fin_sku_marketing: dict[str, Decimal] = defaultdict(lambda: ZERO)
            ym_fin_unalloc_marketing: dict[str, Decimal] = defaultdict(lambda: ZERO)
            ym_finance_rows_by_acc: dict[str, int] = defaultdict(int)
            ym_fin_ops_sql = (
                "SELECT account_id, transaction_id, event_date, order_id, offer_id,"
                " transaction_type, service_type, amount, payout"
                " FROM raw_ym_finance FINAL"
                " WHERE account_id IN {ym_accounts:Array(String)}"
                " AND event_date BETWEEN {start:Date} AND {stop:Date}"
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
                    ym_finance_days[aid_val].add(ev_d)
                    ym_finance_rows_by_acc[aid_val] += 1
                    tx_type = str(r.get("transaction_type") or "")
                    svc_type = str(r.get("service_type") or "")
                    cat = classify_ym_finance(tx_type, svc_type)
                    if cat == "payouts":
                        continue
                    amt = Decimal(str(r.get("amount") or 0))
                    engines[("ym", aid_val)].operations += 1
                    if cat in {"sales", "returns"}:
                        # Sales/returns revenue & qty come from stg_sales
                        continue
                    exp_field = ym_fin_cat_map.get(cat)
                    if exp_field is None:
                        lower_txt = f"{svc_type} {tx_type}".lower()
                        if any(
                            tok in lower_txt
                            for tok in ("boost", "буст", "продвиж", "маркетинг", "отзыв", "реклам")
                        ):
                            exp_field = "marketing"
                        elif "компенс" in lower_txt or "compensation" in lower_txt:
                            exp_field = "compensation"
                        else:
                            exp_field = "other_accruals"
                    offer_str = str(r.get("offer_id") or "").strip()
                    signed_expense = -amt
                    is_fee_cat = cat in {"commission", "acquiring", "logistics"}
                    if is_fee_cat:
                        ym_finance_fee_days[aid_val].add(ev_d)
                    if offer_str:
                        sku_key = ym_offer_to_sku.get((aid_val, offer_str), offer_str)
                        engines[("ym", aid_val)].rows[sku_key][exp_field] += signed_expense
                        engines[("ym", aid_val)].raw_total += amt
                        if is_fee_cat:
                            ym_finance_fee_skus[(aid_val, ev_d)].add(sku_key)
                        if exp_field == "marketing":
                            ym_fin_sku_marketing[aid_val] += signed_expense
                    elif r.get("order_id") is not None and (
                        order_skus := ym_order_items.get((aid_val, str(r["order_id"])))
                    ):
                        if len(order_skus) == 1:
                            sku_key = order_skus[0][0]
                            engines[("ym", aid_val)].rows[sku_key][exp_field] += signed_expense
                            if is_fee_cat:
                                ym_finance_fee_skus[(aid_val, ev_d)].add(sku_key)
                        else:
                            weights = [w for _, w in order_skus]
                            for (sku_k, _), part in zip(
                                order_skus, allocate(signed_expense, weights), strict=True
                            ):
                                engines[("ym", aid_val)].rows[sku_k][exp_field] += part
                                if is_fee_cat:
                                    ym_finance_fee_skus[(aid_val, ev_d)].add(sku_k)
                        engines[("ym", aid_val)].raw_total += amt
                        if exp_field == "marketing":
                            ym_fin_sku_marketing[aid_val] += signed_expense
                    else:
                        engines[("ym", aid_val)].rows["unallocated"][exp_field] += signed_expense
                        engines[("ym", aid_val)].raw_total += amt
                        if exp_field == "marketing":
                            ym_fin_unalloc_marketing[aid_val] += signed_expense
                        op_label = f"{svc_type or tx_type or 'Прочее'} ({ev_d.isoformat()})"
                        ym_unattributed_ops[aid_val][op_label] += signed_expense
            except Exception:
                LOGGER.exception(
                    "article_economics_ym_finance_ops_failed",
                    organization_id=self.org,
                    accounts=ym_accounts,
                )
                msg = "Не удалось загрузить финансовые операции Яндекс Маркета (raw_ym_finance)."
                warnings.append(msg)
                errors.append(msg)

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
                coalesce(
                  s.fee,
                  nullIf(
                    arraySum(
                      c -> if(
                        JSONExtractString(c, 'type') = 'FEE',
                        if(
                          JSONExtract(c, 'actual', 'Nullable(Float64)') > 0,
                          JSONExtractFloat(c, 'actual'),
                          JSONExtractFloat(c, 'predicted')
                        ),
                        0
                      ),
                      comm_arr
                    ) * rev_share,
                    0
                  )
                ) AS eff_fee,
                coalesce(
                  s.acquiring,
                  nullIf(
                    arraySum(
                      c -> if(
                        JSONExtractString(c, 'type') IN ('AGENCY', 'PAYMENT_TRANSFER'),
                        if(
                          JSONExtract(c, 'actual', 'Nullable(Float64)') > 0,
                          JSONExtractFloat(c, 'actual'),
                          JSONExtractFloat(c, 'predicted')
                        ),
                        0
                      ),
                      comm_arr
                    ) * rev_share,
                    0
                  )
                ) AS eff_acquiring,
                coalesce(
                  s.logistics,
                  nullIf(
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
                          JSONExtract(c, 'actual', 'Nullable(Float64)') > 0,
                          JSONExtractFloat(c, 'actual'),
                          JSONExtractFloat(c, 'predicted')
                        ),
                        0
                      ),
                      comm_arr
                    ) * rev_share,
                    0
                  )
                ) AS eff_logistics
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
              s.product_id AS product_id,
              sumIf(s.qty, s.is_return = 0) AS sales_qty,
              sumIf(s.price_gross * s.qty, s.is_return = 0) AS sales_rub,
              sumIf(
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
                ) * s.qty,
                s.is_return = 0 AND coalesce(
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
                ) IS NOT NULL
              ) AS buyer_sales_rub,
              countIf(s.is_return = 0 AND coalesce(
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
              ) IS NULL) AS missing_buyer_sales,
              sumIf(abs(s.qty), s.is_return = 1) AS returns_qty,
              sumIf(s.price_gross * abs(s.qty), s.is_return = 1) AS returns_rub,
              sumIf(
                coalesce(
                  nullIf(s.buyer_price, 0),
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
                ) * abs(s.qty),
                s.is_return = 1 AND coalesce(
                  nullIf(s.buyer_price, 0),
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
                ) IS NOT NULL
              ) AS buyer_returns_rub,
              countIf(s.is_return = 1 AND coalesce(
                nullIf(s.buyer_price, 0),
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
              ) IS NULL) AS missing_buyer_returns,
              sumIf(
                if(
                  os.fee IS NOT NULL AND os.fee > 0,
                  os.fee * (s.qty / if(os.os_qty > 0, os.os_qty, s.qty)),
                  s.price_gross * s.qty * coalesce(p.commission_pct, 0) / 100.0
                ),
                s.is_return = 0
              ) AS est_commission,
              sumIf(
                if(
                  os.acquiring IS NOT NULL AND os.acquiring > 0,
                  os.acquiring * (s.qty / if(os.os_qty > 0, os.os_qty, s.qty)),
                  coalesce(p.acquiring_rub, 0) * s.qty
                ),
                s.is_return = 0
              ) AS est_acquiring,
              sumIf(
                if(
                  os.logistics IS NOT NULL AND os.logistics > 0,
                  os.logistics * (s.qty / if(os.os_qty > 0, os.os_qty, s.qty)),
                  coalesce(p.logistics_rub, 0) * s.qty
                ),
                s.is_return = 0
              ) AS est_logistics,
              any(p.commission_pct) AS commission_pct,
              any(p.acquiring_rub) AS acquiring_rub,
              any(p.logistics_rub) AS logistics_rub
            FROM stg_sales AS s FINAL
            LEFT JOIN (
              SELECT
                account_id,
                order_id,
                offer_id,
                any(os_qty) AS os_qty,
                any(eff_buyer_price) AS buyer_price,
                any(eff_fee) AS fee,
                any(eff_acquiring) AS acquiring,
                any(eff_logistics) AS logistics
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
              AND s.day BETWEEN {start:Date} AND {stop:Date}
            GROUP BY s.day, s.account_id, s.product_id"""
            try:
                for r in self.ch.query(ym_sales_sql, parameters=ym_params).named_results():
                    ym_orders_loaded = True
                    aid_val = str(r["account_id"])
                    day_val = r["day"]
                    if isinstance(day_val, str):
                        day_val = date.fromisoformat(day_val[:10])
                    has_real_fin = (
                        str(r["product_id"]) in ym_finance_fee_skus.get((aid_val, day_val), set())
                        or day_val in ym_finance_fee_days[aid_val]
                    )
                    comm_p = (
                        Decimal(str(r.get("commission_pct") or 0)) if not has_real_fin else ZERO
                    )
                    acq_unit = (
                        Decimal(str(r.get("acquiring_rub") or 0)) if not has_real_fin else ZERO
                    )
                    log_unit = (
                        Decimal(str(r.get("logistics_rub") or 0)) if not has_real_fin else ZERO
                    )
                    if "sales_qty" in r or "returns_qty" in r:
                        sales_q = Decimal(str(r.get("sales_qty") or 0))
                        sales_rev = Decimal(str(r.get("sales_rub") or 0))
                        ym_buyer_sales: Decimal | None = (
                            Decimal(str(r.get("buyer_sales_rub") or 0))
                            if int(r.get("missing_buyer_sales") or 0) == 0
                            else None
                        )
                        returns_q = Decimal(str(r.get("returns_qty") or 0))
                        returns_rev = Decimal(str(r.get("returns_rub") or 0))
                        ym_buyer_returns: Decimal | None = (
                            Decimal(str(r.get("buyer_returns_rub") or 0))
                            if int(r.get("missing_buyer_returns") or 0) == 0
                            else None
                        )
                    else:
                        raw_q = Decimal(str(r.get("qty") or 0))
                        raw_rev = Decimal(str(r.get("sales_rub") or 0))
                        sales_q = raw_q if raw_q >= ZERO else ZERO
                        sales_rev = raw_rev if raw_q >= ZERO else ZERO
                        ym_buyer_sales = None
                        returns_q = abs(raw_q) if raw_q < ZERO else ZERO
                        returns_rev = abs(raw_rev) if raw_q < ZERO else ZERO
                        ym_buyer_returns = None
                    sale_comm = ZERO if has_real_fin else Decimal(str(r.get("est_commission") or 0))
                    sale_acq = ZERO if has_real_fin else Decimal(str(r.get("est_acquiring") or 0))
                    sale_log = ZERO if has_real_fin else Decimal(str(r.get("est_logistics") or 0))
                    if sales_q > ZERO or sales_rev != ZERO:
                        engines[("ym", aid_val)].add_standardized_sale(
                            sku=str(r["product_id"]),
                            qty=sales_q,
                            revenue=sales_rev,
                            buyer_revenue=ym_buyer_sales,
                            commission=sale_comm,
                            acquiring=sale_acq,
                            logistics=sale_log,
                        )
                    if returns_q > ZERO or returns_rev != ZERO:
                        engines[("ym", aid_val)].add_standardized_sale(
                            sku=str(r["product_id"]),
                            qty=-returns_q,
                            revenue=-returns_rev,
                            buyer_revenue=-ym_buyer_returns
                            if ym_buyer_returns is not None
                            else None,
                            commission=-(returns_rev * comm_p / Decimal(100)),
                            acquiring=ZERO,
                            logistics=ZERO,
                        )
            except Exception:
                LOGGER.exception(
                    "article_economics_ym_sales_failed",
                    organization_id=self.org,
                    accounts=ym_accounts,
                )
                msg = "Не удалось загрузить продажи Яндекс Маркета из ClickHouse."
                warnings.append(msg)
                errors.append(msg)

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
            try:
                run_rows = self.ch.query(
                    "SELECT status, finished_at, meta_json, message FROM sys_task_runs"
                    " WHERE startsWith(task_name, 'tasks.ym_collect.ym_finance')"
                    " ORDER BY finished_at DESC LIMIT 1"
                ).result_rows
                if run_rows:
                    r_status, _r_finished, _r_meta, r_msg = run_rows[0]
                    if str(r_status) in {"rate_limited", "partial"}:
                        ym_finance_status = str(r_status)
                        ym_finance_error_msg = (
                            "Финансовый отчёт Яндекс Маркета (united-netting) ожидает лимита API "
                            "(HTTP 420); данные за период неполные."
                        )
                    elif str(r_status) == "failed":
                        ym_finance_error_msg = str(
                            r_msg or "Ошибка загрузки финансового отчёта ЯМ."
                        )
            except Exception:
                pass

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
                if raw_fin_rows == 0 and (fin_days == 0 or target_net == ZERO):
                    if eng.raw_total != ZERO or ym_orders_loaded:
                        if ym_finance_status == "complete":
                            ym_finance_status = "missing"
                        if not ym_finance_error_msg:
                            ym_finance_error_msg = (
                                "Финансовый отчёт Яндекс Маркета (united-netting) за выбранный "
                                "период не загружен. Показаны расчётные данные по заказам "
                                "и тарифам."
                            )
                    continue

                if (
                    len(ym_finance_days.get(aid_val, set())) < total_req_days
                    and fin_days < total_req_days
                    and ym_finance_status == "complete"
                ):
                    ym_finance_status = "partial"

                # Rule 2: Track unreconciled delta separately instead of dumping into other_accruals
                delta = target_net - eng.raw_total
                if abs(delta) > Decimal("0.01"):
                    unreconciled_delta_total += delta
                    unreconciled_breakdown[f"ym:{aid_val}"] = float(delta)
                reconciled_ym.add(aid_val)

            # YM Ads linking (per-SKU from raw_ym_ads; avoid double-counting with finance)
            ym_ads_linked_by_acc: dict[str, Decimal] = defaultdict(lambda: ZERO)
            try:
                ym_perf_sql = (
                    "SELECT a.account_id AS account_id, "
                    "toString(if(m.market_sku > 0, m.market_sku, a.product_id)) AS sku, "
                    "sum(if(a.cost_cash_rub > 0 OR a.cost_bonuses > 0, a.cost_cash_rub, a.cost)) "
                    "AS cost "
                    "FROM raw_ym_ads AS a FINAL "
                    "LEFT JOIN (SELECT account_id, offer_id, market_sku "
                    "FROM raw_ym_offer_mappings FINAL WHERE market_sku > 0) AS m "
                    "ON m.account_id = a.account_id AND m.offer_id = a.offer_id "
                    "WHERE a.account_id IN {ym_accounts:Array(String)} "
                    "AND a.day BETWEEN {start:Date} AND {stop:Date} "
                    "GROUP BY a.account_id, sku"
                )
                for r in self.ch.query(ym_perf_sql, parameters=ym_params).named_results():
                    ym_ads_loaded = True
                    aid_val = str(r.get("account_id") or ym_accounts[0])
                    amt = number(r["cost"])
                    if amt and ym_fin_sku_marketing[aid_val] == ZERO:
                        engines[("ym", aid_val)].rows[str(r["sku"])]["marketing"] += amt
                        engines[("ym", aid_val)].raw_total -= amt
                        ym_ads_linked_by_acc[aid_val] += amt

                for aid_val in ym_accounts:
                    linked = ym_ads_linked_by_acc[aid_val]
                    if aid_val in reconciled_ym and linked:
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
                for r in self.ch.query(ym_total_ads_sql, parameters=ym_params).named_results():
                    if r.get("total_cost") is None:
                        continue
                    ym_ads_loaded = True
                    aid_val = str(r.get("account_id") or ym_accounts[0])
                    tot_ads = number(r["total_cost"])
                    fin_sku_mkt = ym_fin_sku_marketing[aid_val]
                    fin_unalloc_mkt = ym_fin_unalloc_marketing[aid_val]
                    linked = ym_ads_linked_by_acc[aid_val]
                    if aid_val in reconciled_ym:
                        covered = fin_sku_mkt + max(fin_unalloc_mkt, linked)
                        excess = max(ZERO, tot_ads - covered)
                        if excess:
                            engines[("ym", aid_val)].rows["unallocated"]["marketing"] += excess
                            engines[("ym", aid_val)].raw_total -= excess
                    else:
                        covered = fin_sku_mkt + max(fin_unalloc_mkt, linked)
                        unalloc_ads = max(ZERO, tot_ads - covered)
                        if unalloc_ads:
                            engines[("ym", aid_val)].rows["unallocated"]["marketing"] += unalloc_ads
                            engines[("ym", aid_val)].raw_total -= unalloc_ads
            except Exception:
                LOGGER.exception(
                    "article_economics_ym_ads_failed",
                    organization_id=self.org,
                    accounts=ym_accounts,
                )
                warnings.append("Не удалось загрузить расходы на рекламу ЯМ из ClickHouse.")

            for aid in ym_accounts:
                allocated_by_key[("ym", aid)] = engines[("ym", aid)].allocate()

            for aid in ym_accounts:
                linked_ads_by_key[("ym", aid)] = ym_ads_linked_by_acc[aid]
            mp_finance_status["ym"] = ym_finance_status
            mp_last_finance_at["ym"] = ym_last_finance_at
            mp_finance_error_msg["ym"] = ym_finance_error_msg
            source_coverage["ym"] = {
                "orders": "loaded" if ym_orders_loaded else "missing",
                "finance": ym_finance_status,
                "ads": "loaded" if ym_ads_loaded else "missing",
            }

        # 6. Taxes: scoped per marketplace/account
        rate = number(os.getenv("PNL_TAX_RATE_PCT", "8"))
        taxes: dict[tuple[str, str, str], Decimal] = {}
        tax_estimate = False
        any_tax_enabled = False

        for mp, aid in accounts:
            if is_tax_applicable(self.org, mp, aid):
                any_tax_enabled = True
                try:
                    daily_res = DailyPnlService(self.ch, self.org).build(
                        date_from, date_to, mp, aid
                    )
                    target_tax = sum((number(r["tax"]) for r in daily_res["items"]), ZERO)
                    if any(r.get("tax_status") == "estimated" for r in daily_res["items"]):
                        tax_estimate = True
                    mp_engine = engines[(mp, aid)]
                    sku_weights = {
                        sku: row["buyer_revenue"]
                        for sku, row in mp_engine.rows.items()
                        if row["buyer_revenue"] > ZERO and sku != "unallocated"
                    }
                    skus = list(sku_weights)
                    if not skus and target_tax > ZERO:
                        taxes[(mp, aid, "unallocated")] = (
                            taxes.get((mp, aid, "unallocated"), ZERO) + target_tax
                        )
                    elif skus:
                        allocated_taxes = allocate(target_tax, [sku_weights[s] for s in skus])
                        for s, t in zip(skus, allocated_taxes, strict=True):
                            taxes[(mp, aid, s)] = taxes.get((mp, aid, s), ZERO) + t
                except Exception:
                    LOGGER.exception(
                        "article_economics_tax_failed",
                        organization_id=self.org,
                        marketplace=mp,
                        account_id=aid,
                    )
                    warnings.append(f"Не удалось рассчитать налог для {mp.upper()} ({aid}).")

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

        # 8. Assemble result rows
        items: list[dict[str, Any]] = []
        missing: list[str] = []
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

                cost = resolve_cost(mp, aid, offer, sku)
                units = r["sales_qty"] + r["returns_qty"] + r["cis_qty"]
                r["cogs"] = cost * units if cost is not None else (ZERO if not units else None)
                if r["cogs"] is None:
                    missing.append(offer)

                if sku in mp_engine.missing_buyer_skus and sku != "unallocated":
                    r["buyer_revenue"] = None
                r["external"] = ext_part if sku == "unallocated" else ZERO
                r["tax"] = taxes.get((mp, aid, sku), ZERO) if any_tax_enabled else ZERO
                r["tax_main"] = r["tax"]
                r = metric_row(r)
                r.update(
                    sku=sku,
                    offer_id=offer,
                    title=card.get("title") or "",
                    image_url=card.get("image_url") or REFERENCE_IMAGES.get(offer),
                    period=period,
                    marketplace=mp,
                    account_id=aid,
                    is_estimated=(
                        mp_finance_status.get(mp) != "complete" if sku != "unallocated" else False
                    ),
                )
                if mp == "ozon" and not cis_complete:
                    for key in ("revenue_cis", "buyer_cis", "commission_cis", "sales_cis"):
                        r[key] = None
                r.update(self_purchases=None, vat=None)
                items.append(r)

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
        )
        total_mp = marketplaces[0] if len(marketplaces) == 1 else "mixed"
        total.update(
            offer_id="Итого",
            period="Итого",
            abc="—",
            sku="total",
            image_url=None,
            marketplace=total_mp,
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

        costs_status = "complete" if not missing else "partial"
        for mp_key in source_coverage:
            source_coverage[mp_key]["costs"] = costs_status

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

        return {
            "status": overall_status,
            "is_estimated": combined_finance_status != "complete",
            "errors": errors,
            "marketplaces": marketplaces,
            "finance_status": combined_finance_status,
            "last_finance_report_at": combined_last_finance_at,
            "finance_error_message": combined_finance_error_msg,
            "unreconciled_delta": float(unreconciled_delta_total),
            "unreconciled_breakdown": unreconciled_breakdown,
            "unattributed_breakdown": unattributed_op_breakdown,
            "source_coverage": source_coverage,
            "ym_sources": (
                {
                    "orders": "loaded" if ym_orders_loaded else "missing",
                    "finance": ym_finance_status,
                    "ads": "loaded" if ym_ads_loaded else "missing",
                    "costs": costs_status,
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
            "tax_estimate": any_tax_enabled and tax_estimate,
            "missing_costs": missing,
            "operations": total_operations,
            "source_net_accrued": float(total_raw_net),
            "source_finance_accruals": float(
                sum((e.raw_total for (m, _), e in engines.items() if m == "ozon"), ZERO)
            ),
            "cis_buyout_receipts": float(
                sum((e.buyout_receipts for (m, _), e in engines.items() if m == "ozon"), ZERO)
            ),
            "cis_coverage_complete": cis_complete,
            "cis_missing_days": cis_missing_days,
            "cis_days_loaded": len(covered_cis),
            "cis_overlap_prevented": sum(
                e.buyout_overlap_count for (m, _), e in engines.items() if m == "ozon"
            ),
            "unattributed_costs": combined_unattributed,
            "ads_sku_linked": float(total_linked_ads),
            "ads_campaign_days_linked": sum(matched_campaigns_by_key.values()),
            "external_period_incomplete": external_unknown,
            "notes": [
                "Расходы без подтверждённого SKU сохранены в строке «Расходы без привязки». "
                "Пропорционального распределения между артикулами нет.",
                "СНГ/ЕАЭС: отдельный отчёт /v1/finance/products/buyout; сумма продаж включена "
                "один раз по отправлению и SKU. Доставка уже учтена в основной ленте "
                "и повторно не начисляется.",
                "Комиссия/скидка СНГ = цена продавца * количество - фактическая сумма "
                "к начислению в отчёте выкупов. Общая ставка комиссии РФ вместо неё не "
                "подставляется.",
                "Нет загруженного отчёта СНГ за день — это отсутствие данных, не ноль. "
                "Самовыкупы и отдельный НДС пока не настроены.",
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
                *dict.fromkeys(warnings),
            ],
        }
