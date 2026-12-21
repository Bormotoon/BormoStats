"""Management Balance Sheet (Управленческий баланс) and P&L ↔ DDS ↔ Balance reconciliation."""

from __future__ import annotations

import calendar
import io
import re
import zipfile
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from xml.sax.saxutils import escape as xml_escape
from zoneinfo import ZoneInfo

import clickhouse_connect
import structlog
from app.db.ch import PARTITION_LOCAL_FINAL, insert_values_sql, utc_now
from app.models.balance import (
    AssetsSection,
    BalanceHistoryResponse,
    BalanceSheetResponse,
    BalanceSnapshotRow,
    CapitalKpisSection,
    EquitySection,
    InventoryBreakdown,
    InventoryMarketplaceDetail,
    LiabilitiesSection,
    MarketplaceOrAll,
    ReceivableAccountDetail,
    ReceivableBreakdown,
    ReconciliationCheck,
    ReconciliationSection,
)
from app.models.pnl import PnlRow
from app.services.pnl_service import PnlService
from app.services.tenancy import filter_active_accounts

from common.decimal_utils import CENT, ZERO, safe_decimal
from common.financing_math import build_repayment_schedule, remaining_principal_as_of

LOGGER = structlog.get_logger(__name__)

_MSK = ZoneInfo("Europe/Moscow")
_HUNDRED = Decimal("100")
_TWELVE = Decimal("12")
_VALID_MPS = frozenset({"wb", "ozon", "ym"})
_MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
_TAX_CATEGORIES = frozenset({"tax", "taxes", "налоги", "налог"})
_VAT_CATEGORIES = frozenset({"vat", "ндс"})

_SNAPSHOT_COLUMNS: tuple[tuple[str, str], ...] = (
    ("snapshot_month", "Date"),
    ("organization_id", "String"),
    ("cash_rub", "Float64"),
    ("receivable_wb_rub", "Float64"),
    ("receivable_ozon_rub", "Float64"),
    ("receivable_ym_rub", "Float64"),
    ("receivable_total_rub", "Float64"),
    ("inventory_mp_rub", "Float64"),
    ("inventory_own_rub", "Float64"),
    ("inventory_in_transit_rub", "Float64"),
    ("inventory_total_rub", "Float64"),
    ("total_assets_rub", "Float64"),
    ("loans_principal_rub", "Float64"),
    ("tax_accrued_rub", "Float64"),
    ("tax_paid_rub", "Float64"),
    ("tax_payable_rub", "Float64"),
    ("vat_payable_rub", "Float64"),
    ("accounts_payable_rub", "Float64"),
    ("total_liabilities_rub", "Float64"),
    ("equity_rub", "Float64"),
    ("revenue_12m_rub", "Float64"),
    ("ebitda_12m_rub", "Float64"),
    ("net_profit_12m_rub", "Float64"),
    ("ebitda_multiplier", "Float64"),
    ("valuation_rub", "Float64"),
    ("headcount", "UInt32"),
    ("profit_per_employee_rub", "Nullable(Float64)"),
    ("payroll_per_employee_rub", "Nullable(Float64)"),
    ("credit_load_pct", "Nullable(Float64)"),
    ("equity_mom_growth_pct", "Nullable(Float64)"),
    ("reconciliation_diff_rub", "Float64"),
    ("snapshot_payload_json", "String"),
    ("updated_at", "DateTime"),
)

_SNAPSHOT_INSERT = insert_values_sql("mrt_balance_sheet_monthly", _SNAPSHOT_COLUMNS)


def _d(value: Any) -> Decimal:
    if value is None or isinstance(value, bool):
        return ZERO
    return safe_decimal(value)


def _q2(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def _r2(value: Decimal) -> float:
    return float(_q2(value))


def _r2_opt(value: Decimal | None) -> float | None:
    if value is None:
        return None
    return float(_q2(value))


def _to_date(value: Any) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    raw = str(value).strip()
    if not raw:
        return None
    try:
        return date.fromisoformat(raw[:10])
    except ValueError:
        return None


def _month_end(year: int, month: int) -> date:
    return date(year, month, calendar.monthrange(year, month)[1])


def _period_month_last_day(period_month: str) -> date | None:
    raw = period_month.strip()[:7]
    if not _MONTH_RE.fullmatch(raw):
        return None
    y, m = map(int, raw.split("-"))
    return _month_end(y, m)


def _shift_month_start(anchor: date, delta_months: int) -> date:
    total = (anchor.year * 12 + (anchor.month - 1)) + delta_months
    y, m_zero = divmod(total, 12)
    return date(y, m_zero + 1, 1)


def _norm_mp(marketplace: str | None) -> str:
    raw = (marketplace or "").strip().lower()
    if raw in ("", "all"):
        return ""
    return raw


def _mp_label(mp: str) -> str:
    if mp == "wb":
        return "Wildberries"
    if mp == "ozon":
        return "Ozon"
    if mp == "ym":
        return "Яндекс Маркет"
    return mp.upper() if mp else "Организация"


def _col_letter(col_idx: int) -> str:
    result = ""
    n = col_idx
    while n > 0:
        n, rem = divmod(n - 1, 26)
        result = chr(65 + rem) + result
    return result


def _sanitize_xml_text(text: str) -> str:
    return "".join(
        ch
        for ch in text
        if ch in ("\t", "\n", "\r") or 0x20 <= ord(ch) <= 0xD7FF or 0xE000 <= ord(ch) <= 0xFFFD
    )


def _build_xlsx_stdlib(sheets: list[tuple[str, list[list[Any]]]]) -> bytes:
    """Build a valid multi-sheet OOXML .xlsx archive using only Python stdlib."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        sheet_overrides = "".join(
            f'<Override PartName="/xl/worksheets/sheet{i}.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.'
            'spreadsheetml.worksheet+xml"/>'
            for i in range(1, len(sheets) + 1)
        )
        content_types = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" '
            'ContentType="application/vnd.openxmlformats-officedocument.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.'
            'spreadsheetml.sheet.main+xml"/>'
            f"{sheet_overrides}"
            "</Types>"
        )
        zf.writestr("[Content_Types].xml", content_types.encode("utf-8"))

        root_rels = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/'
            'officeDocument" Target="xl/workbook.xml"/>'
            "</Relationships>"
        )
        zf.writestr("_rels/.rels", root_rels.encode("utf-8"))

        wb_sheets = "".join(
            f'<sheet name="{xml_escape(_sanitize_xml_text(title[:31]))}" '
            f'sheetId="{i}" r:id="rId{i}"/>'
            for i, (title, _rows) in enumerate(sheets, start=1)
        )
        workbook_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            f"<sheets>{wb_sheets}</sheets>"
            "</workbook>"
        )
        zf.writestr("xl/workbook.xml", workbook_xml.encode("utf-8"))

        wb_rels_items = "".join(
            f'<Relationship Id="rId{i}" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
            f'Target="worksheets/sheet{i}.xml"/>'
            for i in range(1, len(sheets) + 1)
        )
        wb_rels = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f"{wb_rels_items}"
            "</Relationships>"
        )
        zf.writestr("xl/_rels/workbook.xml.rels", wb_rels.encode("utf-8"))

        for i, (_title, rows) in enumerate(sheets, start=1):
            row_parts: list[str] = []
            for r_idx, row in enumerate(rows, start=1):
                cell_parts: list[str] = []
                for c_idx, val in enumerate(row, start=1):
                    ref = f"{_col_letter(c_idx)}{r_idx}"
                    if val is None:
                        continue
                    if isinstance(val, bool):
                        cell_parts.append(f'<c r="{ref}" t="b"><v>{1 if val else 0}</v></c>')
                    elif isinstance(val, (int, float, Decimal)):
                        cell_parts.append(f'<c r="{ref}" t="n"><v>{val}</v></c>')
                    else:
                        txt = xml_escape(_sanitize_xml_text(str(val)))
                        cell_parts.append(
                            f'<c r="{ref}" t="inlineStr"><is><t xml:space="preserve">'
                            f"{txt}</t></is></c>"
                        )
                row_parts.append(f'<row r="{r_idx}">{"".join(cell_parts)}</row>')
            ws_xml = (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                f"<sheetData>{''.join(row_parts)}</sheetData>"
                "</worksheet>"
            )
            zf.writestr(f"xl/worksheets/sheet{i}.xml", ws_xml.encode("utf-8"))

    return buf.getvalue()


class BalanceSheetService:
    """Service layer for the Management Balance Sheet, snapshots, and reconciliation."""

    def __init__(self, ch: clickhouse_connect.driver.Client, organization_id: str) -> None:
        self._ch = ch
        self._org = organization_id

    # -- ClickHouse helpers --------------------------------------------------------------

    def _query_named(
        self,
        sql: str,
        parameters: dict[str, Any] | None = None,
        *,
        settings: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        res = self._ch.query(sql, parameters=parameters or {}, settings=settings)
        col_names = getattr(res, "column_names", None)
        if col_names:
            return [dict(zip(col_names, row, strict=True)) for row in res.result_rows]
        named_fn = getattr(res, "named_results", None)
        if callable(named_fn):
            return list(named_fn())
        return []

    def _safe_query_named(
        self,
        sql: str,
        parameters: dict[str, Any] | None = None,
        *,
        settings: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        try:
            return self._query_named(sql, parameters=parameters, settings=settings)
        except Exception:
            LOGGER.debug("balance_optional_query_failed", sql=sql[:80], exc_info=True)
            return []

    def _table_exists(self, table_name: str) -> bool:
        try:
            rows = self._ch.query(
                "SELECT count() FROM system.tables"
                " WHERE database = currentDatabase() AND name = {tbl:String}",
                parameters={"tbl": table_name},
            ).result_rows
            return bool(rows and int(rows[0][0] or 0) > 0)
        except Exception:
            return False

    # -- Accounts & settings -------------------------------------------------------------

    def _load_org_accounts(
        self, mp_filter: str = "", account_id: str = ""
    ) -> tuple[list[tuple[str, str]], dict[tuple[str, str], str]]:
        rows = self._safe_query_named(
            "SELECT marketplace, account_id, title FROM dim_account FINAL"
            " WHERE organization_id = {oid:String}"
            " ORDER BY marketplace, account_id",
            parameters={"oid": self._org},
        )
        raw_pairs = [
            (str(r["marketplace"]).lower(), str(r["account_id"]))
            for r in rows
            if str(r.get("marketplace") or "").lower() in _VALID_MPS
        ]
        titles = {
            (str(r["marketplace"]).lower(), str(r["account_id"])): str(r.get("title") or "")
            for r in rows
        }
        try:
            active_pairs = filter_active_accounts(self._ch, raw_pairs, self._org)
        except Exception:
            active_pairs = raw_pairs

        filtered = [
            (mp, aid)
            for mp, aid in active_pairs
            if (not mp_filter or mp == mp_filter) and (not account_id or aid == account_id)
        ]
        return filtered, titles

    def _load_accounting_settings(self) -> dict[str, Any]:
        rows = self._safe_query_named(
            "SELECT cogs_method, ebitda_multiplier, headcount,"
            " payroll_monthly_rub, tax_reserve_rate_pct"
            " FROM dim_org_accounting_settings FINAL"
            " WHERE organization_id = {oid:String}",
            parameters={"oid": self._org},
        )
        if not rows:
            return {
                "cogs_method": "flat",
                "ebitda_multiplier": Decimal("2.0"),
                "headcount": 1,
                "payroll_monthly_rub": ZERO,
                "tax_reserve_rate_pct": ZERO,
            }
        r = rows[0]
        method = str(r.get("cogs_method") or "flat").strip().lower()
        if method not in ("flat", "fifo", "weighted_avg"):
            method = "flat"
        mult_raw = r.get("ebitda_multiplier")
        mult = _d(mult_raw) if mult_raw is not None else Decimal("2.0")
        headcount_raw = r.get("headcount")
        headcount = int(headcount_raw) if headcount_raw is not None else 1
        return {
            "cogs_method": method,
            "ebitda_multiplier": mult,
            "headcount": max(0, headcount),
            "payroll_monthly_rub": max(ZERO, _d(r.get("payroll_monthly_rub"))),
            "tax_reserve_rate_pct": max(ZERO, _d(r.get("tax_reserve_rate_pct"))),
        }

    # -- Cash (Organization-level) -------------------------------------------------------

    def _compute_cash_rub(self, as_of: date) -> tuple[Decimal, Decimal]:
        """Return (cash_rub_as_of, opening_balance_sum_for_active_accounts)."""
        cash_accts = self._safe_query_named(
            "SELECT cash_account_id, opening_balance_rub, opening_date"
            " FROM dim_cash_account FINAL"
            " WHERE organization_id = {oid:String} AND is_deleted = 0 AND is_active = 1",
            parameters={"oid": self._org},
        )
        if not cash_accts:
            return ZERO, ZERO

        eligible_ids: list[str] = []
        opening_total = ZERO
        for acct in cash_accts:
            open_dt = _to_date(acct.get("opening_date"))
            if open_dt is not None and open_dt > as_of:
                continue
            eligible_ids.append(str(acct["cash_account_id"]))
            opening_total += _d(acct.get("opening_balance_rub"))

        if not eligible_ids:
            return ZERO, ZERO

        op_rows = self._safe_query_named(
            "SELECT sum(amount_rub) AS net_ops FROM fct_cashflow_operation FINAL"
            " WHERE organization_id = {oid:String} AND is_deleted = 0"
            " AND op_date <= {as_of:Date} AND cash_account_id IN {cids:Array(String)}",
            parameters={"oid": self._org, "as_of": as_of, "cids": eligible_ids},
            settings=PARTITION_LOCAL_FINAL,
        )
        net_ops = _d(op_rows[0].get("net_ops")) if op_rows else ZERO
        return _q2(opening_total + net_ops), _q2(opening_total)

    # -- Accounts Receivable (WB, Ozon, YM) ----------------------------------------------

    def _compute_wb_receivable(
        self,
        wb_aids: list[str],
        as_of: date,
        titles: dict[tuple[str, str], str],
    ) -> tuple[Decimal, Decimal | None, list[ReceivableAccountDetail]]:
        if not wb_aids:
            return ZERO, None, []

        primary_rows = self._safe_query_named(
            "SELECT account_id,"
            " argMax(balance, snapshot_ts) AS balance,"
            " argMax(for_withdraw, snapshot_ts) AS for_withdraw,"
            " max(snapshot_ts) AS latest_ts"
            " FROM raw_marketplace_balance FINAL"
            " WHERE marketplace = 'wb'"
            " AND toDate(snapshot_ts, 'Europe/Moscow') <= {as_of:Date}"
            " AND (marketplace, account_id) IN ("
            "   SELECT marketplace, account_id FROM dim_account FINAL"
            "   WHERE organization_id = {oid:String}"
            " )"
            " AND account_id IN {aids:Array(String)}"
            " GROUP BY account_id",
            parameters={"oid": self._org, "as_of": as_of, "aids": wb_aids},
        )
        by_aid: dict[str, dict[str, Any]] = {str(r["account_id"]): r for r in primary_rows}
        missing_aids = [aid for aid in wb_aids if aid not in by_aid]

        fallback_by_aid: dict[str, dict[str, Any]] = {}
        if missing_aids:
            fb_rows = self._safe_query_named(
                "SELECT account_id,"
                " argMax(closing_balance, day) AS closing_balance,"
                " argMax(for_withdraw, day) AS for_withdraw,"
                " max(day) AS latest_day"
                " FROM mrt_finance_daily FINAL"
                " WHERE marketplace = 'wb' AND day <= {as_of:Date}"
                " AND closing_balance IS NOT NULL"
                " AND (marketplace, account_id) IN ("
                "   SELECT marketplace, account_id FROM dim_account FINAL"
                "   WHERE organization_id = {oid:String}"
                " )"
                " AND account_id IN {aids:Array(String)}"
                " GROUP BY account_id",
                parameters={"oid": self._org, "as_of": as_of, "aids": missing_aids},
                settings=PARTITION_LOCAL_FINAL,
            )
            fallback_by_aid = {str(r["account_id"]): r for r in fb_rows}

        total_wb = ZERO
        total_fw = ZERO
        has_fw = False
        details: list[ReceivableAccountDetail] = []
        for aid in wb_aids:
            if aid in by_aid:
                row = by_aid[aid]
                bal = _q2(_d(row.get("balance")))
                fw_raw = row.get("for_withdraw")
                fw = _q2(_d(fw_raw)) if fw_raw is not None else None
                src = "raw_marketplace_balance"
                src_ts = str(row.get("latest_ts") or "")[:19]
                note = "Снимок баланса Wildberries"
            elif aid in fallback_by_aid:
                row = fallback_by_aid[aid]
                bal = _q2(_d(row.get("closing_balance")))
                fw_raw = row.get("for_withdraw")
                fw = _q2(_d(fw_raw)) if fw_raw is not None else None
                src = "mrt_finance_daily"
                src_ts = str(row.get("latest_day") or "")[:10]
                note = "Расчёт по дневной витрине финансов"
            else:
                bal = ZERO
                fw = None
                src = "none"
                src_ts = ""
                note = "Нет данных баланса на дату"

            total_wb += bal
            if fw is not None:
                total_fw += fw
                has_fw = True
            details.append(
                ReceivableAccountDetail(
                    marketplace="wb",
                    account_id=aid,
                    account_title=titles.get(("wb", aid), "") or aid,
                    receivable_rub=float(bal),
                    for_withdraw_rub=float(fw) if fw is not None else None,
                    for_withdraw_display=f"{float(fw):.2f}" if fw is not None else "—",
                    as_of_source=src_ts,
                    source=src,
                    note=note,
                )
            )
        return _q2(total_wb), (_q2(total_fw) if has_fw else None), details

    def _compute_ozon_receivable(
        self,
        ozon_aids: list[str],
        as_of: date,
        titles: dict[tuple[str, str], str],
    ) -> tuple[Decimal, list[ReceivableAccountDetail]]:
        if not ozon_aids:
            return ZERO, []

        primary_rows = self._safe_query_named(
            "SELECT account_id,"
            " argMax(closing_balance, day) AS closing_balance,"
            " max(day) AS latest_day"
            " FROM raw_ozon_finance_balance FINAL"
            " WHERE day <= {as_of:Date}"
            " AND account_id IN ("
            "   SELECT account_id FROM dim_account FINAL"
            "   WHERE organization_id = {oid:String} AND marketplace = 'ozon'"
            " )"
            " AND account_id IN {aids:Array(String)}"
            " GROUP BY account_id",
            parameters={"oid": self._org, "as_of": as_of, "aids": ozon_aids},
        )
        by_aid: dict[str, dict[str, Any]] = {str(r["account_id"]): r for r in primary_rows}
        missing_aids = [aid for aid in ozon_aids if aid not in by_aid]

        fallback_by_aid: dict[str, dict[str, Any]] = {}
        if missing_aids:
            fb_rows = self._safe_query_named(
                "SELECT account_id,"
                " argMax(balance, snapshot_ts) AS balance,"
                " max(snapshot_ts) AS latest_ts"
                " FROM raw_marketplace_balance FINAL"
                " WHERE marketplace = 'ozon'"
                " AND toDate(snapshot_ts, 'Europe/Moscow') <= {as_of:Date}"
                " AND (marketplace, account_id) IN ("
                "   SELECT marketplace, account_id FROM dim_account FINAL"
                "   WHERE organization_id = {oid:String}"
                " )"
                " AND account_id IN {aids:Array(String)}"
                " GROUP BY account_id",
                parameters={"oid": self._org, "as_of": as_of, "aids": missing_aids},
            )
            fallback_by_aid = {str(r["account_id"]): r for r in fb_rows}

        total_ozon = ZERO
        details: list[ReceivableAccountDetail] = []
        for aid in ozon_aids:
            if aid in by_aid:
                row = by_aid[aid]
                bal = _q2(_d(row.get("closing_balance")))
                src = "raw_ozon_finance_balance"
                src_ts = str(row.get("latest_day") or "")[:10]
                note = "Сальдо расчётов Ozon на конец дня"
            elif aid in fallback_by_aid:
                row = fallback_by_aid[aid]
                bal = _q2(_d(row.get("balance")))
                src = "raw_marketplace_balance"
                src_ts = str(row.get("latest_ts") or "")[:19]
                note = "Оперативный снимок баланса Ozon"
            else:
                bal = ZERO
                src = "none"
                src_ts = ""
                note = "Нет данных баланса на дату"

            total_ozon += bal
            details.append(
                ReceivableAccountDetail(
                    marketplace="ozon",
                    account_id=aid,
                    account_title=titles.get(("ozon", aid), "") or aid,
                    receivable_rub=float(bal),
                    for_withdraw_rub=None,
                    for_withdraw_display="Не применимо",
                    as_of_source=src_ts,
                    source=src,
                    note=note,
                )
            )
        return _q2(total_ozon), details

    def _compute_ym_receivable(
        self,
        ym_aids: list[str],
        as_of: date,
        titles: dict[tuple[str, str], str],
    ) -> tuple[Decimal, list[ReceivableAccountDetail]]:
        if not ym_aids:
            return ZERO, []

        # 1. Closed months from raw_ym_agent_reports (scoped to org + dim_account)
        agent_rows = self._safe_query_named(
            "SELECT account_id, period_month, contract_number, payable_rub, transferred_rub"
            " FROM raw_ym_agent_reports FINAL"
            " WHERE organization_id = {oid:String}"
            " AND account_id IN ("
            "   SELECT account_id FROM dim_account FINAL"
            "   WHERE organization_id = {oid:String} AND marketplace = 'ym'"
            " )"
            " AND account_id IN {aids:Array(String)}",
            parameters={"oid": self._org, "aids": ym_aids},
        )

        closed_ar: dict[str, Decimal] = defaultdict(lambda: ZERO)
        cutoff_day: dict[str, date | None] = {aid: None for aid in ym_aids}
        closed_months_by_aid: dict[str, set[str]] = defaultdict(set)

        for r in agent_rows:
            aid = str(r.get("account_id") or "")
            if aid not in cutoff_day:
                continue
            pm = str(r.get("period_month") or "").strip()[:7]
            last_day = _period_month_last_day(pm)
            if last_day is None or last_day > as_of:
                continue
            closed_ar[aid] += _d(r.get("payable_rub")) - _d(r.get("transferred_rub"))
            closed_months_by_aid[aid].add(pm)
            cur_cut = cutoff_day[aid]
            if cur_cut is None or last_day > cur_cut:
                cutoff_day[aid] = last_day

        # 2. Unclosed daily accruals & direct payouts from mrt_finance_daily
        daily_rows = self._safe_query_named(
            "SELECT account_id, day, net_accrued, payouts"
            " FROM mrt_finance_daily FINAL"
            " WHERE marketplace = 'ym' AND day <= {as_of:Date}"
            " AND (marketplace, account_id) IN ("
            "   SELECT marketplace, account_id FROM dim_account FINAL"
            "   WHERE organization_id = {oid:String}"
            " )"
            " AND account_id IN {aids:Array(String)}",
            parameters={"oid": self._org, "as_of": as_of, "aids": ym_aids},
            settings=PARTITION_LOCAL_FINAL,
        )
        unclosed_accrued: dict[str, Decimal] = defaultdict(lambda: ZERO)
        unclosed_daily_payouts: dict[str, Decimal] = defaultdict(lambda: ZERO)
        latest_day_by_aid: dict[str, date | None] = {aid: cutoff_day[aid] for aid in ym_aids}

        for r in daily_rows:
            aid = str(r.get("account_id") or "")
            d_val = _to_date(r.get("day"))
            if d_val is None or d_val > as_of or aid not in cutoff_day:
                continue
            cut = cutoff_day[aid]
            if cut is not None and d_val <= cut:
                continue
            unclosed_accrued[aid] += _d(r.get("net_accrued"))
            if r.get("payouts") is not None:
                unclosed_daily_payouts[aid] += abs(_d(r.get("payouts")))
            cur_lat = latest_day_by_aid[aid]
            if cur_lat is None or d_val > cur_lat:
                latest_day_by_aid[aid] = d_val

        # 3. Unclosed deduplicated bank orders from raw_ym_finance
        fin_rows = self._safe_query_named(
            "SELECT account_id, contract_number, bank_order_id, bank_order_date,"
            " event_date, bank_order_amount, payout, currency"
            " FROM raw_ym_finance FINAL"
            " WHERE bank_order_id != ''"
            " AND coalesce(bank_order_date, event_date) <= {as_of:Date}"
            " AND account_id IN ("
            "   SELECT account_id FROM dim_account FINAL"
            "   WHERE organization_id = {oid:String} AND marketplace = 'ym'"
            " )"
            " AND account_id IN {aids:Array(String)}",
            parameters={"oid": self._org, "as_of": as_of, "aids": ym_aids},
        )

        seen_bank_orders: dict[tuple[str, str, str, str], Decimal] = {}
        seen_bo_ids: set[tuple[str, str, str]] = set()
        for r in fin_rows:
            aid = str(r.get("account_id") or "")
            bo_id = str(r.get("bank_order_id") or "").strip()
            bo_date = _to_date(r.get("bank_order_date") or r.get("event_date"))
            if not aid or not bo_id or bo_date is None or bo_date > as_of or aid not in cutoff_day:
                continue
            cut = cutoff_day[aid]
            if cut is not None and bo_date <= cut:
                continue
            contract = str(r.get("contract_number") or "")
            amt_raw = r.get("bank_order_amount")
            amt = abs(_d(amt_raw)) if amt_raw is not None else abs(_d(r.get("payout")))
            dedupe_key = (aid, contract, bo_date.isoformat(), bo_id)
            if dedupe_key not in seen_bank_orders or amt > seen_bank_orders[dedupe_key]:
                seen_bank_orders[dedupe_key] = amt
            seen_bo_ids.add((aid, bo_date.isoformat(), bo_id))

        # 4. Optional raw_ym_bank_orders guarded via system.tables / try-except
        if self._table_exists("raw_ym_bank_orders"):
            opt_bo_rows = self._safe_query_named(
                "SELECT account_id, bank_order_id, bank_order_date, amount"
                " FROM raw_ym_bank_orders FINAL"
                " WHERE bank_order_id != '' AND bank_order_date <= {as_of:Date}"
                " AND account_id IN ("
                "   SELECT account_id FROM dim_account FINAL"
                "   WHERE organization_id = {oid:String} AND marketplace = 'ym'"
                " )"
                " AND account_id IN {aids:Array(String)}",
                parameters={"oid": self._org, "as_of": as_of, "aids": ym_aids},
            )
            for r in opt_bo_rows:
                aid = str(r.get("account_id") or "")
                bo_id = str(r.get("bank_order_id") or "").strip()
                bo_date = _to_date(r.get("bank_order_date"))
                if (
                    not aid
                    or not bo_id
                    or bo_date is None
                    or bo_date > as_of
                    or aid not in cutoff_day
                ):
                    continue
                cut = cutoff_day[aid]
                if cut is not None and bo_date <= cut:
                    continue
                if (aid, bo_date.isoformat(), bo_id) in seen_bo_ids:
                    continue
                amt = abs(_d(r.get("amount")))
                seen_bank_orders[(aid, "", bo_date.isoformat(), bo_id)] = amt
                seen_bo_ids.add((aid, bo_date.isoformat(), bo_id))

        unclosed_bank_orders: dict[str, Decimal] = defaultdict(lambda: ZERO)
        for (aid, _contract, bo_iso, _bo_id), amt in seen_bank_orders.items():
            unclosed_bank_orders[aid] += amt
            bo_d = _to_date(bo_iso)
            cur_lat = latest_day_by_aid[aid]
            if bo_d is not None and (cur_lat is None or bo_d > cur_lat):
                latest_day_by_aid[aid] = bo_d

        total_ym = ZERO
        details: list[ReceivableAccountDetail] = []
        for aid in ym_aids:
            bal = _q2(
                closed_ar[aid]
                + unclosed_accrued[aid]
                - unclosed_daily_payouts[aid]
                - unclosed_bank_orders[aid]
            )
            total_ym += bal
            has_closed = bool(closed_months_by_aid[aid])
            src = (
                "raw_ym_agent_reports+mrt_finance_daily"
                if has_closed
                else "mrt_finance_daily+raw_ym_finance"
            )
            note = (
                f"Закрытые месяцы ({len(closed_months_by_aid[aid])}) по отчёту агента"
                " + незакрытые дни"
                if has_closed
                else "Начисления за вычетом выплат и платёжных поручений ЯМ"
            )
            lat = latest_day_by_aid[aid]
            details.append(
                ReceivableAccountDetail(
                    marketplace="ym",
                    account_id=aid,
                    account_title=titles.get(("ym", aid), "") or aid,
                    receivable_rub=float(bal),
                    for_withdraw_rub=None,
                    for_withdraw_display="Не применимо",
                    as_of_source=lat.isoformat() if lat is not None else "",
                    source=src,
                    note=note,
                )
            )
        return _q2(total_ym), details

    def _compute_receivables(
        self,
        scoped_accounts: list[tuple[str, str]],
        as_of: date,
        titles: dict[tuple[str, str], str],
    ) -> ReceivableBreakdown:
        wb_aids = [aid for mp, aid in scoped_accounts if mp == "wb"]
        ozon_aids = [aid for mp, aid in scoped_accounts if mp == "ozon"]
        ym_aids = [aid for mp, aid in scoped_accounts if mp == "ym"]

        wb_total, wb_fw, wb_details = self._compute_wb_receivable(wb_aids, as_of, titles)
        ozon_total, ozon_details = self._compute_ozon_receivable(ozon_aids, as_of, titles)
        ym_total, ym_details = self._compute_ym_receivable(ym_aids, as_of, titles)

        total = _q2(wb_total + ozon_total + ym_total)
        return ReceivableBreakdown(
            wb_rub=float(wb_total),
            wb_for_withdraw_rub=float(wb_fw) if wb_fw is not None else None,
            ozon_rub=float(ozon_total),
            ym_rub=float(ym_total),
            total_rub=float(total),
            accounts=[*wb_details, *ozon_details, *ym_details],
        )

    # -- Inventory (MP Warehouse, Own Warehouse, In-Transit) -----------------------------

    def _compute_inventory(
        self,
        scoped_accounts: list[tuple[str, str]],
        as_of: date,
        cogs_method: str,
        mp_filter: str,
        account_id: str,
    ) -> InventoryBreakdown:
        # 1. Load active supply batches up to as_of
        batches = self._safe_query_named(
            "SELECT batch_id, marketplace, account_id, product_id, offer_id,"
            " stage, qty_remaining, unit_landed_cost_rub, batch_date"
            " FROM dim_supply_batch FINAL"
            " WHERE organization_id = {oid:String} AND is_deleted = 0"
            " AND batch_date <= {as_of:Date}",
            parameters={"oid": self._org, "as_of": as_of},
            settings=PARTITION_LOCAL_FINAL,
        )

        # Index mp_warehouse batches for batch-cost valuation when cogs_method != 'flat'
        mp_batch_cost_acc: dict[tuple[str, str, str], tuple[Decimal, Decimal]] = defaultdict(
            lambda: (ZERO, ZERO)
        )
        mp_batch_cost_offer: dict[str, tuple[Decimal, Decimal]] = defaultdict(lambda: (ZERO, ZERO))
        own_batch_offers: set[str] = set()
        transit_batch_offers: set[str] = set()
        own_total = ZERO
        transit_total = ZERO
        mp_fallback_by_acct: dict[tuple[str, str], Decimal] = defaultdict(lambda: ZERO)
        mp_fallback_shared = ZERO

        for b in batches:
            b_mp = str(b.get("marketplace") or "").strip().lower()
            b_aid = str(b.get("account_id") or "").strip()
            b_stage = str(b.get("stage") or "").strip().lower()
            b_offer = str(b.get("offer_id") or "").strip()
            b_pid = str(b.get("product_id") or "").strip()
            qty_rem = max(ZERO, _d(b.get("qty_remaining")))
            unit_cost = max(ZERO, _d(b.get("unit_landed_cost_rub")))
            val = qty_rem * unit_cost

            if b_stage == "own_warehouse":
                if b_offer:
                    own_batch_offers.add(b_offer)
                if mp_filter and b_mp and b_mp != mp_filter:
                    continue
                if account_id and b_aid and b_aid != account_id:
                    continue
                own_total += val
            elif b_stage == "in_transit":
                if b_offer:
                    transit_batch_offers.add(b_offer)
                if mp_filter and b_mp and b_mp != mp_filter:
                    continue
                if account_id and b_aid and b_aid != account_id:
                    continue
                transit_total += val
            elif b_stage == "mp_warehouse":
                if b_mp and b_aid:
                    if b_offer:
                        v_sum, q_sum = mp_batch_cost_acc[(b_mp, b_aid, b_offer)]
                        mp_batch_cost_acc[(b_mp, b_aid, b_offer)] = (v_sum + val, q_sum + qty_rem)
                    if b_pid:
                        v_sum, q_sum = mp_batch_cost_acc[(b_mp, b_aid, b_pid)]
                        mp_batch_cost_acc[(b_mp, b_aid, b_pid)] = (v_sum + val, q_sum + qty_rem)
                if b_offer:
                    v_sum, q_sum = mp_batch_cost_offer[b_offer]
                    mp_batch_cost_offer[b_offer] = (v_sum + val, q_sum + qty_rem)

                if mp_filter and b_mp and b_mp != mp_filter:
                    continue
                if account_id and b_aid and b_aid != account_id:
                    continue
                if b_mp in _VALID_MPS and b_aid:
                    mp_fallback_by_acct[(b_mp, b_aid)] += val
                else:
                    mp_fallback_shared += val

        # 2. Load offer cost / ERP quantities from dim_offer_cost
        offer_costs = self._safe_query_named(
            "SELECT offer_id, cost_price_rub, erp_available_qty, erp_intransit_qty"
            " FROM dim_offer_cost FINAL"
            " WHERE organization_id = {oid:String}",
            parameters={"oid": self._org},
        )
        offer_cost_map: dict[str, Decimal] = {}
        for oc in offer_costs:
            oid_str = str(oc.get("offer_id") or "").strip()
            if not oid_str:
                continue
            cp = max(ZERO, _d(oc.get("cost_price_rub")))
            offer_cost_map[oid_str] = cp
            if cp > ZERO:
                if oid_str not in own_batch_offers:
                    erp_avail = max(ZERO, _d(oc.get("erp_available_qty")))
                    own_total += erp_avail * cp
                if oid_str not in transit_batch_offers:
                    erp_tr = max(ZERO, _d(oc.get("erp_intransit_qty")))
                    transit_total += erp_tr * cp

        # 3. MP Warehouse stock from mrt_stock_daily using per-(marketplace, account_id) max(day)
        mp_warehouse_total = ZERO
        by_marketplace_details: list[InventoryMarketplaceDetail] = []

        if scoped_accounts:
            stock_rows = self._safe_query_named(
                "SELECT s.marketplace AS marketplace,"
                " s.account_id AS account_id,"
                " s.product_id AS product_id,"
                " sum(s.stock_end) AS stock_qty"
                " FROM mrt_stock_daily AS s FINAL"
                " INNER JOIN ("
                "   SELECT marketplace, account_id, max(day) AS max_day"
                "   FROM mrt_stock_daily FINAL"
                "   WHERE day <= {as_of:Date}"
                "     AND (marketplace, account_id) IN ("
                "       SELECT marketplace, account_id FROM dim_account FINAL"
                "       WHERE organization_id = {oid:String}"
                "     )"
                "   GROUP BY marketplace, account_id"
                " ) AS latest"
                "   ON s.marketplace = latest.marketplace"
                "  AND s.account_id = latest.account_id"
                "  AND s.day = latest.max_day"
                " WHERE (s.marketplace, s.account_id) IN ("
                "   SELECT marketplace, account_id FROM dim_account FINAL"
                "   WHERE organization_id = {oid:String}"
                " )"
                " GROUP BY s.marketplace, s.account_id, s.product_id",
                parameters={"oid": self._org, "as_of": as_of},
                settings=PARTITION_LOCAL_FINAL,
            )

            scoped_set = set(scoped_accounts)
            scoped_stock_rows = [
                r
                for r in stock_rows
                if (str(r.get("marketplace") or "").lower(), str(r.get("account_id") or ""))
                in scoped_set
            ]

            # Product -> offer_id mapping & v_offer_cost / dim_product_cost
            prod_offer_map: dict[tuple[str, str, str], str] = {}
            v_cost_map: dict[tuple[str, str, str], Decimal] = {}
            legacy_cost_map: dict[tuple[str, str], Decimal] = {}

            if scoped_stock_rows:
                prod_rows = self._safe_query_named(
                    "SELECT marketplace, account_id, product_id, anyLast(offer_id) AS offer_id"
                    " FROM dim_product FINAL"
                    " WHERE (marketplace, account_id) IN ("
                    "   SELECT marketplace, account_id FROM dim_account FINAL"
                    "   WHERE organization_id = {oid:String}"
                    " )"
                    " GROUP BY marketplace, account_id, product_id",
                    parameters={"oid": self._org},
                )
                for pr in prod_rows:
                    prod_offer_map[
                        (
                            str(pr["marketplace"]).lower(),
                            str(pr["account_id"]),
                            str(pr["product_id"]),
                        )
                    ] = str(pr.get("offer_id") or "").strip()

                v_rows = self._safe_query_named(
                    "SELECT marketplace, account_id, product_id,"
                    " any(cost_price_rub) AS cost_price_rub"
                    " FROM v_offer_cost"
                    " WHERE (marketplace, account_id) IN ("
                    "   SELECT marketplace, account_id FROM dim_account FINAL"
                    "   WHERE organization_id = {oid:String}"
                    " )"
                    " GROUP BY marketplace, account_id, product_id",
                    parameters={"oid": self._org},
                )
                for vr in v_rows:
                    cp = max(ZERO, _d(vr.get("cost_price_rub")))
                    if cp > ZERO:
                        v_cost_map[
                            (
                                str(vr["marketplace"]).lower(),
                                str(vr["account_id"]),
                                str(vr["product_id"]),
                            )
                        ] = cp

                if self._org == "default":
                    leg_rows = self._safe_query_named(
                        "SELECT marketplace, toString(product_id) AS product_id,"
                        " any(cost_price_rub) AS cost_price_rub"
                        " FROM dim_product_cost FINAL"
                        " GROUP BY marketplace, product_id"
                    )
                    for lr in leg_rows:
                        cp = max(ZERO, _d(lr.get("cost_price_rub")))
                        if cp > ZERO:
                            legacy_cost_map[
                                (str(lr["marketplace"]).lower(), str(lr["product_id"]))
                            ] = cp

            acct_stock_totals: dict[tuple[str, str], Decimal] = defaultdict(lambda: ZERO)
            accts_with_mart_stock: set[tuple[str, str]] = set()

            for sr in scoped_stock_rows:
                mp = str(sr["marketplace"]).lower()
                aid = str(sr["account_id"])
                pid = str(sr["product_id"])
                qty = max(ZERO, _d(sr.get("stock_qty")))
                accts_with_mart_stock.add((mp, aid))
                if qty <= ZERO:
                    continue

                offer = prod_offer_map.get((mp, aid, pid), "")
                unit_cost = ZERO

                if cogs_method != "flat":
                    batch_v, batch_q = mp_batch_cost_acc.get((mp, aid, offer), (ZERO, ZERO))
                    if batch_q <= ZERO:
                        batch_v, batch_q = mp_batch_cost_acc.get((mp, aid, pid), (ZERO, ZERO))
                    if batch_q <= ZERO and offer:
                        batch_v, batch_q = mp_batch_cost_offer.get(offer, (ZERO, ZERO))
                    if batch_q > ZERO:
                        unit_cost = batch_v / batch_q

                if unit_cost <= ZERO:
                    unit_cost = v_cost_map.get((mp, aid, pid), ZERO)
                if unit_cost <= ZERO and offer:
                    unit_cost = offer_cost_map.get(offer, ZERO)
                if unit_cost <= ZERO:
                    unit_cost = legacy_cost_map.get((mp, pid), ZERO)

                acct_stock_totals[(mp, aid)] += qty * unit_cost

            for mp, aid in scoped_accounts:
                if (mp, aid) in accts_with_mart_stock:
                    val = _q2(acct_stock_totals[(mp, aid)])
                    src = "mrt_stock_daily"
                elif (mp, aid) in mp_fallback_by_acct:
                    val = _q2(mp_fallback_by_acct[(mp, aid)])
                    src = "dim_supply_batch"
                else:
                    val = ZERO
                    src = "none"
                mp_warehouse_total += val
                by_marketplace_details.append(
                    InventoryMarketplaceDetail(
                        marketplace=mp,  # type: ignore[arg-type]
                        account_id=aid,
                        mp_warehouse_rub=float(val),
                        source=src,
                    )
                )

            if not scoped_stock_rows and mp_fallback_shared > ZERO:
                mp_warehouse_total += mp_fallback_shared
        else:
            # No scoped marketplace accounts (or empty org): still sum mp_warehouse batches if any
            for (b_mp, b_aid), val in mp_fallback_by_acct.items():
                val_q = _q2(val)
                mp_warehouse_total += val_q
                by_marketplace_details.append(
                    InventoryMarketplaceDetail(
                        marketplace=b_mp,  # type: ignore[arg-type]
                        account_id=b_aid,
                        mp_warehouse_rub=float(val_q),
                        source="dim_supply_batch",
                    )
                )
            mp_warehouse_total += mp_fallback_shared

        mp_warehouse_q = _q2(mp_warehouse_total)
        own_q = _q2(own_total)
        transit_q = _q2(transit_total)
        inv_total = _q2(mp_warehouse_q + own_q + transit_q)

        return InventoryBreakdown(
            mp_warehouse_rub=float(mp_warehouse_q),
            own_warehouse_rub=float(own_q),
            in_transit_rub=float(transit_q),
            total_rub=float(inv_total),
            by_marketplace=by_marketplace_details,
        )

    # -- Loans (Organization-level) ------------------------------------------------------

    def _compute_loans_principal(self, as_of: date) -> Decimal:
        rows = self._safe_query_named(
            "SELECT instrument_id, principal_rub, received_date, term_months,"
            " annual_rate_pct, repayment_type"
            " FROM dim_financing_instrument FINAL"
            " WHERE organization_id = {oid:String} AND is_deleted = 0"
            " AND status = 'active' AND received_date <= {as_of:Date}",
            parameters={"oid": self._org, "as_of": as_of},
        )
        total_principal = ZERO
        for r in rows:
            received = _to_date(r.get("received_date"))
            if received is None or received > as_of:
                continue
            principal = max(ZERO, _d(r.get("principal_rub")))
            if principal <= ZERO:
                continue
            term_months = max(1, int(r.get("term_months") or 1))
            annual_rate = max(ZERO, _d(r.get("annual_rate_pct")))
            repayment_type = str(r.get("repayment_type") or "annuity").strip().lower()
            if repayment_type not in ("bullet_end", "annuity", "differentiated"):
                repayment_type = "annuity"
            schedule = build_repayment_schedule(
                principal_rub=principal,
                received_date=received,
                term_months=term_months,
                annual_rate_pct=annual_rate,
                repayment_type=repayment_type,  # type: ignore[arg-type]
            )
            rem = remaining_principal_as_of(
                schedule=schedule,
                received_date=received,
                principal_rub=principal,
                as_of_date=as_of,
            )
            total_principal += max(ZERO, _d(rem))
        return _q2(total_principal)

    # -- P&L loading & taxes -------------------------------------------------------------

    def _load_pnl_rows(
        self,
        as_of: date,
        mp_filter: str,
        account_id: str,
    ) -> list[PnlRow]:
        try:
            rows = PnlService(self._ch, self._org).get_pnl(
                date_to=as_of,
                marketplace=mp_filter,
                account_id=account_id,
            )
        except Exception:
            LOGGER.debug("balance_pnl_unavailable", exc_info=True)
            return []
        if mp_filter:
            rows = [
                r
                for r in rows
                if r.marketplace == mp_filter and (not account_id or r.account_id == account_id)
            ]
        return rows

    def _compute_taxes(
        self,
        pnl_rows: list[PnlRow],
        as_of: date,
        tax_reserve_rate_pct: Decimal,
        mp_filter: str,
        account_id: str,
    ) -> tuple[Decimal, Decimal, Decimal, Decimal, Decimal, Decimal]:
        """Return (tax_accrued, tax_paid, tax_payable, vat_accrued, vat_paid, vat_payable)."""
        any_tax_enabled = any(r.tax_enabled for r in pnl_rows)
        if any_tax_enabled:
            tax_accrued = sum(
                (_d(r.tax_rub) for r in pnl_rows if r.tax_enabled and r.tax_rub is not None),
                ZERO,
            )
        elif tax_reserve_rate_pct > ZERO:
            base = sum((_d(r.revenue_rub) - _d(r.returns_cost_rub) for r in pnl_rows), ZERO)
            tax_accrued = max(ZERO, base * tax_reserve_rate_pct / _HUNDRED)
        else:
            tax_accrued = ZERO

        ops = self._safe_query_named(
            "SELECT category, marketplace, account_id, amount_rub"
            " FROM fct_cashflow_operation FINAL"
            " WHERE organization_id = {oid:String} AND is_deleted = 0"
            " AND op_date <= {as_of:Date} AND amount_rub < 0",
            parameters={"oid": self._org, "as_of": as_of},
            settings=PARTITION_LOCAL_FINAL,
        )
        tax_paid = ZERO
        vat_paid = ZERO
        for op in ops:
            op_mp = str(op.get("marketplace") or "").strip().lower()
            op_aid = str(op.get("account_id") or "").strip()
            if mp_filter and op_mp and op_mp != mp_filter:
                continue
            if account_id and op_aid and op_aid != account_id:
                continue
            cat = str(op.get("category") or "").strip().lower()
            amt = abs(_d(op.get("amount_rub")))
            if cat in _TAX_CATEGORIES:
                tax_paid += amt
            elif cat in _VAT_CATEGORIES:
                vat_paid += amt

        tax_accrued_q = _q2(max(ZERO, tax_accrued))
        tax_paid_q = _q2(tax_paid)
        tax_payable_q = _q2(max(ZERO, tax_accrued_q - tax_paid_q))
        vat_accrued_q = ZERO
        vat_paid_q = _q2(vat_paid)
        vat_payable_q = _q2(max(ZERO, vat_accrued_q - vat_paid_q))
        return (
            tax_accrued_q,
            tax_paid_q,
            tax_payable_q,
            vat_accrued_q,
            vat_paid_q,
            vat_payable_q,
        )

    # -- Core Balance Computation --------------------------------------------------------

    def get_balance_sheet(
        self,
        *,
        as_of: date | None = None,
        marketplace: MarketplaceOrAll | str | None = None,
        account_id: str | None = None,
        ebitda_multiplier: float | None = None,
        headcount: int | None = None,
    ) -> BalanceSheetResponse:
        resolved_as_of = as_of or datetime.now(_MSK).date()
        mp_filter = _norm_mp(marketplace)
        aid_filter = (account_id or "").strip()
        return self._build_balance_sheet(
            as_of=resolved_as_of,
            mp_filter=mp_filter,
            aid_filter=aid_filter,
            ebitda_multiplier_override=ebitda_multiplier,
            headcount_override=headcount,
            include_mom_and_reconciliation=True,
        )

    def _build_balance_sheet(
        self,
        *,
        as_of: date,
        mp_filter: str,
        aid_filter: str,
        ebitda_multiplier_override: float | None,
        headcount_override: int | None,
        include_mom_and_reconciliation: bool,
    ) -> BalanceSheetResponse:
        settings = self._load_accounting_settings()
        scoped_accounts, titles = self._load_org_accounts(mp_filter, aid_filter)

        cash_rub, _ = self._compute_cash_rub(as_of)
        receivable = self._compute_receivables(scoped_accounts, as_of, titles)
        inventory = self._compute_inventory(
            scoped_accounts, as_of, settings["cogs_method"], mp_filter, aid_filter
        )
        total_assets_rub = _q2(cash_rub + _d(receivable.total_rub) + _d(inventory.total_rub))

        loans_principal_rub = self._compute_loans_principal(as_of)
        pnl_rows = self._load_pnl_rows(as_of, mp_filter, aid_filter)
        (
            tax_accrued_rub,
            tax_paid_rub,
            tax_payable_rub,
            vat_accrued_rub,
            vat_paid_rub,
            vat_payable_rub,
        ) = self._compute_taxes(
            pnl_rows,
            as_of,
            settings["tax_reserve_rate_pct"],
            mp_filter,
            aid_filter,
        )
        accounts_payable_rub = ZERO
        total_liabilities_rub = _q2(
            loans_principal_rub + tax_payable_rub + vat_payable_rub + accounts_payable_rub
        )
        equity_rub = _q2(total_assets_rub - total_liabilities_rub)

        # Rolling 12 months P&L KPIs
        start_12m_str = _shift_month_start(as_of, -11).strftime("%Y-%m")
        end_m_str = as_of.strftime("%Y-%m")
        rows_12m = [r for r in pnl_rows if start_12m_str <= r.month[:7] <= end_m_str]

        revenue_12m = _q2(sum((_d(r.revenue_rub) for r in rows_12m), ZERO))
        ebitda_12m = _q2(sum((_d(r.ebitda_rub) for r in rows_12m), ZERO))
        net_profit_12m = _q2(
            sum((_d(r.net_profit_rub) for r in rows_12m if r.net_profit_rub is not None), ZERO)
        )

        resolved_mult = (
            _d(ebitda_multiplier_override)
            if ebitda_multiplier_override is not None
            else settings["ebitda_multiplier"]
        )
        valuation_rub = _q2(max(ZERO, ebitda_12m) * resolved_mult)
        credit_load_pct = (
            _q2((loans_principal_rub / total_assets_rub) * _HUNDRED)
            if total_assets_rub > ZERO
            else None
        )

        resolved_headcount = (
            max(0, int(headcount_override))
            if headcount_override is not None
            else int(settings["headcount"])
        )
        payroll_monthly = _q2(settings["payroll_monthly_rub"])
        if resolved_headcount > 0:
            hc_dec = Decimal(resolved_headcount)
            profit_12m_emp: Decimal | None = _q2(net_profit_12m / hc_dec)
            profit_mo_emp: Decimal | None = _q2((net_profit_12m / _TWELVE) / hc_dec)
            payroll_emp: Decimal | None = _q2(payroll_monthly / hc_dec)
        else:
            profit_12m_emp = None
            profit_mo_emp = None
            payroll_emp = None

        # MoM growth & P&L <-> DDS <-> Balance reconciliation
        equity_prev_month_rub: Decimal | None = None
        equity_mom_growth_rub: Decimal | None = None
        equity_mom_growth_pct: Decimal | None = None

        period_from = as_of.replace(day=1)
        period_to = as_of

        if include_mom_and_reconciliation:
            prev_month_end = period_from - timedelta(days=1)
            prev_bs = self._build_balance_sheet(
                as_of=prev_month_end,
                mp_filter=mp_filter,
                aid_filter=aid_filter,
                ebitda_multiplier_override=ebitda_multiplier_override,
                headcount_override=headcount_override,
                include_mom_and_reconciliation=False,
            )

            # Prefer saved monthly snapshot for org-wide prev month if present
            prev_snapshot_equity: Decimal | None = None
            if not mp_filter and not aid_filter:
                snap_rows = self._safe_query_named(
                    "SELECT equity_rub FROM mrt_balance_sheet_monthly FINAL"
                    " WHERE organization_id = {oid:String} AND snapshot_month = {pm:Date}",
                    parameters={"oid": self._org, "pm": prev_month_end.replace(day=1)},
                    settings=PARTITION_LOCAL_FINAL,
                )
                if snap_rows:
                    prev_snapshot_equity = _q2(_d(snap_rows[0].get("equity_rub")))

            if prev_snapshot_equity is not None:
                equity_prev_month_rub = prev_snapshot_equity
            elif (
                prev_bs.assets.total_assets_rub != 0.0
                or prev_bs.liabilities.total_liabilities_rub != 0.0
            ):
                equity_prev_month_rub = _q2(_d(prev_bs.equity.equity_rub))

            if equity_prev_month_rub is not None:
                equity_mom_growth_rub = _q2(equity_rub - equity_prev_month_rub)
                if equity_prev_month_rub != ZERO:
                    equity_mom_growth_pct = _q2(
                        (equity_mom_growth_rub / abs(equity_prev_month_rub)) * _HUNDRED
                    )

            reconciliation = self._build_reconciliation(
                period_from=period_from,
                period_to=period_to,
                mp_filter=mp_filter,
                aid_filter=aid_filter,
                pnl_rows=pnl_rows,
                cash_start=_d(prev_bs.assets.cash_rub),
                cash_end=cash_rub,
                ar_start=_d(prev_bs.assets.receivable.total_rub),
                ar_end=_d(receivable.total_rub),
                inv_start=_d(prev_bs.assets.inventory.total_rub),
                inv_end=_d(inventory.total_rub),
                tax_payable_start=_d(prev_bs.liabilities.tax_payable_rub),
                tax_payable_end=tax_payable_rub,
                total_assets_rub=total_assets_rub,
                total_liabilities_rub=total_liabilities_rub,
                equity_rub=equity_rub,
            )
        else:
            reconciliation = ReconciliationSection(
                period_from=period_from,
                period_to=period_to,
            )

        scope_note = (
            "Денежные остатки и займы учитываются на уровне организации"
            if mp_filter or aid_filter
            else "Консолидированный баланс по всем площадкам и счетам организации"
        )

        return BalanceSheetResponse(
            as_of=as_of,
            organization_id=self._org,
            marketplace=(mp_filter or "all"),  # type: ignore[arg-type]
            account_id=aid_filter,
            scope_note=scope_note,
            assets=AssetsSection(
                cash_rub=float(cash_rub),
                cash_scope="organization_level",
                receivable=receivable,
                inventory=inventory,
                total_assets_rub=float(total_assets_rub),
            ),
            liabilities=LiabilitiesSection(
                loans_principal_rub=float(loans_principal_rub),
                loans_scope="organization_level",
                tax_accrued_rub=float(tax_accrued_rub),
                tax_paid_rub=float(tax_paid_rub),
                tax_payable_rub=float(tax_payable_rub),
                vat_accrued_rub=float(vat_accrued_rub),
                vat_paid_rub=float(vat_paid_rub),
                vat_payable_rub=float(vat_payable_rub),
                accounts_payable_rub=float(accounts_payable_rub),
                total_liabilities_rub=float(total_liabilities_rub),
            ),
            equity=EquitySection(
                equity_rub=float(equity_rub),
                equity_prev_month_rub=_r2_opt(equity_prev_month_rub),
                equity_mom_growth_rub=_r2_opt(equity_mom_growth_rub),
                equity_mom_growth_pct=_r2_opt(equity_mom_growth_pct),
            ),
            kpis=CapitalKpisSection(
                revenue_12m_rub=float(revenue_12m),
                ebitda_12m_rub=float(ebitda_12m),
                net_profit_12m_rub=float(net_profit_12m),
                ebitda_multiplier=float(_q2(resolved_mult)),
                valuation_rub=float(valuation_rub),
                credit_load_pct=_r2_opt(credit_load_pct),
                headcount=resolved_headcount,
                payroll_monthly_rub=float(payroll_monthly),
                net_profit_12m_per_employee_rub=_r2_opt(profit_12m_emp),
                net_profit_monthly_per_employee_rub=_r2_opt(profit_mo_emp),
                payroll_per_employee_rub=_r2_opt(payroll_emp),
            ),
            reconciliation=reconciliation,
        )

    def _build_reconciliation(
        self,
        *,
        period_from: date,
        period_to: date,
        mp_filter: str,
        aid_filter: str,
        pnl_rows: list[PnlRow],
        cash_start: Decimal,
        cash_end: Decimal,
        ar_start: Decimal,
        ar_end: Decimal,
        inv_start: Decimal,
        inv_end: Decimal,
        tax_payable_start: Decimal,
        tax_payable_end: Decimal,
        total_assets_rub: Decimal,
        total_liabilities_rub: Decimal,
        equity_rub: Decimal,
    ) -> ReconciliationSection:
        period_month_str = period_from.strftime("%Y-%m")
        pnl_net_period = _q2(
            sum(
                (
                    _d(r.net_profit_rub)
                    for r in pnl_rows
                    if r.month[:7] == period_month_str and r.net_profit_rub is not None
                ),
                ZERO,
            )
        )

        # Active cash account IDs up to period_to
        cash_accts = self._safe_query_named(
            "SELECT cash_account_id, opening_balance_rub, opening_date"
            " FROM dim_cash_account FINAL"
            " WHERE organization_id = {oid:String} AND is_deleted = 0 AND is_active = 1",
            parameters={"oid": self._org},
        )
        active_cids: list[str] = []
        new_accts_opening = ZERO
        for acct in cash_accts:
            open_dt = _to_date(acct.get("opening_date"))
            if open_dt is not None and open_dt > period_to:
                continue
            active_cids.append(str(acct["cash_account_id"]))
            if open_dt is not None and period_from <= open_dt <= period_to:
                new_accts_opening += _d(acct.get("opening_balance_rub"))

        dds_operating_net = ZERO
        dds_total_net = ZERO
        if active_cids:
            dds_rows = self._safe_query_named(
                "SELECT category_group, marketplace, account_id, amount_rub"
                " FROM fct_cashflow_operation FINAL"
                " WHERE organization_id = {oid:String} AND is_deleted = 0"
                " AND op_date >= {dfrom:Date} AND op_date <= {dto:Date}"
                " AND cash_account_id IN {cids:Array(String)}",
                parameters={
                    "oid": self._org,
                    "dfrom": period_from,
                    "dto": period_to,
                    "cids": active_cids,
                },
                settings=PARTITION_LOCAL_FINAL,
            )
            for op in dds_rows:
                amt = _d(op.get("amount_rub"))
                dds_total_net += amt
                op_mp = str(op.get("marketplace") or "").strip().lower()
                op_aid = str(op.get("account_id") or "").strip()
                if mp_filter and op_mp and op_mp != mp_filter:
                    continue
                if aid_filter and op_aid and op_aid != aid_filter:
                    continue
                if str(op.get("category_group") or "operating").strip().lower() == "operating":
                    dds_operating_net += amt

        dds_operating_net = _q2(dds_operating_net)
        dds_total_net = _q2(dds_total_net)

        ar_delta = _q2(ar_end - ar_start)
        inv_delta = _q2(inv_end - inv_start)
        tax_payable_delta = _q2(tax_payable_end - tax_payable_start)
        wc_delta = _q2(ar_delta + inv_delta - tax_payable_delta)

        balance_eq_diff = _q2(total_assets_rub - (total_liabilities_rub + equity_rub))
        expected_cash_end = _q2(cash_start + new_accts_opening + dds_total_net)
        cash_dds_diff = _q2(cash_end - expected_cash_end)
        bridge_expected = pnl_net_period
        bridge_actual = _q2(dds_operating_net + wc_delta)
        bridge_diff = _q2(bridge_expected - bridge_actual)

        checks = [
            ReconciliationCheck(
                name="balance_identity",
                title="Тождество баланса (Активы = Пассивы + Капитал)",
                status="ok" if abs(balance_eq_diff) <= CENT else "warn",
                diff_rub=float(balance_eq_diff),
                expected_rub=float(total_assets_rub),
                actual_rub=float(_q2(total_liabilities_rub + equity_rub)),
                detail=(
                    "Активы полностью сходятся с пассивами и собственным капиталом."
                    if abs(balance_eq_diff) <= CENT
                    else "Обнаружено расхождение в балансовом уравнении."
                ),
            ),
            ReconciliationCheck(
                name="cash_dds_sync",
                title="Синхронизация денежных средств с ДДС",
                status="ok" if abs(cash_dds_diff) <= CENT else "warn",
                diff_rub=float(cash_dds_diff),
                expected_rub=float(expected_cash_end),
                actual_rub=float(cash_end),
                detail=(
                    "Остаток денежных средств в Балансе полностью совпадает с журналом ДДС."
                    if abs(cash_dds_diff) <= CENT
                    else "Остаток денежных средств расходится с движением в ДДС."
                ),
            ),
            ReconciliationCheck(
                name="pnl_dds_bridge",
                title="Сверка P&L ↔ ДДС через оборотный капитал",
                status="ok" if abs(bridge_diff) <= CENT else "warn",
                diff_rub=float(bridge_diff),
                expected_rub=float(bridge_expected),
                actual_rub=float(bridge_actual),
                detail=(
                    "Операционный ДДС с учётом изменения оборотного капитала сходится с P&L."
                    if abs(bridge_diff) <= CENT
                    else "Разница обусловлена неденежными корректировками, кассовыми сдвигами или "
                    "операциями финансирования."
                ),
            ),
        ]

        return ReconciliationSection(
            period_from=period_from,
            period_to=period_to,
            pnl_net_profit_period_rub=float(pnl_net_period),
            dds_operating_net_rub=float(dds_operating_net),
            ar_delta_rub=float(ar_delta),
            inventory_delta_rub=float(inv_delta),
            tax_payable_delta_rub=float(tax_payable_delta),
            working_capital_delta_rub=float(wc_delta),
            balance_equation_diff_rub=float(balance_eq_diff),
            checks=checks,
        )

    # -- Snapshots & History -------------------------------------------------------------

    def create_snapshot(
        self,
        *,
        as_of: date | None = None,
        ebitda_multiplier: float | None = None,
        headcount: int | None = None,
    ) -> BalanceSnapshotRow:
        resolved_as_of = as_of or datetime.now(_MSK).date()
        bs = self.get_balance_sheet(
            as_of=resolved_as_of,
            marketplace="all",
            account_id=None,
            ebitda_multiplier=ebitda_multiplier,
            headcount=headcount,
        )
        snapshot_month = resolved_as_of.replace(day=1)
        now = utc_now()
        payload_json = bs.model_dump_json()

        params: dict[str, Any] = {
            "snapshot_month": snapshot_month,
            "organization_id": self._org,
            "cash_rub": bs.assets.cash_rub,
            "receivable_wb_rub": bs.assets.receivable.wb_rub,
            "receivable_ozon_rub": bs.assets.receivable.ozon_rub,
            "receivable_ym_rub": bs.assets.receivable.ym_rub,
            "receivable_total_rub": bs.assets.receivable.total_rub,
            "inventory_mp_rub": bs.assets.inventory.mp_warehouse_rub,
            "inventory_own_rub": bs.assets.inventory.own_warehouse_rub,
            "inventory_in_transit_rub": bs.assets.inventory.in_transit_rub,
            "inventory_total_rub": bs.assets.inventory.total_rub,
            "total_assets_rub": bs.assets.total_assets_rub,
            "loans_principal_rub": bs.liabilities.loans_principal_rub,
            "tax_accrued_rub": bs.liabilities.tax_accrued_rub,
            "tax_paid_rub": bs.liabilities.tax_paid_rub,
            "tax_payable_rub": bs.liabilities.tax_payable_rub,
            "vat_payable_rub": bs.liabilities.vat_payable_rub,
            "accounts_payable_rub": bs.liabilities.accounts_payable_rub,
            "total_liabilities_rub": bs.liabilities.total_liabilities_rub,
            "equity_rub": bs.equity.equity_rub,
            "revenue_12m_rub": bs.kpis.revenue_12m_rub,
            "ebitda_12m_rub": bs.kpis.ebitda_12m_rub,
            "net_profit_12m_rub": bs.kpis.net_profit_12m_rub,
            "ebitda_multiplier": bs.kpis.ebitda_multiplier,
            "valuation_rub": bs.kpis.valuation_rub,
            "headcount": bs.kpis.headcount,
            "profit_per_employee_rub": bs.kpis.net_profit_12m_per_employee_rub,
            "payroll_per_employee_rub": bs.kpis.payroll_per_employee_rub,
            "credit_load_pct": bs.kpis.credit_load_pct,
            "equity_mom_growth_pct": bs.equity.equity_mom_growth_pct,
            "reconciliation_diff_rub": bs.reconciliation.balance_equation_diff_rub,
            "snapshot_payload_json": payload_json,
            "updated_at": now,
        }
        self._ch.command(_SNAPSHOT_INSERT, parameters=params)

        return BalanceSnapshotRow(
            snapshot_month=snapshot_month,
            organization_id=self._org,
            cash_rub=bs.assets.cash_rub,
            receivable_wb_rub=bs.assets.receivable.wb_rub,
            receivable_ozon_rub=bs.assets.receivable.ozon_rub,
            receivable_ym_rub=bs.assets.receivable.ym_rub,
            receivable_total_rub=bs.assets.receivable.total_rub,
            inventory_mp_rub=bs.assets.inventory.mp_warehouse_rub,
            inventory_own_rub=bs.assets.inventory.own_warehouse_rub,
            inventory_in_transit_rub=bs.assets.inventory.in_transit_rub,
            inventory_total_rub=bs.assets.inventory.total_rub,
            total_assets_rub=bs.assets.total_assets_rub,
            loans_principal_rub=bs.liabilities.loans_principal_rub,
            tax_accrued_rub=bs.liabilities.tax_accrued_rub,
            tax_paid_rub=bs.liabilities.tax_paid_rub,
            tax_payable_rub=bs.liabilities.tax_payable_rub,
            vat_payable_rub=bs.liabilities.vat_payable_rub,
            accounts_payable_rub=bs.liabilities.accounts_payable_rub,
            total_liabilities_rub=bs.liabilities.total_liabilities_rub,
            equity_rub=bs.equity.equity_rub,
            revenue_12m_rub=bs.kpis.revenue_12m_rub,
            ebitda_12m_rub=bs.kpis.ebitda_12m_rub,
            net_profit_12m_rub=bs.kpis.net_profit_12m_rub,
            ebitda_multiplier=bs.kpis.ebitda_multiplier,
            valuation_rub=bs.kpis.valuation_rub,
            headcount=bs.kpis.headcount,
            profit_per_employee_rub=bs.kpis.net_profit_12m_per_employee_rub,
            payroll_per_employee_rub=bs.kpis.payroll_per_employee_rub,
            credit_load_pct=bs.kpis.credit_load_pct,
            equity_mom_growth_pct=bs.equity.equity_mom_growth_pct,
            reconciliation_diff_rub=bs.reconciliation.balance_equation_diff_rub,
            updated_at=now,
        )

    def list_history(self, *, limit: int = 24, offset: int = 0) -> BalanceHistoryResponse:
        rows = self._safe_query_named(
            "SELECT snapshot_month, organization_id, cash_rub,"
            " receivable_wb_rub, receivable_ozon_rub, receivable_ym_rub, receivable_total_rub,"
            " inventory_mp_rub, inventory_own_rub, inventory_in_transit_rub, inventory_total_rub,"
            " total_assets_rub, loans_principal_rub, tax_accrued_rub, tax_paid_rub,"
            " tax_payable_rub, vat_payable_rub, accounts_payable_rub, total_liabilities_rub,"
            " equity_rub, revenue_12m_rub, ebitda_12m_rub, net_profit_12m_rub,"
            " ebitda_multiplier, valuation_rub, headcount, profit_per_employee_rub,"
            " payroll_per_employee_rub, credit_load_pct, equity_mom_growth_pct,"
            " reconciliation_diff_rub, updated_at"
            " FROM mrt_balance_sheet_monthly FINAL"
            " WHERE organization_id = {oid:String}"
            " ORDER BY snapshot_month DESC"
            " LIMIT {limit:UInt32} OFFSET {offset:UInt32}",
            parameters={"oid": self._org, "limit": limit, "offset": offset},
            settings=PARTITION_LOCAL_FINAL,
        )
        items: list[BalanceSnapshotRow] = []
        for r in rows:
            sm = _to_date(r.get("snapshot_month")) or date.today().replace(day=1)
            items.append(
                BalanceSnapshotRow(
                    snapshot_month=sm,
                    organization_id=str(r.get("organization_id") or self._org),
                    cash_rub=float(_d(r.get("cash_rub"))),
                    receivable_wb_rub=float(_d(r.get("receivable_wb_rub"))),
                    receivable_ozon_rub=float(_d(r.get("receivable_ozon_rub"))),
                    receivable_ym_rub=float(_d(r.get("receivable_ym_rub"))),
                    receivable_total_rub=float(_d(r.get("receivable_total_rub"))),
                    inventory_mp_rub=float(_d(r.get("inventory_mp_rub"))),
                    inventory_own_rub=float(_d(r.get("inventory_own_rub"))),
                    inventory_in_transit_rub=float(_d(r.get("inventory_in_transit_rub"))),
                    inventory_total_rub=float(_d(r.get("inventory_total_rub"))),
                    total_assets_rub=float(_d(r.get("total_assets_rub"))),
                    loans_principal_rub=float(_d(r.get("loans_principal_rub"))),
                    tax_accrued_rub=float(_d(r.get("tax_accrued_rub"))),
                    tax_paid_rub=float(_d(r.get("tax_paid_rub"))),
                    tax_payable_rub=float(_d(r.get("tax_payable_rub"))),
                    vat_payable_rub=float(_d(r.get("vat_payable_rub"))),
                    accounts_payable_rub=float(_d(r.get("accounts_payable_rub"))),
                    total_liabilities_rub=float(_d(r.get("total_liabilities_rub"))),
                    equity_rub=float(_d(r.get("equity_rub"))),
                    revenue_12m_rub=float(_d(r.get("revenue_12m_rub"))),
                    ebitda_12m_rub=float(_d(r.get("ebitda_12m_rub"))),
                    net_profit_12m_rub=float(_d(r.get("net_profit_12m_rub"))),
                    ebitda_multiplier=float(_d(r.get("ebitda_multiplier") or 2.0)),
                    valuation_rub=float(_d(r.get("valuation_rub"))),
                    headcount=int(r.get("headcount") or 1),
                    profit_per_employee_rub=(
                        float(_d(r["profit_per_employee_rub"]))
                        if r.get("profit_per_employee_rub") is not None
                        else None
                    ),
                    payroll_per_employee_rub=(
                        float(_d(r["payroll_per_employee_rub"]))
                        if r.get("payroll_per_employee_rub") is not None
                        else None
                    ),
                    credit_load_pct=(
                        float(_d(r["credit_load_pct"]))
                        if r.get("credit_load_pct") is not None
                        else None
                    ),
                    equity_mom_growth_pct=(
                        float(_d(r["equity_mom_growth_pct"]))
                        if r.get("equity_mom_growth_pct") is not None
                        else None
                    ),
                    reconciliation_diff_rub=float(_d(r.get("reconciliation_diff_rub"))),
                    updated_at=r.get("updated_at"),
                )
            )
        return BalanceHistoryResponse(items=items)

    # -- Multi-Sheet XLSX Export ---------------------------------------------------------

    def export_xlsx(
        self,
        *,
        as_of: date | None = None,
        marketplace: MarketplaceOrAll | str | None = None,
        account_id: str | None = None,
        ebitda_multiplier: float | None = None,
        headcount: int | None = None,
    ) -> bytes:
        bs = self.get_balance_sheet(
            as_of=as_of,
            marketplace=marketplace,
            account_id=account_id,
            ebitda_multiplier=ebitda_multiplier,
            headcount=headcount,
        )

        # Sheet 1: "Баланс"
        balance_rows: list[list[Any]] = [
            ["Раздел", "Показатель", "Сумма / Значение", "Уровень / Примечание"],
            ["Параметры", "Дата баланса", bs.as_of.isoformat(), ""],
            ["Параметры", "Площадка", _mp_label(_norm_mp(bs.marketplace)), bs.scope_note],
            ["Активы", "Денежные средства", bs.assets.cash_rub, "Уровень организации"],
            ["Активы", "Дебиторка площадок — всего", bs.assets.receivable.total_rub, ""],
            ["Активы", "  Дебиторка Wildberries", bs.assets.receivable.wb_rub, ""],
            ["Активы", "  Дебиторка Ozon", bs.assets.receivable.ozon_rub, ""],
            ["Активы", "  Дебиторка Яндекс Маркет", bs.assets.receivable.ym_rub, ""],
            ["Активы", "Товарные остатки — всего", bs.assets.inventory.total_rub, ""],
            ["Активы", "  Склад МП", bs.assets.inventory.mp_warehouse_rub, ""],
            [
                "Активы",
                "  Собственный склад",
                bs.assets.inventory.own_warehouse_rub,
                "Уровень организации",
            ],
            [
                "Активы",
                "  Товары в пути",
                bs.assets.inventory.in_transit_rub,
                "Уровень организации",
            ],
            ["Активы", "Итого активы", bs.assets.total_assets_rub, ""],
            [
                "Пассивы",
                "Остаток долга по займам и кредитам",
                bs.liabilities.loans_principal_rub,
                "Уровень организации",
            ],
            ["Пассивы", "Налоги начисленные", bs.liabilities.tax_accrued_rub, ""],
            ["Пассивы", "Налоги уплаченные", bs.liabilities.tax_paid_rub, ""],
            ["Пассивы", "Налоги к уплате", bs.liabilities.tax_payable_rub, ""],
            ["Пассивы", "НДС уплаченный", bs.liabilities.vat_paid_rub, ""],
            ["Пассивы", "НДС к уплате", bs.liabilities.vat_payable_rub, ""],
            ["Пассивы", "Кредиторская задолженность", bs.liabilities.accounts_payable_rub, ""],
            ["Пассивы", "Итого пассивы", bs.liabilities.total_liabilities_rub, ""],
            ["Капитал", "Собственный капитал", bs.equity.equity_rub, "Активы - Пассивы"],
            [
                "Капитал",
                "Капитал на конец прошлого месяца",
                bs.equity.equity_prev_month_rub
                if bs.equity.equity_prev_month_rub is not None
                else "—",
                "",
            ],
            [
                "Капитал",
                "Рост капитала MoM (₽)",
                bs.equity.equity_mom_growth_rub
                if bs.equity.equity_mom_growth_rub is not None
                else "—",
                "",
            ],
            [
                "Капитал",
                "Рост капитала MoM (%)",
                bs.equity.equity_mom_growth_pct
                if bs.equity.equity_mom_growth_pct is not None
                else "—",
                "",
            ],
            ["KPI", "Выручка (12 мес.)", bs.kpis.revenue_12m_rub, ""],
            ["KPI", "EBITDA (12 мес.)", bs.kpis.ebitda_12m_rub, ""],
            ["KPI", "Чистая прибыль (12 мес.)", bs.kpis.net_profit_12m_rub, ""],
            ["KPI", "Мультипликатор EBITDA", bs.kpis.ebitda_multiplier, ""],
            ["KPI", "Капитализация бизнеса", bs.kpis.valuation_rub, ""],
            [
                "KPI",
                "Кредитная нагрузка (%)",
                bs.kpis.credit_load_pct if bs.kpis.credit_load_pct is not None else "—",
                "",
            ],
            ["Команда", "Численность команды", bs.kpis.headcount, ""],
            ["Команда", "ФОТ в месяц", bs.kpis.payroll_monthly_rub, ""],
            [
                "Команда",
                "Прибыль (12 мес.) на сотрудника",
                bs.kpis.net_profit_12m_per_employee_rub
                if bs.kpis.net_profit_12m_per_employee_rub is not None
                else "—",
                "",
            ],
            [
                "Команда",
                "Прибыль (в мес.) на сотрудника",
                bs.kpis.net_profit_monthly_per_employee_rub
                if bs.kpis.net_profit_monthly_per_employee_rub is not None
                else "—",
                "",
            ],
            [
                "Команда",
                "ФОТ на сотрудника",
                bs.kpis.payroll_per_employee_rub
                if bs.kpis.payroll_per_employee_rub is not None
                else "—",
                "",
            ],
        ]

        # Sheet 2: "Дебиторка МП"
        ar_rows: list[list[Any]] = [
            [
                "Площадка",
                "Кабинет",
                "Название",
                "Дебиторка (₽)",
                "К выводу (WB) (₽)",
                "Актуально на",
                "Источник",
                "Примечание",
            ]
        ]
        for acct in bs.assets.receivable.accounts:
            fw_val: Any = (
                acct.for_withdraw_rub
                if acct.marketplace == "wb" and acct.for_withdraw_rub is not None
                else ("Не применимо" if acct.marketplace != "wb" else "—")
            )
            ar_rows.append(
                [
                    _mp_label(acct.marketplace),
                    acct.account_id,
                    acct.account_title,
                    acct.receivable_rub,
                    fw_val,
                    acct.as_of_source or "—",
                    acct.source,
                    acct.note,
                ]
            )
        ar_rows.append(
            [
                "Итого",
                "",
                "",
                bs.assets.receivable.total_rub,
                bs.assets.receivable.wb_for_withdraw_rub
                if bs.assets.receivable.wb_for_withdraw_rub is not None
                else "—",
                bs.as_of.isoformat(),
                "",
                "",
            ]
        )

        # Sheet 3: "Товарные остатки"
        inv_rows: list[list[Any]] = [
            ["Этап", "Площадка", "Кабинет", "Стоимость (₽)", "Источник / Уровень"],
            [
                "Склад МП (итого)",
                "Все",
                "",
                bs.assets.inventory.mp_warehouse_rub,
                "Агрегат по кабинетам площадок",
            ],
        ]
        for mp_det in bs.assets.inventory.by_marketplace:
            inv_rows.append(
                [
                    "Склад МП",
                    _mp_label(mp_det.marketplace),
                    mp_det.account_id,
                    mp_det.mp_warehouse_rub,
                    mp_det.source,
                ]
            )
        inv_rows.extend(
            [
                [
                    "Собственный склад",
                    "Организация",
                    "",
                    bs.assets.inventory.own_warehouse_rub,
                    "Партии / ERP",
                ],
                [
                    "В пути",
                    "Организация",
                    "",
                    bs.assets.inventory.in_transit_rub,
                    "Партии / ERP",
                ],
                [
                    "Итого товарные остатки",
                    "Организация",
                    "",
                    bs.assets.inventory.total_rub,
                    "",
                ],
            ]
        )

        # Sheet 4: "Сверка P&L-ДДС-Баланс"
        rec = bs.reconciliation
        rec_rows: list[list[Any]] = [
            [
                "Показатель / Проверка",
                "Статус",
                "Ожидалось (₽)",
                "Факт (₽)",
                "Расхождение (₽)",
                "Комментарий",
            ],
            [
                "Период сверки",
                "info",
                rec.period_from.isoformat(),
                rec.period_to.isoformat(),
                0.0,
                "",
            ],
            [
                "Чистая прибыль (P&L за период)",
                "info",
                rec.pnl_net_profit_period_rub,
                rec.pnl_net_profit_period_rub,
                0.0,
                "",
            ],
            [
                "Операционный ДДС (нетто за период)",
                "info",
                rec.dds_operating_net_rub,
                rec.dds_operating_net_rub,
                0.0,
                "",
            ],
            [
                "Изменение дебиторки площадок (Δ AR)",
                "info",
                rec.ar_delta_rub,
                rec.ar_delta_rub,
                0.0,
                "",
            ],
            [
                "Изменение товарных остатков (Δ Запасы)",
                "info",
                rec.inventory_delta_rub,
                rec.inventory_delta_rub,
                0.0,
                "",
            ],
            [
                "Изменение налогов к уплате (Δ Налоги)",
                "info",
                rec.tax_payable_delta_rub,
                rec.tax_payable_delta_rub,
                0.0,
                "",
            ],
            [
                "Изменение оборотного капитала (Δ WC)",
                "info",
                rec.working_capital_delta_rub,
                rec.working_capital_delta_rub,
                0.0,
                "",
            ],
        ]
        for chk in rec.checks:
            rec_rows.append(
                [
                    chk.title,
                    chk.status,
                    chk.expected_rub,
                    chk.actual_rub,
                    chk.diff_rub,
                    chk.detail,
                ]
            )

        sheets: list[tuple[str, list[list[Any]]]] = [
            ("Баланс", balance_rows),
            ("Дебиторка МП", ar_rows),
            ("Товарные остатки", inv_rows),
            ("Сверка P&L-ДДС-Баланс", rec_rows),
        ]

        try:
            from openpyxl import Workbook  # type: ignore[import-untyped]
            from openpyxl.styles import Font  # type: ignore[import-untyped]
        except ImportError:
            return _build_xlsx_stdlib(sheets)

        wb = Workbook()
        bold = Font(bold=True)
        for idx, (sheet_title, rows) in enumerate(sheets):
            ws = wb.active if idx == 0 else wb.create_sheet(sheet_title)
            assert ws is not None
            ws.title = sheet_title
            for row in rows:
                ws.append(row)
            for cell in ws[1]:
                cell.font = bold

        out = io.BytesIO()
        wb.save(out)
        return out.getvalue()
