"""Unified Finance API service with full WB, Ozon, and Yandex Market parity.

Provides:
- ``summary``: period coverage, ingestion health, KPI cards (rubles + kopecks,
  ``None`` when unknown — never fabricated ``0``), deduplicated bank orders /
  payouts, YM bonus movement summary with ``netting_vs_services_diff``, and
  monthly agent report reconciliation.
- ``operations``: line-level drilldown across ``wb``, ``ozon``, and ``ym`` for
  UI tables and XLSX export.
- ``import_agent_report``: parses a YM agent report XLSX via
  ``collectors.ym.parsers.parse_ym_agent_report_xlsx`` and inserts rows into
  ``raw_ym_agent_reports``.
"""

from __future__ import annotations

import calendar
import json
import re
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

import structlog
from app.db.ch import PARTITION_LOCAL_FINAL
from app.services.daily_pnl_service import DailyPnlService
from app.services.tenancy import ensure_account_access, filter_active_accounts
from clickhouse_connect.driver import Client

from common.decimal_utils import CENT, ZERO, round_half_away_from_zero, safe_decimal
from common.finance import FINANCE_CATEGORIES, classify_ym_finance, classify_ym_netting_contour
from common.fulfillment import expand_fulfillment_filter
from common.ym_bonus_overlap import distinct_bonus_rows

LOGGER = structlog.get_logger(__name__)

_MOSCOW_TZ = ZoneInfo("Europe/Moscow")
_MOSCOW_TZ_NAME = "Europe/Moscow"
_VALID_RECOGNITION_MODES = frozenset({"operations", "bank_orders", "orders", "delivery"})
_BANK_ORDER_LOOKBACK_DAYS = 45
_BANK_ORDER_LOOKAHEAD_DAYS = 15
_CENT_DIFF_TOLERANCE = Decimal("0.01")
_HUNDRED = Decimal("100")

_TASK_PREFIXES: dict[str, str] = {
    "wb": "tasks.wb_collect.",
    "ozon": "tasks.ozon_collect.",
    "ym": "tasks.ym_collect.",
}

_FINANCE_TASK_HINTS: dict[str, tuple[str, ...]] = {
    "wb": ("finance", "sales_report", "balance"),
    "ozon": ("finance", "accrual", "balance"),
    "ym": ("finance", "netting", "services", "bank_order", "agent_report", "balance"),
}

_BONUS_BUCKETS: tuple[str, ...] = (
    "confirmed_accrual",
    "return_accrual",
    "confirmed_netting",
    "restoration",
    "pending",
    "cancelled",
    "premia",
)

_YM_BANK_ORDER_ID_KEYS = (
    "bankOrderId",
    "bank_order_id",
    "paymentOrderId",
    "paymentOrderNumber",
    "bankOrderNumber",
    "Номер платёжного поручения",
    "Номер платежного поручения",
    "Платёжное поручение",
    "Платежное поручение",
    "№ п/п",
)
_YM_BANK_ORDER_DATE_KEYS = (
    "bankOrderDate",
    "bank_order_date",
    "paymentOrderDate",
    "payoutDate",
    "Дата платёжного поручения",
    "Дата платежного поручения",
    "Дата выплаты",
    "Дата перевода",
)
_YM_BANK_ORDER_TOTAL_KEYS = (
    "bankOrderAmount",
    "bankOrderSum",
    "bank_order_amount",
    "bankSum",
    "paymentOrderAmount",
    "paymentOrderSum",
    "payoutAmount",
    "Сумма платёжного поручения",
    "Сумма платежного поручения",
    "Сумма к перечислению",
    "Сумма выплаты",
)
_YM_BUSINESS_ID_KEYS = ("businessId", "business_id", "ID бизнеса", "Бизнес ID")
_YM_CONTRACT_KEYS = ("contractNumber", "contract_number", "contractId", "Номер договора", "Договор")
_YM_CURRENCY_KEYS = ("currency", "currencyCode", "Валюта")
_YM_ORDER_ID_KEYS = ("orderId", "order_id", "Номер заказа или отгрузки", "Номер заказа", "Заказ")
_YM_OFFER_ID_KEYS = ("offerId", "offer_id", "shopSku", "Ваш SKU", "SKU")

_DATE_DMY_RE = re.compile(r"^(\d{2})[.-](\d{2})[.-](\d{4})")
_MONTH_RE = re.compile(r"^\d{4}-\d{2}$")

_AGENT_REPORT_DEFAULT_COLUMNS: tuple[str, ...] = (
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
    "source_checksum",
    "payload",
    "ingested_at",
)


def _to_decimal_opt(value: Any) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, str) and not value.strip():
        return None
    try:
        return safe_decimal(value)
    except ValueError:
        return None


def _to_rub_float(value: Decimal | None) -> float | None:
    if value is None:
        return None
    rounded = round_half_away_from_zero(value, CENT)
    return float(rounded) if rounded is not None else None


def _to_kopecks(value: Decimal | None) -> int | None:
    if value is None:
        return None
    rounded = round_half_away_from_zero(value, CENT)
    if rounded is None:
        return None
    return int((rounded * _HUNDRED).to_integral_exact())


def _money_fields(prefix: str, value: Decimal | None) -> dict[str, Any]:
    return {
        f"{prefix}_rub": _to_rub_float(value),
        f"{prefix}_kopecks": _to_kopecks(value),
    }


def _parse_json(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if not raw or not isinstance(raw, str):
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except TypeError, ValueError:
        return {}


def _first_present(mapping: dict[str, Any], keys: tuple[str, ...]) -> Any:
    for key in keys:
        if key in mapping:
            val = mapping[key]
            if val is not None and str(val).strip() != "":
                return val
    return None


def _parse_date(value: Any) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    raw = str(value).strip()
    if not raw:
        return None
    m_dmy = _DATE_DMY_RE.match(raw)
    if m_dmy:
        day_s, month_s, year_s = m_dmy.groups()
        try:
            return date(int(year_s), int(month_s), int(day_s))
        except ValueError:
            return None
    try:
        return date.fromisoformat(raw[:10])
    except ValueError:
        return None


def _missing_intervals(
    requested_from: date, requested_to: date, covered_days: set[date]
) -> list[dict[str, str]]:
    if requested_from > requested_to:
        return []
    intervals: list[dict[str, str]] = []
    current = requested_from
    gap_start: date | None = None
    while current <= requested_to:
        if current not in covered_days:
            if gap_start is None:
                gap_start = current
        elif gap_start is not None:
            intervals.append(
                {
                    "from": gap_start.isoformat(),
                    "to": (current - timedelta(days=1)).isoformat(),
                }
            )
            gap_start = None
        current += timedelta(days=1)
    if gap_start is not None:
        intervals.append({"from": gap_start.isoformat(), "to": requested_to.isoformat()})
    return intervals


def _months_in_range(start: date, stop: date) -> list[tuple[date, date]]:
    if start > stop:
        return []
    months: list[tuple[date, date]] = []
    cur = start.replace(day=1)
    end_month = stop.replace(day=1)
    while cur <= end_month:
        last_day = calendar.monthrange(cur.year, cur.month)[1]
        months.append((cur, cur.replace(day=last_day)))
        cur = (cur.replace(day=last_day) + timedelta(days=1)).replace(day=1)
    return months


def _iso_or_none(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return str(value.astimezone(_MOSCOW_TZ).isoformat())
    if isinstance(value, date):
        return value.isoformat()
    text = str(value).strip()
    return text or None


def _normalize_str_id(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text or text == "0":
        return None
    return text


def _is_premia_row(tx_source: str, service_type: str, service_name: str, tx_type: str = "") -> bool:
    for val in (tx_source, service_type, tx_type):
        if val.strip().lower() == "премия":
            return True
    lowered = f"{tx_source} {service_type} {service_name}".lower()
    return "премия за" in lowered or lowered.strip() == "премия"


def _classify_bonus_bucket(row: dict[str, Any]) -> str:
    tx_src = str(row.get("transaction_source") or "").strip().lower()
    tx_type = str(row.get("transaction_type") or "").strip().lower()
    pay_st = str(row.get("payment_status") or "").strip().lower()
    b_status = str(row.get("bonus_status") or "").strip().lower()
    svc_name = str(row.get("service_name") or "").strip().lower()
    amt = _to_decimal_opt(row.get("amount")) or ZERO

    if _is_premia_row(tx_src, "", svc_name, tx_type):
        return "premia"
    if b_status == "cancelled" or "не будет" in pay_st:
        return "cancelled"
    if b_status == "pending" or "будет пополнен" in pay_st:
        return "pending"
    if "возврат баллов" in tx_src or ("баллы за скидку" in tx_src and amt < ZERO):
        return "return_accrual"
    if "баллы за скидку" in tx_src or b_status == "confirmed_accrual":
        return "confirmed_accrual"
    if (
        "возврат скидки" in tx_src
        or "возврат списания" in tx_type
        or ("совместных акциях" in tx_src and amt > ZERO)
    ):
        return "restoration"
    if "совместных акциях" in tx_src or b_status == "confirmed_netting":
        return "confirmed_netting"
    return "confirmed_netting" if amt < ZERO else "confirmed_accrual"


def _empty_bonus_summary(*, available: bool) -> dict[str, Any]:
    buckets: dict[str, Any] = {}
    for bucket in _BONUS_BUCKETS:
        if available:
            buckets[bucket] = {"amount_rub": 0.0, "amount_kopecks": 0, "count": 0}
        else:
            buckets[bucket] = {"amount_rub": None, "amount_kopecks": None, "count": 0}
    return {
        "available": available,
        **buckets,
        "netting_vs_services_diff": {
            "service_discounts_rub": 0.0 if available else None,
            "service_discounts_kopecks": 0 if available else None,
            "bonus_netting_rub": 0.0 if available else None,
            "bonus_netting_kopecks": 0 if available else None,
            "diff_rub": 0.0 if available else None,
            "diff_kopecks": 0 if available else None,
            "by_date": [],
            "by_status": {},
            "note": (
                "Разница между скидками в отчёте услуг и списаниями бонусов "
                "объясняется датами/статусами зачёта и не корректирует прибыль автоматически."
            ),
        },
    }


def _bank_order_dedupe_key(order: dict[str, Any]) -> tuple[str, str, str, str, str]:
    return (
        str(order.get("business_id") or "").strip(),
        str(order.get("contract_number") or "").strip(),
        str(order.get("bank_order_date") or "").strip(),
        str(order.get("bank_order_id") or "").strip(),
        str(order.get("currency") or "RUB").strip().upper(),
    )


def _dedupe_bank_orders(orders: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Deduplicate bank orders by business, contract, date, order ID, and currency."""
    by_key: dict[tuple[str, str, str, str, str], dict[str, Any]] = {}
    for order in orders:
        key = _bank_order_dedupe_key(order)
        existing = by_key.get(key)
        if existing is None:
            by_key[key] = dict(order)
            continue
        # Prefer explicit bank_orders table over derived raw_ym_finance rows,
        # otherwise keep the entry with a more recent ingested_at or non-null amount.
        existing_priority = int(existing.get("_priority", 0))
        new_priority = int(order.get("_priority", 0))
        existing_ts = str(existing.get("_ingested_at") or "")
        new_ts = str(order.get("_ingested_at") or "")
        existing_has_amt = existing.get("amount_kopecks") is not None
        new_has_amt = order.get("amount_kopecks") is not None
        if (new_priority, new_has_amt, new_ts) > (
            existing_priority,
            existing_has_amt,
            existing_ts,
        ):
            merged = dict(order)
            # Keep union of linked transaction count if both come from transaction ledger.
            if existing_priority == new_priority == 0:
                merged["transaction_count"] = max(
                    int(existing.get("transaction_count") or 0),
                    int(order.get("transaction_count") or 0),
                )
            by_key[key] = merged
        elif existing_priority == new_priority == 0:
            existing["transaction_count"] = max(
                int(existing.get("transaction_count") or 0),
                int(order.get("transaction_count") or 0),
            )

    cleaned: list[dict[str, Any]] = []
    for item in sorted(
        by_key.values(),
        key=lambda o: (
            str(o.get("bank_order_date") or ""),
            str(o.get("marketplace") or ""),
            str(o.get("bank_order_id") or ""),
            str(o.get("account_id") or ""),
        ),
        reverse=True,
    ):
        item.pop("_priority", None)
        item.pop("_ingested_at", None)
        cleaned.append(item)
    return cleaned


def _wb_row_category(row: dict[str, Any]) -> str:
    doc_type = str(row.get("doc_type") or "").lower()
    oper_name = str(row.get("oper_name") or "").lower()
    if "возврат" in doc_type or "возврат" in oper_name:
        if _to_decimal_opt(row.get("reverse_logistics")):
            return "reverse_logistics"
        if _to_decimal_opt(row.get("returns")):
            return "returns"
    for cat in FINANCE_CATEGORIES:
        val = _to_decimal_opt(row.get(cat))
        if val is not None and val != ZERO:
            return cat
    return "other"


class FinanceSummaryService:
    """Unified Finance summary, drilldown operations, and YM agent report import."""

    def __init__(self, ch: Client) -> None:
        self._ch = ch
        self._column_cache: dict[str, set[str]] = {}

    def _query_dicts(
        self,
        sql: str,
        parameters: dict[str, Any] | None = None,
        settings: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        res = self._ch.query(sql, parameters=parameters or {}, settings=settings)
        return [dict(zip(res.column_names, row, strict=True)) for row in res.result_rows]

    def _table_columns(self, table_name: str) -> set[str]:
        if table_name in self._column_cache:
            return self._column_cache[table_name]
        try:
            rows = self._ch.query(
                "SELECT name FROM system.columns"
                " WHERE database = currentDatabase() AND table = {tbl:String}",
                parameters={"tbl": table_name},
            ).result_rows
            cols = {str(r[0]) for r in rows}
        except Exception:
            cols = set()
        self._column_cache[table_name] = cols
        return cols

    def _resolve_accounts(
        self,
        organization_id: str,
        marketplace: str | None = None,
        account_id: str | None = None,
    ) -> list[tuple[str, str]]:
        mp_filter = (marketplace or "").strip().lower()
        aid_filter = (account_id or "").strip()
        rows = self._ch.query(
            "SELECT marketplace, account_id FROM dim_account FINAL"
            " WHERE organization_id = {oid:String}"
            " AND ({mp:String} = '' OR marketplace = {mp:String})"
            " AND ({aid:String} = '' OR account_id = {aid:String})"
            " ORDER BY marketplace, account_id",
            parameters={"oid": organization_id, "mp": mp_filter, "aid": aid_filter},
        ).result_rows
        raw_accounts = [(str(r[0]), str(r[1])) for r in rows]
        active = filter_active_accounts(self._ch, raw_accounts, organization_id)
        return active if active else raw_accounts

    def _load_mart_daily(
        self,
        accounts: list[tuple[str, str]],
        date_from: date,
        date_to: date,
        fulfillment_model: str = "",
    ) -> list[dict[str, Any]]:
        if not accounts:
            return []
        cols = self._table_columns("mrt_finance_daily")
        allowed_models = expand_fulfillment_filter(fulfillment_model)
        params: dict[str, Any] = {
            "accounts": accounts,
            "date_from": date_from,
            "date_to": date_to,
        }
        fm_clause = ""
        if allowed_models and "fulfillment_model" in cols:
            params["allowed_models"] = list(allowed_models)
            fm_clause = " AND fulfillment_model IN {allowed_models:Array(String)}"
        sql = (
            "SELECT day, marketplace, account_id,"
            " sum(sales) AS sales, sum(returns) AS returns,"
            " sum(commission) AS commission, sum(acquiring) AS acquiring,"
            " sum(logistics) AS logistics, sum(reverse_logistics) AS reverse_logistics,"
            " sum(storage) AS storage, sum(acceptance) AS acceptance,"
            " sum(penalties) AS penalties, sum(other) AS other,"
            " sum(net_accrued) AS net_accrued,"
            " if(countIf(payouts IS NOT NULL) > 0, sumIf(payouts, payouts IS NOT NULL),"
            "    CAST(NULL, 'Nullable(Float64)')) AS payouts,"
            " if(countIf(opening_balance IS NOT NULL) > 0,"
            "    anyIf(opening_balance, opening_balance IS NOT NULL),"
            "    CAST(NULL, 'Nullable(Float64)')) AS opening_balance,"
            " if(countIf(closing_balance IS NOT NULL) > 0,"
            "    anyIf(closing_balance, closing_balance IS NOT NULL),"
            "    CAST(NULL, 'Nullable(Float64)')) AS closing_balance,"
            " if(countIf(for_withdraw IS NOT NULL) > 0,"
            "    anyIf(for_withdraw, for_withdraw IS NOT NULL),"
            "    CAST(NULL, 'Nullable(Float64)')) AS for_withdraw"
            " FROM mrt_finance_daily FINAL"
            " WHERE day BETWEEN {date_from:Date} AND {date_to:Date}"
            " AND (marketplace, account_id) IN {accounts:Array(Tuple(String, String))}"
            f"{fm_clause}"
            " GROUP BY day, marketplace, account_id"
            " ORDER BY day, marketplace, account_id"
        )
        try:
            return self._query_dicts(sql, parameters=params, settings=PARTITION_LOCAL_FINAL)
        except Exception:
            LOGGER.warning("finance_summary_mart_unavailable", exc_info=True)
            return []

    def _load_ingestion_health_with_stats(
        self, accounts: list[tuple[str, str]]
    ) -> tuple[str | None, str | None, str | None, dict[str, dict[str, Any]]]:
        """Return (last_attempt_at, last_complete_import_at, worst_run_status, stats_by_mp)."""
        mps = sorted({mp for mp, _ in accounts})
        if not mps:
            return None, None, None, {}
        last_attempt: datetime | None = None
        last_complete: datetime | None = None
        worst_status: str | None = None
        stats_by_mp: dict[str, dict[str, Any]] = {}
        status_rank = {"complete": 0, "success": 0, "partial": 1, "rate_limited": 2, "failed": 3}

        run_cols = self._table_columns("sys_task_runs")
        select_meta = ", meta_json" if (not run_cols or "meta_json" in run_cols) else ""

        from common.task_runs import run_matches_accounts

        for mp in mps:
            prefix = _TASK_PREFIXES.get(mp)
            if not prefix:
                continue
            hints = _FINANCE_TASK_HINTS.get(mp, ())
            mp_allowed = [(m, a) for m, a in accounts if m == mp]
            try:
                rows = self._query_dicts(
                    f"SELECT task_name, status, finished_at, started_at{select_meta}"
                    " FROM sys_task_runs"
                    " WHERE startsWith(task_name, {prefix:String})"
                    " ORDER BY finished_at DESC LIMIT 50",
                    parameters={"prefix": prefix},
                )
            except Exception:
                continue
            for row in rows:
                tname = str(row.get("task_name") or "").lower()
                if hints and not any(h in tname for h in hints):
                    continue
                if (
                    select_meta
                    and mp_allowed
                    and not run_matches_accounts(
                        str(row.get("task_name") or ""),
                        row.get("meta_json"),
                        mp_allowed,
                        allow_unscoped=True,
                    )
                ):
                    continue
                fin = row.get("finished_at") or row.get("started_at")
                if isinstance(fin, datetime):
                    if last_attempt is None or fin > last_attempt:
                        last_attempt = fin
                    st = str(row.get("status") or "").lower()
                    if st in {"success", "complete", "completed", "ok"} and (
                        last_complete is None or fin > last_complete
                    ):
                        last_complete = fin
                    if worst_status is None or status_rank.get(st, 0) > status_rank.get(
                        worst_status, 0
                    ):
                        worst_status = st
                meta = _parse_json(row.get("meta_json"))
                raw_stats = meta.get("ingestion_stats")
                if isinstance(raw_stats, dict) and raw_stats:
                    parsed_stats: dict[str, Any] = {}
                    for k, v in raw_stats.items():
                        if k == "rejected_reasons" and isinstance(v, dict):
                            parsed_stats[k] = {
                                str(rk): int(rv)
                                for rk, rv in v.items()
                                if isinstance(rv, int | float) and not isinstance(rv, bool)
                            }
                        elif isinstance(v, bool):
                            continue
                        elif isinstance(v, int | float):
                            parsed_stats[k] = int(v)
                    if parsed_stats:
                        stats_by_mp[mp] = parsed_stats
                break
        if last_complete is None:
            try:
                wm_rows = self._query_dicts(
                    "SELECT source, account_id, max(updated_at) AS updated_at"
                    " FROM sys_watermarks FINAL"
                    " WHERE (splitByChar('_', source)[1], account_id)"
                    "   IN {accounts:Array(Tuple(String, String))}"
                    " GROUP BY source, account_id",
                    parameters={"accounts": accounts},
                )
                for row in wm_rows:
                    src = str(row.get("source") or "").lower()
                    if not any(tok in src for tok in ("finance", "netting", "accrual", "balance")):
                        continue
                    upd = row.get("updated_at")
                    if isinstance(upd, datetime) and (last_complete is None or upd > last_complete):
                        last_complete = upd
            except Exception:
                pass
        return _iso_or_none(last_attempt), _iso_or_none(last_complete), worst_status, stats_by_mp

    def _load_ingestion_health(
        self, accounts: list[tuple[str, str]]
    ) -> tuple[str | None, str | None, str | None]:
        """Return (last_attempt_at, last_complete_import_at, worst_run_status)."""
        last_attempt_at, last_complete_import_at, worst_status, _stats = (
            self._load_ingestion_health_with_stats(accounts)
        )
        return last_attempt_at, last_complete_import_at, worst_status

    def _load_ym_bank_orders_and_raw(
        self,
        ym_accounts: list[str],
        date_from: date,
        date_to: date,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
        """Load YM bank orders (deduplicated) and raw_ym_finance rows overlapping period.

        Uses a lookback/lookahead window on ``event_date`` so that selecting a single
        payout day (e.g. ``2026-12-14``) still returns bank order #137666 = 13,118.47 ₽
        even when the underlying order transactions occurred on earlier days.
        """
        if not ym_accounts:
            return [], [], 0

        bank_orders: list[dict[str, Any]] = []
        bank_order_table_rows = 0

        # 1. Dedicated raw_ym_bank_orders table (if present from migration).
        bo_cols = self._table_columns("raw_ym_bank_orders")
        if bo_cols:
            date_col = "bank_order_date" if "bank_order_date" in bo_cols else "payment_date"
            if date_col in bo_cols:
                select_cols = [
                    c
                    for c in (
                        "account_id",
                        "business_id",
                        "contract_number",
                        "bank_order_id",
                        date_col,
                        "currency",
                        "amount_rub",
                        "amount_kopecks",
                        "amount",
                        "status",
                        "ingested_at",
                    )
                    if c in bo_cols
                ]
                try:
                    rows = self._query_dicts(
                        f"SELECT {', '.join(select_cols)} FROM raw_ym_bank_orders FINAL"
                        " WHERE account_id IN {accounts:Array(String)}"
                        f" AND {date_col} BETWEEN {{date_from:Date}} AND {{date_to:Date}}",
                        parameters={
                            "accounts": ym_accounts,
                            "date_from": date_from,
                            "date_to": date_to,
                        },
                    )
                    bank_order_table_rows = len(rows)
                    for r in rows:
                        bo_date = _parse_date(r.get(date_col))
                        if bo_date is None:
                            continue
                        amt_dec: Decimal | None = None
                        if r.get("amount_kopecks") is not None:
                            amt_dec = Decimal(int(r["amount_kopecks"])) / _HUNDRED
                        elif r.get("amount_rub") is not None:
                            amt_dec = _to_decimal_opt(r.get("amount_rub"))
                        elif r.get("amount") is not None:
                            amt_dec = _to_decimal_opt(r.get("amount"))
                        bank_orders.append(
                            {
                                "marketplace": "ym",
                                "account_id": str(r.get("account_id") or ""),
                                "business_id": str(r.get("business_id") or ""),
                                "contract_number": str(r.get("contract_number") or ""),
                                "bank_order_id": str(r.get("bank_order_id") or ""),
                                "bank_order_date": bo_date.isoformat(),
                                "currency": str(r.get("currency") or "RUB").upper(),
                                **_money_fields("amount", amt_dec),
                                "status": str(r.get("status") or "confirmed"),
                                "source": "raw_ym_bank_orders",
                                "transaction_count": 0,
                                "_priority": 2,
                                "_ingested_at": _iso_or_none(r.get("ingested_at")) or "",
                            }
                        )
                except Exception:
                    LOGGER.debug("finance_ym_bank_orders_table_unavailable", exc_info=True)

        # 2. Scan raw_ym_finance with lookback/lookahead to capture bank orders paid in range.
        fin_cols = self._table_columns("raw_ym_finance")
        extra_cols = [
            c
            for c in (
                "transaction_source",
                "payment_status",
                "bonus_account_year_month",
                "service_name",
                "bank_order_id",
                "bank_order_date",
                "bank_order_amount",
                "business_id",
                "partner_id",
                "contract_number",
                "fulfillment_model",
                "currency",
            )
            if c in fin_cols
        ]
        base_cols = [
            "account_id",
            "transaction_id",
            "event_date",
            "order_id",
            "offer_id",
            "transaction_type",
            "service_type",
            "amount",
            "payout",
            "payload",
            "ingested_at",
        ]
        query_cols = base_cols + [c for c in extra_cols if c not in base_cols]
        lookback_from = date_from - timedelta(days=_BANK_ORDER_LOOKBACK_DAYS)
        lookahead_to = date_to + timedelta(days=_BANK_ORDER_LOOKAHEAD_DAYS)
        or_bo_clause = ""
        if "bank_order_date" in fin_cols:
            or_bo_clause = " OR bank_order_date BETWEEN {date_from:Date} AND {date_to:Date}"
        try:
            raw_rows = self._query_dicts(
                f"SELECT {', '.join(query_cols)} FROM raw_ym_finance FINAL"
                " WHERE account_id IN {accounts:Array(String)}"
                " AND (event_date BETWEEN {lookback:Date} AND {lookahead:Date}"
                f"{or_bo_clause})",
                parameters={
                    "accounts": ym_accounts,
                    "lookback": lookback_from,
                    "lookahead": lookahead_to,
                    "date_from": date_from,
                    "date_to": date_to,
                },
            )
        except Exception:
            LOGGER.warning("finance_ym_raw_unavailable", exc_info=True)
            return _dedupe_bank_orders(bank_orders), [], bank_order_table_rows

        # Group transaction rows referencing bank orders in [date_from, date_to].
        bo_tx_groups: dict[tuple[str, str, str, str, str], dict[str, Any]] = {}
        period_raw_rows: list[dict[str, Any]] = []
        seen_tx_in_bo: dict[tuple[str, str, str, str, str], set[str]] = defaultdict(set)

        for r in raw_rows:
            ev_date = _parse_date(r.get("event_date"))
            payload = _parse_json(r.get("payload"))
            bo_id = _normalize_str_id(
                r.get("bank_order_id") or _first_present(payload, _YM_BANK_ORDER_ID_KEYS)
            )
            bo_date = _parse_date(
                r.get("bank_order_date") or _first_present(payload, _YM_BANK_ORDER_DATE_KEYS)
            )
            # Fall back to event_date only when this row is explicitly a payout row.
            if bo_date is None and bo_id is not None:
                cat_check = classify_ym_finance(
                    str(r.get("transaction_type") or ""),
                    f"{r.get('service_type') or ''} {r.get('service_name') or ''}".strip(),
                )
                if cat_check == "payouts":
                    bo_date = ev_date

            enriched = dict(r)
            enriched["_payload"] = payload
            enriched["_bank_order_id"] = bo_id
            enriched["_bank_order_date"] = bo_date
            if ev_date is not None and date_from <= ev_date <= date_to:
                period_raw_rows.append(enriched)

            if bo_id is None or bo_date is None or not (date_from <= bo_date <= date_to):
                continue

            biz_id = str(
                r.get("business_id") or _first_present(payload, _YM_BUSINESS_ID_KEYS) or ""
            ).strip()
            contract = str(
                r.get("contract_number") or _first_present(payload, _YM_CONTRACT_KEYS) or ""
            ).strip()
            currency = (
                str(r.get("currency") or _first_present(payload, _YM_CURRENCY_KEYS) or "RUB")
                .strip()
                .upper()
            )
            dedupe_key = (biz_id, contract, bo_date.isoformat(), bo_id, currency)

            tx_id = str(r.get("transaction_id") or "")
            explicit_total = _to_decimal_opt(r.get("bank_order_amount"))
            if explicit_total is None:
                explicit_total = _to_decimal_opt(_first_present(payload, _YM_BANK_ORDER_TOTAL_KEYS))
            payout_val = _to_decimal_opt(r.get("payout"))
            if explicit_total is None and payout_val is not None and payout_val != ZERO:
                explicit_total = payout_val
            row_amt = _to_decimal_opt(r.get("amount")) or ZERO

            grp = bo_tx_groups.get(dedupe_key)
            if grp is None:
                grp = {
                    "marketplace": "ym",
                    "account_id": str(r.get("account_id") or ""),
                    "business_id": biz_id,
                    "contract_number": contract,
                    "bank_order_id": bo_id,
                    "bank_order_date": bo_date.isoformat(),
                    "currency": currency,
                    "status": str(r.get("payment_status") or "confirmed"),
                    "source": "raw_ym_finance",
                    "explicit_total": explicit_total,
                    "tx_sum": ZERO,
                    "transaction_count": 0,
                    "_ingested_at": _iso_or_none(r.get("ingested_at")) or "",
                }
                bo_tx_groups[dedupe_key] = grp
            else:
                if grp["explicit_total"] is None and explicit_total is not None:
                    grp["explicit_total"] = explicit_total
                elif (
                    explicit_total is not None
                    and str(_iso_or_none(r.get("ingested_at")) or "") > grp["_ingested_at"]
                ):
                    grp["explicit_total"] = explicit_total
                    grp["_ingested_at"] = _iso_or_none(r.get("ingested_at")) or ""

            if not tx_id or tx_id not in seen_tx_in_bo[dedupe_key]:
                if tx_id:
                    seen_tx_in_bo[dedupe_key].add(tx_id)
                tx_src = str(r.get("transaction_source") or "")
                pay_st = str(r.get("payment_status") or "")
                if classify_ym_netting_contour(tx_src, pay_st)[0] == "money":
                    grp["tx_sum"] += row_amt
                    grp["transaction_count"] += 1

        for grp in bo_tx_groups.values():
            final_amt: Decimal | None = (
                grp["explicit_total"]
                if grp["explicit_total"] is not None
                else (grp["tx_sum"] if grp["transaction_count"] > 0 else None)
            )
            bank_orders.append(
                {
                    "marketplace": "ym",
                    "account_id": grp["account_id"],
                    "business_id": grp["business_id"],
                    "contract_number": grp["contract_number"],
                    "bank_order_id": grp["bank_order_id"],
                    "bank_order_date": grp["bank_order_date"],
                    "currency": grp["currency"],
                    **_money_fields("amount", final_amt),
                    "status": grp["status"],
                    "source": grp["source"],
                    "transaction_count": grp["transaction_count"],
                    "_priority": 1 if grp["explicit_total"] is not None else 0,
                    "_ingested_at": grp["_ingested_at"],
                }
            )

        return _dedupe_bank_orders(bank_orders), period_raw_rows, bank_order_table_rows

    def _load_ozon_payouts_and_balances(
        self,
        ozon_accounts: list[str],
        date_from: date,
        date_to: date,
    ) -> tuple[list[dict[str, Any]], dict[str, dict[str, Decimal | None]], int]:
        if not ozon_accounts:
            return [], {}, 0
        try:
            rows = self._query_dicts(
                "SELECT account_id, day, payouts, opening_balance, closing_balance, net_accrued,"
                " ingested_at"
                " FROM raw_ozon_finance_balance FINAL"
                " WHERE account_id IN {accounts:Array(String)}"
                " AND day BETWEEN {date_from:Date} AND {date_to:Date}"
                " ORDER BY account_id, day",
                parameters={
                    "accounts": ozon_accounts,
                    "date_from": date_from,
                    "date_to": date_to,
                },
            )
        except Exception:
            LOGGER.debug("finance_ozon_balance_unavailable", exc_info=True)
            return [], {}, 0

        payouts: list[dict[str, Any]] = []
        balances: dict[str, dict[str, Decimal | None]] = {}
        for r in rows:
            aid = str(r.get("account_id") or "")
            day = _parse_date(r.get("day"))
            if day is None:
                continue
            opening = _to_decimal_opt(r.get("opening_balance"))
            closing = _to_decimal_opt(r.get("closing_balance"))
            payout = _to_decimal_opt(r.get("payouts"))
            entry = balances.setdefault(aid, {"opening": None, "closing": None, "payouts": ZERO})
            if entry["opening"] is None and opening is not None:
                entry["opening"] = opening
            if closing is not None:
                entry["closing"] = closing
            if payout is not None:
                entry["payouts"] = (entry["payouts"] or ZERO) + payout
                if payout != ZERO:
                    payouts.append(
                        {
                            "marketplace": "ozon",
                            "account_id": aid,
                            "business_id": "",
                            "contract_number": "",
                            "bank_order_id": f"ozon-{aid}-{day.isoformat()}",
                            "bank_order_date": day.isoformat(),
                            "currency": "RUB",
                            **_money_fields("amount", abs(payout)),
                            "status": "confirmed",
                            "source": "raw_ozon_finance_balance",
                            "transaction_count": 1,
                            "_priority": 2,
                            "_ingested_at": _iso_or_none(r.get("ingested_at")) or "",
                        }
                    )
        return _dedupe_bank_orders(payouts), balances, len(rows)

    def _load_ym_bonuses(
        self,
        ym_accounts: list[str],
        date_from: date,
        date_to: date,
        ym_raw_rows: list[dict[str, Any]],
    ) -> tuple[dict[str, Any], int, int]:
        if not ym_accounts:
            return _empty_bonus_summary(available=False), 0, 0

        bonus_cols = self._table_columns("raw_ym_netting_bonuses")
        svc_cols = self._table_columns("raw_ym_marketplace_services")
        bonus_rows: list[dict[str, Any]] = []
        svc_rows: list[dict[str, Any]] = []

        if bonus_cols:
            try:
                bonus_rows = self._query_dicts(
                    "SELECT account_id, transaction_id, event_date, order_id, offer_id,"
                    " transaction_type, transaction_source, payment_status, bonus_status,"
                    " bonus_account_year_month, service_name, amount, payload"
                    " FROM raw_ym_netting_bonuses FINAL"
                    " WHERE account_id IN {accounts:Array(String)}"
                    " AND event_date BETWEEN {date_from:Date} AND {date_to:Date}",
                    parameters={
                        "accounts": ym_accounts,
                        "date_from": date_from,
                        "date_to": date_to,
                    },
                )
            except Exception:
                LOGGER.debug("finance_ym_bonuses_unavailable", exc_info=True)

        if svc_cols:
            try:
                svc_rows = self._query_dicts(
                    "SELECT account_id, event_date, order_id, offer_id, service_sheet,"
                    " service_category, netted_bonuses, promo_bonuses, loyalty_discount"
                    " FROM raw_ym_marketplace_services FINAL"
                    " WHERE account_id IN {accounts:Array(String)}"
                    " AND event_date BETWEEN {date_from:Date} AND {date_to:Date}",
                    parameters={
                        "accounts": ym_accounts,
                        "date_from": date_from,
                        "date_to": date_to,
                    },
                )
            except Exception:
                LOGGER.debug("finance_ym_services_unavailable", exc_info=True)

        bucket_totals: dict[str, Decimal] = {b: ZERO for b in _BONUS_BUCKETS}
        bucket_counts: dict[str, int] = {b: 0 for b in _BONUS_BUCKETS}
        seen_premia_tx: set[str] = set()

        netting_by_date: dict[str, Decimal] = defaultdict(lambda: ZERO)
        status_by_date: dict[str, set[str]] = defaultdict(set)
        by_status_totals: dict[str, Decimal] = defaultdict(lambda: ZERO)
        by_status_counts: dict[str, int] = defaultdict(int)

        bonus_rows = distinct_bonus_rows(bonus_rows)
        for r in bonus_rows:
            bucket = _classify_bonus_bucket(r)
            amt = _to_decimal_opt(r.get("amount")) or ZERO
            bucket_totals[bucket] += amt
            bucket_counts[bucket] += 1
            if bucket == "premia":
                tx_id = str(r.get("transaction_id") or "")
                if tx_id:
                    seen_premia_tx.add(tx_id)

            b_status = str(r.get("bonus_status") or bucket).strip() or bucket
            by_status_totals[b_status] += amt
            by_status_counts[b_status] += 1

            ev_date = _parse_date(r.get("event_date"))
            if ev_date is not None and bucket in {"confirmed_netting", "restoration"}:
                d_iso = ev_date.isoformat()
                # Netting discounts are negative in raw_ym_netting_bonuses; convert to
                # positive write-off magnitude to compare cleanly against netted_bonuses.
                netting_by_date[d_iso] += -amt
                status_by_date[d_iso].add(b_status)

        # Include monthly Премия rows from raw_ym_finance without double-counting.
        for r in ym_raw_rows:
            tx_id = str(r.get("transaction_id") or "")
            if tx_id and tx_id in seen_premia_tx:
                continue
            tx_src = str(r.get("transaction_source") or "")
            svc_type = str(r.get("service_type") or "")
            svc_name = str(r.get("service_name") or "")
            tx_type = str(r.get("transaction_type") or "")
            if _is_premia_row(tx_src, svc_type, svc_name, tx_type):
                amt = _to_decimal_opt(r.get("amount")) or ZERO
                bucket_totals["premia"] += amt
                bucket_counts["premia"] += 1
                by_status_totals["premia"] += amt
                by_status_counts["premia"] += 1
                if tx_id:
                    seen_premia_tx.add(tx_id)

        svc_discounts_by_date: dict[str, Decimal] = defaultdict(lambda: ZERO)
        total_svc_discounts = ZERO
        for r in svc_rows:
            disc = _to_decimal_opt(r.get("netted_bonuses")) or ZERO
            total_svc_discounts += disc
            ev_date = _parse_date(r.get("event_date"))
            if ev_date is not None:
                svc_discounts_by_date[ev_date.isoformat()] += disc

        total_bonus_netting = sum(netting_by_date.values(), ZERO)
        total_diff = total_svc_discounts - total_bonus_netting

        all_dates = sorted(set(svc_discounts_by_date) | set(netting_by_date))
        by_date: list[dict[str, Any]] = []
        for d_iso in all_dates:
            s_val = svc_discounts_by_date[d_iso]
            b_val = netting_by_date[d_iso]
            d_val = s_val - b_val
            if abs(d_val) < _CENT_DIFF_TOLERANCE:
                continue
            statuses = sorted(status_by_date.get(d_iso, set()))
            if s_val != ZERO and b_val == ZERO:
                reason = (
                    "Скидка отражена в отчёте услуг; "
                    "подтверждённое списание бонусов ещё не проведено."
                )
            elif s_val == ZERO and b_val != ZERO:
                reason = (
                    "Списание/возврат бонусов проведены в другую дату относительно оказания услуги."
                )
            else:
                reason = "Частичное расхождение по дате/статусу зачёта бонусов."
            by_date.append(
                {
                    "event_date": d_iso,
                    "service_discounts_rub": _to_rub_float(s_val),
                    "service_discounts_kopecks": _to_kopecks(s_val),
                    "bonus_netting_rub": _to_rub_float(b_val),
                    "bonus_netting_kopecks": _to_kopecks(b_val),
                    "diff_rub": _to_rub_float(d_val),
                    "diff_kopecks": _to_kopecks(d_val),
                    "bonus_statuses": statuses,
                    "reason": reason,
                }
            )

        summary: dict[str, Any] = {"available": True}
        for b in _BONUS_BUCKETS:
            summary[b] = {
                "amount_rub": _to_rub_float(bucket_totals[b]),
                "amount_kopecks": _to_kopecks(bucket_totals[b]),
                "count": bucket_counts[b],
            }
        summary["netting_vs_services_diff"] = {
            "service_discounts_rub": _to_rub_float(total_svc_discounts),
            "service_discounts_kopecks": _to_kopecks(total_svc_discounts),
            "bonus_netting_rub": _to_rub_float(total_bonus_netting),
            "bonus_netting_kopecks": _to_kopecks(total_bonus_netting),
            "diff_rub": _to_rub_float(total_diff),
            "diff_kopecks": _to_kopecks(total_diff),
            "by_date": by_date,
            "by_status": {
                k: {
                    "amount_rub": _to_rub_float(by_status_totals[k]),
                    "amount_kopecks": _to_kopecks(by_status_totals[k]),
                    "count": by_status_counts[k],
                }
                for k in sorted(by_status_totals)
            },
            "note": (
                "Разница между скидками в отчёте услуг и списаниями бонусов "
                "объясняется датами/статусами зачёта и не корректирует прибыль автоматически."
            ),
        }
        return summary, len(bonus_rows), len(svc_rows)

    def _load_agent_reconciliation(
        self,
        organization_id: str,
        ym_accounts: list[str],
        date_from: date,
        date_to: date,
    ) -> tuple[dict[str, Any], int]:
        if not ym_accounts:
            return {
                "status": "Не применимо",
                "months": [],
                "note": "Отчёт агента применяется только к кабинетам Яндекс Маркета.",
            }, 0

        agent_cols = self._table_columns("raw_ym_agent_reports")
        if not agent_cols:
            return {
                "status": "Нет отчётов",
                "months": [],
                "note": (
                    "Таблица raw_ym_agent_reports пока не инициализирована или отчёты не загружены."
                ),
            }, 0

        month_col = "period_month" if "period_month" in agent_cols else "month"
        if month_col not in agent_cols:
            return {
                "status": "Нет отчётов",
                "months": [],
                "note": "В raw_ym_agent_reports отсутствует колонка периода.",
            }, 0

        amount_col = (
            "payable_rub"
            if "payable_rub" in agent_cols
            else (
                "amount_kopecks"
                if "amount_kopecks" in agent_cols
                else ("amount_rub" if "amount_rub" in agent_cols else "amount")
            )
        )
        months_meta = _months_in_range(date_from, date_to)
        month_keys = [m_start.strftime("%Y-%m") for m_start, _ in months_meta]
        today_msk = datetime.now(_MOSCOW_TZ).date()

        where_parts = [
            "account_id IN {accounts:Array(String)}",
            f"{month_col} IN {{months:Array(String)}}",
        ]
        params: dict[str, Any] = {"accounts": ym_accounts, "months": month_keys}
        if "organization_id" in agent_cols:
            where_parts.append("organization_id = {oid:String}")
            params["oid"] = organization_id

        select_list = ["account_id", f"{month_col} AS period_month", f"{amount_col} AS raw_amount"]
        for opt_col in (
            "business_id",
            "contract_number",
            "received_rub",
            "returned_rub",
            "services_rub",
            "penalties_rub",
            "compensations_rub",
            "premia_rub",
            "transferred_rub",
            "label",
            "line_code",
        ):
            if opt_col in agent_cols:
                select_list.append(opt_col)

        try:
            agent_rows = self._query_dicts(
                f"SELECT {', '.join(select_list)} FROM raw_ym_agent_reports FINAL"
                f" WHERE {' AND '.join(where_parts)}",
                parameters=params,
            )
        except Exception:
            LOGGER.debug("finance_agent_reports_unavailable", exc_info=True)
            return {
                "status": "Нет отчётов",
                "months": [],
                "note": "Не удалось прочитать raw_ym_agent_reports.",
            }, 0

        if not agent_rows:
            return {
                "status": "Нет отчётов",
                "months": [],
                "note": "Отчёты агента Яндекс Маркета за выбранный период не загружены.",
            }, 0

        agent_by_month: dict[str, Decimal] = defaultdict(lambda: ZERO)
        agent_counts_by_month: dict[str, int] = defaultdict(int)
        for r in agent_rows:
            pm = str(r.get("period_month") or "").strip()[:7]
            if not pm:
                continue
            raw_amt = _to_decimal_opt(r.get("raw_amount"))
            if raw_amt is None:
                continue
            if amount_col == "amount_kopecks":
                agent_by_month[pm] += raw_amt / _HUNDRED
            else:
                agent_by_month[pm] += raw_amt
            agent_counts_by_month[pm] += 1

        month_results: list[dict[str, Any]] = []
        has_incomplete = False
        has_mismatch = False

        fin_cols = self._table_columns("raw_ym_finance")
        has_tx_src = "transaction_source" in fin_cols
        has_pay_st = "payment_status" in fin_cols
        has_svc_name = "service_name" in fin_cols

        for m_start, m_end in months_meta:
            pm = m_start.strftime("%Y-%m")
            if pm not in agent_by_month:
                continue
            is_closed = m_end < today_msk
            agent_total = agent_by_month[pm]

            sel_fin = ["event_date", "transaction_type", "service_type", "amount"]
            if has_tx_src:
                sel_fin.append("transaction_source")
            if has_pay_st:
                sel_fin.append("payment_status")
            if has_svc_name:
                sel_fin.append("service_name")
            ledger_rows = self._query_dicts(
                f"SELECT {', '.join(sel_fin)} FROM raw_ym_finance FINAL"
                " WHERE account_id IN {accounts:Array(String)}"
                " AND event_date BETWEEN {m_start:Date} AND {m_end:Date}",
                parameters={"accounts": ym_accounts, "m_start": m_start, "m_end": m_end},
            )
            covered_days: set[date] = set()
            ledger_total = ZERO
            for lr in ledger_rows:
                ev = _parse_date(lr.get("event_date"))
                if ev is not None:
                    covered_days.add(ev)
                tx_src = str(lr.get("transaction_source") or "")
                pay_st = str(lr.get("payment_status") or "")
                if classify_ym_netting_contour(tx_src, pay_st)[0] != "money":
                    continue
                svc_type = str(lr.get("service_type") or "")
                svc_name = str(lr.get("service_name") or "")
                tx_type = str(lr.get("transaction_type") or "")
                if _is_premia_row(tx_src, svc_type, svc_name, tx_type):
                    continue
                if classify_ym_finance(tx_type, f"{svc_type} {svc_name}".strip()) == "payouts":
                    continue
                ledger_total += _to_decimal_opt(lr.get("amount")) or ZERO

            expected_end = min(m_end, today_msk)
            expected_days = (expected_end - m_start).days + 1 if expected_end >= m_start else 0
            ledger_incomplete = len(ledger_rows) == 0 or len(covered_days) < expected_days

            if ledger_incomplete:
                status = "Детализация неполная"
                diff: Decimal | None = agent_total - ledger_total if ledger_rows else None
                has_incomplete = True
            else:
                diff = agent_total - ledger_total
                if abs(diff) <= _CENT_DIFF_TOLERANCE:
                    status = "Совпадает"
                else:
                    status = "Расхождение"
                    has_mismatch = True

            month_results.append(
                {
                    "period_month": pm,
                    "is_closed": is_closed,
                    "status": status,
                    "agent_report_rows": agent_counts_by_month[pm],
                    "ledger_rows": len(ledger_rows),
                    "ledger_covered_days": len(covered_days),
                    "ledger_expected_days": expected_days,
                    "agent_total_rub": _to_rub_float(agent_total),
                    "agent_total_kopecks": _to_kopecks(agent_total),
                    "ledger_total_rub": _to_rub_float(ledger_total) if ledger_rows else None,
                    "ledger_total_kopecks": _to_kopecks(ledger_total) if ledger_rows else None,
                    "diff_rub": _to_rub_float(diff),
                    "diff_kopecks": _to_kopecks(diff),
                }
            )

        if has_incomplete:
            overall_status = "Детализация неполная"
        elif has_mismatch:
            overall_status = "Расхождение"
        elif month_results:
            overall_status = "Совпадает"
        else:
            overall_status = "Нет отчётов"

        return {
            "status": overall_status,
            "months": month_results,
            "note": (
                "Сверка отчётов агента за закрытые месяцы с детализацией операций; "
                "при неполной детализации начисления не додумываются."
            ),
        }, len(agent_rows)

    def _count_raw_rows(
        self, table: str, accounts: list[str], date_col: str, date_from: date, date_to: date
    ) -> int:
        if not accounts or not self._table_columns(table):
            return 0
        try:
            res = self._ch.query(
                f"SELECT count() FROM {table} FINAL"
                " WHERE account_id IN {accounts:Array(String)}"
                f" AND {date_col} BETWEEN {{date_from:Date}} AND {{date_to:Date}}",
                parameters={"accounts": accounts, "date_from": date_from, "date_to": date_to},
            ).result_rows
            return int(res[0][0]) if res else 0
        except Exception:
            return 0

    def _compute_profit_before_tax(
        self,
        organization_id: str,
        date_from: date,
        date_to: date,
        marketplace: str,
        account_id: str,
        fulfillment_model: str,
    ) -> Decimal | None:
        try:
            pnl = DailyPnlService(self._ch, organization_id).build(
                date_from,
                date_to,
                marketplace=marketplace,
                account_id=account_id,
                fulfillment_model=fulfillment_model,
            )
        except Exception:
            LOGGER.debug("finance_summary_profit_unavailable", exc_info=True)
            return None
        if not pnl.get("profit_available") or pnl.get("finance_status") != "complete":
            return None
        items = pnl.get("items") or []
        if not items:
            return None
        total = ZERO
        for item in items:
            bt = item.get("before_tax")
            if bt is None:
                return None
            total += safe_decimal(bt)
        return total

    def summary(
        self,
        organization_id: str,
        date_from: date,
        date_to: date,
        marketplace: str | None = None,
        account_id: str | None = None,
        fulfillment_model: str = "",
        recognition_mode: str = "operations",
    ) -> dict[str, Any]:
        mode = recognition_mode if recognition_mode in _VALID_RECOGNITION_MODES else "operations"
        mp_filter = (marketplace or "").strip().lower()
        aid_filter = (account_id or "").strip()
        accounts = self._resolve_accounts(organization_id, mp_filter, aid_filter)

        wb_accounts = [aid for mp, aid in accounts if mp == "wb"]
        ozon_accounts = [aid for mp, aid in accounts if mp == "ozon"]
        ym_accounts = [aid for mp, aid in accounts if mp == "ym"]

        mart_rows = self._load_mart_daily(accounts, date_from, date_to, fulfillment_model)
        (
            last_attempt_at,
            last_complete_import_at,
            worst_run_status,
            ingestion_stats_by_mp,
        ) = self._load_ingestion_health_with_stats(accounts)

        # Aggregate mart metrics per day, category, and marketplace.
        covered_days: set[date] = set()
        cat_totals: dict[str, Decimal] = {cat: ZERO for cat in FINANCE_CATEGORIES}
        net_accrued_total: Decimal | None = None
        by_mp_net: dict[str, Decimal] = defaultdict(lambda: ZERO)
        by_mp_days: dict[str, set[date]] = defaultdict(set)
        by_mp_mart_payouts: dict[str, Decimal | None] = {}
        by_mp_opening: dict[str, Decimal | None] = {}
        by_mp_closing: dict[str, Decimal | None] = {}
        by_acc_opening: dict[tuple[str, str], Decimal] = {}
        by_acc_closing: dict[tuple[str, str], Decimal] = {}
        wb_for_withdraw_by_acc: dict[str, Decimal] = {}
        wb_for_withdraw: Decimal | None = None

        for r in mart_rows:
            day = _parse_date(r.get("day"))
            mp = str(r.get("marketplace") or "")
            acc = str(r.get("account_id") or "")
            if day is not None:
                covered_days.add(day)
                by_mp_days[mp].add(day)
            for cat in FINANCE_CATEGORIES:
                cat_totals[cat] += _to_decimal_opt(r.get(cat)) or ZERO
            na = _to_decimal_opt(r.get("net_accrued"))
            if na is not None:
                net_accrued_total = (net_accrued_total or ZERO) + na
                by_mp_net[mp] += na
            p_val = _to_decimal_opt(r.get("payouts"))
            if p_val is not None:
                by_mp_mart_payouts[mp] = (by_mp_mart_payouts.get(mp) or ZERO) + p_val
            op_val = _to_decimal_opt(r.get("opening_balance"))
            if op_val is not None and (mp, acc) not in by_acc_opening:
                by_acc_opening[(mp, acc)] = op_val
            cl_val = _to_decimal_opt(r.get("closing_balance"))
            if cl_val is not None:
                by_acc_closing[(mp, acc)] = cl_val
            fw_val = _to_decimal_opt(r.get("for_withdraw"))
            if fw_val is not None:
                wb_for_withdraw_by_acc[acc] = fw_val

        for (mp_k, _acc_k), val in by_acc_opening.items():
            by_mp_opening[mp_k] = (by_mp_opening.get(mp_k) or ZERO) + val
        for (mp_k, _acc_k), val in by_acc_closing.items():
            by_mp_closing[mp_k] = (by_mp_closing.get(mp_k) or ZERO) + val
        if wb_for_withdraw_by_acc:
            wb_for_withdraw = sum(wb_for_withdraw_by_acc.values(), ZERO)

        # Load YM bank orders & raw rows (with lookback so single-day queries capture bank orders).
        ym_bank_orders, ym_raw_rows, ym_bo_table_rows = self._load_ym_bank_orders_and_raw(
            ym_accounts, date_from, date_to
        )
        # Load Ozon payouts & balances.
        ozon_payouts, ozon_balances, ozon_balance_rows = self._load_ozon_payouts_and_balances(
            ozon_accounts, date_from, date_to
        )
        # Combine payouts across all marketplaces and deduplicate.
        all_payouts = _dedupe_bank_orders([*ym_bank_orders, *ozon_payouts])

        # Compute payouts total (None when unknown — NEVER fake 0!).
        payout_known_by_mp: dict[str, bool] = {}
        payouts_total: Decimal | None = None
        if ym_accounts:
            ym_bo_amounts = [
                _to_decimal_opt(o.get("amount_rub"))
                for o in ym_bank_orders
                if o.get("amount_rub") is not None
            ]
            if ym_bo_amounts:
                payouts_total = (payouts_total or ZERO) + sum(
                    (a for a in ym_bo_amounts if a is not None), ZERO
                )
                payout_known_by_mp["ym"] = True
            elif by_mp_mart_payouts.get("ym") is not None:
                payouts_total = (payouts_total or ZERO) + (by_mp_mart_payouts["ym"] or ZERO)
                payout_known_by_mp["ym"] = True
            elif ym_raw_rows:
                # YM period covered by ledger with no bank orders issued on those days.
                payouts_total = (payouts_total or ZERO) + ZERO
                payout_known_by_mp["ym"] = True
            else:
                payout_known_by_mp["ym"] = False
        if ozon_accounts:
            if ozon_balances:
                ozon_p_sum = sum((b["payouts"] or ZERO for b in ozon_balances.values()), ZERO)
                payouts_total = (payouts_total or ZERO) + ozon_p_sum
                payout_known_by_mp["ozon"] = True
            elif by_mp_mart_payouts.get("ozon") is not None:
                payouts_total = (payouts_total or ZERO) + (by_mp_mart_payouts["ozon"] or ZERO)
                payout_known_by_mp["ozon"] = True
            else:
                payout_known_by_mp["ozon"] = False
        if wb_accounts:
            if by_mp_mart_payouts.get("wb") is not None:
                payouts_total = (payouts_total or ZERO) + (by_mp_mart_payouts["wb"] or ZERO)
                payout_known_by_mp["wb"] = True
            else:
                payout_known_by_mp["wb"] = False
        all_mps_payout_known = bool(payout_known_by_mp) and all(payout_known_by_mp.values())
        if not any(payout_known_by_mp.values()):
            payouts_total = None

        # Debt delta = net_accrued - payouts (only when ALL active marketplaces have known payouts).
        debt_delta: Decimal | None = (
            (net_accrued_total - payouts_total)
            if (
                net_accrued_total is not None and payouts_total is not None and all_mps_payout_known
            )
            else None
        )

        # Opening & closing balance (None whenever opening balance is unknown!).
        # In mixed mode (or WB/YM without opening balance snapshot), never invent opening=0.
        opening_balance: Decimal | None = None
        closing_balance: Decimal | None = None
        if ozon_accounts and not wb_accounts and not ym_accounts:
            openings = [b["opening"] for b in ozon_balances.values() if b["opening"] is not None]
            if openings:
                opening_balance = sum(openings, ZERO)
                closings = [
                    b["closing"] for b in ozon_balances.values() if b["closing"] is not None
                ]
                if len(closings) == len(ozon_balances) and closings:
                    closing_balance = sum(closings, ZERO)
                elif debt_delta is not None:
                    closing_balance = opening_balance + debt_delta
            elif (ozon_open := by_mp_opening.get("ozon")) is not None:
                opening_balance = ozon_open
                ozon_close = by_mp_closing.get("ozon")
                closing_balance = (
                    ozon_close
                    if ozon_close is not None
                    else (ozon_open + debt_delta if debt_delta is not None else None)
                )

        # Bonuses & agent reconciliation (YM contour, explicit N/A for WB/Ozon).
        bonuses, bonus_rows_cnt, svc_rows_cnt = self._load_ym_bonuses(
            ym_accounts, date_from, date_to, ym_raw_rows
        )
        agent_reconciliation, agent_rows_cnt = self._load_agent_reconciliation(
            organization_id, ym_accounts, date_from, date_to
        )

        # Count WB/Ozon raw rows for ingestion counters.
        wb_report_rows = self._count_raw_rows(
            "raw_wb_sales_report", wb_accounts, "day", date_from, date_to
        )
        ozon_accrual_rows = self._count_raw_rows(
            "raw_ozon_accrual_snapshots", ozon_accounts, "operation_day", date_from, date_to
        )

        # Coverage status.
        missing_intervals = _missing_intervals(date_from, date_to, covered_days)
        covered_from = min(covered_days).isoformat() if covered_days else None
        covered_to = max(covered_days).isoformat() if covered_days else None
        total_days = (date_to - date_from).days + 1 if date_from <= date_to else 0

        active_mp_codes = [
            mp_code
            for mp_code, accs in (("ym", ym_accounts), ("wb", wb_accounts), ("ozon", ozon_accounts))
            if accs
        ]
        any_mp_incomplete = any(
            len(by_mp_days.get(mp_code, set())) < total_days for mp_code in active_mp_codes
        )

        if not covered_days:
            if worst_run_status == "rate_limited":
                finance_status = "rate_limited"
            elif worst_run_status == "failed":
                finance_status = "error"
            else:
                finance_status = "missing"
        elif missing_intervals or len(covered_days) < total_days or any_mp_incomplete:
            finance_status = "rate_limited" if worst_run_status == "rate_limited" else "partial"
        else:
            finance_status = "complete"

        effective_net: Decimal | None = (
            payouts_total
            if mode == "bank_orders" and payouts_total is not None
            else net_accrued_total
        )

        profit_before_tax = (
            self._compute_profit_before_tax(
                organization_id, date_from, date_to, mp_filter, aid_filter, fulfillment_model
            )
            if finance_status == "complete"
            else None
        )

        if finance_status == "complete" and not missing_intervals:
            if closing_balance is not None and payouts_total is not None:
                confirmation_status = "confirmed"
            elif payouts_total is not None or net_accrued_total is not None:
                confirmation_status = "estimated"
            else:
                confirmation_status = "unconfirmed"
        elif finance_status in {"partial", "rate_limited"}:
            confirmation_status = "estimated"
        else:
            confirmation_status = "unconfirmed"

        by_marketplace: dict[str, dict[str, Any]] = {}
        for mp, _aid in accounts:
            if mp in by_marketplace:
                continue
            mp_days = by_mp_days.get(mp, set())
            mp_net = by_mp_net.get(mp) if mp_days else None
            mp_payouts: Decimal | None = None
            if mp == "ym":
                ym_p = [
                    _to_decimal_opt(o.get("amount_rub"))
                    for o in ym_bank_orders
                    if o.get("amount_rub") is not None
                ]
                mp_payouts = (
                    sum((a for a in ym_p if a is not None), ZERO)
                    if ym_p
                    else (by_mp_mart_payouts.get("ym") if mp_days else None)
                )
            elif mp == "ozon" and ozon_balances:
                mp_payouts = sum((b["payouts"] or ZERO for b in ozon_balances.values()), ZERO)
            elif mp == "wb":
                mp_payouts = by_mp_mart_payouts.get("wb")
            by_marketplace[mp] = {
                "covered_days": len(mp_days),
                **_money_fields("net_accrued", mp_net),
                **_money_fields("payouts", mp_payouts),
            }

        ingestion_stats_totals: dict[str, Any] = {}
        rejected_reasons_total: dict[str, int] = {}
        for mp_stats in ingestion_stats_by_mp.values():
            for k, v in mp_stats.items():
                if k == "rejected_reasons" and isinstance(v, dict):
                    for rk, rv in v.items():
                        rejected_reasons_total[rk] = rejected_reasons_total.get(rk, 0) + int(
                            rv or 0
                        )
                elif isinstance(v, bool):
                    continue
                elif isinstance(v, int | float):
                    ingestion_stats_totals[k] = ingestion_stats_totals.get(k, 0) + int(v)
        if rejected_reasons_total:
            ingestion_stats_totals["rejected_reasons"] = rejected_reasons_total

        return {
            "requested_from": date_from.isoformat(),
            "requested_to": date_to.isoformat(),
            "covered_from": covered_from,
            "covered_to": covered_to,
            "missing_intervals": missing_intervals,
            "timezone": _MOSCOW_TZ_NAME,
            "recognition_mode": mode,
            "fulfillment_model": fulfillment_model,
            "last_attempt_at": last_attempt_at,
            "last_complete_import_at": last_complete_import_at,
            "finance_status": finance_status,
            "confirmation_status": confirmation_status,
            "ingestion_counters": {
                "mart_rows": len(mart_rows),
                "ym_finance_rows": len(ym_raw_rows),
                "ym_bonus_rows": bonus_rows_cnt,
                "ym_service_rows": svc_rows_cnt,
                "ym_bank_order_rows": ym_bo_table_rows,
                "ym_agent_report_rows": agent_rows_cnt,
                "wb_report_rows": wb_report_rows,
                "ozon_balance_rows": ozon_balance_rows,
                "ozon_accrual_rows": ozon_accrual_rows,
                "by_marketplace": ingestion_stats_by_mp,
                "ingestion_stats": ingestion_stats_totals,
            },
            **_money_fields("net_accrued", effective_net),
            **_money_fields("payouts", payouts_total),
            **_money_fields("debt_delta", debt_delta),
            **_money_fields("opening_balance", opening_balance),
            **_money_fields("closing_balance", closing_balance),
            **_money_fields("for_withdraw", wb_for_withdraw),
            **_money_fields("profit_before_tax", profit_before_tax),
            "categories": {
                cat: {
                    "amount_rub": _to_rub_float(cat_totals[cat]) if covered_days else None,
                    "amount_kopecks": _to_kopecks(cat_totals[cat]) if covered_days else None,
                }
                for cat in FINANCE_CATEGORIES
            },
            "by_marketplace": by_marketplace,
            "payouts": all_payouts,
            "bonuses": bonuses,
            "agent_reconciliation": agent_reconciliation,
        }

    def operations(
        self,
        organization_id: str,
        date_from: date,
        date_to: date,
        marketplace: str | None = None,
        account_id: str | None = None,
        category: str | None = None,
        limit: int = 500,
        offset: int = 0,
    ) -> dict[str, Any]:
        mp_filter = (marketplace or "").strip().lower()
        aid_filter = (account_id or "").strip()
        cat_filter = (category or "").strip().lower()
        accounts = self._resolve_accounts(organization_id, mp_filter, aid_filter)

        wb_accounts = [aid for mp, aid in accounts if mp == "wb"]
        ozon_accounts = [aid for mp, aid in accounts if mp == "ozon"]
        ym_accounts = [aid for mp, aid in accounts if mp == "ym"]

        items: list[dict[str, Any]] = []

        # 1. Yandex Market: money contour + bonus contour.
        if ym_accounts:
            fin_cols = self._table_columns("raw_ym_finance")
            if fin_cols:
                extra_cols = [
                    c
                    for c in (
                        "transaction_source",
                        "payment_status",
                        "service_name",
                        "bank_order_id",
                        "bank_order_date",
                    )
                    if c in fin_cols
                ]
                select_cols = [
                    "account_id",
                    "transaction_id",
                    "event_date",
                    "order_id",
                    "offer_id",
                    "transaction_type",
                    "service_type",
                    "amount",
                    "payload",
                    *extra_cols,
                ]
                try:
                    rows = self._query_dicts(
                        f"SELECT {', '.join(select_cols)} FROM raw_ym_finance FINAL"
                        " WHERE account_id IN {accounts:Array(String)}"
                        " AND event_date BETWEEN {date_from:Date} AND {date_to:Date}",
                        parameters={
                            "accounts": ym_accounts,
                            "date_from": date_from,
                            "date_to": date_to,
                        },
                    )
                    for r in rows:
                        payload = _parse_json(r.get("payload"))
                        tx_type = str(r.get("transaction_type") or "")
                        svc_type = str(r.get("service_type") or "")
                        svc_name = str(r.get("service_name") or "")
                        tx_src = str(r.get("transaction_source") or "")
                        pay_st = str(r.get("payment_status") or "")
                        contour, _ = classify_ym_netting_contour(tx_src, pay_st)
                        is_premia = _is_premia_row(tx_src, svc_type, svc_name, tx_type)
                        cat = (
                            "premia"
                            if is_premia
                            else classify_ym_finance(tx_type, f"{svc_type} {svc_name}".strip())
                        )
                        participates = contour == "money" and cat not in {"payouts", "premia"}
                        amt = _to_decimal_opt(r.get("amount"))
                        bo_id = _normalize_str_id(
                            r.get("bank_order_id")
                            or _first_present(payload, _YM_BANK_ORDER_ID_KEYS)
                        )
                        bo_date = _parse_date(
                            r.get("bank_order_date")
                            or _first_present(payload, _YM_BANK_ORDER_DATE_KEYS)
                        )
                        ev_date = _parse_date(r.get("event_date"))
                        order_id = _normalize_str_id(
                            r.get("order_id") or _first_present(payload, _YM_ORDER_ID_KEYS)
                        )
                        sku = _normalize_str_id(
                            r.get("offer_id") or _first_present(payload, _YM_OFFER_ID_KEYS)
                        )
                        items.append(
                            {
                                "marketplace": "ym",
                                "account_id": str(r.get("account_id") or ""),
                                "operation_id": str(r.get("transaction_id") or ""),
                                "order_id": order_id,
                                "sku": sku,
                                "event_date": ev_date.isoformat() if ev_date else "",
                                "category": cat,
                                "source": "raw_ym_finance",
                                "status": pay_st or contour,
                                **_money_fields("amount", amt),
                                "bank_order_id": bo_id,
                                "bank_order_date": bo_date.isoformat() if bo_date else None,
                                "participates_in_accrual": participates,
                                "description": (svc_name or svc_type or tx_type).strip(),
                            }
                        )
                except Exception:
                    LOGGER.debug("finance_ops_ym_raw_unavailable", exc_info=True)

            bonus_cols = self._table_columns("raw_ym_netting_bonuses")
            if bonus_cols:
                try:
                    b_rows = self._query_dicts(
                        "SELECT account_id, transaction_id, event_date, order_id, offer_id,"
                        " transaction_type, transaction_source, payment_status, bonus_status,"
                        " service_name, amount, payload, bonus_account_year_month"
                        " FROM raw_ym_netting_bonuses FINAL"
                        " WHERE account_id IN {accounts:Array(String)}"
                        " AND event_date BETWEEN {date_from:Date} AND {date_to:Date}",
                        parameters={
                            "accounts": ym_accounts,
                            "date_from": date_from,
                            "date_to": date_to,
                        },
                    )
                    for r in distinct_bonus_rows(b_rows):
                        ev_date = _parse_date(r.get("event_date"))
                        amt = _to_decimal_opt(r.get("amount"))
                        bucket = _classify_bonus_bucket(r)
                        items.append(
                            {
                                "marketplace": "ym",
                                "account_id": str(r.get("account_id") or ""),
                                "operation_id": str(r.get("transaction_id") or ""),
                                "order_id": _normalize_str_id(r.get("order_id")),
                                "sku": _normalize_str_id(r.get("offer_id")),
                                "event_date": ev_date.isoformat() if ev_date else "",
                                "category": f"bonus_{bucket}",
                                "source": "raw_ym_netting_bonuses",
                                "status": str(
                                    r.get("bonus_status") or r.get("payment_status") or bucket
                                ),
                                **_money_fields("amount", amt),
                                "bank_order_id": None,
                                "bank_order_date": None,
                                "participates_in_accrual": False,
                                "description": str(
                                    r.get("service_name")
                                    or r.get("transaction_source")
                                    or r.get("transaction_type")
                                    or ""
                                ).strip(),
                            }
                        )
                except Exception:
                    LOGGER.debug("finance_ops_ym_bonuses_unavailable", exc_info=True)

        # 2. Wildberries: raw_wb_sales_report.
        if wb_accounts and self._table_columns("raw_wb_sales_report"):
            try:
                wb_rows = self._query_dicts(
                    "SELECT account_id, rrd_id, report_id, day, nm_id, doc_type, oper_name,"
                    " sales, returns, commission, acquiring, logistics, reverse_logistics,"
                    " storage, acceptance, penalties, other, net_accrued, payload"
                    " FROM raw_wb_sales_report FINAL"
                    " WHERE account_id IN {accounts:Array(String)}"
                    " AND day BETWEEN {date_from:Date} AND {date_to:Date}",
                    parameters={
                        "accounts": wb_accounts,
                        "date_from": date_from,
                        "date_to": date_to,
                    },
                )
                for r in wb_rows:
                    payload = _parse_json(r.get("payload"))
                    ev_date = _parse_date(r.get("day"))
                    amt = _to_decimal_opt(r.get("net_accrued"))
                    order_id = _normalize_str_id(payload.get("srid") or r.get("rrd_id"))
                    sku = _normalize_str_id(r.get("nm_id") or payload.get("sa_name"))
                    items.append(
                        {
                            "marketplace": "wb",
                            "account_id": str(r.get("account_id") or ""),
                            "operation_id": str(r.get("rrd_id") or ""),
                            "order_id": order_id,
                            "sku": sku,
                            "event_date": ev_date.isoformat() if ev_date else "",
                            "category": _wb_row_category(r),
                            "source": "raw_wb_sales_report",
                            "status": "confirmed",
                            **_money_fields("amount", amt),
                            "bank_order_id": None,
                            "bank_order_date": None,
                            "participates_in_accrual": True,
                            "description": str(
                                r.get("oper_name") or r.get("doc_type") or ""
                            ).strip(),
                        }
                    )
            except Exception:
                LOGGER.debug("finance_ops_wb_unavailable", exc_info=True)

        # 3. Ozon: prefer active accrual snapshots per account, fallback to finance_ops.
        if ozon_accounts:
            ozon_snapshot_accounts: set[str] = set()
            if self._table_columns("raw_ozon_accrual_snapshots"):
                try:
                    oz_rows = self._query_dicts(
                        "SELECT account_id, accrual_id, component_key, operation_day,"
                        " service_group, operation_type, offer_id, sku, amount, source, payload"
                        " FROM raw_ozon_accrual_snapshots FINAL"
                        " WHERE account_id IN {accounts:Array(String)}"
                        " AND operation_day BETWEEN {date_from:Date} AND {date_to:Date}",
                        parameters={
                            "accounts": ozon_accounts,
                            "date_from": date_from,
                            "date_to": date_to,
                        },
                    )
                    if oz_rows:
                        for r in oz_rows:
                            acc_s = str(r.get("account_id") or "")
                            if acc_s:
                                ozon_snapshot_accounts.add(acc_s)
                            payload = _parse_json(r.get("payload"))
                            ev_date = _parse_date(r.get("operation_day"))
                            amt = _to_decimal_opt(r.get("amount"))
                            posting = payload.get("posting")
                            posting_num = (
                                posting.get("posting_number")
                                if isinstance(posting, dict)
                                else payload.get("posting_number")
                            )
                            items.append(
                                {
                                    "marketplace": "ozon",
                                    "account_id": acc_s,
                                    "operation_id": str(
                                        r.get("component_key") or r.get("accrual_id") or ""
                                    ),
                                    "order_id": _normalize_str_id(
                                        posting_num or r.get("accrual_id")
                                    ),
                                    "sku": _normalize_str_id(r.get("offer_id") or r.get("sku")),
                                    "event_date": ev_date.isoformat() if ev_date else "",
                                    "category": str(r.get("service_group") or "other").lower(),
                                    "source": str(r.get("source") or "raw_ozon_accrual_snapshots"),
                                    "status": "confirmed",
                                    **_money_fields("amount", amt),
                                    "bank_order_id": None,
                                    "bank_order_date": None,
                                    "participates_in_accrual": True,
                                    "description": str(r.get("operation_type") or "").strip(),
                                }
                            )
                except Exception:
                    LOGGER.debug("finance_ops_ozon_accruals_unavailable", exc_info=True)

            fallback_ozon_accounts = [a for a in ozon_accounts if a not in ozon_snapshot_accounts]
            if fallback_ozon_accounts and self._table_columns("raw_ozon_finance_ops"):
                try:
                    ops_rows = self._query_dicts(
                        "SELECT account_id, operation_id, operation_ts, type, amount, payload"
                        " FROM raw_ozon_finance_ops FINAL"
                        " WHERE account_id IN {accounts:Array(String)}"
                        " AND toDate(operation_ts, 'Europe/Moscow')"
                        "     BETWEEN {date_from:Date} AND {date_to:Date}",
                        parameters={
                            "accounts": fallback_ozon_accounts,
                            "date_from": date_from,
                            "date_to": date_to,
                        },
                    )
                    for r in ops_rows:
                        payload = _parse_json(r.get("payload"))
                        op_ts = r.get("operation_ts")
                        ev_date = (
                            op_ts.astimezone(_MOSCOW_TZ).date()
                            if isinstance(op_ts, datetime) and op_ts.tzinfo is not None
                            else _parse_date(op_ts)
                        )
                        amt = _to_decimal_opt(r.get("amount"))
                        posting = payload.get("posting")
                        posting_num = (
                            posting.get("posting_number")
                            if isinstance(posting, dict)
                            else payload.get("posting_number")
                        )
                        items.append(
                            {
                                "marketplace": "ozon",
                                "account_id": str(r.get("account_id") or ""),
                                "operation_id": str(r.get("operation_id") or ""),
                                "order_id": _normalize_str_id(posting_num),
                                "sku": _normalize_str_id(payload.get("sku")),
                                "event_date": ev_date.isoformat() if ev_date else "",
                                "category": str(r.get("type") or "other").lower(),
                                "source": "raw_ozon_finance_ops",
                                "status": "confirmed",
                                **_money_fields("amount", amt),
                                "bank_order_id": None,
                                "bank_order_date": None,
                                "participates_in_accrual": True,
                                "description": str(r.get("type") or "").strip(),
                            }
                        )
                except Exception:
                    LOGGER.debug("finance_ops_ozon_legacy_unavailable", exc_info=True)

        if cat_filter:
            items = [i for i in items if str(i.get("category") or "").lower() == cat_filter]

        items.sort(
            key=lambda i: (
                str(i.get("event_date") or ""),
                str(i.get("marketplace") or ""),
                str(i.get("account_id") or ""),
                str(i.get("operation_id") or ""),
            ),
            reverse=True,
        )
        total = len(items)
        safe_limit = max(1, min(limit, 5000))
        safe_offset = max(0, offset)
        page = items[safe_offset : safe_offset + safe_limit]
        has_more = safe_offset + safe_limit < total
        return {
            "from": date_from.isoformat(),
            "to": date_to.isoformat(),
            "timezone": _MOSCOW_TZ_NAME,
            "total": total,
            "items": page,
            "pagination": {
                "limit": safe_limit,
                "offset": safe_offset,
                "returned": len(page),
                "next_offset": (safe_offset + safe_limit) if has_more else None,
                "has_more": has_more,
            },
        }

    def import_agent_report(
        self,
        organization_id: str,
        account_id: str,
        content: bytes,
        period_month: str = "",
    ) -> dict[str, Any]:
        """Parse a YM agent report XLSX and insert rows into ``raw_ym_agent_reports``."""
        if not content:
            raise ValueError("Файл отчёта агента пустой")
        if period_month and not _MONTH_RE.fullmatch(period_month.strip()):
            raise ValueError("period_month должен быть в формате YYYY-MM")
        ensure_account_access(self._ch, organization_id, "ym", account_id)

        try:
            from collectors.ym.parsers import parse_ym_agent_report_xlsx
        except ImportError as exc:
            raise NotImplementedError(
                "Парсер отчёта агента Яндекс Маркета "
                "(parse_ym_agent_report_xlsx) ещё не установлен."
            ) from exc

        parsed = parse_ym_agent_report_xlsx(
            content,
            organization_id=organization_id,
            account_id=account_id,
            period_month=period_month.strip(),
        )
        if not parsed:
            return {
                "status": "empty",
                "organization_id": organization_id,
                "account_id": account_id,
                "period_month": period_month.strip(),
                "rows_inserted": 0,
                "periods": [],
            }
        parsed_rows = [parsed] if isinstance(parsed, dict) else list(parsed)

        table_cols = self._table_columns("raw_ym_agent_reports")
        available_cols = table_cols or set(_AGENT_REPORT_DEFAULT_COLUMNS)
        first_row_keys = set(parsed_rows[0].keys())
        insert_cols = [c for c in parsed_rows[0] if c in available_cols]
        if not insert_cols:
            raise RuntimeError(
                "Схема raw_ym_agent_reports не совпадает с полями парсера: "
                f"{sorted(first_row_keys)}"
            )
        data = [[row.get(c) for c in insert_cols] for row in parsed_rows]
        self._ch.insert("raw_ym_agent_reports", data, column_names=insert_cols)

        periods = sorted(
            {
                str(r.get("period_month") or r.get("month") or period_month.strip())
                for r in parsed_rows
                if r.get("period_month") or r.get("month") or period_month.strip()
            }
        )
        response: dict[str, Any] = {
            "status": "imported",
            "organization_id": organization_id,
            "account_id": account_id,
            "period_month": period_month.strip() or (periods[0] if periods else ""),
            "rows_inserted": len(parsed_rows),
            "periods": periods,
        }
        if isinstance(parsed, dict):
            payable_dec = _to_decimal_opt(parsed.get("payable_rub"))
            transferred_dec = _to_decimal_opt(parsed.get("transferred_rub"))
            response.update(
                {
                    "business_id": str(parsed.get("business_id") or ""),
                    "contract_number": str(parsed.get("contract_number") or ""),
                    "source_checksum": str(parsed.get("source_checksum") or ""),
                    **_money_fields("payable", payable_dec),
                    **_money_fields("transferred", transferred_dec),
                }
            )
        return response
