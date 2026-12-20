"""REST API for supply batches (Landed Cost), accounting settings, and XLSX export."""

from __future__ import annotations

import io
from datetime import date
from typing import Annotated, Literal

from app.api.errors import API_ERROR_RESPONSES
from app.core.auth import AdminAuth, AuthContext, ManagerAuth
from app.core.config import Settings
from app.core.deps import (
    ChClientDependency,
    QueryCacheDependency,
    get_app_settings,
)
from app.models.supplies import (
    BridgeBatchSyncResult,
    OrgAccountingSettings,
    OrgAccountingSettingsUpdate,
    SupplyBatch,
    SupplyBatchCreate,
    SupplyBatchImportRequest,
    SupplyBatchImportResult,
    SupplyBatchListResponse,
    SupplyBatchUpdate,
)
from app.services.bridge_service import BridgeService
from app.services.supply_batch_service import SupplyBatchService
from app.services.tenancy import AccountAccessError
from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import StreamingResponse

from common.bridge import BridgeProtocolError

router = APIRouter(prefix="/supplies", tags=["supplies"], responses=API_ERROR_RESPONSES)


def _svc(ch: ChClientDependency, auth: AuthContext) -> SupplyBatchService:
    return SupplyBatchService(ch, auth.organization_id)


@router.get("/settings", response_model=OrgAccountingSettings)
def get_accounting_settings(
    ch: ChClientDependency,
    auth: ManagerAuth,
) -> OrgAccountingSettings:
    return _svc(ch, auth).get_settings()


@router.put("/settings", response_model=OrgAccountingSettings)
def update_accounting_settings(
    auth: AdminAuth,
    body: OrgAccountingSettingsUpdate,
    ch: ChClientDependency,
    cache: QueryCacheDependency,
) -> OrgAccountingSettings:
    updated = _svc(ch, auth).update_settings(body)
    if cache is not None:
        cache.invalidate()
    return updated


@router.get("/batches", response_model=SupplyBatchListResponse)
def list_supply_batches(
    ch: ChClientDependency,
    auth: ManagerAuth,
    marketplace: Literal["wb", "ozon", "ym", "all", ""] | None = Query(default=None),
    account_id: str | None = Query(default=None, max_length=64),
    stage: Literal["in_transit", "own_warehouse", "mp_warehouse", "written_off"] | None = Query(
        default=None
    ),
    offer_id: str | None = Query(default=None, max_length=128),
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=5000),
    offset: int = Query(default=0, ge=0),
) -> SupplyBatchListResponse:
    return _svc(ch, auth).list_batches(
        marketplace=marketplace,
        account_id=account_id,
        stage=stage,
        offer_id=offer_id,
        date_from=date_from,
        date_to=date_to,
        limit=limit,
        offset=offset,
    )


@router.post("/batches", response_model=SupplyBatch, status_code=status.HTTP_201_CREATED)
def create_supply_batch(
    auth: AdminAuth,
    body: SupplyBatchCreate,
    ch: ChClientDependency,
    cache: QueryCacheDependency,
) -> SupplyBatch:
    try:
        batch = _svc(ch, auth).create_batch(body)
    except AccountAccessError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    if cache is not None:
        cache.invalidate()
    return batch


@router.patch("/batches/{batch_id}", response_model=SupplyBatch)
def update_supply_batch(
    batch_id: str,
    auth: AdminAuth,
    body: SupplyBatchUpdate,
    ch: ChClientDependency,
    cache: QueryCacheDependency,
) -> SupplyBatch:
    try:
        batch = _svc(ch, auth).update_batch(batch_id, body)
    except AccountAccessError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    if batch is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="supply batch not found")
    if cache is not None:
        cache.invalidate()
    return batch


@router.delete("/batches/{batch_id}")
def delete_supply_batch(
    batch_id: str,
    auth: AdminAuth,
    ch: ChClientDependency,
    cache: QueryCacheDependency,
) -> dict[str, bool]:
    if not _svc(ch, auth).delete_batch(batch_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="supply batch not found")
    if cache is not None:
        cache.invalidate()
    return {"deleted": True}


@router.post("/batches/import", response_model=SupplyBatchImportResult)
def import_supply_batches(
    auth: AdminAuth,
    body: SupplyBatchImportRequest,
    ch: ChClientDependency,
    cache: QueryCacheDependency,
) -> SupplyBatchImportResult:
    try:
        result = _svc(ch, auth).import_batches(body)
    except AccountAccessError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    if cache is not None:
        cache.invalidate()
    return result


@router.post("/batches/sync-bridge", response_model=BridgeBatchSyncResult)
def sync_batches_from_bridge(
    auth: AdminAuth,
    ch: ChClientDependency,
    settings: Annotated[Settings, Depends(get_app_settings)],
    cache: QueryCacheDependency,
) -> BridgeBatchSyncResult:
    try:
        result = BridgeService(ch, settings, auth.organization_id).pull_batches_from_sklad(
            cache=cache
        )
    except BridgeProtocolError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    return BridgeBatchSyncResult(**result)


@router.get("/export.xlsx")
def export_supplies_xlsx(
    ch: ChClientDependency,
    auth: ManagerAuth,
    marketplace: Literal["wb", "ozon", "ym", "all", ""] | None = Query(default=None),
    account_id: str | None = Query(default=None, max_length=64),
    stage: Literal["in_transit", "own_warehouse", "mp_warehouse", "written_off"] | None = Query(
        default=None
    ),
    offer_id: str | None = Query(default=None, max_length=128),
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
) -> StreamingResponse:
    payload = _svc(ch, auth).export_xlsx(
        marketplace=marketplace,
        account_id=account_id,
        stage=stage,
        offer_id=offer_id,
        date_from=date_from,
        date_to=date_to,
    )
    return StreamingResponse(
        io.BytesIO(payload),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="supply_batches.xlsx"'},
    )
