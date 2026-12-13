"""Strict zero-dependency XML reader for XLSX workbooks."""

from __future__ import annotations

import datetime
import re
import xml.etree.ElementTree as ET
import zipfile
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from .decimal_utils import safe_decimal

_SCIENTIFIC_OR_INT_FLOAT_RE = re.compile(r"^[+-]?\d+(?:\.\d+)?[eE][+-]?\d+$|^[+-]?\d+\.0+$")


def col_index_to_letter(idx: int) -> str:
    """Convert 0-based column index to Excel column letters (0 -> A, 26 -> AA)."""
    s = ""
    n = idx + 1
    while n > 0:
        n, rem = divmod(n - 1, 26)
        s = chr(65 + rem) + s
    return s


def excel_serial_to_date(value: Any) -> datetime.date | None:
    """Parse Excel serial dates (1900 date system) or ISO/RU date strings."""
    if value is None:
        return None
    if isinstance(value, datetime.datetime):
        return value.date()
    if isinstance(value, datetime.date):
        return value
    s = str(value).strip()
    if not s:
        return None
    if len(s) >= 10 and s[4:5] == "-" and s[7:8] == "-":
        return datetime.date.fromisoformat(s[:10])
    if len(s) >= 10 and s[2:3] == "." and s[5:6] == ".":
        return datetime.datetime.strptime(s[:10], "%d.%m.%Y").date()
    try:
        serial = int(float(s))
    except ValueError as exc:
        raise ValueError(f"Unsupported Excel date value: {value}") from exc
    return datetime.date(1899, 12, 30) + datetime.timedelta(days=serial)


def normalize_identifier(value: Any) -> str:
    """Normalize SKU / accrual ID / article without losing leading zeros on text values."""
    if value is None:
        return ""
    s = str(value).strip()
    if not s:
        return ""
    if _SCIENTIFIC_OR_INT_FLOAT_RE.match(s):
        try:
            dec = Decimal(s)
            if dec == dec.to_integral_value():
                return str(dec.to_integral_value())
        except InvalidOperation:
            pass
    return s


def normalize_decimal(value: Any) -> Decimal:
    """Parse cell numeric string strictly as Decimal."""
    return safe_decimal(value)


def _resolve_sheet_path(zf: zipfile.ZipFile, sheet_name: str | None) -> str:
    names = set(zf.namelist())
    if not sheet_name or "xl/workbook.xml" not in names:
        return "xl/worksheets/sheet1.xml"

    wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
    rel_map: dict[str, str] = {}
    rels_path = "xl/_rels/workbook.xml.rels"
    if rels_path in names:
        rels_root = ET.fromstring(zf.read(rels_path))
        for rel in rels_root:
            rid = rel.attrib.get("Id")
            target = rel.attrib.get("Target")
            if rid and target:
                clean = target.lstrip("/")
                if not clean.startswith("xl/"):
                    clean = f"xl/{clean}"
                rel_map[rid] = clean

    for sheet_el in wb_root.iter():
        if not (sheet_el.tag.endswith("}sheet") or sheet_el.tag == "sheet"):
            continue
        if sheet_el.attrib.get("name") == sheet_name:
            for attr_k, attr_v in sheet_el.attrib.items():
                if attr_k.endswith("}id") or attr_k == "r:id":
                    resolved = rel_map.get(attr_v)
                    if resolved and resolved in names:
                        return resolved
            sid = sheet_el.attrib.get("sheetId")
            candidate = f"xl/worksheets/sheet{sid}.xml"
            if candidate in names:
                return candidate
    raise ValueError(f"Worksheet '{sheet_name}' not found in workbook")


def read_xlsx_sheet_rows(
    path: str | Path,
    *,
    sheet_name: str | None = None,
) -> list[tuple[int, dict[str, str | None]]]:
    """Read all rows from an XLSX worksheet as ``(1_based_row_num, {col_letter: raw_str})``."""
    with zipfile.ZipFile(path) as zf:
        sst: list[str] = []
        if "xl/sharedStrings.xml" in zf.namelist():
            sst_root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in sst_root:
                sst.append(
                    "".join(t.text or "" for t in si.iter() if t.tag.endswith("}t") or t.tag == "t")
                )

        ws_path = _resolve_sheet_path(zf, sheet_name)
        ws_root = ET.fromstring(zf.read(ws_path))
        rows: list[tuple[int, dict[str, str | None]]] = []
        cur_row = 0
        for row_el in ws_root.iter():
            if not (row_el.tag.endswith("}row") or row_el.tag == "row"):
                continue
            cur_row = int(row_el.attrib["r"]) if "r" in row_el.attrib else cur_row + 1
            cells: dict[str, str | None] = {}
            for idx, cell_el in enumerate(row_el):
                ref = cell_el.attrib.get("r", "")
                col = "".join(ch for ch in ref if ch.isalpha()) if ref else col_index_to_letter(idx)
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
                    val: str | None = sst[int(v_el.text)]
                elif cell_type == "inlineStr" and is_el is not None:
                    val = "".join(
                        x.text or "" for x in is_el.iter() if x.tag.endswith("}t") or x.tag == "t"
                    )
                elif v_el is not None:
                    val = v_el.text
                else:
                    val = None
                cells[col] = val
            rows.append((cur_row, cells))
        return rows
