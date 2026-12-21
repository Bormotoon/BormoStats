"""SKU external advertising and self-buyouts API endpoints."""

from __future__ import annotations

from datetime import date
from email.parser import BytesParser
from email.policy import default as email_default_policy
from typing import Literal

from app.api.errors import API_ERROR_RESPONSES
from app.core.auth import AuthContext, ManagerAuth, ViewerAuth
from app.core.deps import ChClientDependency, QueryCacheDependency
from app.models.adjustments import (
    AdjustmentKind,
    MarketplaceCode,
    SkuAdjustmentBulkImportRequest,
    SkuAdjustmentCreate,
    SkuAdjustmentImportResult,
    SkuAdjustmentItem,
    SkuAdjustmentUpdate,
)
from app.services.adjustments_service import AdjustmentsService, parse_adjustments_file
from fastapi import APIRouter, HTTPException, Query, Request, status

router = APIRouter(prefix="/adjustments", tags=["adjustments"], responses=API_ERROR_RESPONSES)

_MAX_UPLOAD_BYTES = 10 * 1024 * 1024


def _svc(ch: ChClientDependency, auth: AuthContext) -> AdjustmentsService:
    return AdjustmentsService(ch, auth.organization_id)


def _extract_upload(request: Request, body: bytes) -> tuple[str, bytes]:
    content_type = request.headers.get("content-type", "")
    if content_type.lower().startswith("multipart/form-data"):
        raw_msg = (
            f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("latin-1") + body
        )
        msg = BytesParser(policy=email_default_policy).parsebytes(raw_msg)
        if msg.is_multipart():
            for part in msg.iter_parts():
                part_name = part.get_param("name", header="content-disposition")
                filename = part.get_filename() or ""
                if filename or part_name in ("file", "upload"):
                    payload = part.get_payload(decode=True)
                    if isinstance(payload, bytes):
                        return filename or "adjustments.csv", payload
        raise HTTPException(status_code=422, detail="Файл не найден в multipart-запросе")

    # Fallback for direct raw CSV/XLSX upload bodies
    filename = request.headers.get("x-filename", "")
    if not filename:
        filename = "adjustments.xlsx" if body[:2] == b"PK" else "adjustments.csv"
    return filename, body


@router.get("")
def list_adjustments(
    ch: ChClientDependency,
    auth: ViewerAuth,
    date_from: date | None = None,
    date_to: date | None = None,
    marketplace: Literal["wb", "ozon", "ym", "all"] | None = None,
    account_id: str | None = Query(default=None, max_length=64),
    product_id: str | None = Query(default=None, max_length=128),
    kind: AdjustmentKind | None = None,
    limit: int = Query(default=500, ge=1, le=5000),
    offset: int = Query(default=0, ge=0),
) -> list[SkuAdjustmentItem]:
    return _svc(ch, auth).list_adjustments(
        date_from=date_from,
        date_to=date_to,
        marketplace=marketplace,
        account_id=account_id,
        product_id=product_id,
        kind=kind,
        limit=limit,
        offset=offset,
    )


@router.post("", status_code=status.HTTP_201_CREATED)
def create_adjustment(
    body: SkuAdjustmentCreate,
    ch: ChClientDependency,
    auth: ManagerAuth,
    cache: QueryCacheDependency,
) -> SkuAdjustmentItem:
    item = _svc(ch, auth).create_adjustment(body, created_by=auth.principal_id)
    if cache is not None:
        cache.invalidate()
    return item


@router.patch("/{adjustment_id}")
def update_adjustment(
    adjustment_id: str,
    body: SkuAdjustmentUpdate,
    ch: ChClientDependency,
    auth: ManagerAuth,
    cache: QueryCacheDependency,
) -> SkuAdjustmentItem:
    item = _svc(ch, auth).update_adjustment(adjustment_id, body)
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="adjustment not found")
    if cache is not None:
        cache.invalidate()
    return item


@router.delete("/{adjustment_id}")
def delete_adjustment(
    adjustment_id: str,
    ch: ChClientDependency,
    auth: ManagerAuth,
    cache: QueryCacheDependency,
) -> dict[str, bool]:
    if not _svc(ch, auth).delete_adjustment(adjustment_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="adjustment not found")
    if cache is not None:
        cache.invalidate()
    return {"deleted": True}


@router.post("/import")
def bulk_import_adjustments(
    body: SkuAdjustmentBulkImportRequest,
    ch: ChClientDependency,
    auth: ManagerAuth,
    cache: QueryCacheDependency,
) -> SkuAdjustmentImportResult:
    result = _svc(ch, auth).bulk_import(body.rows, created_by=auth.principal_id)
    if cache is not None:
        cache.invalidate()
    return result


@router.post("/import-file")
async def import_adjustments_file(
    request: Request,
    ch: ChClientDependency,
    auth: ManagerAuth,
    cache: QueryCacheDependency,
    marketplace: MarketplaceCode | None = None,
    account_id: str | None = Query(default=None, max_length=64),
) -> SkuAdjustmentImportResult:
    body = await request.body()
    if not body:
        raise HTTPException(status_code=422, detail="Пустой файл импорта")
    if len(body) > _MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=422, detail="Размер файла превышает 10 МБ")
    filename, file_bytes = _extract_upload(request, body)
    parsed_rows, errors = parse_adjustments_file(
        filename,
        file_bytes,
        default_marketplace=marketplace,
        default_account_id=account_id,
    )
    if not parsed_rows:
        raise HTTPException(
            status_code=422,
            detail=errors[0] if errors else "Не найдено ни одной валидной строки для импорта",
        )
    result = _svc(ch, auth).bulk_import(
        parsed_rows,
        created_by=auth.principal_id,
        errors=errors,
    )
    if cache is not None:
        cache.invalidate()
    return result
