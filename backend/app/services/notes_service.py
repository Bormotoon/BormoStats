"""Product notes and hypotheses journal CRUD service."""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta
from typing import Any

from app.db.ch import insert_values_sql, utc_now
from app.models.notes import (
    NoteCreate,
    NoteItem,
    NoteTimelineMarker,
    NoteUpdate,
)
from app.services.tenancy import account_scope_sql, ensure_account_access
from clickhouse_connect.driver import Client
from fastapi import HTTPException

_NOTE_COLUMNS: tuple[tuple[str, str], ...] = (
    ("note_id", "String"),
    ("organization_id", "String"),
    ("marketplace", "String"),
    ("account_id", "String"),
    ("product_id", "String"),
    ("offer_id", "String"),
    ("note_date", "Date"),
    ("note_type", "String"),
    ("title", "String"),
    ("hypothesis_text", "String"),
    ("result_text", "String"),
    ("status", "String"),
    ("ab_hold_enabled", "UInt8"),
    ("ab_start_date", "Nullable(Date)"),
    ("ab_end_date", "Nullable(Date)"),
    ("is_deleted", "UInt8"),
    ("created_by", "String"),
    ("created_at", "DateTime"),
    ("updated_at", "DateTime"),
)

_NOTE_SELECT_COLS = (
    "note_id, organization_id, marketplace, account_id, product_id, offer_id, "
    "note_date, note_type, title, hypothesis_text, result_text, status, "
    "ab_hold_enabled, ab_start_date, ab_end_date, created_by, created_at, updated_at"
)
_NOTE_INSERT = insert_values_sql("dim_product_notes", _NOTE_COLUMNS)


def _to_date(value: Any) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


def _to_opt_date(value: Any) -> date | None:
    if value is None or value == "":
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


def _row_to_note(r: dict[str, Any]) -> NoteItem:
    return NoteItem(
        note_id=str(r["note_id"]),
        organization_id=str(r["organization_id"]),
        marketplace=r["marketplace"],
        account_id=str(r.get("account_id") or ""),
        product_id=str(r.get("product_id") or ""),
        offer_id=str(r.get("offer_id") or ""),
        note_date=_to_date(r["note_date"]),
        note_type=r["note_type"],
        title=str(r["title"]),
        hypothesis_text=str(r.get("hypothesis_text") or ""),
        result_text=str(r.get("result_text") or ""),
        status=r["status"],
        ab_hold_enabled=bool(int(r.get("ab_hold_enabled") or 0)),
        ab_start_date=_to_opt_date(r.get("ab_start_date")),
        ab_end_date=_to_opt_date(r.get("ab_end_date")),
        created_by=str(r.get("created_by") or ""),
        created_at=r.get("created_at"),
        updated_at=r.get("updated_at"),
    )


def _row_to_marker(r: dict[str, Any]) -> NoteTimelineMarker:
    return NoteTimelineMarker(
        note_id=str(r["note_id"]),
        note_date=_to_date(r["note_date"]),
        note_type=r["note_type"],
        title=str(r["title"]),
        status=r["status"],
        ab_hold_enabled=bool(int(r.get("ab_hold_enabled") or 0)),
        marketplace=r["marketplace"],
        account_id=str(r.get("account_id") or ""),
        product_id=str(r.get("product_id") or ""),
        offer_id=str(r.get("offer_id") or ""),
    )


class NotesService:
    def __init__(self, ch: Client, organization_id: str) -> None:
        self._ch = ch
        self._org = organization_id

    def _validate_scope(self, marketplace: str, account_id: str) -> None:
        if account_id and marketplace == "all":
            raise HTTPException(
                status_code=422,
                detail="account_id requires a specific marketplace (wb, ozon, or ym)",
            )
        if account_id and marketplace in ("wb", "ozon", "ym"):
            ensure_account_access(self._ch, self._org, marketplace, account_id)

    def _scope_clause(self) -> str:
        acct_scope = account_scope_sql("oid")
        return (
            "organization_id = {oid:String} AND is_deleted = 0"
            f" AND (account_id = '' OR marketplace = 'all' OR {acct_scope})"
        )

    def list_notes(
        self,
        *,
        date_from: date | None = None,
        date_to: date | None = None,
        marketplace: str | None = None,
        account_id: str | None = None,
        product_id: str | None = None,
        offer_id: str | None = None,
        note_type: str | None = None,
        status: str | None = None,
        limit: int = 200,
        offset: int = 0,
    ) -> list[NoteItem]:
        where = [self._scope_clause()]
        params: dict[str, Any] = {"oid": self._org, "lim": limit, "off_n": offset}
        if date_from is not None:
            where.append("note_date >= {dfrom:Date}")
            params["dfrom"] = date_from
        if date_to is not None:
            where.append("note_date <= {dto:Date}")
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
        if offer_id:
            where.append("offer_id = {off:String}")
            params["off"] = offer_id
        if note_type:
            where.append("note_type = {ntype:String}")
            params["ntype"] = note_type
        if status:
            where.append("status = {st:String}")
            params["st"] = status

        sql = (
            f"SELECT {_NOTE_SELECT_COLS} FROM dim_product_notes FINAL"
            f" WHERE {' AND '.join(where)}"
            " ORDER BY note_date DESC, updated_at DESC, note_id ASC"
            " LIMIT {lim:UInt32} OFFSET {off_n:UInt32}"
        )
        rows = self._ch.query(sql, parameters=params)
        return [_row_to_note(r) for r in rows.named_results()]

    def list_timeline(
        self,
        *,
        date_from: date | None = None,
        date_to: date | None = None,
        marketplace: str | None = None,
        account_id: str | None = None,
        product_id: str | None = None,
        limit: int = 500,
    ) -> list[NoteTimelineMarker]:
        where = [self._scope_clause()]
        params: dict[str, Any] = {"oid": self._org, "lim": limit}
        if date_from is not None:
            where.append("note_date >= {dfrom:Date}")
            params["dfrom"] = date_from
        if date_to is not None:
            where.append("note_date <= {dto:Date}")
            params["dto"] = date_to
        if marketplace and marketplace != "all":
            where.append("(marketplace = {mp:String} OR marketplace = 'all')")
            params["mp"] = marketplace
        if account_id:
            where.append("(account_id = {aid:String} OR account_id = '')")
            params["aid"] = account_id
        if product_id:
            where.append("(product_id = {pid:String} OR product_id = '')")
            params["pid"] = product_id

        sql = (
            "SELECT note_id, note_date, note_type, title, status, ab_hold_enabled,"
            " marketplace, account_id, product_id, offer_id"
            " FROM dim_product_notes FINAL"
            f" WHERE {' AND '.join(where)}"
            " ORDER BY note_date ASC, updated_at DESC, note_id ASC"
            " LIMIT {lim:UInt32}"
        )
        rows = self._ch.query(sql, parameters=params)
        return [_row_to_marker(r) for r in rows.named_results()]

    def get_note(self, note_id: str) -> NoteItem | None:
        sql = (
            f"SELECT {_NOTE_SELECT_COLS} FROM dim_product_notes FINAL"
            f" WHERE {self._scope_clause()} AND note_id = {{nid:String}}"
            " LIMIT 1"
        )
        rows = list(
            self._ch.query(sql, parameters={"oid": self._org, "nid": note_id}).named_results()
        )
        return _row_to_note(rows[0]) if rows else None

    def create_note(self, data: NoteCreate, *, created_by: str = "") -> NoteItem:
        self._validate_scope(data.marketplace, data.account_id)
        now = utc_now()
        item = NoteItem(
            note_id=str(uuid.uuid4()),
            organization_id=self._org,
            marketplace=data.marketplace,
            account_id=data.account_id,
            product_id=data.product_id,
            offer_id=data.offer_id,
            note_date=data.note_date,
            note_type=data.note_type,
            title=data.title,
            hypothesis_text=data.hypothesis_text,
            result_text=data.result_text,
            status=data.status,
            ab_hold_enabled=data.ab_hold_enabled,
            ab_start_date=data.ab_start_date,
            ab_end_date=data.ab_end_date,
            created_by=created_by,
            created_at=now,
            updated_at=now,
        )
        self._write(item, is_deleted=0)
        return item

    def update_note(self, note_id: str, data: NoteUpdate) -> NoteItem | None:
        existing = self.get_note(note_id)
        if existing is None:
            return None
        raw_changes = data.model_dump(exclude_unset=True)
        changes = {
            k: v
            for k, v in raw_changes.items()
            if v is not None or k in ("ab_start_date", "ab_end_date")
        }
        merged = existing.model_copy(update=changes)
        if (
            merged.ab_start_date is not None
            and merged.ab_end_date is not None
            and merged.ab_start_date > merged.ab_end_date
        ):
            raise HTTPException(
                status_code=422,
                detail="ab_start_date must be less than or equal to ab_end_date",
            )
        self._validate_scope(merged.marketplace, merged.account_id)
        now = _next_updated_at(existing.updated_at)
        updated = merged.model_copy(
            update={
                "created_at": existing.created_at or now,
                "updated_at": now,
            }
        )
        self._write(updated, is_deleted=0)
        return updated

    def delete_note(self, note_id: str) -> bool:
        existing = self.get_note(note_id)
        if existing is None:
            return False
        self._validate_scope(existing.marketplace, existing.account_id)
        now = _next_updated_at(existing.updated_at)
        deleted_row = existing.model_copy(
            update={
                "created_at": existing.created_at or now,
                "updated_at": now,
            }
        )
        self._write(deleted_row, is_deleted=1)
        return True

    def _write(self, item: NoteItem, *, is_deleted: int) -> None:
        self._ch.command(
            _NOTE_INSERT,
            parameters={
                "note_id": item.note_id,
                "organization_id": item.organization_id,
                "marketplace": item.marketplace,
                "account_id": item.account_id,
                "product_id": item.product_id,
                "offer_id": item.offer_id,
                "note_date": item.note_date,
                "note_type": item.note_type,
                "title": item.title,
                "hypothesis_text": item.hypothesis_text,
                "result_text": item.result_text,
                "status": item.status,
                "ab_hold_enabled": 1 if item.ab_hold_enabled else 0,
                "ab_start_date": item.ab_start_date,
                "ab_end_date": item.ab_end_date,
                "is_deleted": is_deleted,
                "created_by": item.created_by,
                "created_at": item.created_at,
                "updated_at": item.updated_at,
            },
        )
