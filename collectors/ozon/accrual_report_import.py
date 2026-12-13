"""Strict parser and atomic snapshot importer for Ozon 'Начисления' XLSX reports."""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from common.decimal_utils import ZERO, safe_decimal
from common.xlsx_reader import (
    excel_serial_to_date,
    normalize_decimal,
    normalize_identifier,
    read_xlsx_sheet_rows,
)


@dataclass(frozen=True)
class OzonAccrualReportRow:
    source_row: int
    accrual_id: str
    operation_day: date
    service_group: str
    operation_type: str
    offer_id: str
    sku: str
    quantity: int
    qty_contribution: int
    amount: Decimal
    order_date: date | None
    component_key: str
    occurrence_idx: int
    currency: str = "RUB"


def _qty_contribution(operation_type: str, quantity: int) -> int:
    if operation_type == "Сумма реализации":
        return abs(quantity)
    if operation_type == "Возврат суммы реализации":
        return -abs(quantity)
    return 0


def parse_ozon_accruals_xlsx(
    path: str | Path,
    *,
    date_from: date | None = None,
    date_to: date | None = None,
    sheet_name: str = "Начисления",
    abort_after_rows: int | None = None,
) -> list[OzonAccrualReportRow]:
    """Parse Ozon 'Начисления' XLSX rows directly from XML.

    - Filters strictly by column B (operation day), never by column J (order date).
    - Preserves identical repeated rows within the same accrual_id via ``occurrence_idx``.
    - ``abort_after_rows`` is used in tests to simulate an interrupted upload mid-file.
    """
    raw_rows = read_xlsx_sheet_rows(path, sheet_name=sheet_name)
    if len(raw_rows) < 3:
        return []

    seen_counts: dict[str, int] = defaultdict(int)
    parsed: list[OzonAccrualReportRow] = []
    processed_data_rows = 0

    for row_num, cells in raw_rows[2:]:
        if abort_after_rows is not None and processed_data_rows >= abort_after_rows:
            raise InterruptedError(f"Simulated upload interruption after {abort_after_rows} rows")
        processed_data_rows += 1

        op_day = excel_serial_to_date(cells.get("B"))
        if op_day is None:
            continue
        if date_from is not None and op_day < date_from:
            continue
        if date_to is not None and op_day > date_to:
            continue

        accrual_id = normalize_identifier(cells.get("A"))
        service_group = (cells.get("C") or "").strip()
        operation_type = (cells.get("D") or "").strip()
        offer_id = normalize_identifier(cells.get("E"))
        sku = normalize_identifier(cells.get("F"))
        qty_dec = safe_decimal(cells.get("H"), default=ZERO)
        quantity = int(qty_dec.to_integral_value())
        amount = normalize_decimal(cells.get("P"))
        order_date = excel_serial_to_date(cells.get("J"))
        qty_contrib = _qty_contribution(operation_type, quantity)

        base_key_raw = "|".join(
            [
                accrual_id,
                op_day.isoformat(),
                service_group,
                operation_type,
                offer_id,
                sku,
                str(quantity),
                str(amount),
            ]
        )
        component_key = hashlib.sha256(base_key_raw.encode("utf-8")).hexdigest()[:32]
        occurrence_idx = seen_counts[component_key]
        seen_counts[component_key] += 1

        parsed.append(
            OzonAccrualReportRow(
                source_row=row_num,
                accrual_id=accrual_id,
                operation_day=op_day,
                service_group=service_group,
                operation_type=operation_type,
                offer_id=offer_id,
                sku=sku,
                quantity=quantity,
                qty_contribution=qty_contrib,
                amount=amount,
                order_date=order_date,
                component_key=component_key,
                occurrence_idx=occurrence_idx,
            )
        )

    return parsed


def report_rows_to_accrual_payloads(rows: list[OzonAccrualReportRow]) -> list[dict[str, Any]]:
    """Convert parsed XLSX rows into normalized payload dicts compatible with AccrualEconomics."""
    payloads: list[dict[str, Any]] = []
    for row in rows:
        payloads.append(
            {
                "accrual_id": row.accrual_id,
                "component_key": row.component_key,
                "occurrence_idx": row.occurrence_idx,
                "source_row": row.source_row,
                "date": row.operation_day.isoformat(),
                "service_group": row.service_group,
                "operation_type": row.operation_type,
                "operation_type_name": row.operation_type,
                "offer_id": row.offer_id,
                "sku": row.sku,
                "quantity": row.quantity,
                "qty_contribution": row.qty_contribution,
                "total_amount": str(row.amount),
                "currency": row.currency,
                "source": "xlsx_accrual_report",
            }
        )
    return payloads


@dataclass
class SnapshotState:
    active_version: str | None = None
    synced_at: datetime | None = None
    snapshots: dict[str, list[OzonAccrualReportRow]] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


class AtomicOzonReportImporter:
    """In-memory / DB-adaptable atomic importer guaranteeing idempotency and rollback on abort."""

    def __init__(self) -> None:
        self.state = SnapshotState()

    def import_xlsx(
        self,
        path: str | Path,
        *,
        date_from: date | None = None,
        date_to: date | None = None,
        abort_after_rows: int | None = None,
        synced_at: datetime | None = None,
    ) -> tuple[bool, list[OzonAccrualReportRow]]:
        """Atomically publish a complete snapshot; on error keep the last published version."""
        sync_ts = synced_at or datetime.now(UTC)
        try:
            rows = parse_ozon_accruals_xlsx(
                path,
                date_from=date_from,
                date_to=date_to,
                abort_after_rows=abort_after_rows,
            )
        except Exception as exc:
            self.state.warnings.append(
                f"Прервана загрузка отчёта Ozon ({exc}); сохранена последняя полная версия."
            )
            active = (
                self.state.snapshots.get(self.state.active_version or "", [])
                if self.state.active_version
                else []
            )
            return False, active

        digest = hashlib.sha256(
            json.dumps(
                [
                    (
                        r.operation_day.isoformat(),
                        r.component_key,
                        r.occurrence_idx,
                        str(r.amount),
                    )
                    for r in rows
                ],
                sort_keys=False,
            ).encode("utf-8")
        ).hexdigest()[:16]

        # Idempotent publish: re-importing identical content keeps the same dataset.
        self.state.snapshots[digest] = rows
        self.state.active_version = digest
        self.state.synced_at = sync_ts
        return True, rows

    def import_xlsx_to_clickhouse(
        self,
        ch: Any,
        account_id: str,
        path: str | Path,
        *,
        date_from: date | None = None,
        date_to: date | None = None,
        period_key: str | None = None,
        abort_after_rows: int | None = None,
        synced_at: datetime | None = None,
    ) -> tuple[bool, str | None, int]:
        """Atomically stage rows into raw_ozon_accrual_snapshots and publish registry."""
        import uuid

        sync_ts = synced_at or datetime.now(UTC)
        p_key = period_key or (
            f"{date_from.isoformat()}:{date_to.isoformat()}" if date_from and date_to else "full"
        )
        ok, rows = self.import_xlsx(
            path,
            date_from=date_from,
            date_to=date_to,
            abort_after_rows=abort_after_rows,
            synced_at=sync_ts,
        )
        if not ok:
            return False, self.state.active_version, 0

        version = self.state.active_version or ""
        run_id = str(uuid.uuid4())
        payloads = report_rows_to_accrual_payloads(rows)
        ch_rows = [
            [
                run_id,
                account_id,
                version,
                r.operation_day,
                r.accrual_id,
                r.component_key,
                r.occurrence_idx,
                r.service_group,
                r.operation_type,
                r.offer_id,
                r.sku,
                r.quantity,
                r.qty_contribution,
                r.amount,
                r.currency,
                r.order_date,
                "xlsx_accrual_report",
                json.dumps(p, ensure_ascii=True),
                sync_ts.replace(tzinfo=None),
            ]
            for r, p in zip(rows, payloads, strict=True)
        ]
        if ch_rows:
            ch.insert(
                "raw_ozon_accrual_snapshots",
                ch_rows,
                column_names=[
                    "run_id",
                    "account_id",
                    "snapshot_version",
                    "operation_day",
                    "accrual_id",
                    "component_key",
                    "occurrence_idx",
                    "service_group",
                    "operation_type",
                    "offer_id",
                    "sku",
                    "quantity",
                    "qty_contribution",
                    "amount",
                    "currency",
                    "order_date",
                    "source",
                    "payload",
                    "ingested_at",
                ],
            )
        ch.insert(
            "sys_snapshot_registry",
            [
                [
                    account_id,
                    "ozon_accrual_xlsx",
                    p_key,
                    version,
                    "published",
                    len(ch_rows),
                    "",
                    sync_ts.replace(tzinfo=None),
                    sync_ts.replace(tzinfo=None),
                ]
            ],
            column_names=[
                "account_id",
                "source",
                "period_key",
                "active_snapshot_version",
                "status",
                "row_count",
                "last_error",
                "synced_at",
                "updated_at",
            ],
        )
        return True, version, len(ch_rows)

    def active_rows(self) -> list[OzonAccrualReportRow]:
        if not self.state.active_version:
            return []
        return list(self.state.snapshots.get(self.state.active_version, []))
