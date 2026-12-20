"""Cashflow (DDS), statement import, marketplace payout sync, calendar, and loans service."""

from __future__ import annotations

import base64
import csv
import hashlib
import io
import re
import tempfile
import uuid
import zipfile
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as xml_escape
from zoneinfo import ZoneInfo

import clickhouse_connect
import structlog
from app.db.ch import PARTITION_LOCAL_FINAL, insert_values_sql, utc_now
from app.models.cashflow import (
    CalendarEventItem,
    CashAccountCreate,
    CashAccountRead,
    CashAccountUpdate,
    CashCalendarResponse,
    CashflowImportRequest,
    CashflowImportResult,
    CashflowOperationCreate,
    CashflowOperationListResponse,
    CashflowOperationRead,
    CashflowOperationUpdate,
    CashGapItem,
    CategoryGroup,
    DailyCashProjectionRow,
    FinancingInstrumentCreate,
    FinancingInstrumentRead,
    FinancingInstrumentUpdate,
    InstrumentStatus,
    LoanScheduleResponse,
    LoansListResponse,
    LoansSummary,
    MonthlyCashflowResponse,
    MonthlyCashflowRow,
    PaginationMeta,
    PlannedCashflowCreate,
    PlannedCashflowRead,
    PlannedCashflowUpdate,
    RepaymentType,
    ScheduleInstallmentRead,
    SyncPayoutsMarketplaceStatus,
    SyncPayoutsRequest,
    SyncPayoutsResponse,
)
from app.services.tenancy import ensure_account_access, filter_active_accounts
from fastapi import HTTPException

from common.financing_math import (
    add_months,
    build_repayment_schedule,
    remaining_principal_as_of,
    summary_monthly_metrics,
)
from common.xlsx_reader import excel_serial_to_date, normalize_decimal, read_xlsx_sheet_rows

LOGGER = structlog.get_logger(__name__)

_MSK = ZoneInfo("Europe/Moscow")
_ZERO = Decimal("0.00")
_CENT = Decimal("0.01")
_VALID_MPS = frozenset({"wb", "ozon", "ym"})
_VALID_CAT_GROUPS = frozenset({"operating", "investing", "financing"})

_MP_LABELS = {
    "wb": "Wildberries",
    "ozon": "Ozon",
    "ym": "Яндекс Маркет",
}

_CASH_ACCOUNT_COLUMNS: tuple[tuple[str, str], ...] = (
    ("cash_account_id", "String"),
    ("organization_id", "String"),
    ("name", "String"),
    ("kind", "String"),
    ("currency", "String"),
    ("opening_balance_rub", "Float64"),
    ("opening_date", "Date"),
    ("is_active", "UInt8"),
    ("is_deleted", "UInt8"),
    ("created_at", "DateTime"),
    ("updated_at", "DateTime"),
)
_CASH_ACCOUNT_COLS = ", ".join(c for c, _ in _CASH_ACCOUNT_COLUMNS)
_CASH_ACCOUNT_INSERT = insert_values_sql("dim_cash_account", _CASH_ACCOUNT_COLUMNS)

_OP_COLUMNS: tuple[tuple[str, str], ...] = (
    ("op_id", "String"),
    ("organization_id", "String"),
    ("cash_account_id", "String"),
    ("op_date", "Date"),
    ("amount_rub", "Float64"),
    ("category_group", "String"),
    ("category", "String"),
    ("counterparty", "String"),
    ("marketplace", "String"),
    ("account_id", "String"),
    ("source", "String"),
    ("external_ref", "String"),
    ("comment", "String"),
    ("is_deleted", "UInt8"),
    ("created_at", "DateTime"),
    ("updated_at", "DateTime"),
)
_OP_COLS = ", ".join(c for c, _ in _OP_COLUMNS)
_OP_INSERT = insert_values_sql("fct_cashflow_operation", _OP_COLUMNS)

_PLANNED_COLUMNS: tuple[tuple[str, str], ...] = (
    ("planned_id", "String"),
    ("organization_id", "String"),
    ("cash_account_id", "String"),
    ("planned_date", "Date"),
    ("amount_rub", "Float64"),
    ("category_group", "String"),
    ("category", "String"),
    ("counterparty", "String"),
    ("marketplace", "String"),
    ("account_id", "String"),
    ("recurrence", "String"),
    ("recurrence_end_date", "Nullable(Date)"),
    ("status", "String"),
    ("instrument_id", "String"),
    ("comment", "String"),
    ("is_deleted", "UInt8"),
    ("created_at", "DateTime"),
    ("updated_at", "DateTime"),
)
_PLANNED_COLS = ", ".join(c for c, _ in _PLANNED_COLUMNS)
_PLANNED_INSERT = insert_values_sql("dim_planned_cashflow", _PLANNED_COLUMNS)

_LOAN_COLUMNS: tuple[tuple[str, str], ...] = (
    ("instrument_id", "String"),
    ("organization_id", "String"),
    ("kind", "String"),
    ("counterparty", "String"),
    ("cash_account_id", "String"),
    ("principal_rub", "Float64"),
    ("received_date", "Date"),
    ("term_months", "UInt16"),
    ("annual_rate_pct", "Float64"),
    ("repayment_type", "String"),
    ("monthly_interest_pnl_rub", "Float64"),
    ("monthly_cashflow_dds_rub", "Float64"),
    ("status", "String"),
    ("comment", "String"),
    ("is_deleted", "UInt8"),
    ("created_at", "DateTime"),
    ("updated_at", "DateTime"),
)
_LOAN_COLS = ", ".join(c for c, _ in _LOAN_COLUMNS)
_LOAN_INSERT = insert_values_sql("dim_financing_instrument", _LOAN_COLUMNS)

_CSV_HEADER_ALIASES: dict[str, str] = {
    "date": "op_date",
    "op_date": "op_date",
    "дата": "op_date",
    "дата операции": "op_date",
    "дата документа": "op_date",
    "amount": "amount_rub",
    "amount_rub": "amount_rub",
    "sum": "amount_rub",
    "сумма": "amount_rub",
    "сумма операции": "amount_rub",
    "inflow": "inflow_rub",
    "credit": "inflow_rub",
    "приход": "inflow_rub",
    "поступление": "inflow_rub",
    "кредит": "inflow_rub",
    "outflow": "outflow_rub",
    "debit": "outflow_rub",
    "расход": "outflow_rub",
    "списание": "outflow_rub",
    "дебет": "outflow_rub",
    "cash_account": "cash_account_id",
    "cash_account_id": "cash_account_id",
    "счёт": "cash_account_id",
    "счет": "cash_account_id",
    "category_group": "category_group",
    "group": "category_group",
    "группа": "category_group",
    "вид деятельности": "category_group",
    "category": "category",
    "статья": "category",
    "категория": "category",
    "counterparty": "counterparty",
    "контрагент": "counterparty",
    "получатель": "counterparty",
    "плательщик": "counterparty",
    "marketplace": "marketplace",
    "mp": "marketplace",
    "площадка": "marketplace",
    "маркетплейс": "marketplace",
    "мп": "marketplace",
    "account_id": "account_id",
    "кабинет": "account_id",
    "comment": "comment",
    "note": "comment",
    "description": "comment",
    "комментарий": "comment",
    "назначение": "comment",
    "назначение платежа": "comment",
    "external_ref": "external_ref",
    "внешний id": "external_ref",
    "id": "external_ref",
    "номер": "external_ref",
}

_MP_ALIASES: dict[str, str] = {
    "wb": "wb",
    "wildberries": "wb",
    "вб": "wb",
    "вайлдберриз": "wb",
    "ozon": "ozon",
    "озон": "ozon",
    "ym": "ym",
    "yandex": "ym",
    "yandex market": "ym",
    "yandex_market": "ym",
    "ям": "ym",
    "яндекс": "ym",
    "яндекс маркет": "ym",
}

_GROUP_ALIASES: dict[str, CategoryGroup] = {
    "operating": "operating",
    "операционная": "operating",
    "операционная деятельность": "operating",
    "опер": "operating",
    "investing": "investing",
    "инвестиционная": "investing",
    "инвестиционная деятельность": "investing",
    "инвест": "investing",
    "financing": "financing",
    "финансовая": "financing",
    "финансовая деятельность": "financing",
    "фин": "financing",
}

_DATE_DMY_RE = re.compile(r"^(\d{2})[./-](\d{2})[./-](\d{4})$")


def _d2(value: Any) -> Decimal:
    if value is None or isinstance(value, bool):
        return _ZERO
    if isinstance(value, Decimal):
        return value.quantize(_CENT, rounding=ROUND_HALF_UP)
    raw = str(value).strip().replace("\u00a0", "").replace(" ", "").replace(",", ".")
    if not raw:
        return _ZERO
    return Decimal(raw).quantize(_CENT, rounding=ROUND_HALF_UP)


def _to_date(value: Any) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    raw = str(value).strip()
    m = _DATE_DMY_RE.match(raw)
    if m:
        d_s, m_s, y_s = m.groups()
        return date(int(y_s), int(m_s), int(d_s))
    return date.fromisoformat(raw[:10])


def _to_date_opt(value: Any) -> date | None:
    if value is None:
        return None
    if isinstance(value, str) and not value.strip():
        return None
    return _to_date(value)


def _next_updated_at(existing_updated_at: datetime | None) -> datetime:
    now = utc_now()
    if existing_updated_at is not None:
        base = existing_updated_at.replace(microsecond=0)
        if base.tzinfo is None and now.tzinfo is not None:
            base = base.replace(tzinfo=now.tzinfo)
        if now <= base:
            return base + timedelta(seconds=1)
    return now


def _today_msk() -> date:
    return datetime.now(_MSK).date()


def _norm_mp(value: str | None) -> str:
    raw = (value or "").strip().lower()
    if raw in ("", "all"):
        return ""
    return _MP_ALIASES.get(raw, raw)


def _decode_bytes(raw: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "cp1251"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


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
    """Build a multi-sheet OOXML .xlsx workbook using only Python stdlib."""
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
            'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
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


def _deterministic_import_ref(
    cash_account_id: str,
    op_date: date,
    amount_dec: Decimal,
    counterparty: str,
    comment: str,
    doc_no: str = "",
) -> str:
    raw = "|".join(
        (
            cash_account_id,
            op_date.isoformat(),
            str(amount_dec),
            counterparty.strip(),
            comment.strip()[:120],
            doc_no.strip(),
        )
    )
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
    return f"bank_import:{digest}"


def _parse_flexible_date(value: Any) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    s = str(value).strip()
    if not s:
        return None
    m_dmy = _DATE_DMY_RE.match(s)
    if m_dmy:
        d_s, m_s, y_s = m_dmy.groups()
        return date(int(y_s), int(m_s), int(d_s))
    return excel_serial_to_date(s)


def _parse_1c_statement(
    text: str,
    *,
    default_cash_account_id: str,
    default_category_group: CategoryGroup,
    default_category: str,
) -> tuple[list[dict[str, Any]], list[str]]:
    parsed: list[dict[str, Any]] = []
    errors: list[str] = []
    header_account = ""
    in_doc = False
    doc: dict[str, str] = {}
    doc_idx = 0

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("СекцияДокумент"):
            in_doc = True
            doc = {}
            doc_idx += 1
            continue
        if line == "КонецДокумента":
            if in_doc:
                in_doc = False
                try:
                    raw_amount = normalize_decimal(doc.get("Сумма"))
                    if raw_amount == _ZERO:
                        continue
                    in_date_str = doc.get("ДатаПоступило", "").strip()
                    out_date_str = doc.get("ДатаСписано", "").strip()
                    doc_date_str = (doc.get("ДатаДок") or doc.get("Дата") or "").strip()

                    if in_date_str and not out_date_str:
                        op_date = _parse_flexible_date(in_date_str)
                        signed_amount = abs(raw_amount)
                        counterparty = (
                            doc.get("Плательщик") or doc.get("Плательщик1") or ""
                        ).strip()
                    elif out_date_str and not in_date_str:
                        op_date = _parse_flexible_date(out_date_str)
                        signed_amount = -abs(raw_amount)
                        counterparty = (
                            doc.get("Получатель") or doc.get("Получатель1") or ""
                        ).strip()
                    else:
                        op_date = _parse_flexible_date(in_date_str or out_date_str or doc_date_str)
                        payer_acc = doc.get("ПлательщикСчет", "").strip()
                        recip_acc = doc.get("ПолучательСчет", "").strip()
                        if (
                            header_account
                            and recip_acc == header_account
                            and payer_acc != header_account
                        ):
                            signed_amount = abs(raw_amount)
                            counterparty = (
                                doc.get("Плательщик") or doc.get("Плательщик1") or ""
                            ).strip()
                        elif (
                            header_account
                            and payer_acc == header_account
                            and recip_acc != header_account
                        ):
                            signed_amount = -abs(raw_amount)
                            counterparty = (
                                doc.get("Получатель") or doc.get("Получатель1") or ""
                            ).strip()
                        else:
                            signed_amount = raw_amount
                            counterparty = (
                                doc.get("Плательщик")
                                or doc.get("Получатель")
                                or doc.get("Плательщик1")
                                or doc.get("Получатель1")
                                or ""
                            ).strip()

                    if op_date is None:
                        errors.append(f"1C doc #{doc_idx}: missing document date")
                        continue

                    signed_amount = _d2(signed_amount)
                    comment = (doc.get("НазначениеПлатежа") or "").strip()
                    doc_no = (doc.get("Номер") or "").strip()
                    ext_ref = _deterministic_import_ref(
                        default_cash_account_id,
                        op_date,
                        signed_amount,
                        counterparty,
                        comment,
                        doc_no,
                    )
                    parsed.append(
                        {
                            "cash_account_id": default_cash_account_id,
                            "op_date": op_date,
                            "amount_rub": signed_amount,
                            "category_group": default_category_group,
                            "category": default_category,
                            "counterparty": counterparty[:255],
                            "marketplace": "",
                            "account_id": "",
                            "external_ref": ext_ref,
                            "comment": comment[:1000],
                        }
                    )
                except Exception as exc:
                    errors.append(f"1C doc #{doc_idx}: {exc}")
            continue

        if "=" in line:
            k, v = line.split("=", 1)
            key = k.strip()
            val = v.strip()
            if in_doc:
                doc[key] = val
            elif key == "РасчСчет" and val:
                header_account = val

    return parsed, errors


def _parse_tabular_rows(
    rows: list[list[str]],
    *,
    default_cash_account_id: str,
    default_category_group: CategoryGroup,
    default_category: str,
) -> tuple[list[dict[str, Any]], list[str]]:
    if not rows:
        return [], ["Empty statement file"]

    header_row = rows[0]
    col_map: dict[int, str] = {}
    for idx, raw_hdr in enumerate(header_row):
        norm = re.sub(r"\s+", " ", raw_hdr.strip().lower())
        canonical = _CSV_HEADER_ALIASES.get(norm)
        if canonical:
            col_map[idx] = canonical

    if "op_date" not in col_map.values():
        return [], ["Missing date column ('Дата' / 'date')"]
    if (
        "amount_rub" not in col_map.values()
        and "inflow_rub" not in col_map.values()
        and "outflow_rub" not in col_map.values()
    ):
        return [], ["Missing amount column ('Сумма' / 'amount')"]

    parsed: list[dict[str, Any]] = []
    errors: list[str] = []

    for row_num, raw_row in enumerate(rows[1:], start=2):
        if not any(cell.strip() for cell in raw_row):
            continue
        fields: dict[str, str] = {}
        for idx, field_name in col_map.items():
            if idx < len(raw_row):
                fields[field_name] = raw_row[idx].strip()

        try:
            op_date = _parse_flexible_date(fields.get("op_date"))
            if op_date is None:
                errors.append(f"Row {row_num}: invalid or empty date")
                continue

            amount_dec: Decimal
            if fields.get("amount_rub"):
                amount_dec = _d2(normalize_decimal(fields["amount_rub"]))
            else:
                inflow = _d2(normalize_decimal(fields.get("inflow_rub")))
                outflow = _d2(normalize_decimal(fields.get("outflow_rub")))
                amount_dec = _d2(abs(inflow) - abs(outflow))

            if amount_dec == _ZERO:
                continue

            cash_account_id = fields.get("cash_account_id") or default_cash_account_id
            raw_group = (fields.get("category_group") or "").strip().lower()
            cat_group = _GROUP_ALIASES.get(raw_group, default_category_group)
            category = (fields.get("category") or default_category).strip() or default_category
            counterparty = fields.get("counterparty", "")[:255]
            mp_norm = _norm_mp(fields.get("marketplace"))
            if mp_norm and mp_norm not in _VALID_MPS:
                mp_norm = ""
            account_id = fields.get("account_id", "")[:64] if mp_norm else ""
            comment = fields.get("comment", "")[:1000]
            ext_ref = fields.get("external_ref", "").strip()[:255]
            if not ext_ref:
                ext_ref = _deterministic_import_ref(
                    cash_account_id, op_date, amount_dec, counterparty, comment
                )

            parsed.append(
                {
                    "cash_account_id": cash_account_id,
                    "op_date": op_date,
                    "amount_rub": amount_dec,
                    "category_group": cat_group,
                    "category": category,
                    "counterparty": counterparty,
                    "marketplace": mp_norm,
                    "account_id": account_id,
                    "external_ref": ext_ref,
                    "comment": comment,
                }
            )
        except Exception as exc:
            errors.append(f"Row {row_num}: {exc}")

    return parsed, errors


def _read_csv_rows(text: str) -> list[list[str]]:
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        return []
    sample = "\n".join(lines[:5])
    if "\t" in lines[0] and lines[0].count("\t") >= max(lines[0].count(";"), lines[0].count(",")):
        delimiter = "\t"
    elif sample.count(";") >= sample.count(","):
        delimiter = ";"
    else:
        delimiter = ","
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    return [row for row in reader if any(cell.strip() for cell in row)]


def _read_xlsx_base64_rows(raw_bytes: bytes) -> list[list[str]]:
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir) / "statement.xlsx"
        tmp_path.write_bytes(raw_bytes)
        raw_rows = read_xlsx_sheet_rows(tmp_path)

    out: list[list[str]] = []
    for _row_num, cell_map in raw_rows:
        if not cell_map:
            continue
        max_idx = 0
        indexed: dict[int, str] = {}
        for col_letters, val in cell_map.items():
            idx = 0
            for ch in col_letters.upper():
                idx = idx * 26 + (ord(ch) - 64)
            idx -= 1
            if idx >= 0:
                max_idx = max(max_idx, idx)
                indexed[idx] = "" if val is None else str(val)
        out.append([indexed.get(i, "") for i in range(max_idx + 1)])
    return out


class CashflowService:
    """Service layer for DDS cash accounts, operations, calendar, and financing instruments."""

    def __init__(self, ch: clickhouse_connect.driver.Client, organization_id: str) -> None:
        self._ch = ch
        self._org = organization_id
        self._table_exists_cache: dict[str, bool] = {}

    # -- ClickHouse Query Helpers ---------------------------------------------------------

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
            return self._query_named(sql, parameters, settings=settings)
        except Exception as exc:
            LOGGER.debug("cashflow_optional_query_failed", error=str(exc))
            return []

    def _table_exists(self, table_name: str) -> bool:
        if table_name in self._table_exists_cache:
            return self._table_exists_cache[table_name]
        try:
            rows = self._ch.query(
                "SELECT count() FROM system.tables"
                " WHERE database = currentDatabase() AND name = {tbl:String}",
                parameters={"tbl": table_name},
            ).result_rows
            exists = bool(rows and int(rows[0][0] or 0) > 0)
        except Exception:
            exists = False
        self._table_exists_cache[table_name] = exists
        return exists

    def _ensure_mp_account_access(self, marketplace: str, account_id: str) -> None:
        if marketplace in _VALID_MPS and account_id:
            ensure_account_access(self._ch, self._org, marketplace, account_id)

    def _resolve_mp_accounts(
        self, marketplace: str | None = None, account_id: str | None = None
    ) -> list[tuple[str, str]]:
        mp_filter = _norm_mp(marketplace)
        aid_filter = (account_id or "").strip()
        rows = self._ch.query(
            "SELECT marketplace, account_id FROM dim_account FINAL"
            " WHERE organization_id = {oid:String}"
            " AND ({mp:String} = '' OR marketplace = {mp:String})"
            " AND ({aid:String} = '' OR account_id = {aid:String})"
            " ORDER BY marketplace, account_id",
            parameters={"oid": self._org, "mp": mp_filter, "aid": aid_filter},
        ).result_rows
        raw_accounts = [(str(r[0]), str(r[1])) for r in rows]
        active = filter_active_accounts(self._ch, raw_accounts, self._org)
        return active if active else raw_accounts

    # -- Cash Accounts CRUD ---------------------------------------------------------------

    def _raw_accounts(self) -> list[dict[str, Any]]:
        return self._query_named(
            f"SELECT {_CASH_ACCOUNT_COLS} FROM dim_cash_account FINAL"
            " WHERE organization_id = {oid:String} AND is_deleted = 0"
            " ORDER BY created_at ASC, cash_account_id ASC",
            {"oid": self._org},
        )

    def _cash_account_status_sets(self) -> tuple[set[str], set[str]]:
        """Return (deleted_ids, inactive_or_deleted_ids) from dim_cash_account FINAL."""
        rows = self._safe_query_named(
            "SELECT cash_account_id, is_active, is_deleted"
            " FROM dim_cash_account FINAL"
            " WHERE organization_id = {oid:String}",
            {"oid": self._org},
        )
        active_ids: set[str] = set()
        non_deleted_ids: set[str] = set()
        inactive_ids: set[str] = set()
        deleted_ids: set[str] = set()
        for r in rows:
            cid = str(r.get("cash_account_id") or "")
            if not cid:
                continue
            is_del_raw = r.get("is_deleted")
            is_act_raw = r.get("is_active")
            is_deleted = int(is_del_raw if is_del_raw is not None else 0) == 1
            is_active = int(is_act_raw if is_act_raw is not None else 1) == 1
            if not is_deleted:
                non_deleted_ids.add(cid)
                if is_active:
                    active_ids.add(cid)
                else:
                    inactive_ids.add(cid)
            else:
                deleted_ids.add(cid)
        return deleted_ids - non_deleted_ids, (inactive_ids | deleted_ids) - active_ids

    def _account_balances(
        self,
        as_of_date: date | None = None,
        *,
        include_inactive: bool = False,
    ) -> dict[str, Decimal]:
        conds = ["organization_id = {oid:String}", "is_deleted = 0"]
        params: dict[str, Any] = {"oid": self._org}
        if as_of_date is not None:
            conds.append("op_date <= {as_of:Date}")
            params["as_of"] = as_of_date
        rows = self._safe_query_named(
            "SELECT cash_account_id, sum(amount_rub) AS net_amount"
            " FROM fct_cashflow_operation FINAL"
            f" WHERE {' AND '.join(conds)}"
            " GROUP BY cash_account_id",
            params,
            settings=PARTITION_LOCAL_FINAL,
        )
        deleted_ids, inactive_ids = self._cash_account_status_sets()
        excluded = deleted_ids if include_inactive else inactive_ids
        return {
            str(r["cash_account_id"]): _d2(r.get("net_amount"))
            for r in rows
            if str(r["cash_account_id"]) not in excluded
        }

    def list_accounts(self) -> list[CashAccountRead]:
        rows = self._raw_accounts()
        deltas = self._account_balances(include_inactive=True)
        out: list[CashAccountRead] = []
        for r in rows:
            cid = str(r["cash_account_id"])
            opening = _d2(r.get("opening_balance_rub"))
            current = _d2(opening + deltas.get(cid, _ZERO))
            out.append(
                CashAccountRead(
                    cash_account_id=cid,
                    organization_id=str(r.get("organization_id") or self._org),
                    name=str(r["name"]),
                    kind=r.get("kind") or "bank",
                    currency=str(r.get("currency") or "RUB"),
                    opening_balance_rub=float(opening),
                    opening_date=_to_date(r["opening_date"]),
                    current_balance_rub=float(current),
                    is_active=bool(int(r.get("is_active", 1))),
                    created_at=r.get("created_at"),
                    updated_at=r.get("updated_at"),
                )
            )
        return out

    def get_account(self, cash_account_id: str) -> CashAccountRead | None:
        for acc in self.list_accounts():
            if acc.cash_account_id == cash_account_id:
                return acc
        return None

    def ensure_default_account(self, cash_account_id: str | None = None) -> str:
        target = (cash_account_id or "").strip()
        accounts = self._raw_accounts()
        if target:
            if any(str(a["cash_account_id"]) == target for a in accounts):
                return target
            now = utc_now()
            self._ch.command(
                _CASH_ACCOUNT_INSERT,
                parameters={
                    "cash_account_id": target,
                    "organization_id": self._org,
                    "name": "Основной счёт" if target == "main" else target,
                    "kind": "bank",
                    "currency": "RUB",
                    "opening_balance_rub": 0.0,
                    "opening_date": _today_msk().replace(day=1),
                    "is_active": 1,
                    "is_deleted": 0,
                    "created_at": now,
                    "updated_at": now,
                },
            )
            return target
        if accounts:
            active = [a for a in accounts if int(a.get("is_active", 1)) == 1]
            return str((active or accounts)[0]["cash_account_id"])
        return self.ensure_default_account("main")

    def create_account(self, data: CashAccountCreate) -> CashAccountRead:
        now = utc_now()
        cid = str(uuid.uuid4())
        opening_date = data.opening_date or _today_msk().replace(day=1)
        opening_dec = _d2(data.opening_balance_rub)
        self._ch.command(
            _CASH_ACCOUNT_INSERT,
            parameters={
                "cash_account_id": cid,
                "organization_id": self._org,
                "name": data.name,
                "kind": data.kind,
                "currency": data.currency,
                "opening_balance_rub": float(opening_dec),
                "opening_date": opening_date,
                "is_active": 1 if data.is_active else 0,
                "is_deleted": 0,
                "created_at": now,
                "updated_at": now,
            },
        )
        return CashAccountRead(
            cash_account_id=cid,
            organization_id=self._org,
            name=data.name,
            kind=data.kind,
            currency=data.currency,
            opening_balance_rub=float(opening_dec),
            opening_date=opening_date,
            current_balance_rub=float(opening_dec),
            is_active=data.is_active,
            created_at=now,
            updated_at=now,
        )

    def update_account(
        self, cash_account_id: str, data: CashAccountUpdate
    ) -> CashAccountRead | None:
        existing = self.get_account(cash_account_id)
        if existing is None:
            return None
        now = _next_updated_at(existing.updated_at)
        changes = data.model_dump(exclude_none=True)
        updated = existing.model_copy(
            update={
                **changes,
                "created_at": existing.created_at or now,
                "updated_at": now,
            }
        )
        opening_dec = _d2(updated.opening_balance_rub)
        self._ch.command(
            _CASH_ACCOUNT_INSERT,
            parameters={
                "cash_account_id": updated.cash_account_id,
                "organization_id": self._org,
                "name": updated.name,
                "kind": updated.kind,
                "currency": updated.currency,
                "opening_balance_rub": float(opening_dec),
                "opening_date": updated.opening_date,
                "is_active": 1 if updated.is_active else 0,
                "is_deleted": 0,
                "created_at": updated.created_at or now,
                "updated_at": now,
            },
        )
        deltas = self._account_balances(include_inactive=True)
        current = _d2(opening_dec + deltas.get(updated.cash_account_id, _ZERO))
        return updated.model_copy(update={"current_balance_rub": float(current)})

    def delete_account(self, cash_account_id: str) -> bool:
        existing = self.get_account(cash_account_id)
        if existing is None:
            return False
        now = _next_updated_at(existing.updated_at)
        self._ch.command(
            _CASH_ACCOUNT_INSERT,
            parameters={
                "cash_account_id": existing.cash_account_id,
                "organization_id": self._org,
                "name": existing.name,
                "kind": existing.kind,
                "currency": existing.currency,
                "opening_balance_rub": float(_d2(existing.opening_balance_rub)),
                "opening_date": existing.opening_date,
                "is_active": 0,
                "is_deleted": 1,
                "created_at": existing.created_at or now,
                "updated_at": now,
            },
        )
        return True

    # -- Operations Ledger CRUD -----------------------------------------------------------

    @staticmethod
    def _row_to_op(r: dict[str, Any]) -> CashflowOperationRead:
        mp_raw = _norm_mp(str(r.get("marketplace") or ""))
        mp_val = mp_raw if mp_raw in _VALID_MPS else ""
        return CashflowOperationRead(
            op_id=str(r["op_id"]),
            organization_id=str(r.get("organization_id") or ""),
            cash_account_id=str(r["cash_account_id"]),
            op_date=_to_date(r["op_date"]),
            amount_rub=float(_d2(r.get("amount_rub"))),
            category_group=r.get("category_group") or "operating",
            category=str(r.get("category") or "other"),
            counterparty=str(r.get("counterparty") or ""),
            marketplace=mp_val,  # type: ignore[arg-type]
            account_id=str(r.get("account_id") or ""),
            source=r.get("source") or "manual",
            external_ref=str(r.get("external_ref") or ""),
            comment=str(r.get("comment") or ""),
            created_at=r.get("created_at"),
            updated_at=r.get("updated_at"),
        )

    def _fetch_all_ops(
        self,
        *,
        cash_account_id: str | None = None,
        category_group: str | None = None,
        marketplace: str | None = None,
        account_id: str | None = None,
        source: str | None = None,
    ) -> list[CashflowOperationRead]:
        conds = ["organization_id = {oid:String}", "is_deleted = 0"]
        params: dict[str, Any] = {"oid": self._org}
        cid_filter = (cash_account_id or "").strip()
        if cid_filter:
            conds.append("cash_account_id = {cid:String}")
            params["cid"] = cid_filter
        if category_group:
            conds.append("category_group = {cg:String}")
            params["cg"] = category_group
        mp_norm = _norm_mp(marketplace)
        if mp_norm:
            conds.append("marketplace = {mp:String}")
            params["mp"] = mp_norm
        if account_id:
            conds.append("account_id = {aid:String}")
            params["aid"] = account_id.strip()
        if source:
            conds.append("source = {src:String}")
            params["src"] = source
        rows = self._query_named(
            f"SELECT {_OP_COLS} FROM fct_cashflow_operation FINAL"
            f" WHERE {' AND '.join(conds)}"
            " ORDER BY op_date DESC, created_at DESC, op_id DESC",
            params,
            settings=PARTITION_LOCAL_FINAL,
        )
        ops = [self._row_to_op(r) for r in rows]
        if not cid_filter:
            _, inactive_ids = self._cash_account_status_sets()
            if inactive_ids:
                ops = [op for op in ops if op.cash_account_id not in inactive_ids]
        return ops

    def get_operation(self, op_id: str) -> CashflowOperationRead | None:
        rows = self._query_named(
            f"SELECT {_OP_COLS} FROM fct_cashflow_operation FINAL"
            " WHERE organization_id = {oid:String} AND op_id = {op_id:String} AND is_deleted = 0",
            {"oid": self._org, "op_id": op_id},
            settings=PARTITION_LOCAL_FINAL,
        )
        return self._row_to_op(rows[0]) if rows else None

    def list_operations(
        self,
        *,
        date_from: date | None = None,
        date_to: date | None = None,
        cash_account_id: str | None = None,
        category_group: str | None = None,
        marketplace: str | None = None,
        account_id: str | None = None,
        source: str | None = None,
        limit: int = 200,
        offset: int = 0,
    ) -> CashflowOperationListResponse:
        all_matching = self._fetch_all_ops(
            cash_account_id=cash_account_id,
            category_group=category_group,
            marketplace=marketplace,
            account_id=account_id,
            source=source,
        )
        mp_norm = _norm_mp(marketplace)
        use_account_opening = not mp_norm and not account_id and not category_group and not source

        cid_filter = (cash_account_id or "").strip()
        opening_cash = _ZERO
        if use_account_opening:
            accounts = self._raw_accounts()
            for acc in accounts:
                if int(acc.get("is_active", 1)) != 1:
                    continue
                if cid_filter and str(acc["cash_account_id"]) != cid_filter:
                    continue
                opening_cash += _d2(acc.get("opening_balance_rub"))

        if date_from is not None:
            for op in all_matching:
                if op.op_date < date_from:
                    opening_cash += _d2(op.amount_rub)

        period_ops = [
            op
            for op in all_matching
            if (date_from is None or op.op_date >= date_from)
            and (date_to is None or op.op_date <= date_to)
        ]

        total_inflows = _ZERO
        total_outflows = _ZERO
        for op in period_ops:
            amt = _d2(op.amount_rub)
            if amt > _ZERO:
                total_inflows += amt
            elif amt < _ZERO:
                total_outflows += abs(amt)

        opening_cash = _d2(opening_cash)
        total_inflows = _d2(total_inflows)
        total_outflows = _d2(total_outflows)
        net_cashflow = _d2(total_inflows - total_outflows)
        closing_cash = _d2(opening_cash + net_cashflow)
        reconciliation_ok = (
            abs((opening_cash + total_inflows - total_outflows) - closing_cash) <= _CENT
        )

        paged = period_ops[offset : offset + limit]
        return CashflowOperationListResponse(
            items=paged,
            opening_cash_rub=float(opening_cash),
            total_inflows_rub=float(total_inflows),
            total_outflows_rub=float(total_outflows),
            net_cashflow_rub=float(net_cashflow),
            closing_cash_rub=float(closing_cash),
            reconciliation_ok=reconciliation_ok,
            pagination=PaginationMeta(total=len(period_ops), limit=limit, offset=offset),
        )

    def create_operation(self, data: CashflowOperationCreate) -> CashflowOperationRead:
        if data.marketplace and data.account_id:
            self._ensure_mp_account_access(data.marketplace, data.account_id)
        cid = self.ensure_default_account(data.cash_account_id)
        now = utc_now()
        op_id = str(uuid.uuid4())
        amt = _d2(data.amount_rub)
        self._ch.command(
            _OP_INSERT,
            parameters={
                "op_id": op_id,
                "organization_id": self._org,
                "cash_account_id": cid,
                "op_date": data.op_date,
                "amount_rub": float(amt),
                "category_group": data.category_group,
                "category": data.category,
                "counterparty": data.counterparty,
                "marketplace": data.marketplace,
                "account_id": data.account_id,
                "source": data.source,
                "external_ref": data.external_ref,
                "comment": data.comment,
                "is_deleted": 0,
                "created_at": now,
                "updated_at": now,
            },
        )
        return CashflowOperationRead(
            op_id=op_id,
            organization_id=self._org,
            cash_account_id=cid,
            op_date=data.op_date,
            amount_rub=float(amt),
            category_group=data.category_group,
            category=data.category,
            counterparty=data.counterparty,
            marketplace=data.marketplace,  # type: ignore[arg-type]
            account_id=data.account_id,
            source=data.source,
            external_ref=data.external_ref,
            comment=data.comment,
            created_at=now,
            updated_at=now,
        )

    def update_operation(
        self, op_id: str, data: CashflowOperationUpdate
    ) -> CashflowOperationRead | None:
        existing = self.get_operation(op_id)
        if existing is None:
            return None
        changes = data.model_dump(exclude_none=True)
        new_mp = changes.get("marketplace", existing.marketplace)
        new_aid = changes.get("account_id", existing.account_id)
        if new_mp and new_aid:
            self._ensure_mp_account_access(str(new_mp), str(new_aid))
        if not new_mp and new_aid:
            changes["account_id"] = ""

        now = _next_updated_at(existing.updated_at)
        updated = existing.model_copy(
            update={
                **changes,
                "created_at": existing.created_at or now,
                "updated_at": now,
            }
        )
        amt = _d2(updated.amount_rub)
        self._ch.command(
            _OP_INSERT,
            parameters={
                "op_id": updated.op_id,
                "organization_id": self._org,
                "cash_account_id": updated.cash_account_id,
                "op_date": updated.op_date,
                "amount_rub": float(amt),
                "category_group": updated.category_group,
                "category": updated.category,
                "counterparty": updated.counterparty,
                "marketplace": updated.marketplace,
                "account_id": updated.account_id,
                "source": updated.source,
                "external_ref": updated.external_ref,
                "comment": updated.comment,
                "is_deleted": 0,
                "created_at": updated.created_at or now,
                "updated_at": now,
            },
        )
        old_ym = existing.op_date.year * 100 + existing.op_date.month
        new_ym = updated.op_date.year * 100 + updated.op_date.month
        if new_ym != old_ym:
            self._ch.command(
                "ALTER TABLE fct_cashflow_operation DELETE"
                " WHERE organization_id = {oid:String} AND op_id = {op_id:String}"
                " AND toYYYYMM(op_date) = {old_ym:UInt32}",
                parameters={"oid": self._org, "op_id": op_id, "old_ym": old_ym},
                settings={"mutations_sync": 2},
            )
        return updated.model_copy(update={"amount_rub": float(amt)})

    def delete_operation(self, op_id: str) -> bool:
        existing = self.get_operation(op_id)
        if existing is None:
            return False
        now = _next_updated_at(existing.updated_at)
        self._ch.command(
            _OP_INSERT,
            parameters={
                "op_id": existing.op_id,
                "organization_id": self._org,
                "cash_account_id": existing.cash_account_id,
                "op_date": existing.op_date,
                "amount_rub": float(_d2(existing.amount_rub)),
                "category_group": existing.category_group,
                "category": existing.category,
                "counterparty": existing.counterparty,
                "marketplace": existing.marketplace,
                "account_id": existing.account_id,
                "source": existing.source,
                "external_ref": existing.external_ref,
                "comment": existing.comment,
                "is_deleted": 1,
                "created_at": existing.created_at or now,
                "updated_at": now,
            },
        )
        return True

    # -- Statement Import (CSV, XLSX, 1CClientBankExchange) ---------------------------------

    def _existing_external_refs(self) -> set[str]:
        rows = self._safe_query_named(
            "SELECT DISTINCT external_ref FROM fct_cashflow_operation FINAL"
            " WHERE organization_id = {oid:String} AND is_deleted = 0 AND external_ref != ''",
            {"oid": self._org},
            settings=PARTITION_LOCAL_FINAL,
        )
        return {str(r["external_ref"]) for r in rows if r.get("external_ref")}

    def import_operations(self, req: CashflowImportRequest) -> CashflowImportResult:
        raw_bytes: bytes | None = None
        text_content = req.content or ""

        if req.file_base64:
            b64_payload = req.file_base64.strip()
            if "," in b64_payload and b64_payload.lower().startswith("data:"):
                b64_payload = b64_payload.split(",", 1)[1]
            try:
                raw_bytes = base64.b64decode(b64_payload, validate=True)
            except Exception as exc:
                raise HTTPException(
                    status_code=422, detail=f"Invalid base64 payload: {exc}"
                ) from exc

        detected_format: str
        if req.format != "auto":
            detected_format = req.format
        elif raw_bytes is not None and (
            raw_bytes[:2] == b"PK" or req.filename.lower().endswith(".xlsx")
        ):
            detected_format = "xlsx"
        else:
            probe_text = text_content if text_content else _decode_bytes(raw_bytes or b"")
            if "1CClientBankExchange" in probe_text[:1000] or "СекцияДокумент" in probe_text[:4000]:
                detected_format = "1c"
            else:
                detected_format = "csv"

        if detected_format == "xlsx":
            if raw_bytes is None:
                raise HTTPException(status_code=422, detail="XLSX import requires file_base64")
            try:
                rows = _read_xlsx_base64_rows(raw_bytes)
            except Exception as exc:
                raise HTTPException(status_code=422, detail=f"Failed to parse XLSX: {exc}") from exc
            parsed_rows, errors = _parse_tabular_rows(
                rows,
                default_cash_account_id=req.cash_account_id,
                default_category_group=req.default_category_group,
                default_category=req.default_category,
            )
        elif detected_format == "1c":
            statement_text = text_content if text_content else _decode_bytes(raw_bytes or b"")
            parsed_rows, errors = _parse_1c_statement(
                statement_text,
                default_cash_account_id=req.cash_account_id,
                default_category_group=req.default_category_group,
                default_category=req.default_category,
            )
        else:
            csv_text = text_content if text_content else _decode_bytes(raw_bytes or b"")
            rows = _read_csv_rows(csv_text)
            parsed_rows, errors = _parse_tabular_rows(
                rows,
                default_cash_account_id=req.cash_account_id,
                default_category_group=req.default_category_group,
                default_category=req.default_category,
            )

        known_refs = self._existing_external_refs()
        created_items: list[CashflowOperationRead] = []
        skipped = 0

        for item in parsed_rows:
            ext_ref = str(item["external_ref"])
            if ext_ref in known_refs:
                skipped += 1
                continue
            known_refs.add(ext_ref)
            created = self.create_operation(
                CashflowOperationCreate(
                    cash_account_id=str(item["cash_account_id"]),
                    op_date=item["op_date"],
                    amount_rub=float(item["amount_rub"]),
                    category_group=item["category_group"],
                    category=str(item["category"]),
                    counterparty=str(item["counterparty"]),
                    marketplace=str(item["marketplace"]),  # type: ignore[arg-type]
                    account_id=str(item["account_id"]),
                    source="bank_import",
                    external_ref=ext_ref,
                    comment=str(item["comment"]),
                )
            )
            created_items.append(created)

        return CashflowImportResult(
            detected_format=detected_format,  # type: ignore[arg-type]
            imported=len(created_items),
            skipped_duplicates=skipped,
            errors=errors[:50],
            items=created_items,
        )

    # -- Monthly DDS Report ---------------------------------------------------------------

    def get_monthly(
        self,
        *,
        date_from: date | None = None,
        date_to: date | None = None,
        cash_account_id: str | None = None,
        marketplace: str | None = None,
        account_id: str | None = None,
    ) -> MonthlyCashflowResponse:
        all_ops = self._fetch_all_ops(
            cash_account_id=cash_account_id,
            marketplace=marketplace,
            account_id=account_id,
        )
        mp_norm = _norm_mp(marketplace)
        use_account_opening = not mp_norm and not account_id

        cid_filter = (cash_account_id or "").strip()
        base_opening = _ZERO
        if use_account_opening:
            for acc in self._raw_accounts():
                if int(acc.get("is_active", 1)) != 1:
                    continue
                if cid_filter and str(acc["cash_account_id"]) != cid_filter:
                    continue
                base_opening += _d2(acc.get("opening_balance_rub"))

        month_keys: set[str] = set()
        if date_from is not None and date_to is not None:
            cur_m = date_from.replace(day=1)
            end_m = date_to.replace(day=1)
            while cur_m <= end_m:
                month_keys.add(cur_m.strftime("%Y-%m"))
                cur_m = add_months(cur_m, 1)
        else:
            for op in all_ops:
                if (date_from is None or op.op_date >= date_from) and (
                    date_to is None or op.op_date <= date_to
                ):
                    month_keys.add(op.op_date.strftime("%Y-%m"))

        sorted_months = sorted(month_keys)
        first_month_str = (
            sorted_months[0]
            if sorted_months
            else (date_from.strftime("%Y-%m") if date_from else _today_msk().strftime("%Y-%m"))
        )

        running_opening = _d2(base_opening)
        for op in all_ops:
            op_ym = op.op_date.strftime("%Y-%m")
            if date_from is not None:
                if op.op_date < date_from:
                    running_opening += _d2(op.amount_rub)
            elif sorted_months and op_ym < first_month_str:
                running_opening += _d2(op.amount_rub)
        running_opening = _d2(running_opening)

        ops_by_month: dict[str, list[CashflowOperationRead]] = defaultdict(list)
        for op in all_ops:
            if (date_from is None or op.op_date >= date_from) and (
                date_to is None or op.op_date <= date_to
            ):
                ops_by_month[op.op_date.strftime("%Y-%m")].append(op)

        month_rows: list[MonthlyCashflowRow] = []
        tot_op_in = _ZERO
        tot_op_out = _ZERO
        tot_inv_in = _ZERO
        tot_inv_out = _ZERO
        tot_fin_in = _ZERO
        tot_fin_out = _ZERO
        tot_by_mp: dict[str, Decimal] = {
            "wb": _ZERO,
            "ozon": _ZERO,
            "ym": _ZERO,
            "unallocated": _ZERO,
        }
        tot_by_cat: dict[str, Decimal] = defaultdict(lambda: _ZERO)
        overall_opening = running_opening

        for ym in sorted_months:
            m_opening = running_opening
            op_in = op_out = inv_in = inv_out = fin_in = fin_out = _ZERO
            m_by_mp: dict[str, Decimal] = {
                "wb": _ZERO,
                "ozon": _ZERO,
                "ym": _ZERO,
                "unallocated": _ZERO,
            }
            m_by_cat: dict[str, Decimal] = defaultdict(lambda: _ZERO)

            for op in ops_by_month.get(ym, []):
                amt = _d2(op.amount_rub)
                if op.category_group == "operating":
                    if amt >= _ZERO:
                        op_in += amt
                    else:
                        op_out += abs(amt)
                elif op.category_group == "investing":
                    if amt >= _ZERO:
                        inv_in += amt
                    else:
                        inv_out += abs(amt)
                else:
                    if amt >= _ZERO:
                        fin_in += amt
                    else:
                        fin_out += abs(amt)

                mp_bucket = op.marketplace if op.marketplace in _VALID_MPS else "unallocated"
                m_by_mp[mp_bucket] += amt
                tot_by_mp[mp_bucket] += amt
                m_by_cat[op.category] += amt
                tot_by_cat[op.category] += amt

            op_in, op_out = _d2(op_in), _d2(op_out)
            inv_in, inv_out = _d2(inv_in), _d2(inv_out)
            fin_in, fin_out = _d2(fin_in), _d2(fin_out)
            m_inflows = _d2(op_in + inv_in + fin_in)
            m_outflows = _d2(op_out + inv_out + fin_out)
            m_net = _d2(m_inflows - m_outflows)
            m_closing = _d2(m_opening + m_net)
            rec_ok = abs((m_opening + m_inflows - m_outflows) - m_closing) <= _CENT

            month_rows.append(
                MonthlyCashflowRow(
                    month=ym,
                    opening_cash_rub=float(m_opening),
                    operating_inflows_rub=float(op_in),
                    operating_outflows_rub=float(op_out),
                    operating_net_rub=float(_d2(op_in - op_out)),
                    investing_inflows_rub=float(inv_in),
                    investing_outflows_rub=float(inv_out),
                    investing_net_rub=float(_d2(inv_in - inv_out)),
                    financing_inflows_rub=float(fin_in),
                    financing_outflows_rub=float(fin_out),
                    financing_net_rub=float(_d2(fin_in - fin_out)),
                    total_inflows_rub=float(m_inflows),
                    total_outflows_rub=float(m_outflows),
                    net_cashflow_rub=float(m_net),
                    closing_cash_rub=float(m_closing),
                    reconciliation_ok=rec_ok,
                    by_marketplace={k: float(_d2(v)) for k, v in m_by_mp.items()},
                    by_category={k: float(_d2(v)) for k, v in sorted(m_by_cat.items())},
                )
            )
            running_opening = m_closing
            tot_op_in += op_in
            tot_op_out += op_out
            tot_inv_in += inv_in
            tot_inv_out += inv_out
            tot_fin_in += fin_in
            tot_fin_out += fin_out

        tot_op_in, tot_op_out = _d2(tot_op_in), _d2(tot_op_out)
        tot_inv_in, tot_inv_out = _d2(tot_inv_in), _d2(tot_inv_out)
        tot_fin_in, tot_fin_out = _d2(tot_fin_in), _d2(tot_fin_out)
        tot_inflows = _d2(tot_op_in + tot_inv_in + tot_fin_in)
        tot_outflows = _d2(tot_op_out + tot_inv_out + tot_fin_out)
        tot_net = _d2(tot_inflows - tot_outflows)
        tot_closing = _d2(overall_opening + tot_net)
        tot_rec_ok = abs((overall_opening + tot_inflows - tot_outflows) - tot_closing) <= _CENT

        totals_row = MonthlyCashflowRow(
            month="total",
            opening_cash_rub=float(overall_opening),
            operating_inflows_rub=float(tot_op_in),
            operating_outflows_rub=float(tot_op_out),
            operating_net_rub=float(_d2(tot_op_in - tot_op_out)),
            investing_inflows_rub=float(tot_inv_in),
            investing_outflows_rub=float(tot_inv_out),
            investing_net_rub=float(_d2(tot_inv_in - tot_inv_out)),
            financing_inflows_rub=float(tot_fin_in),
            financing_outflows_rub=float(tot_fin_out),
            financing_net_rub=float(_d2(tot_fin_in - tot_fin_out)),
            total_inflows_rub=float(tot_inflows),
            total_outflows_rub=float(tot_outflows),
            net_cashflow_rub=float(tot_net),
            closing_cash_rub=float(tot_closing),
            reconciliation_ok=tot_rec_ok,
            by_marketplace={k: float(_d2(v)) for k, v in tot_by_mp.items()},
            by_category={k: float(_d2(v)) for k, v in sorted(tot_by_cat.items())},
        )
        return MonthlyCashflowResponse(months=month_rows, totals=totals_row)

    # -- Marketplace Auto-Payout Sync (WB + Ozon + YM) ------------------------------------

    def sync_payouts(self, req: SyncPayoutsRequest | None = None) -> SyncPayoutsResponse:
        params = req or SyncPayoutsRequest()
        d_to = params.date_to or _today_msk()
        d_from = params.date_from or (d_to - timedelta(days=29))
        if d_from > d_to:
            raise HTTPException(status_code=422, detail="date_from must be on or before date_to")

        cid = self.ensure_default_account(params.cash_account_id)
        accounts = self._resolve_mp_accounts(params.marketplace)
        target_mps = (
            [params.marketplace] if params.marketplace in _VALID_MPS else ["wb", "ozon", "ym"]
        )
        known_refs = self._existing_external_refs()

        by_mp: dict[str, SyncPayoutsMarketplaceStatus] = {}
        total_synced = 0
        total_skipped = 0

        for mp in target_mps:
            mp_accounts = [aid for m, aid in accounts if m == mp]
            if not mp_accounts:
                by_mp[mp] = SyncPayoutsMarketplaceStatus(
                    synced=0,
                    skipped_existing=0,
                    total_amount_rub=0.0,
                    status="no_accounts",
                    note="Нет подключённых кабинетов для данной площадки.",
                )
                continue

            candidates: list[tuple[str, str, date, Decimal, str]] = []
            # Tuple: (account_id, external_ref, op_date, positive_amount_dec, comment)

            if mp == "ozon":
                covered_ozon_days: set[tuple[str, date]] = set()
                raw_ozon_rows = self._safe_query_named(
                    "SELECT account_id, day, payouts FROM raw_ozon_finance_balance FINAL"
                    " WHERE account_id IN {accounts:Array(String)}"
                    " AND day BETWEEN {dfrom:Date} AND {dto:Date}"
                    " AND payouts != 0"
                    " AND ('ozon', account_id) IN ("
                    "   SELECT marketplace, account_id FROM dim_account FINAL"
                    "   WHERE organization_id = {oid:String}"
                    " )",
                    {"oid": self._org, "accounts": mp_accounts, "dfrom": d_from, "dto": d_to},
                )
                for r in raw_ozon_rows:
                    aid = str(r["account_id"])
                    day_val = _to_date(r["day"])
                    amt = abs(_d2(r.get("payouts")))
                    if amt <= _ZERO:
                        continue
                    covered_ozon_days.add((aid, day_val))
                    candidates.append(
                        (
                            aid,
                            f"mp_payout:ozon:{aid}:{day_val.isoformat()}",
                            day_val,
                            amt,
                            f"Автовыплата Ozon ({aid}) за {day_val.isoformat()}",
                        )
                    )

                mart_ozon_rows = self._safe_query_named(
                    "SELECT account_id, day, sum(payouts) AS payouts"
                    " FROM mrt_finance_daily FINAL"
                    " WHERE marketplace = 'ozon'"
                    " AND account_id IN {accounts:Array(String)}"
                    " AND day BETWEEN {dfrom:Date} AND {dto:Date}"
                    " AND payouts IS NOT NULL AND payouts != 0"
                    " AND (marketplace, account_id) IN ("
                    "   SELECT marketplace, account_id FROM dim_account FINAL"
                    "   WHERE organization_id = {oid:String}"
                    " )"
                    " GROUP BY account_id, day",
                    {"oid": self._org, "accounts": mp_accounts, "dfrom": d_from, "dto": d_to},
                    settings=PARTITION_LOCAL_FINAL,
                )
                for r in mart_ozon_rows:
                    aid = str(r["account_id"])
                    day_val = _to_date(r["day"])
                    if (aid, day_val) in covered_ozon_days:
                        continue
                    amt = abs(_d2(r.get("payouts")))
                    if amt <= _ZERO:
                        continue
                    candidates.append(
                        (
                            aid,
                            f"mp_payout:ozon:{aid}:{day_val.isoformat()}",
                            day_val,
                            amt,
                            f"Автовыплата Ozon ({aid}) за {day_val.isoformat()}",
                        )
                    )

            elif mp == "ym":
                covered_ym_dates: set[tuple[str, date]] = set()
                seen_ym_orders: set[tuple[str, date, str]] = set()

                if self._table_exists("raw_ym_bank_orders"):
                    bo_rows = self._safe_query_named(
                        "SELECT account_id, bank_order_date, bank_order_id, amount_rub"
                        " FROM raw_ym_bank_orders FINAL"
                        " WHERE account_id IN {accounts:Array(String)}"
                        " AND bank_order_date BETWEEN {dfrom:Date} AND {dto:Date}"
                        " AND ('ym', account_id) IN ("
                        "   SELECT marketplace, account_id FROM dim_account FINAL"
                        "   WHERE organization_id = {oid:String}"
                        " )",
                        {"oid": self._org, "accounts": mp_accounts, "dfrom": d_from, "dto": d_to},
                    )
                    for r in bo_rows:
                        aid = str(r["account_id"])
                        bo_date = _to_date(r["bank_order_date"])
                        bo_id = str(r.get("bank_order_id") or "").strip()
                        amt = abs(_d2(r.get("amount_rub")))
                        if not bo_id or amt <= _ZERO:
                            continue
                        key = (aid, bo_date, bo_id)
                        if key in seen_ym_orders:
                            continue
                        seen_ym_orders.add(key)
                        covered_ym_dates.add((aid, bo_date))
                        candidates.append(
                            (
                                aid,
                                f"mp_payout:ym:{aid}:{bo_date.isoformat()}:{bo_id}",
                                bo_date,
                                amt,
                                f"Платёжное поручение Яндекс Маркет №{bo_id} ({aid})",
                            )
                        )

                raw_ym_rows = self._safe_query_named(
                    "SELECT account_id,"
                    " coalesce(bank_order_date, event_date) AS bo_date,"
                    " bank_order_id,"
                    " any(coalesce(bank_order_amount, if(payout != 0, payout, amount))) AS amt"
                    " FROM raw_ym_finance FINAL"
                    " WHERE account_id IN {accounts:Array(String)}"
                    " AND bank_order_id != ''"
                    " AND coalesce(bank_order_date, event_date) BETWEEN {dfrom:Date} AND {dto:Date}"
                    " AND ('ym', account_id) IN ("
                    "   SELECT marketplace, account_id FROM dim_account FINAL"
                    "   WHERE organization_id = {oid:String}"
                    " )"
                    " GROUP BY account_id, bo_date, bank_order_id",
                    {"oid": self._org, "accounts": mp_accounts, "dfrom": d_from, "dto": d_to},
                )
                for r in raw_ym_rows:
                    aid = str(r["account_id"])
                    bo_date = _to_date(r["bo_date"])
                    bo_id = str(r.get("bank_order_id") or "").strip()
                    amt = abs(_d2(r.get("amt")))
                    if not bo_id or amt <= _ZERO:
                        continue
                    key = (aid, bo_date, bo_id)
                    if key in seen_ym_orders:
                        continue
                    seen_ym_orders.add(key)
                    covered_ym_dates.add((aid, bo_date))
                    candidates.append(
                        (
                            aid,
                            f"mp_payout:ym:{aid}:{bo_date.isoformat()}:{bo_id}",
                            bo_date,
                            amt,
                            f"Платёжное поручение Яндекс Маркет №{bo_id} ({aid})",
                        )
                    )

                mart_ym_rows = self._safe_query_named(
                    "SELECT account_id, day, sum(payouts) AS payouts"
                    " FROM mrt_finance_daily FINAL"
                    " WHERE marketplace = 'ym'"
                    " AND account_id IN {accounts:Array(String)}"
                    " AND day BETWEEN {dfrom:Date} AND {dto:Date}"
                    " AND payouts IS NOT NULL AND payouts != 0"
                    " AND (marketplace, account_id) IN ("
                    "   SELECT marketplace, account_id FROM dim_account FINAL"
                    "   WHERE organization_id = {oid:String}"
                    " )"
                    " GROUP BY account_id, day",
                    {"oid": self._org, "accounts": mp_accounts, "dfrom": d_from, "dto": d_to},
                    settings=PARTITION_LOCAL_FINAL,
                )
                for r in mart_ym_rows:
                    aid = str(r["account_id"])
                    day_val = _to_date(r["day"])
                    if (aid, day_val) in covered_ym_dates:
                        continue
                    amt = abs(_d2(r.get("payouts")))
                    if amt <= _ZERO:
                        continue
                    candidates.append(
                        (
                            aid,
                            f"mp_payout:ym:{aid}:{day_val.isoformat()}",
                            day_val,
                            amt,
                            f"Автовыплата Яндекс Маркет ({aid}) за {day_val.isoformat()}",
                        )
                    )

            elif mp == "wb":
                mart_wb_rows = self._safe_query_named(
                    "SELECT account_id, day, sum(payouts) AS payouts"
                    " FROM mrt_finance_daily FINAL"
                    " WHERE marketplace = 'wb'"
                    " AND account_id IN {accounts:Array(String)}"
                    " AND day BETWEEN {dfrom:Date} AND {dto:Date}"
                    " AND payouts IS NOT NULL AND payouts != 0"
                    " AND (marketplace, account_id) IN ("
                    "   SELECT marketplace, account_id FROM dim_account FINAL"
                    "   WHERE organization_id = {oid:String}"
                    " )"
                    " GROUP BY account_id, day",
                    {"oid": self._org, "accounts": mp_accounts, "dfrom": d_from, "dto": d_to},
                    settings=PARTITION_LOCAL_FINAL,
                )
                for r in mart_wb_rows:
                    aid = str(r["account_id"])
                    day_val = _to_date(r["day"])
                    amt = abs(_d2(r.get("payouts")))
                    if amt <= _ZERO:
                        continue
                    candidates.append(
                        (
                            aid,
                            f"mp_payout:wb:{aid}:{day_val.isoformat()}",
                            day_val,
                            amt,
                            f"Автовыплата Wildberries ({aid}) за {day_val.isoformat()}",
                        )
                    )

            mp_synced = 0
            mp_skipped = 0
            mp_total = _ZERO
            for aid, ext_ref, op_date, amt, comment in candidates:
                if ext_ref in known_refs:
                    mp_skipped += 1
                    continue
                known_refs.add(ext_ref)
                self.create_operation(
                    CashflowOperationCreate(
                        cash_account_id=cid,
                        op_date=op_date,
                        amount_rub=float(amt),
                        category_group="operating",
                        category="mp_payout",
                        counterparty=_MP_LABELS[mp],
                        marketplace=mp,  # type: ignore[arg-type]
                        account_id=aid,
                        source="mp_auto_payout",
                        external_ref=ext_ref,
                        comment=comment,
                    )
                )
                mp_synced += 1
                mp_total += amt

            if mp == "wb" and mp_synced == 0 and mp_skipped == 0:
                by_mp[mp] = SyncPayoutsMarketplaceStatus(
                    synced=0,
                    skipped_existing=0,
                    total_amount_rub=0.0,
                    status="no_direct_payout_feed",
                    note=(
                        "Площадка не передаёт банковские платёжки напрямую; "
                        "используйте импорт банковской выписки или укажите выплаты."
                    ),
                )
            else:
                by_mp[mp] = SyncPayoutsMarketplaceStatus(
                    synced=mp_synced,
                    skipped_existing=mp_skipped,
                    total_amount_rub=float(_d2(mp_total)),
                    status="ok",
                    note="",
                )
            total_synced += mp_synced
            total_skipped += mp_skipped

        return SyncPayoutsResponse(
            date_from=d_from,
            date_to=d_to,
            cash_account_id=cid,
            synced=total_synced,
            skipped_existing=total_skipped,
            by_marketplace=by_mp,
        )

    # -- Planned Cashflow & Payment Calendar ----------------------------------------------

    @staticmethod
    def _row_to_planned(r: dict[str, Any]) -> PlannedCashflowRead:
        mp_raw = _norm_mp(str(r.get("marketplace") or ""))
        mp_val = mp_raw if mp_raw in _VALID_MPS else ""
        return PlannedCashflowRead(
            planned_id=str(r["planned_id"]),
            organization_id=str(r.get("organization_id") or ""),
            cash_account_id=str(r.get("cash_account_id") or ""),
            planned_date=_to_date(r["planned_date"]),
            amount_rub=float(_d2(r.get("amount_rub"))),
            category_group=r.get("category_group") or "operating",
            category=str(r.get("category") or "other"),
            counterparty=str(r.get("counterparty") or ""),
            marketplace=mp_val,  # type: ignore[arg-type]
            account_id=str(r.get("account_id") or ""),
            recurrence=r.get("recurrence") or "once",
            recurrence_end_date=_to_date_opt(r.get("recurrence_end_date")),
            status=r.get("status") or "planned",
            instrument_id=str(r.get("instrument_id") or ""),
            comment=str(r.get("comment") or ""),
            created_at=r.get("created_at"),
            updated_at=r.get("updated_at"),
        )

    def list_planned(self, *, status_filter: str | None = None) -> list[PlannedCashflowRead]:
        conds = ["organization_id = {oid:String}", "is_deleted = 0"]
        params: dict[str, Any] = {"oid": self._org}
        if status_filter:
            conds.append("status = {st:String}")
            params["st"] = status_filter
        rows = self._query_named(
            f"SELECT {_PLANNED_COLS} FROM dim_planned_cashflow FINAL"
            f" WHERE {' AND '.join(conds)}"
            " ORDER BY planned_date ASC, created_at ASC",
            params,
            settings=PARTITION_LOCAL_FINAL,
        )
        return [self._row_to_planned(r) for r in rows]

    def get_planned(self, planned_id: str) -> PlannedCashflowRead | None:
        rows = self._query_named(
            f"SELECT {_PLANNED_COLS} FROM dim_planned_cashflow FINAL"
            " WHERE organization_id = {oid:String} AND planned_id = {pid:String}"
            " AND is_deleted = 0",
            {"oid": self._org, "pid": planned_id},
            settings=PARTITION_LOCAL_FINAL,
        )
        return self._row_to_planned(rows[0]) if rows else None

    def create_planned(self, data: PlannedCashflowCreate) -> PlannedCashflowRead:
        if data.marketplace and data.account_id:
            self._ensure_mp_account_access(data.marketplace, data.account_id)
        now = utc_now()
        pid = str(uuid.uuid4())
        amt = _d2(data.amount_rub)
        self._ch.command(
            _PLANNED_INSERT,
            parameters={
                "planned_id": pid,
                "organization_id": self._org,
                "cash_account_id": data.cash_account_id,
                "planned_date": data.planned_date,
                "amount_rub": float(amt),
                "category_group": data.category_group,
                "category": data.category,
                "counterparty": data.counterparty,
                "marketplace": data.marketplace,
                "account_id": data.account_id,
                "recurrence": data.recurrence,
                "recurrence_end_date": data.recurrence_end_date,
                "status": data.status,
                "instrument_id": data.instrument_id,
                "comment": data.comment,
                "is_deleted": 0,
                "created_at": now,
                "updated_at": now,
            },
        )
        return PlannedCashflowRead(
            planned_id=pid,
            organization_id=self._org,
            cash_account_id=data.cash_account_id,
            planned_date=data.planned_date,
            amount_rub=float(amt),
            category_group=data.category_group,
            category=data.category,
            counterparty=data.counterparty,
            marketplace=data.marketplace,  # type: ignore[arg-type]
            account_id=data.account_id,
            recurrence=data.recurrence,
            recurrence_end_date=data.recurrence_end_date,
            status=data.status,
            instrument_id=data.instrument_id,
            comment=data.comment,
            created_at=now,
            updated_at=now,
        )

    def update_planned(
        self, planned_id: str, data: PlannedCashflowUpdate
    ) -> PlannedCashflowRead | None:
        existing = self.get_planned(planned_id)
        if existing is None:
            return None
        changes = data.model_dump(exclude_none=True)
        new_mp = changes.get("marketplace", existing.marketplace)
        new_aid = changes.get("account_id", existing.account_id)
        if new_mp and new_aid:
            self._ensure_mp_account_access(str(new_mp), str(new_aid))
        if not new_mp and new_aid:
            changes["account_id"] = ""

        now = _next_updated_at(existing.updated_at)
        updated = existing.model_copy(
            update={
                **changes,
                "created_at": existing.created_at or now,
                "updated_at": now,
            }
        )
        if (
            updated.recurrence_end_date is not None
            and updated.recurrence_end_date < updated.planned_date
        ):
            raise HTTPException(
                status_code=422, detail="recurrence_end_date must be on or after planned_date"
            )
        amt = _d2(updated.amount_rub)
        self._ch.command(
            _PLANNED_INSERT,
            parameters={
                "planned_id": updated.planned_id,
                "organization_id": self._org,
                "cash_account_id": updated.cash_account_id,
                "planned_date": updated.planned_date,
                "amount_rub": float(amt),
                "category_group": updated.category_group,
                "category": updated.category,
                "counterparty": updated.counterparty,
                "marketplace": updated.marketplace,
                "account_id": updated.account_id,
                "recurrence": updated.recurrence,
                "recurrence_end_date": updated.recurrence_end_date,
                "status": updated.status,
                "instrument_id": updated.instrument_id,
                "comment": updated.comment,
                "is_deleted": 0,
                "created_at": updated.created_at or now,
                "updated_at": now,
            },
        )
        old_ym = existing.planned_date.year * 100 + existing.planned_date.month
        new_ym = updated.planned_date.year * 100 + updated.planned_date.month
        if new_ym != old_ym:
            self._ch.command(
                "ALTER TABLE dim_planned_cashflow DELETE"
                " WHERE organization_id = {oid:String} AND planned_id = {pid:String}"
                " AND toYYYYMM(planned_date) = {old_ym:UInt32}",
                parameters={"oid": self._org, "pid": planned_id, "old_ym": old_ym},
                settings={"mutations_sync": 2},
            )
        return updated.model_copy(update={"amount_rub": float(amt)})

    def delete_planned(self, planned_id: str) -> bool:
        existing = self.get_planned(planned_id)
        if existing is None:
            return False
        now = _next_updated_at(existing.updated_at)
        self._ch.command(
            _PLANNED_INSERT,
            parameters={
                "planned_id": existing.planned_id,
                "organization_id": self._org,
                "cash_account_id": existing.cash_account_id,
                "planned_date": existing.planned_date,
                "amount_rub": float(_d2(existing.amount_rub)),
                "category_group": existing.category_group,
                "category": existing.category,
                "counterparty": existing.counterparty,
                "marketplace": existing.marketplace,
                "account_id": existing.account_id,
                "recurrence": existing.recurrence,
                "recurrence_end_date": existing.recurrence_end_date,
                "status": existing.status,
                "instrument_id": existing.instrument_id,
                "comment": existing.comment,
                "is_deleted": 1,
                "created_at": existing.created_at or now,
                "updated_at": now,
            },
        )
        return True

    def get_calendar(
        self,
        *,
        horizon_days: int = 30,
        as_of_date: date | None = None,
        cash_account_id: str | None = None,
        marketplace: str | None = None,
        include_loans: bool = True,
    ) -> CashCalendarResponse:
        if horizon_days not in (30, 60, 90):
            raise HTTPException(status_code=422, detail="horizon_days must be 30, 60, or 90")
        start_day = as_of_date or _today_msk()
        end_day = start_day + timedelta(days=horizon_days)
        mp_norm = _norm_mp(marketplace)

        cid_filter = (cash_account_id or "").strip()
        starting_cash = _ZERO
        for acc in self._raw_accounts():
            if int(acc.get("is_active", 1)) != 1:
                continue
            if cid_filter and str(acc["cash_account_id"]) != cid_filter:
                continue
            starting_cash += _d2(acc.get("opening_balance_rub"))

        deltas = self._account_balances(
            as_of_date=start_day,
            include_inactive=bool(cid_filter),
        )
        if cid_filter:
            starting_cash += deltas.get(cid_filter, _ZERO)
        else:
            for d_val in deltas.values():
                starting_cash += d_val
        starting_cash = _d2(starting_cash)

        events_by_day: dict[date, list[CalendarEventItem]] = defaultdict(list)

        for p in self.list_planned(status_filter="planned"):
            if (
                cash_account_id
                and p.cash_account_id
                and p.cash_account_id != cash_account_id.strip()
            ):
                continue
            if mp_norm and p.marketplace != mp_norm:
                continue
            limit_end = min(end_day, p.recurrence_end_date) if p.recurrence_end_date else end_day
            if limit_end < start_day:
                continue

            occurrences: list[date] = []
            if p.recurrence == "once":
                if start_day <= p.planned_date <= limit_end:
                    occurrences.append(p.planned_date)
            elif p.recurrence == "weekly":
                cur = p.planned_date
                while cur <= limit_end:
                    if cur >= start_day:
                        occurrences.append(cur)
                    cur += timedelta(days=7)
            elif p.recurrence == "monthly":
                step = 0
                while True:
                    cur = add_months(p.planned_date, step)
                    if cur > limit_end:
                        break
                    if cur >= start_day:
                        occurrences.append(cur)
                    step += 1

            title = p.counterparty or p.comment or p.category
            for occ_day in occurrences:
                events_by_day[occ_day].append(
                    CalendarEventItem(
                        source_type="planned",
                        source_id=p.planned_id,
                        title=title,
                        category_group=p.category_group,
                        category=p.category,
                        counterparty=p.counterparty,
                        marketplace=p.marketplace,
                        amount_rub=p.amount_rub,
                    )
                )

        if include_loans and not mp_norm:
            for loan in self._raw_loans():
                if str(loan.get("status") or "active") != "active":
                    continue
                loan_cid = str(loan.get("cash_account_id") or "")
                if cash_account_id and loan_cid and loan_cid != cash_account_id.strip():
                    continue
                sched = build_repayment_schedule(
                    principal_rub=Decimal(str(loan["principal_rub"])),
                    received_date=_to_date(loan["received_date"]),
                    term_months=int(loan["term_months"]),
                    annual_rate_pct=Decimal(str(loan["annual_rate_pct"])),
                    repayment_type=loan.get("repayment_type") or "annuity",
                )
                counterparty = str(loan.get("counterparty") or "Займ")
                inst_id = str(loan["instrument_id"])
                for inst in sched:
                    if start_day <= inst.due_date <= end_day and inst.total_payment_rub > _ZERO:
                        events_by_day[inst.due_date].append(
                            CalendarEventItem(
                                source_type="loan_installment",
                                source_id=inst_id,
                                title=f"Платёж по займу: {counterparty} (#{inst.period_index})",
                                category_group="financing",
                                category="loan_payment",
                                counterparty=counterparty,
                                marketplace="",
                                amount_rub=-float(inst.total_payment_rub),
                            )
                        )

        daily_rows: list[DailyCashProjectionRow] = []
        running = starting_cash
        min_cash = starting_cash
        min_date = start_day

        gap_start: date | None = None
        gap_end: date | None = None
        gap_worst_date: date | None = None
        gap_min_bal = _ZERO
        gap_drivers: list[str] = []
        cash_gaps: list[CashGapItem] = []

        cur_day = start_day
        while cur_day <= end_day:
            day_open = running
            day_events = events_by_day.get(cur_day, [])
            inflows = _ZERO
            outflows = _ZERO
            for ev in day_events:
                amt = _d2(ev.amount_rub)
                if amt >= _ZERO:
                    inflows += amt
                else:
                    outflows += abs(amt)
            inflows = _d2(inflows)
            outflows = _d2(outflows)
            net = _d2(inflows - outflows)
            day_close = _d2(day_open + net)
            is_gap = day_close < _ZERO

            if day_close < min_cash:
                min_cash = day_close
                min_date = cur_day

            if is_gap:
                day_driver_names = [ev.title for ev in day_events if _d2(ev.amount_rub) < _ZERO]
                if gap_start is None:
                    gap_start = cur_day
                    gap_end = cur_day
                    gap_worst_date = cur_day
                    gap_min_bal = day_close
                    gap_drivers = list(dict.fromkeys(day_driver_names))
                else:
                    gap_end = cur_day
                    if day_close < gap_min_bal:
                        gap_min_bal = day_close
                        gap_worst_date = cur_day
                    for drv in day_driver_names:
                        if drv not in gap_drivers and len(gap_drivers) < 10:
                            gap_drivers.append(drv)
            elif gap_start is not None:
                assert gap_end is not None and gap_worst_date is not None
                cash_gaps.append(
                    CashGapItem(
                        start_date=gap_start,
                        end_date=gap_end,
                        worst_date=gap_worst_date,
                        min_balance_rub=float(gap_min_bal),
                        shortfall_rub=float(abs(gap_min_bal)),
                        drivers=gap_drivers,
                    )
                )
                gap_start = None
                gap_drivers = []

            daily_rows.append(
                DailyCashProjectionRow(
                    day=cur_day,
                    opening_cash_rub=float(day_open),
                    inflows_rub=float(inflows),
                    outflows_rub=float(outflows),
                    net_rub=float(net),
                    closing_cash_rub=float(day_close),
                    is_cash_gap=is_gap,
                    events=day_events,
                )
            )
            running = day_close
            cur_day += timedelta(days=1)

        if gap_start is not None:
            assert gap_end is not None and gap_worst_date is not None
            cash_gaps.append(
                CashGapItem(
                    start_date=gap_start,
                    end_date=gap_end,
                    worst_date=gap_worst_date,
                    min_balance_rub=float(gap_min_bal),
                    shortfall_rub=float(abs(gap_min_bal)),
                    drivers=gap_drivers,
                )
            )

        return CashCalendarResponse(
            as_of_date=start_day,
            horizon_days=horizon_days,  # type: ignore[arg-type]
            starting_cash_rub=float(starting_cash),
            min_projected_cash_rub=float(_d2(min_cash)),
            min_projected_date=min_date,
            has_cash_gap=bool(cash_gaps),
            cash_gaps=cash_gaps,
            daily_projection=daily_rows,
        )

    # -- Financing Instruments (Loans, Credit Lines, Investments) -------------------------

    def _raw_loans(self) -> list[dict[str, Any]]:
        return self._query_named(
            f"SELECT {_LOAN_COLS} FROM dim_financing_instrument FINAL"
            " WHERE organization_id = {oid:String} AND is_deleted = 0"
            " ORDER BY received_date DESC, created_at DESC",
            {"oid": self._org},
        )

    def _row_to_loan(self, r: dict[str, Any], as_of: date | None = None) -> FinancingInstrumentRead:
        principal = _d2(r["principal_rub"])
        rec_date = _to_date(r["received_date"])
        term = int(r["term_months"])
        rate = Decimal(str(r["annual_rate_pct"]))
        raw_rep = str(r.get("repayment_type") or "annuity")
        if raw_rep == "bullet_end":
            rep_type: RepaymentType = "bullet_end"
        elif raw_rep == "differentiated":
            rep_type = "differentiated"
        else:
            rep_type = "annuity"
        schedule = build_repayment_schedule(
            principal_rub=principal,
            received_date=rec_date,
            term_months=term,
            annual_rate_pct=rate,
            repayment_type=rep_type,
        )
        m_interest, m_dds = summary_monthly_metrics(
            principal_rub=principal,
            term_months=term,
            annual_rate_pct=rate,
            repayment_type=rep_type,
        )
        status_val: InstrumentStatus = (
            "closed" if str(r.get("status") or "") == "closed" else "active"
        )
        if status_val == "closed":
            rem_principal = _ZERO
        else:
            rem_principal = remaining_principal_as_of(
                schedule, rec_date, principal, as_of or _today_msk()
            )
        return FinancingInstrumentRead(
            instrument_id=str(r["instrument_id"]),
            organization_id=str(r.get("organization_id") or self._org),
            kind=r.get("kind") or "loan",
            counterparty=str(r["counterparty"]),
            cash_account_id=str(r.get("cash_account_id") or "main"),
            principal_rub=float(principal),
            received_date=rec_date,
            term_months=term,
            annual_rate_pct=float(rate),
            repayment_type=rep_type,
            monthly_interest_pnl_rub=float(m_interest),
            monthly_cashflow_dds_rub=float(m_dds),
            remaining_principal_rub=float(rem_principal),
            status=status_val,
            comment=str(r.get("comment") or ""),
            created_at=r.get("created_at"),
            updated_at=r.get("updated_at"),
        )

    def list_loans(self, *, as_of_date: date | None = None) -> LoansListResponse:
        items = [self._row_to_loan(r, as_of=as_of_date) for r in self._raw_loans()]
        active = [item for item in items if item.status == "active"]
        summary = LoansSummary(
            active_count=len(active),
            total_principal_rub=float(
                _d2(sum((Decimal(str(i.principal_rub)) for i in active), _ZERO))
            ),
            remaining_debt_rub=float(
                _d2(sum((Decimal(str(i.remaining_principal_rub)) for i in active), _ZERO))
            ),
            monthly_interest_pnl_rub=float(
                _d2(sum((Decimal(str(i.monthly_interest_pnl_rub)) for i in active), _ZERO))
            ),
            monthly_cashflow_dds_rub=float(
                _d2(sum((Decimal(str(i.monthly_cashflow_dds_rub)) for i in active), _ZERO))
            ),
        )
        return LoansListResponse(items=items, summary=summary)

    def get_loan(self, instrument_id: str) -> FinancingInstrumentRead | None:
        rows = self._query_named(
            f"SELECT {_LOAN_COLS} FROM dim_financing_instrument FINAL"
            " WHERE organization_id = {oid:String} AND instrument_id = {iid:String}"
            " AND is_deleted = 0",
            {"oid": self._org, "iid": instrument_id},
        )
        return self._row_to_loan(rows[0]) if rows else None

    def get_loan_schedule(self, instrument_id: str) -> LoanScheduleResponse | None:
        loan = self.get_loan(instrument_id)
        if loan is None:
            return None
        sched = build_repayment_schedule(
            principal_rub=Decimal(str(loan.principal_rub)),
            received_date=loan.received_date,
            term_months=loan.term_months,
            annual_rate_pct=Decimal(str(loan.annual_rate_pct)),
            repayment_type=loan.repayment_type,
        )
        return LoanScheduleResponse(
            instrument=loan,
            schedule=[
                ScheduleInstallmentRead(
                    period_index=s.period_index,
                    due_date=s.due_date,
                    opening_principal_rub=float(s.opening_principal_rub),
                    principal_payment_rub=float(s.principal_payment_rub),
                    interest_payment_rub=float(s.interest_payment_rub),
                    total_payment_rub=float(s.total_payment_rub),
                    closing_principal_rub=float(s.closing_principal_rub),
                )
                for s in sched
            ],
        )

    def create_loan(self, data: FinancingInstrumentCreate) -> FinancingInstrumentRead:
        cid = self.ensure_default_account(data.cash_account_id or "main")
        now = utc_now()
        instrument_id = str(uuid.uuid4())
        principal = _d2(data.principal_rub)
        m_interest, m_dds = summary_monthly_metrics(
            principal_rub=principal,
            term_months=data.term_months,
            annual_rate_pct=data.annual_rate_pct,
            repayment_type=data.repayment_type,
        )
        self._ch.command(
            _LOAN_INSERT,
            parameters={
                "instrument_id": instrument_id,
                "organization_id": self._org,
                "kind": data.kind,
                "counterparty": data.counterparty,
                "cash_account_id": cid,
                "principal_rub": float(principal),
                "received_date": data.received_date,
                "term_months": data.term_months,
                "annual_rate_pct": float(data.annual_rate_pct),
                "repayment_type": data.repayment_type,
                "monthly_interest_pnl_rub": float(m_interest),
                "monthly_cashflow_dds_rub": float(m_dds),
                "status": data.status,
                "comment": data.comment,
                "is_deleted": 0,
                "created_at": now,
                "updated_at": now,
            },
        )
        if data.record_receipt_in_dds:
            ext_ref = f"loan_receipt:{instrument_id}"
            if ext_ref not in self._existing_external_refs():
                self.create_operation(
                    CashflowOperationCreate(
                        cash_account_id=cid,
                        op_date=data.received_date,
                        amount_rub=float(principal),
                        category_group="financing",
                        category="loan_receipt",
                        counterparty=data.counterparty,
                        marketplace="",
                        account_id="",
                        source="loan_schedule",
                        external_ref=ext_ref,
                        comment=f"Получение средств ({data.kind}): {data.counterparty}",
                    )
                )
        created = self.get_loan(instrument_id)
        assert created is not None
        return created

    def update_loan(
        self, instrument_id: str, data: FinancingInstrumentUpdate
    ) -> FinancingInstrumentRead | None:
        existing = self.get_loan(instrument_id)
        if existing is None:
            return None
        now = _next_updated_at(existing.updated_at)
        changes = data.model_dump(exclude_none=True)
        updated = existing.model_copy(
            update={
                **changes,
                "created_at": existing.created_at or now,
                "updated_at": now,
            }
        )
        principal = _d2(updated.principal_rub)
        m_interest, m_dds = summary_monthly_metrics(
            principal_rub=principal,
            term_months=updated.term_months,
            annual_rate_pct=updated.annual_rate_pct,
            repayment_type=updated.repayment_type,
        )
        self._ch.command(
            _LOAN_INSERT,
            parameters={
                "instrument_id": updated.instrument_id,
                "organization_id": self._org,
                "kind": updated.kind,
                "counterparty": updated.counterparty,
                "cash_account_id": updated.cash_account_id,
                "principal_rub": float(principal),
                "received_date": updated.received_date,
                "term_months": updated.term_months,
                "annual_rate_pct": float(updated.annual_rate_pct),
                "repayment_type": updated.repayment_type,
                "monthly_interest_pnl_rub": float(m_interest),
                "monthly_cashflow_dds_rub": float(m_dds),
                "status": updated.status,
                "comment": updated.comment,
                "is_deleted": 0,
                "created_at": updated.created_at or now,
                "updated_at": now,
            },
        )
        return self.get_loan(instrument_id)

    def delete_loan(self, instrument_id: str) -> bool:
        existing = self.get_loan(instrument_id)
        if existing is None:
            return False
        now = _next_updated_at(existing.updated_at)
        self._ch.command(
            _LOAN_INSERT,
            parameters={
                "instrument_id": existing.instrument_id,
                "organization_id": self._org,
                "kind": existing.kind,
                "counterparty": existing.counterparty,
                "cash_account_id": existing.cash_account_id,
                "principal_rub": float(_d2(existing.principal_rub)),
                "received_date": existing.received_date,
                "term_months": existing.term_months,
                "annual_rate_pct": float(existing.annual_rate_pct),
                "repayment_type": existing.repayment_type,
                "monthly_interest_pnl_rub": float(_d2(existing.monthly_interest_pnl_rub)),
                "monthly_cashflow_dds_rub": float(_d2(existing.monthly_cashflow_dds_rub)),
                "status": existing.status,
                "comment": existing.comment,
                "is_deleted": 1,
                "created_at": existing.created_at or now,
                "updated_at": now,
            },
        )
        return True

    # -- Multi-Sheet XLSX Export ----------------------------------------------------------

    def export_xlsx(
        self,
        *,
        date_from: date | None = None,
        date_to: date | None = None,
        cash_account_id: str | None = None,
        marketplace: str | None = None,
        account_id: str | None = None,
        horizon_days: int = 30,
    ) -> bytes:
        monthly = self.get_monthly(
            date_from=date_from,
            date_to=date_to,
            cash_account_id=cash_account_id,
            marketplace=marketplace,
            account_id=account_id,
        )
        ops = self.list_operations(
            date_from=date_from,
            date_to=date_to,
            cash_account_id=cash_account_id,
            marketplace=marketplace,
            account_id=account_id,
            limit=10_000,
            offset=0,
        )
        calendar_data = self.get_calendar(
            horizon_days=horizon_days if horizon_days in (30, 60, 90) else 30,
            cash_account_id=cash_account_id,
            marketplace=marketplace,
        )
        loans_data = self.list_loans()

        # Sheet 1: "ДДС по месяцам"
        monthly_rows: list[list[Any]] = [
            [
                "Месяц",
                "Деньги на начало (₽)",
                "Операционные поступления (₽)",
                "Операционные расходы (₽)",
                "Операционный ЧДП (₽)",
                "Инвестиционные поступления (₽)",
                "Инвестиционные расходы (₽)",
                "Инвестиционный ЧДП (₽)",
                "Финансовые поступления (₽)",
                "Финансовые расходы (₽)",
                "Финансовый ЧДП (₽)",
                "Всего поступлений (₽)",  # noqa: RUF001
                "Всего расходов (₽)",  # noqa: RUF001
                "Чистый денежный поток (₽)",
                "Деньги на конец (₽)",
                "Сверка ДДС",
                "Wildberries (₽)",
                "Ozon (₽)",
                "Яндекс Маркет (₽)",
                "Не распределено (₽)",
            ]
        ]
        for row in [*monthly.months, monthly.totals]:
            monthly_rows.append(
                [
                    "Итого" if row.month == "total" else row.month,
                    row.opening_cash_rub,
                    row.operating_inflows_rub,
                    row.operating_outflows_rub,
                    row.operating_net_rub,
                    row.investing_inflows_rub,
                    row.investing_outflows_rub,
                    row.investing_net_rub,
                    row.financing_inflows_rub,
                    row.financing_outflows_rub,
                    row.financing_net_rub,
                    row.total_inflows_rub,
                    row.total_outflows_rub,
                    row.net_cashflow_rub,
                    row.closing_cash_rub,
                    "ОК" if row.reconciliation_ok else "Расхождение",
                    row.by_marketplace.get("wb", 0.0),
                    row.by_marketplace.get("ozon", 0.0),
                    row.by_marketplace.get("ym", 0.0),
                    row.by_marketplace.get("unallocated", 0.0),
                ]
            )

        # Sheet 2: "Журнал операций"
        op_rows: list[list[Any]] = [
            [
                "Дата",
                "Счёт",
                "Группа",
                "Статья",
                "Сумма (₽)",
                "Контрагент",
                "Площадка",
                "Кабинет",
                "Источник",
                "Внешний ID",
                "Комментарий",
            ]
        ]
        for op in ops.items:
            op_rows.append(
                [
                    op.op_date.isoformat(),
                    op.cash_account_id,
                    op.category_group,
                    op.category,
                    op.amount_rub,
                    op.counterparty or "—",
                    _MP_LABELS.get(op.marketplace, "Не распределено"),
                    op.account_id or "—",
                    op.source,
                    op.external_ref or "—",
                    op.comment or "—",
                ]
            )

        # Sheet 3: "Платёжный календарь"
        cal_rows: list[list[Any]] = [
            [
                "Дата",
                "Остаток на начало (₽)",
                "Поступления (₽)",
                "Списания (₽)",
                "Чистый поток (₽)",
                "Прогноз остатка (₽)",
                "Кассовый разрыв",
                "События",
            ]
        ]
        for d_row in calendar_data.daily_projection:
            ev_desc = "; ".join(f"{ev.title} ({ev.amount_rub:+.2f} ₽)" for ev in d_row.events)
            cal_rows.append(
                [
                    d_row.day.isoformat(),
                    d_row.opening_cash_rub,
                    d_row.inflows_rub,
                    d_row.outflows_rub,
                    d_row.net_rub,
                    d_row.closing_cash_rub,
                    "ДА" if d_row.is_cash_gap else "Нет",
                    ev_desc or "—",
                ]
            )

        # Sheet 4: "Займы и инвестиции"
        loan_rows: list[list[Any]] = [
            [
                "Тип",
                "Контрагент",
                "Счёт",
                "Сумма (₽)",
                "Дата получения",
                "Срок (мес)",
                "Ставка (% годовых)",
                "График погашения",
                "Проценты в P&L (₽/мес)",
                "Платёж в ДДС (₽/мес)",
                "Остаток долга (₽)",
                "Статус",
                "Комментарий",
            ]
        ]
        for loan in loans_data.items:
            loan_rows.append(
                [
                    loan.kind,
                    loan.counterparty,
                    loan.cash_account_id,
                    loan.principal_rub,
                    loan.received_date.isoformat(),
                    loan.term_months,
                    loan.annual_rate_pct,
                    loan.repayment_type,
                    loan.monthly_interest_pnl_rub,
                    loan.monthly_cashflow_dds_rub,
                    loan.remaining_principal_rub,
                    loan.status,
                    loan.comment or "—",
                ]
            )

        sheets: list[tuple[str, list[list[Any]]]] = [
            ("ДДС по месяцам", monthly_rows),
            ("Журнал операций", op_rows),
            ("Платёжный календарь", cal_rows),
            ("Займы и инвестиции", loan_rows),
        ]

        try:
            from openpyxl import Workbook  # type: ignore[import-untyped]
            from openpyxl.styles import Font  # type: ignore[import-untyped]
        except ImportError:
            return _build_xlsx_stdlib(sheets)

        wb = Workbook()
        bold = Font(bold=True)
        for idx, (sheet_title, sheet_rows) in enumerate(sheets):
            ws = wb.active if idx == 0 else wb.create_sheet(sheet_title)
            assert ws is not None
            ws.title = sheet_title
            for sheet_row in sheet_rows:
                ws.append(sheet_row)
            for cell in ws[1]:
                cell.font = bold

        buf = io.BytesIO()
        wb.save(buf)
        return buf.getvalue()
