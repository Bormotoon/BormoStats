"""Product notes and hypotheses journal API endpoints."""

from __future__ import annotations

from datetime import date
from typing import Literal

from app.api.errors import API_ERROR_RESPONSES
from app.core.auth import AuthContext, ManagerAuth, ViewerAuth
from app.core.deps import ChClientDependency, QueryCacheDependency
from app.models.notes import (
    NoteCreate,
    NoteItem,
    NoteStatus,
    NoteTimelineMarker,
    NoteType,
    NoteUpdate,
)
from app.services.notes_service import NotesService
from fastapi import APIRouter, HTTPException, Query, status

router = APIRouter(prefix="/notes", tags=["notes"], responses=API_ERROR_RESPONSES)


def _svc(ch: ChClientDependency, auth: AuthContext) -> NotesService:
    return NotesService(ch, auth.organization_id)


@router.get("")
def list_notes(
    ch: ChClientDependency,
    auth: ViewerAuth,
    date_from: date | None = None,
    date_to: date | None = None,
    marketplace: Literal["wb", "ozon", "ym", "all"] | None = None,
    account_id: str | None = Query(default=None, max_length=64),
    product_id: str | None = Query(default=None, max_length=128),
    offer_id: str | None = Query(default=None, max_length=128),
    note_type: NoteType | None = None,
    note_status: NoteStatus | None = Query(default=None, alias="status"),
    limit: int = Query(default=200, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
) -> list[NoteItem]:
    return _svc(ch, auth).list_notes(
        date_from=date_from,
        date_to=date_to,
        marketplace=marketplace,
        account_id=account_id,
        product_id=product_id,
        offer_id=offer_id,
        note_type=note_type,
        status=note_status,
        limit=limit,
        offset=offset,
    )


@router.get("/timeline")
def list_notes_timeline(
    ch: ChClientDependency,
    auth: ViewerAuth,
    date_from: date | None = None,
    date_to: date | None = None,
    marketplace: Literal["wb", "ozon", "ym", "all"] | None = None,
    account_id: str | None = Query(default=None, max_length=64),
    product_id: str | None = Query(default=None, max_length=128),
    limit: int = Query(default=500, ge=1, le=2000),
) -> list[NoteTimelineMarker]:
    return _svc(ch, auth).list_timeline(
        date_from=date_from,
        date_to=date_to,
        marketplace=marketplace,
        account_id=account_id,
        product_id=product_id,
        limit=limit,
    )


@router.post("", status_code=status.HTTP_201_CREATED)
def create_note(
    body: NoteCreate,
    ch: ChClientDependency,
    auth: ManagerAuth,
    cache: QueryCacheDependency,
) -> NoteItem:
    item = _svc(ch, auth).create_note(body, created_by=auth.principal_id)
    if cache is not None:
        cache.invalidate()
    return item


@router.patch("/{note_id}")
def update_note(
    note_id: str,
    body: NoteUpdate,
    ch: ChClientDependency,
    auth: ManagerAuth,
    cache: QueryCacheDependency,
) -> NoteItem:
    item = _svc(ch, auth).update_note(note_id, body)
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="note not found")
    if cache is not None:
        cache.invalidate()
    return item


@router.delete("/{note_id}")
def delete_note(
    note_id: str,
    ch: ChClientDependency,
    auth: ManagerAuth,
    cache: QueryCacheDependency,
) -> dict[str, bool]:
    if not _svc(ch, auth).delete_note(note_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="note not found")
    if cache is not None:
        cache.invalidate()
    return {"deleted": True}
