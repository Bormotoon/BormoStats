"""SKU external advertising and self-buyouts CRUD and CSV/XLSX import service."""

from __future__ import annotations

import csv
import io
import re
import uuid
import xml.etree.ElementTree as ET
import zipfile
from datetime import date, datetime, timedelta
from typing import Any

from app.db.ch import insert_values_sql, utc_now
from app.models.adjustments import (
    SkuAdjustmentCreate,
    SkuAdjustmentImportResult,
    SkuAdjustmentItem,
    SkuAdjustmentUpdate,
    _normalize_adjustment_values,
)
from app.services.tenancy import account_scope_sql, ensure_account_access
from clickhouse_connect.driver import Client
from fastapi import HTTPException
from pydantic import ValidationError

from common.xlsx_reader import col_index_to_letter, excel_serial_to_date, normalize_identifier

_ADJ_COLUMNS: tuple[tuple[str, str], ...] = (
    ("adjustment_id", "String"),
    ("organization_id", "String"),
    ("marketplace", "String"),
    ("account_id", "String"),
    ("product_id", "String"),
    ("offer_id", "String"),
    ("size", "String"),
    ("event_date", "Date"),
    ("kind", "String"),
    ("channel", "String"),
    ("qty", "Int32"),
    ("unit_buyout_rub", "Float64"),
    ("extra_cost_rub", "Float64"),
    ("total_amount_rub", "Float64"),
    ("comment", "String"),
    ("is_deleted", "UInt8"),
    ("created_by", "String"),
    ("created_at", "DateTime"),
    ("updated_at", "DateTime"),
)

_ADJ_SELECT_COLS = (
    "adjustment_id, organization_id, marketplace, account_id, product_id, offer_id, "
    "size, event_date, kind, channel, qty, unit_buyout_rub, extra_cost_rub, "
    "total_amount_rub, comment, created_by, created_at, updated_at"
)
_ADJ_INSERT = insert_values_sql("dim_sku_adjustment", _ADJ_COLUMNS)
_ADJ_COL_NAMES = [col for col, _ in _ADJ_COLUMNS]

_MAX_IMPORT_ERRORS = 50

_HEADER_ALIASES: dict[str, str] = {
    "marketplace": "marketplace",
    "mp": "marketplace",
    "площадка": "marketplace",
    "мп": "marketplace",
    "маркетплейс": "marketplace",
    "account_id": "account_id",
    "account": "account_id",
    "кабинет": "account_id",
    "id кабинета": "account_id",
    "product_id": "product_id",
    "sku": "product_id",
    "nmid": "product_id",
    "nm_id": "product_id",
    "артикул площадки": "product_id",
    "id товара": "product_id",
    "offer_id": "offer_id",
    "article": "offer_id",
    "vendor_code": "offer_id",
    "артикул": "offer_id",
    "артикул продавца": "offer_id",
    "size": "size",
    "размер": "size",
    "event_date": "event_date",
    "date": "event_date",
    "дата": "event_date",
    "kind": "kind",
    "type": "kind",
    "тип": "kind",
    "вид": "kind",
    "channel": "channel",
    "source": "channel",
    "канал": "channel",
    "источник": "channel",
    "qty": "qty",
    "quantity": "qty",
    "количество": "qty",
    "шт": "qty",
    "unit_buyout_rub": "unit_buyout_rub",
    "buyout_price": "unit_buyout_rub",
    "price": "unit_buyout_rub",
    "цена выкупа": "unit_buyout_rub",
    "цена за шт": "unit_buyout_rub",
    "стоимость выкупа": "unit_buyout_rub",
    "extra_cost_rub": "extra_cost_rub",
    "extra_cost": "extra_cost_rub",
    "доп расходы": "extra_cost_rub",
    "доп. расходы": "extra_cost_rub",
    "комиссия выкупа": "extra_cost_rub",
    "total_amount_rub": "total_amount_rub",
    "total": "total_amount_rub",
    "amount": "total_amount_rub",
    "сумма": "total_amount_rub",
    "итого": "total_amount_rub",
    "расход": "total_amount_rub",
    "comment": "comment",
    "note": "comment",
    "комментарий": "comment",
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

_KIND_ALIASES: dict[str, str] = {
    "external_ad": "external_ad",
    "external_ads": "external_ad",
    "ad": "external_ad",
    "внешняя реклама": "external_ad",
    "реклама": "external_ad",
    "self_buyout": "self_buyout",
    "buyout": "self_buyout",
    "самовыкуп": "self_buyout",
    "выкуп": "self_buyout",
}


def _to_date(value: Any) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


def _next_updated_at(existing_updated_at: datetime | None) -> datetime:
    now = utc_now()
    if existing_updated_at is not None:
        base = existing_updated_at.replace(microsecond=0)
        if base.tzinfo is None and now.tzinfo is not None:
            base = base.replace(tzinfo=now.tzinfo)
        if now <= base:
            return base + timedelta(seconds=1)
    return now


def _row_to_adjustment(r: dict[str, Any]) -> SkuAdjustmentItem:
    return SkuAdjustmentItem(
        adjustment_id=str(r["adjustment_id"]),
        organization_id=str(r["organization_id"]),
        marketplace=r["marketplace"],
        account_id=str(r["account_id"]),
        product_id=str(r["product_id"]),
        offer_id=str(r.get("offer_id") or ""),
        size=str(r.get("size") or ""),
        event_date=_to_date(r["event_date"]),
        kind=r["kind"],
        channel=str(r.get("channel") or ""),
        qty=int(r.get("qty") or 0),
        unit_buyout_rub=float(r.get("unit_buyout_rub") or 0.0),
        extra_cost_rub=float(r.get("extra_cost_rub") or 0.0),
        total_amount_rub=float(r.get("total_amount_rub") or 0.0),
        comment=str(r.get("comment") or ""),
        created_by=str(r.get("created_by") or ""),
        created_at=r.get("created_at"),
        updated_at=r.get("updated_at"),
    )


def _parse_number(raw: Any) -> float | None:
    if raw is None:
        return None
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return float(raw)
    text = str(raw).replace("\u00a0", "").replace(" ", "").strip()
    if not text:
        return None
    cleaned = re.sub(r"[^0-9,.\-]", "", text).replace(",", ".")
    if not re.search(r"[0-9]", cleaned):
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def _parse_int(raw: Any) -> int | None:
    val = _parse_number(raw)
    if val is None:
        return None
    return round(val)


def _decode_csv_bytes(raw_bytes: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-8", "cp1251"):
        try:
            return raw_bytes.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw_bytes.decode("utf-8", errors="replace")


def _read_xlsx_bytes(raw_bytes: bytes) -> list[list[str]]:
    with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
        names = set(zf.namelist())
        sst: list[str] = []
        if "xl/sharedStrings.xml" in names:
            sst_root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in sst_root:
                sst.append(
                    "".join(t.text or "" for t in si.iter() if t.tag.endswith("}t") or t.tag == "t")
                )
        ws_candidates = sorted(
            n for n in names if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")
        )
        ws_path = "xl/worksheets/sheet1.xml" if "xl/worksheets/sheet1.xml" in names else ""
        if not ws_path and ws_candidates:
            ws_path = ws_candidates[0]
        if not ws_path:
            raise ValueError("Workbook has no worksheets")
        ws_root = ET.fromstring(zf.read(ws_path))

        rows: list[list[str]] = []
        for row_el in ws_root.iter():
            if not (row_el.tag.endswith("}row") or row_el.tag == "row"):
                continue
            cells_by_col: dict[str, str] = {}
            max_idx = -1
            for idx, cell_el in enumerate(row_el):
                ref = cell_el.attrib.get("r", "")
                col = "".join(ch for ch in ref if ch.isalpha()) if ref else col_index_to_letter(idx)
                col_idx = 0
                for ch in col.upper():
                    col_idx = col_idx * 26 + (ord(ch) - 64)
                col_idx -= 1
                max_idx = max(max_idx, col_idx)
                cell_type = cell_el.attrib.get("t")
                v_el = next(
                    (ch for ch in cell_el if ch.tag.endswith("}v") or ch.tag == "v"),
                    None,
                )
                is_el = next(
                    (ch for ch in cell_el if ch.tag.endswith("}is") or ch.tag == "is"),
                    None,
                )
                if cell_type == "s" and v_el is not None and v_el.text is not None:
                    val = sst[int(v_el.text)]
                elif cell_type == "inlineStr" and is_el is not None:
                    val = "".join(
                        x.text or "" for x in is_el.iter() if x.tag.endswith("}t") or x.tag == "t"
                    )
                elif v_el is not None and v_el.text is not None:
                    val = v_el.text
                else:
                    val = ""
                cells_by_col[col_index_to_letter(max(0, col_idx))] = val
            if max_idx < 0:
                continue
            row_vals = [cells_by_col.get(col_index_to_letter(i), "") for i in range(max_idx + 1)]
            rows.append(row_vals)
        return rows


def _read_csv_bytes(raw_bytes: bytes) -> list[list[str]]:
    text = _decode_csv_bytes(raw_bytes)
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        return []
    sample = "\n".join(lines[:5])
    delimiter = ";" if sample.count(";") >= sample.count(",") else ","
    if "\t" in lines[0] and delimiter not in lines[0]:
        delimiter = "\t"
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    return [row for row in reader if any(cell.strip() for cell in row)]


def parse_adjustments_file(
    filename: str,
    raw_bytes: bytes,
    *,
    default_marketplace: str | None = None,
    default_account_id: str | None = None,
) -> tuple[list[SkuAdjustmentCreate], list[str]]:
    """Parse CSV or XLSX adjustments file into validated ``SkuAdjustmentCreate`` models."""
    lower_name = filename.lower().strip()
    is_xlsx = lower_name.endswith(".xlsx") or raw_bytes[:2] == b"PK"
    try:
        table_rows = _read_xlsx_bytes(raw_bytes) if is_xlsx else _read_csv_bytes(raw_bytes)
    except Exception as exc:
        raise HTTPException(
            status_code=422, detail=f"Не удалось прочитать файл импорта: {exc}"
        ) from exc

    if not table_rows:
        return [], ["Файл пуст."]

    header_row = [str(c).strip().lower() for c in table_rows[0]]
    col_map: dict[int, str] = {}
    for idx, hdr in enumerate(header_row):
        canonical = _HEADER_ALIASES.get(hdr)
        if canonical is not None:
            col_map[idx] = canonical

    if not col_map or "event_date" not in col_map.values():
        raise HTTPException(
            status_code=422,
            detail=(
                "Не распознаны заголовки столбцов. Ожидаются как минимум: "
                "marketplace, account_id, product_id, event_date, kind, total_amount_rub."
            ),
        )

    valid_rows: list[SkuAdjustmentCreate] = []
    errors: list[str] = []

    def _add_err(msg: str) -> None:
        if len(errors) < _MAX_IMPORT_ERRORS:
            errors.append(msg)

    for row_num, raw_cells in enumerate(table_rows[1:], start=2):
        if not any(str(c).strip() for c in raw_cells):
            continue
        mapped: dict[str, Any] = {}
        for idx, field_name in col_map.items():
            mapped[field_name] = raw_cells[idx].strip() if idx < len(raw_cells) else ""

        mp_raw = str(mapped.get("marketplace") or default_marketplace or "").strip().lower()
        mp = _MP_ALIASES.get(mp_raw, mp_raw)

        aid = str(mapped.get("account_id") or default_account_id or "").strip()
        pid = normalize_identifier(mapped.get("product_id"))
        offer_id = normalize_identifier(mapped.get("offer_id"))
        if not pid and offer_id:
            pid = offer_id

        kind_raw = str(mapped.get("kind") or "").strip().lower()
        kind = _KIND_ALIASES.get(kind_raw, kind_raw)

        try:
            ev_date = excel_serial_to_date(mapped.get("event_date"))
            if ev_date is None:
                raise ValueError("empty event_date")
        except Exception:
            _add_err(f"Строка {row_num}: некорректная дата '{mapped.get('event_date', '')}'")
            continue

        qty_parsed = _parse_int(mapped.get("qty"))
        unit_parsed = _parse_number(mapped.get("unit_buyout_rub"))
        extra_parsed = _parse_number(mapped.get("extra_cost_rub"))
        total_parsed = _parse_number(mapped.get("total_amount_rub"))

        try:
            model = SkuAdjustmentCreate(
                marketplace=mp,  # type: ignore[arg-type]
                account_id=aid,
                product_id=pid,
                offer_id=offer_id,
                size=str(mapped.get("size") or "").strip(),
                event_date=ev_date,
                kind=kind,  # type: ignore[arg-type]
                channel=str(mapped.get("channel") or "").strip(),
                qty=qty_parsed if qty_parsed is not None else 0,
                unit_buyout_rub=unit_parsed if unit_parsed is not None else 0.0,
                extra_cost_rub=extra_parsed if extra_parsed is not None else 0.0,
                total_amount_rub=total_parsed,
                comment=str(mapped.get("comment") or "").strip(),
            )
            valid_rows.append(model)
        except ValidationError as exc:
            msg = "; ".join(err["msg"] for err in exc.errors())
            _add_err(f"Строка {row_num}: {msg}")

    return valid_rows, errors


class AdjustmentsService:
    def __init__(self, ch: Client, organization_id: str) -> None:
        self._ch = ch
        self._org = organization_id

    def _scope_clause(self) -> str:
        acct_scope = account_scope_sql("oid")
        return f"organization_id = {{oid:String}} AND is_deleted = 0 AND {acct_scope}"

    def list_adjustments(
        self,
        *,
        date_from: date | None = None,
        date_to: date | None = None,
        marketplace: str | None = None,
        account_id: str | None = None,
        product_id: str | None = None,
        kind: str | None = None,
        limit: int = 500,
        offset: int = 0,
    ) -> list[SkuAdjustmentItem]:
        where = [self._scope_clause()]
        params: dict[str, Any] = {"oid": self._org, "lim": limit, "off_n": offset}
        if date_from is not None:
            where.append("event_date >= {dfrom:Date}")
            params["dfrom"] = date_from
        if date_to is not None:
            where.append("event_date <= {dto:Date}")
            params["dto"] = date_to
        if marketplace and marketplace != "all":
            where.append("marketplace = {mp:String}")
            params["mp"] = marketplace
        if account_id:
            where.append("account_id = {aid:String}")
            params["aid"] = account_id
        if product_id:
            where.append("product_id = {pid:String}")
            params["pid"] = product_id
        if kind:
            where.append("kind = {kind:String}")
            params["kind"] = kind

        sql = (
            f"SELECT {_ADJ_SELECT_COLS} FROM dim_sku_adjustment FINAL"
            f" WHERE {' AND '.join(where)}"
            " ORDER BY event_date DESC, updated_at DESC, adjustment_id ASC"
            " LIMIT {lim:UInt32} OFFSET {off_n:UInt32}"
        )
        rows = self._ch.query(sql, parameters=params)
        return [_row_to_adjustment(r) for r in rows.named_results()]

    def get_adjustment(self, adjustment_id: str) -> SkuAdjustmentItem | None:
        sql = (
            f"SELECT {_ADJ_SELECT_COLS} FROM dim_sku_adjustment FINAL"
            f" WHERE {self._scope_clause()} AND adjustment_id = {{adj_id:String}}"
            " LIMIT 1"
        )
        rows = list(
            self._ch.query(
                sql, parameters={"oid": self._org, "adj_id": adjustment_id}
            ).named_results()
        )
        return _row_to_adjustment(rows[0]) if rows else None

    def create_adjustment(
        self, data: SkuAdjustmentCreate, *, created_by: str = ""
    ) -> SkuAdjustmentItem:
        ensure_account_access(self._ch, self._org, data.marketplace, data.account_id)
        now = utc_now()
        item = SkuAdjustmentItem(
            adjustment_id=str(uuid.uuid4()),
            organization_id=self._org,
            marketplace=data.marketplace,
            account_id=data.account_id,
            product_id=data.product_id,
            offer_id=data.offer_id,
            size=data.size,
            event_date=data.event_date,
            kind=data.kind,
            channel=data.channel,
            qty=data.qty,
            unit_buyout_rub=data.unit_buyout_rub,
            extra_cost_rub=data.extra_cost_rub,
            total_amount_rub=float(data.total_amount_rub or 0.0),
            comment=data.comment,
            created_by=created_by,
            created_at=now,
            updated_at=now,
        )
        self._write_single(item, is_deleted=0)
        return item

    def update_adjustment(
        self, adjustment_id: str, data: SkuAdjustmentUpdate
    ) -> SkuAdjustmentItem | None:
        existing = self.get_adjustment(adjustment_id)
        if existing is None:
            return None
        ensure_account_access(self._ch, self._org, existing.marketplace, existing.account_id)

        raw_changes = data.model_dump(exclude_unset=True)
        changes = {k: v for k, v in raw_changes.items() if v is not None}
        merged = existing.model_copy(update=changes)

        # Re-normalize merged numeric fields; if total_amount_rub was not explicitly
        # patched on a self_buyout when qty/unit/extra changed, recompute it.
        total_arg: float | None = (
            float(merged.total_amount_rub)
            if "total_amount_rub" in changes or merged.kind == "external_ad"
            else None
        )
        try:
            qty_n, unit_n, extra_n, total_n = _normalize_adjustment_values(
                kind=merged.kind,
                qty=merged.qty,
                unit_buyout_rub=merged.unit_buyout_rub,
                extra_cost_rub=merged.extra_cost_rub,
                total_amount_rub=total_arg,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        ensure_account_access(self._ch, self._org, merged.marketplace, merged.account_id)
        now = _next_updated_at(existing.updated_at)
        updated = merged.model_copy(
            update={
                "qty": qty_n,
                "unit_buyout_rub": unit_n,
                "extra_cost_rub": extra_n,
                "total_amount_rub": total_n,
                "created_at": existing.created_at or now,
                "updated_at": now,
            }
        )
        self._write_single(updated, is_deleted=0)
        return updated

    def delete_adjustment(self, adjustment_id: str) -> bool:
        existing = self.get_adjustment(adjustment_id)
        if existing is None:
            return False
        ensure_account_access(self._ch, self._org, existing.marketplace, existing.account_id)
        now = _next_updated_at(existing.updated_at)
        deleted_row = existing.model_copy(
            update={
                "created_at": existing.created_at or now,
                "updated_at": now,
            }
        )
        self._write_single(deleted_row, is_deleted=1)
        return True

    def bulk_import(
        self,
        rows: list[SkuAdjustmentCreate],
        *,
        created_by: str = "",
        errors: list[str] | None = None,
    ) -> SkuAdjustmentImportResult:
        if not rows:
            return SkuAdjustmentImportResult(imported_count=0, items=[], errors=errors or [])
        distinct_accounts = sorted({(r.marketplace, r.account_id) for r in rows})
        for mp, aid in distinct_accounts:
            ensure_account_access(self._ch, self._org, mp, aid)

        now = utc_now()
        items: list[SkuAdjustmentItem] = []
        payload_rows: list[list[Any]] = []
        for r in rows:
            item = SkuAdjustmentItem(
                adjustment_id=str(uuid.uuid4()),
                organization_id=self._org,
                marketplace=r.marketplace,
                account_id=r.account_id,
                product_id=r.product_id,
                offer_id=r.offer_id,
                size=r.size,
                event_date=r.event_date,
                kind=r.kind,
                channel=r.channel,
                qty=r.qty,
                unit_buyout_rub=r.unit_buyout_rub,
                extra_cost_rub=r.extra_cost_rub,
                total_amount_rub=float(r.total_amount_rub or 0.0),
                comment=r.comment,
                created_by=created_by,
                created_at=now,
                updated_at=now,
            )
            items.append(item)
            payload_rows.append(
                [
                    item.adjustment_id,
                    item.organization_id,
                    item.marketplace,
                    item.account_id,
                    item.product_id,
                    item.offer_id,
                    item.size,
                    item.event_date,
                    item.kind,
                    item.channel,
                    item.qty,
                    item.unit_buyout_rub,
                    item.extra_cost_rub,
                    item.total_amount_rub,
                    item.comment,
                    0,
                    item.created_by,
                    item.created_at,
                    item.updated_at,
                ]
            )

        if hasattr(self._ch, "insert"):
            self._ch.insert("dim_sku_adjustment", payload_rows, column_names=_ADJ_COL_NAMES)
        else:
            for item in items:
                self._write_single(item, is_deleted=0)

        return SkuAdjustmentImportResult(
            imported_count=len(items),
            items=items,
            errors=errors or [],
        )

    def _write_single(self, item: SkuAdjustmentItem, *, is_deleted: int) -> None:
        self._ch.command(
            _ADJ_INSERT,
            parameters={
                "adjustment_id": item.adjustment_id,
                "organization_id": item.organization_id,
                "marketplace": item.marketplace,
                "account_id": item.account_id,
                "product_id": item.product_id,
                "offer_id": item.offer_id,
                "size": item.size,
                "event_date": item.event_date,
                "kind": item.kind,
                "channel": item.channel,
                "qty": item.qty,
                "unit_buyout_rub": item.unit_buyout_rub,
                "extra_cost_rub": item.extra_cost_rub,
                "total_amount_rub": item.total_amount_rub,
                "comment": item.comment,
                "is_deleted": is_deleted,
                "created_by": item.created_by,
                "created_at": item.created_at,
                "updated_at": item.updated_at,
            },
        )
