"""Supply batches (Landed Cost), organization accounting settings, and XLSX export."""

from __future__ import annotations

import base64
import csv
import io
import uuid
import zipfile
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from xml.sax.saxutils import escape as xml_escape

import structlog
from app.db.ch import PARTITION_LOCAL_FINAL, utc_now
from app.models.supplies import (
    BatchStage,
    CogsMethod,
    OrgAccountingSettings,
    OrgAccountingSettingsUpdate,
    SupplyBatch,
    SupplyBatchCreate,
    SupplyBatchImportRequest,
    SupplyBatchImportResult,
    SupplyBatchListResponse,
    SupplyBatchPagination,
    SupplyBatchStageSummary,
    SupplyBatchSummary,
    SupplyBatchUpdate,
)
from app.services.tenancy import ensure_account_access
from clickhouse_connect.driver import Client
from fastapi import HTTPException, status

from common.cogs_resolver import BatchLot
from common.decimal_utils import safe_decimal
from common.xlsx_reader import excel_serial_to_date, normalize_identifier, read_xlsx_sheet_rows

LOGGER = structlog.get_logger(__name__)

_BATCH_COLS = [
    "batch_id",
    "organization_id",
    "marketplace",
    "account_id",
    "product_id",
    "offer_id",
    "size",
    "batch_date",
    "stage",
    "qty_initial",
    "qty_remaining",
    "purchase_rub",
    "inbound_logistics_rub",
    "fulfillment_rub",
    "packaging_rub",
    "other_cost_rub",
    "unit_landed_cost_rub",
    "source",
    "external_ref",
    "comment",
    "is_deleted",
    "created_at",
    "updated_at",
]

_SETTINGS_COLS = [
    "organization_id",
    "cogs_method",
    "ebitda_multiplier",
    "headcount",
    "payroll_monthly_rub",
    "tax_reserve_rate_pct",
    "updated_at",
]

_STAGE_LABELS: dict[str, str] = {
    "in_transit": "В пути",
    "own_warehouse": "Свой склад",
    "mp_warehouse": "Склад МП",
    "written_off": "Списана",
}

_MP_LABELS: dict[str, str] = {
    "": "Общий склад",
    "wb": "Wildberries",
    "ozon": "Ozon",
    "ym": "Яндекс Маркет",
}

_VALID_STAGES = frozenset({"in_transit", "own_warehouse", "mp_warehouse", "written_off"})
_VALID_MPS = frozenset({"wb", "ozon", "ym"})
_VALID_COGS_METHODS = frozenset({"flat", "fifo", "weighted_avg"})


def _q2(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _to_date(value: Any) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


def _next_updated_at(existing_updated_at: datetime | None) -> datetime:
    now = utc_now()
    if existing_updated_at is not None:
        base = (
            existing_updated_at.astimezone(UTC)
            if existing_updated_at.tzinfo is not None
            else existing_updated_at.replace(tzinfo=UTC)
        ).replace(microsecond=0)
        return max(now, base + timedelta(seconds=1))
    return now


def _norm_mp(value: str | None) -> str:
    raw = (value or "").strip().lower()
    if raw in ("", "*", "all"):
        return ""
    return raw


def _compute_unit_cost(
    *,
    qty_initial: Decimal,
    purchase: Decimal,
    inbound: Decimal,
    fulfillment: Decimal,
    packaging: Decimal,
    other: Decimal,
    explicit_unit_cost: float | None,
) -> Decimal:
    total = purchase + inbound + fulfillment + packaging + other
    if explicit_unit_cost is not None:
        return _q2(Decimal(str(explicit_unit_cost)))
    if qty_initial <= Decimal("0"):
        return Decimal("0.00")
    return _q2(total / qty_initial)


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


def _render_xlsx(sheets: list[tuple[str, list[list[Any]]]]) -> bytes:
    try:
        import openpyxl  # type: ignore[import-untyped]

        wb = openpyxl.Workbook()
        default_ws = wb.active
        for idx, (title, rows) in enumerate(sheets):
            ws = default_ws if idx == 0 else wb.create_sheet()
            ws.title = title[:31]
            for row in rows:
                ws.append(row)
        out = io.BytesIO()
        wb.save(out)
        return out.getvalue()
    except ImportError:
        return _build_xlsx_stdlib(sheets)


class SupplyBatchService:
    """Service layer for supply batches, landed cost, and org accounting settings."""

    def __init__(self, ch: Client, organization_id: str) -> None:
        self._ch = ch
        self._org = organization_id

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

    # -- Settings ---------------------------------------------------------------

    def get_settings(self) -> OrgAccountingSettings:
        try:
            rows = self._query_named(
                f"SELECT {', '.join(_SETTINGS_COLS)} FROM dim_org_accounting_settings FINAL"
                " WHERE organization_id = {oid:String} LIMIT 1",
                {"oid": self._org},
            )
        except Exception:
            rows = []
        if not rows:
            return OrgAccountingSettings(organization_id=self._org)
        r = rows[0]
        method_raw = str(r.get("cogs_method") or "flat").strip()
        method: CogsMethod = method_raw if method_raw in _VALID_COGS_METHODS else "flat"  # type: ignore[assignment]
        return OrgAccountingSettings(
            organization_id=str(r.get("organization_id") or self._org),
            cogs_method=method,
            ebitda_multiplier=float(r["ebitda_multiplier"])
            if r.get("ebitda_multiplier") is not None
            else 2.0,
            headcount=int(r["headcount"]) if r.get("headcount") is not None else 1,
            payroll_monthly_rub=float(r.get("payroll_monthly_rub") or 0.0),
            tax_reserve_rate_pct=float(r.get("tax_reserve_rate_pct") or 0.0),
            updated_at=r.get("updated_at") if isinstance(r.get("updated_at"), datetime) else None,
        )

    def resolve_cogs_method(self, explicit: str | None = None) -> CogsMethod:
        if explicit in _VALID_COGS_METHODS:
            return explicit  # type: ignore[return-value]
        try:
            return self.get_settings().cogs_method
        except Exception:
            return "flat"

    def update_settings(self, data: OrgAccountingSettingsUpdate) -> OrgAccountingSettings:
        current = self.get_settings()
        now = _next_updated_at(current.updated_at)
        updated = current.model_copy(
            update={
                **data.model_dump(exclude_none=True),
                "updated_at": now,
            }
        )
        self._ch.insert(
            "dim_org_accounting_settings",
            [
                [
                    self._org,
                    updated.cogs_method,
                    float(updated.ebitda_multiplier),
                    int(updated.headcount),
                    float(updated.payroll_monthly_rub),
                    float(updated.tax_reserve_rate_pct),
                    now,
                ]
            ],
            column_names=_SETTINGS_COLS,
        )
        return updated

    # -- Batches CRUD -----------------------------------------------------------

    def _row_to_batch(self, r: dict[str, Any]) -> SupplyBatch:
        qty_init = Decimal(str(r.get("qty_initial") or 0))
        qty_rem = Decimal(str(r.get("qty_remaining") or 0))
        unit_cost = Decimal(str(r.get("unit_landed_cost_rub") or 0))
        mp_raw = _norm_mp(r.get("marketplace"))
        mp_val = mp_raw if mp_raw in _VALID_MPS else ""
        stage_raw = str(r.get("stage") or "own_warehouse").strip().lower()
        stage_val: BatchStage = (
            stage_raw if stage_raw in _VALID_STAGES else "own_warehouse"  # type: ignore[assignment]
        )
        return SupplyBatch(
            batch_id=str(r.get("batch_id") or ""),
            organization_id=str(r.get("organization_id") or self._org),
            marketplace=mp_val,  # type: ignore[arg-type]
            account_id=str(r.get("account_id") or ""),
            product_id=str(r.get("product_id") or ""),
            offer_id=str(r.get("offer_id") or ""),
            size=str(r.get("size") or ""),
            batch_date=_to_date(r["batch_date"]),
            stage=stage_val,
            qty_initial=float(qty_init),
            qty_remaining=float(qty_rem),
            purchase_rub=float(r.get("purchase_rub") or 0.0),
            inbound_logistics_rub=float(r.get("inbound_logistics_rub") or 0.0),
            fulfillment_rub=float(r.get("fulfillment_rub") or 0.0),
            packaging_rub=float(r.get("packaging_rub") or 0.0),
            other_cost_rub=float(r.get("other_cost_rub") or 0.0),
            unit_landed_cost_rub=float(unit_cost),
            total_landed_cost_rub=float(_q2(qty_init * unit_cost)),
            remaining_value_rub=float(_q2(qty_rem * unit_cost)),
            source=str(r.get("source") or "manual"),
            external_ref=str(r.get("external_ref") or ""),
            comment=str(r.get("comment") or ""),
            created_at=r.get("created_at") if isinstance(r.get("created_at"), datetime) else None,
            updated_at=r.get("updated_at") if isinstance(r.get("updated_at"), datetime) else None,
        )

    def _fetch_all_active_batches(self) -> list[SupplyBatch]:
        rows = self._query_named(
            f"SELECT {', '.join(_BATCH_COLS)} FROM dim_supply_batch FINAL"
            " WHERE organization_id = {oid:String} AND is_deleted = 0"
            " ORDER BY batch_date ASC, batch_id ASC",
            {"oid": self._org},
            settings=PARTITION_LOCAL_FINAL,
        )
        return [self._row_to_batch(r) for r in rows]

    def get_batch(self, batch_id: str) -> SupplyBatch | None:
        rows = self._query_named(
            f"SELECT {', '.join(_BATCH_COLS)} FROM dim_supply_batch FINAL"
            " WHERE organization_id = {oid:String} AND batch_id = {bid:String}"
            " AND is_deleted = 0 LIMIT 1",
            {"oid": self._org, "bid": batch_id},
            settings=PARTITION_LOCAL_FINAL,
        )
        return self._row_to_batch(rows[0]) if rows else None

    def load_lots_for_period(self, date_to: date) -> list[BatchLot]:
        """Load eligible non-deleted, non-written-off batch lots up to ``date_to``."""
        try:
            batches = self._fetch_all_active_batches()
        except Exception:
            return []
        lots: list[BatchLot] = []
        for b in batches:
            if b.stage == "written_off" or b.batch_date > date_to:
                continue
            lots.append(
                BatchLot(
                    batch_id=b.batch_id,
                    batch_date=b.batch_date,
                    marketplace=b.marketplace,
                    account_id=b.account_id,
                    product_id=b.product_id,
                    offer_id=b.offer_id,
                    stage=b.stage,
                    qty_initial=Decimal(str(b.qty_initial)),
                    qty_remaining=Decimal(str(b.qty_remaining)),
                    unit_landed_cost_rub=Decimal(str(b.unit_landed_cost_rub)),
                )
            )
        return lots

    def list_batches(
        self,
        *,
        marketplace: str | None = None,
        account_id: str | None = None,
        stage: str | None = None,
        offer_id: str | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> SupplyBatchListResponse:
        all_batches = self._fetch_all_active_batches()
        mp_norm = _norm_mp(marketplace)
        aid_norm = (account_id or "").strip()
        stage_norm = (stage or "").strip().lower()
        offer_norm = (offer_id or "").strip().lower()

        filtered = [
            b
            for b in all_batches
            if (not mp_norm or b.marketplace == mp_norm)
            and (not aid_norm or b.account_id == aid_norm)
            and (not stage_norm or b.stage == stage_norm)
            and (not offer_norm or offer_norm in b.offer_id.lower())
            and (date_from is None or b.batch_date >= date_from)
            and (date_to is None or b.batch_date <= date_to)
        ]

        by_stage: dict[str, Decimal] = {k: Decimal("0.00") for k in _VALID_STAGES}
        tot_init = Decimal("0")
        tot_rem = Decimal("0")
        tot_val = Decimal("0.00")
        for b in filtered:
            qi = Decimal(str(b.qty_initial))
            qr = Decimal(str(b.qty_remaining))
            rv = _q2(qr * Decimal(str(b.unit_landed_cost_rub)))
            tot_init += qi
            tot_rem += qr
            tot_val += rv
            by_stage[b.stage] = by_stage.get(b.stage, Decimal("0.00")) + rv

        paged = filtered[offset : offset + limit]
        return SupplyBatchListResponse(
            items=paged,
            summary=SupplyBatchSummary(
                total_batches=len(filtered),
                total_qty_initial=float(tot_init),
                total_qty_remaining=float(tot_rem),
                total_landed_value_rub=float(_q2(tot_val)),
                by_stage=SupplyBatchStageSummary(
                    in_transit=float(_q2(by_stage["in_transit"])),
                    own_warehouse=float(_q2(by_stage["own_warehouse"])),
                    mp_warehouse=float(_q2(by_stage["mp_warehouse"])),
                    written_off=float(_q2(by_stage["written_off"])),
                ),
            ),
            pagination=SupplyBatchPagination(
                limit=limit,
                offset=offset,
                total=len(filtered),
            ),
        )

    def _validate_account(self, marketplace: str, account_id: str) -> None:
        if marketplace in _VALID_MPS and account_id:
            ensure_account_access(self._ch, self._org, marketplace, account_id)

    def _write_batch(self, batch: SupplyBatch, *, is_deleted: int = 0) -> None:
        now = batch.updated_at or utc_now()
        created = batch.created_at or now
        self._ch.insert(
            "dim_supply_batch",
            [
                [
                    batch.batch_id,
                    self._org,
                    batch.marketplace,
                    batch.account_id,
                    batch.product_id,
                    batch.offer_id,
                    batch.size,
                    batch.batch_date,
                    batch.stage,
                    float(batch.qty_initial),
                    float(batch.qty_remaining),
                    float(batch.purchase_rub),
                    float(batch.inbound_logistics_rub),
                    float(batch.fulfillment_rub),
                    float(batch.packaging_rub),
                    float(batch.other_cost_rub),
                    float(batch.unit_landed_cost_rub),
                    batch.source,
                    batch.external_ref,
                    batch.comment,
                    is_deleted,
                    created,
                    now,
                ]
            ],
            column_names=_BATCH_COLS,
        )

    def create_batch(self, data: SupplyBatchCreate) -> SupplyBatch:
        self._validate_account(data.marketplace, data.account_id)
        now = utc_now()
        qty_init = Decimal(str(data.qty_initial))
        qty_rem = Decimal(str(data.qty_remaining)) if data.qty_remaining is not None else qty_init
        purchase = Decimal(str(data.purchase_rub))
        inbound = Decimal(str(data.inbound_logistics_rub))
        fulfillment = Decimal(str(data.fulfillment_rub))
        packaging = Decimal(str(data.packaging_rub))
        other = Decimal(str(data.other_cost_rub))
        unit_cost = _compute_unit_cost(
            qty_initial=qty_init,
            purchase=purchase,
            inbound=inbound,
            fulfillment=fulfillment,
            packaging=packaging,
            other=other,
            explicit_unit_cost=data.unit_landed_cost_rub,
        )
        batch = SupplyBatch(
            batch_id=str(uuid.uuid4()),
            organization_id=self._org,
            marketplace=data.marketplace,
            account_id=data.account_id,
            product_id=data.product_id,
            offer_id=data.offer_id,
            size=data.size,
            batch_date=data.batch_date,
            stage=data.stage,
            qty_initial=float(qty_init),
            qty_remaining=float(qty_rem),
            purchase_rub=float(purchase),
            inbound_logistics_rub=float(inbound),
            fulfillment_rub=float(fulfillment),
            packaging_rub=float(packaging),
            other_cost_rub=float(other),
            unit_landed_cost_rub=float(unit_cost),
            total_landed_cost_rub=float(_q2(qty_init * unit_cost)),
            remaining_value_rub=float(_q2(qty_rem * unit_cost)),
            source=data.source,
            external_ref=data.external_ref,
            comment=data.comment,
            created_at=now,
            updated_at=now,
        )
        self._write_batch(batch)
        return batch

    def update_batch(self, batch_id: str, data: SupplyBatchUpdate) -> SupplyBatch | None:
        existing = self.get_batch(batch_id)
        if existing is None:
            return None

        changes = data.model_dump(exclude_none=True)
        new_mp = changes.get("marketplace", existing.marketplace)
        new_aid = changes.get("account_id", existing.account_id)
        self._validate_account(new_mp, new_aid)

        new_qty_init = Decimal(str(changes.get("qty_initial", existing.qty_initial)))
        new_qty_rem = Decimal(str(changes.get("qty_remaining", existing.qty_remaining)))
        if new_qty_init <= Decimal("0"):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="qty_initial must be greater than 0",
            )
        if new_qty_rem < Decimal("0") or new_qty_rem > new_qty_init:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="qty_remaining must satisfy 0 <= qty_remaining <= qty_initial",
            )

        purchase = Decimal(str(changes.get("purchase_rub", existing.purchase_rub)))
        inbound = Decimal(str(changes.get("inbound_logistics_rub", existing.inbound_logistics_rub)))
        fulfillment = Decimal(str(changes.get("fulfillment_rub", existing.fulfillment_rub)))
        packaging = Decimal(str(changes.get("packaging_rub", existing.packaging_rub)))
        other = Decimal(str(changes.get("other_cost_rub", existing.other_cost_rub)))
        total_cost = purchase + inbound + fulfillment + packaging + other

        if data.unit_landed_cost_rub is not None:
            unit_cost = _q2(Decimal(str(data.unit_landed_cost_rub)))
        elif any(
            k in changes
            for k in (
                "qty_initial",
                "purchase_rub",
                "inbound_logistics_rub",
                "fulfillment_rub",
                "packaging_rub",
                "other_cost_rub",
            )
        ) and total_cost > Decimal("0"):
            unit_cost = _q2(total_cost / new_qty_init)
        else:
            unit_cost = Decimal(str(existing.unit_landed_cost_rub))

        now = _next_updated_at(existing.updated_at)
        updated = existing.model_copy(
            update={
                **changes,
                "unit_landed_cost_rub": float(unit_cost),
                "total_landed_cost_rub": float(_q2(new_qty_init * unit_cost)),
                "remaining_value_rub": float(_q2(new_qty_rem * unit_cost)),
                "updated_at": now,
            }
        )
        self._write_batch(updated)

        old_ym = existing.batch_date.strftime("%Y%m")
        new_ym = updated.batch_date.strftime("%Y%m")
        if new_ym != old_ym:
            self._ch.command(
                "ALTER TABLE dim_supply_batch DELETE"
                " WHERE organization_id = {oid:String} AND batch_id = {bid:String}"
                " AND toYYYYMM(batch_date) = {old_ym:UInt32}",
                parameters={"oid": self._org, "bid": batch_id, "old_ym": int(old_ym)},
                settings={"mutations_sync": 2},
            )
        return updated

    def delete_batch(self, batch_id: str) -> bool:
        existing = self.get_batch(batch_id)
        if existing is None:
            return False
        now = _next_updated_at(existing.updated_at)
        deleted = existing.model_copy(update={"updated_at": now})
        self._write_batch(deleted, is_deleted=1)
        return True

    def upsert_external_batches(
        self,
        items: list[dict[str, Any]],
        *,
        source: str = "bormosklad_bridge",
    ) -> tuple[int, int]:
        """Idempotently upsert batches keyed by ``(source, external_ref)``.

        Returns ``(created_count, updated_count)``.
        """
        if not items:
            return 0, 0
        existing_by_ref: dict[str, SupplyBatch] = {}
        try:
            for b in self._fetch_all_active_batches():
                if b.source == source and b.external_ref:
                    existing_by_ref[b.external_ref] = b
        except Exception:
            existing_by_ref = {}

        now = utc_now()
        today = datetime.now(UTC).date()
        created = 0
        updated = 0
        rows_to_insert: list[list[Any]] = []

        for item in items:
            ext_ref = str(item.get("external_ref") or "").strip()
            offer_id = str(item.get("offer_id") or "").strip()
            if not offer_id:
                continue
            mp_norm = _norm_mp(item.get("marketplace"))
            aid_str = str(item.get("account_id") or "").strip()
            pid_str = str(item.get("product_id") or "").strip()
            stage_raw = str(item.get("stage") or "own_warehouse").strip().lower()
            stage_val = stage_raw if stage_raw in _VALID_STAGES else "own_warehouse"
            batch_date = (
                _to_date(item["batch_date"]) if item.get("batch_date") is not None else today
            )
            qty_init = Decimal(str(item.get("qty_initial") or 0))
            if qty_init <= Decimal("0"):
                continue
            qty_rem = (
                Decimal(str(item["qty_remaining"]))
                if item.get("qty_remaining") is not None
                else qty_init
            )
            qty_rem = max(Decimal("0"), min(qty_init, qty_rem))
            purchase = Decimal(str(item.get("purchase_rub") or 0))
            inbound = Decimal(str(item.get("inbound_logistics_rub") or 0))
            fulfillment = Decimal(str(item.get("fulfillment_rub") or 0))
            packaging = Decimal(str(item.get("packaging_rub") or 0))
            other = Decimal(str(item.get("other_cost_rub") or 0))
            explicit_unit = item.get("unit_landed_cost_rub")
            unit_cost = _compute_unit_cost(
                qty_initial=qty_init,
                purchase=purchase,
                inbound=inbound,
                fulfillment=fulfillment,
                packaging=packaging,
                other=other,
                explicit_unit_cost=float(explicit_unit) if explicit_unit is not None else None,
            )

            existing = existing_by_ref.get(ext_ref) if ext_ref else None
            if existing is not None:
                batch_id = existing.batch_id
                row_updated_at = _next_updated_at(existing.updated_at)
                created_at = existing.created_at or row_updated_at
                updated += 1
                old_ym = existing.batch_date.strftime("%Y%m")
                new_ym = batch_date.strftime("%Y%m")
                if new_ym != old_ym:
                    self._ch.command(
                        "ALTER TABLE dim_supply_batch DELETE"
                        " WHERE organization_id = {oid:String} AND batch_id = {bid:String}"
                        " AND toYYYYMM(batch_date) = {old_ym:UInt32}",
                        parameters={"oid": self._org, "bid": batch_id, "old_ym": int(old_ym)},
                        settings={"mutations_sync": 2},
                    )
            else:
                batch_id = str(uuid.uuid4())
                row_updated_at = now
                created_at = now
                created += 1

            rows_to_insert.append(
                [
                    batch_id,
                    self._org,
                    mp_norm if mp_norm in _VALID_MPS else "",
                    aid_str,
                    pid_str,
                    offer_id,
                    str(item.get("size") or ""),
                    batch_date,
                    stage_val,
                    float(qty_init),
                    float(qty_rem),
                    float(purchase),
                    float(inbound),
                    float(fulfillment),
                    float(packaging),
                    float(other),
                    float(unit_cost),
                    source,
                    ext_ref,
                    str(item.get("comment") or ""),
                    0,
                    created_at,
                    row_updated_at,
                ]
            )

        if rows_to_insert:
            self._ch.insert("dim_supply_batch", rows_to_insert, column_names=_BATCH_COLS)
        return created, updated

    # -- Import (CSV / TSV / XLSX) ----------------------------------------------

    def import_batches(self, req: SupplyBatchImportRequest) -> SupplyBatchImportResult:
        raw_rows: list[dict[str, Any]] = []
        if req.csv_text and req.csv_text.strip():
            text = req.csv_text.strip().lstrip("\ufeff")
            sample = text[:2048]
            delimiter = ";" if sample.count(";") >= sample.count(",") else ","
            if "\t" in sample and sample.count("\t") > max(sample.count(";"), sample.count(",")):
                delimiter = "\t"
            reader = csv.DictReader(io.StringIO(text), delimiter=delimiter)
            raw_rows = [dict(row) for row in reader]
        elif req.xlsx_base64 and req.xlsx_base64.strip():
            b64 = req.xlsx_base64.strip()
            if "," in b64 and b64.startswith("data:"):
                b64 = b64.split(",", 1)[1]
            xlsx_bytes = base64.b64decode(b64)
            sheet_rows = read_xlsx_sheet_rows(io.BytesIO(xlsx_bytes))  # type: ignore[arg-type]
            if sheet_rows:
                _, header_cells = sheet_rows[0]
                headers = {
                    col: str(val or "").strip()
                    for col, val in header_cells.items()
                    if val is not None and str(val).strip()
                }
                for _, cells in sheet_rows[1:]:
                    row_dict = {
                        headers[col]: cells.get(col)
                        for col in headers
                        if cells.get(col) is not None
                    }
                    if row_dict:
                        raw_rows.append(row_dict)
        else:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Необходимо передать csv_text или xlsx_base64",
            )

        imported = 0
        skipped = 0
        errors: list[str] = []
        today = datetime.now(UTC).date()

        def _pick(row_norm: dict[str, Any], *aliases: str) -> Any:
            for alias in aliases:
                if alias in row_norm and row_norm[alias] not in (None, ""):
                    return row_norm[alias]
            return None

        for idx, raw in enumerate(raw_rows, start=2):
            norm = {str(k).strip().lower(): v for k, v in raw.items() if k is not None}
            offer_val = normalize_identifier(
                _pick(norm, "offer_id", "артикул", "sku", "vendorcode")
            )
            if not offer_val:
                skipped += 1
                errors.append(f"Строка {idx}: пустой артикул (offer_id)")
                continue
            try:
                qty_raw = _pick(norm, "qty_initial", "кол-во", "количество", "qty")
                if qty_raw is None:
                    raise ValueError("отсутствует количество")
                qty_init_d = safe_decimal(qty_raw)
                if qty_init_d <= Decimal("0"):
                    raise ValueError("количество должно быть > 0")

                qty_rem_raw = _pick(norm, "qty_remaining", "остаток")
                qty_rem_d = safe_decimal(qty_rem_raw) if qty_rem_raw is not None else qty_init_d
                if qty_rem_d < Decimal("0") or qty_rem_d > qty_init_d:
                    raise ValueError("остаток должен быть от 0 до начального количества")

                date_raw = _pick(norm, "batch_date", "дата", "дата партии", "date")
                batch_dt = excel_serial_to_date(date_raw) if date_raw is not None else today
                if batch_dt is None:
                    batch_dt = today

                mp_raw = _norm_mp(
                    str(
                        _pick(norm, "marketplace", "площадка", "маркетплейс")
                        or req.default_marketplace
                    )
                )
                aid_raw = str(
                    _pick(norm, "account_id", "кабинет") or req.default_account_id or ""
                ).strip()
                stage_raw = (
                    str(_pick(norm, "stage", "этап", "статус") or req.default_stage).strip().lower()
                )
                stage_map = {
                    "в пути": "in_transit",
                    "свой склад": "own_warehouse",
                    "склад мп": "mp_warehouse",
                    "списана": "written_off",
                }
                stage_val = stage_map.get(stage_raw, stage_raw)
                if stage_val not in _VALID_STAGES:
                    stage_val = req.default_stage

                purchase_v = float(
                    safe_decimal(_pick(norm, "purchase_rub", "закупка", "purchase") or 0)
                )
                inbound_v = float(
                    safe_decimal(_pick(norm, "inbound_logistics_rub", "логистика", "доставка") or 0)
                )
                fulfill_v = float(
                    safe_decimal(_pick(norm, "fulfillment_rub", "фулфилмент", "fulfillment") or 0)
                )
                pack_v = float(
                    safe_decimal(_pick(norm, "packaging_rub", "упаковка", "packaging") or 0)
                )
                other_v = float(safe_decimal(_pick(norm, "other_cost_rub", "прочее", "other") or 0))
                unit_raw = _pick(
                    norm,
                    "unit_landed_cost_rub",
                    "себестоимость ед",
                    "себестоимость",
                    "unit_cost",
                )
                unit_v = float(safe_decimal(unit_raw)) if unit_raw is not None else None

                payload = SupplyBatchCreate(
                    marketplace=mp_raw if mp_raw in _VALID_MPS else "",  # type: ignore[arg-type]
                    account_id=aid_raw,
                    product_id=normalize_identifier(_pick(norm, "product_id", "sku_id")),
                    offer_id=offer_val,
                    size=str(_pick(norm, "size", "размер") or "").strip(),
                    batch_date=batch_dt,
                    stage=stage_val,  # type: ignore[arg-type]
                    qty_initial=float(qty_init_d),
                    qty_remaining=float(qty_rem_d),
                    purchase_rub=purchase_v,
                    inbound_logistics_rub=inbound_v,
                    fulfillment_rub=fulfill_v,
                    packaging_rub=pack_v,
                    other_cost_rub=other_v,
                    unit_landed_cost_rub=unit_v,
                    source="import",
                    comment=str(_pick(norm, "comment", "комментарий") or "").strip(),
                )
                self.create_batch(payload)
                imported += 1
            except Exception as exc:
                skipped += 1
                errors.append(f"Строка {idx} ({offer_val}): {exc}")

        return SupplyBatchImportResult(imported=imported, skipped=skipped, errors=errors[:50])

    # -- Multi-Sheet XLSX Export ------------------------------------------------

    def export_xlsx(
        self,
        *,
        marketplace: str | None = None,
        account_id: str | None = None,
        stage: str | None = None,
        offer_id: str | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
    ) -> bytes:
        data = self.list_batches(
            marketplace=marketplace,
            account_id=account_id,
            stage=stage,
            offer_id=offer_id,
            date_from=date_from,
            date_to=date_to,
            limit=50_000,
            offset=0,
        )
        settings = self.get_settings()

        batches_rows: list[list[Any]] = [
            [
                "ID партии",
                "Дата партии",
                "Площадка",
                "Кабинет",
                "Артикул",
                "Product ID",
                "Размер",
                "Этап",
                "Начальное кол-во, шт",
                "Остаток, шт",
                "Закупка, ₽",
                "Логистика до склада, ₽",
                "Фулфилмент, ₽",
                "Упаковка, ₽",
                "Прочие расходы, ₽",
                "Себестоимость ед., ₽",
                "Стоимость остатка, ₽",
                "Источник",
                "Комментарий",
            ]
        ]
        stage_counts: dict[str, int] = {k: 0 for k in _VALID_STAGES}
        stage_init_qty: dict[str, Decimal] = {k: Decimal("0") for k in _VALID_STAGES}
        stage_rem_qty: dict[str, Decimal] = {k: Decimal("0") for k in _VALID_STAGES}
        stage_val: dict[str, Decimal] = {k: Decimal("0.00") for k in _VALID_STAGES}

        for b in data.items:
            batches_rows.append(
                [
                    b.batch_id,
                    b.batch_date.isoformat(),
                    _MP_LABELS.get(b.marketplace, b.marketplace or "Общий склад"),
                    b.account_id or "—",
                    b.offer_id,
                    b.product_id or "—",
                    b.size or "—",
                    _STAGE_LABELS.get(b.stage, b.stage),
                    b.qty_initial,
                    b.qty_remaining,
                    b.purchase_rub,
                    b.inbound_logistics_rub,
                    b.fulfillment_rub,
                    b.packaging_rub,
                    b.other_cost_rub,
                    b.unit_landed_cost_rub,
                    b.remaining_value_rub,
                    b.source,
                    b.comment,
                ]
            )
            stage_counts[b.stage] = stage_counts.get(b.stage, 0) + 1
            stage_init_qty[b.stage] += Decimal(str(b.qty_initial))
            stage_rem_qty[b.stage] += Decimal(str(b.qty_remaining))
            stage_val[b.stage] += Decimal(str(b.remaining_value_rub))

        stage_rows: list[list[Any]] = [
            [
                "Этап",
                "Кол-во партий",
                "Начальное кол-во, шт",
                "Остаток, шт",
                "Стоимость остатка, ₽",
            ]
        ]
        for st_key in ("in_transit", "own_warehouse", "mp_warehouse", "written_off"):
            stage_rows.append(
                [
                    _STAGE_LABELS[st_key],
                    stage_counts[st_key],
                    float(stage_init_qty[st_key]),
                    float(stage_rem_qty[st_key]),
                    float(_q2(stage_val[st_key])),
                ]
            )
        stage_rows.append(
            [
                "Итого",
                data.summary.total_batches,
                data.summary.total_qty_initial,
                data.summary.total_qty_remaining,
                data.summary.total_landed_value_rub,
            ]
        )

        settings_rows: list[list[Any]] = [
            ["Параметр", "Значение"],
            ["Организация", settings.organization_id],
            ["Метод расчёта себестоимости", settings.cogs_method],
            ["Мультипликатор EBITDA", settings.ebitda_multiplier],
            ["Численность команды", settings.headcount],
            ["ФОТ в месяц, ₽", settings.payroll_monthly_rub],
            ["Резерв налога, %", settings.tax_reserve_rate_pct],
        ]

        return _render_xlsx(
            [
                ("Партии поставок", batches_rows),
                ("Сводка по этапам", stage_rows),
                ("Настройки учёта", settings_rows),
            ]
        )
