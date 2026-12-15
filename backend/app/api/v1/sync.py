"""Manual & scheduled data synchronization endpoints for organization admins."""

from __future__ import annotations

import contextlib
from datetime import date
from typing import Any

from app.api.errors import API_ERROR_RESPONSES
from app.core.auth import AdminAuth, ManagerAuth, ViewerAuth
from app.core.deps import ChClientDependency, SettingsDependency, open_redis_client
from app.services.sync_service import SyncService
from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

router = APIRouter(prefix="/sync", tags=["sync"], responses=API_ERROR_RESPONSES)


class SyncRunRequest(BaseModel):
    marketplace: str = "ym"
    account_id: str | None = None
    datasets: list[str] = Field(default_factory=list)
    date_from: date | None = None
    date_to: date | None = None
    days: int = 30


class SyncSettingItem(BaseModel):
    marketplace: str | None = None
    dataset: str
    enabled: bool = True
    interval_minutes: int = 60
    history_days: int = 30
    overlap_days: int = 3


class SyncSettingsUpdateRequest(BaseModel):
    marketplace: str = "ym"
    items: list[SyncSettingItem]


def _redis_from_request(request: Request, settings: SettingsDependency) -> Any:
    with contextlib.suppress(Exception):
        return open_redis_client(request.app, settings)
    return getattr(request.app.state, "redis_client", None)


@router.get("/status")
def sync_status(
    ch: ChClientDependency,
    settings: SettingsDependency,
    auth: ViewerAuth,
    request: Request,
    marketplace: str = "ym",
    account_id: str | None = None,
) -> dict[str, Any]:
    return SyncService(
        ch, settings, auth.organization_id, _redis_from_request(request, settings)
    ).status(marketplace=marketplace, account_id=account_id)


@router.post("/run")
def run_sync(
    payload: SyncRunRequest,
    ch: ChClientDependency,
    settings: SettingsDependency,
    auth: ManagerAuth,
    request: Request,
) -> dict[str, Any]:
    return SyncService(
        ch, settings, auth.organization_id, _redis_from_request(request, settings)
    ).run_sync(
        marketplace=payload.marketplace,
        account_id=payload.account_id,
        datasets=payload.datasets,
        date_from=payload.date_from,
        date_to=payload.date_to,
        days=payload.days,
    )


@router.get("/settings")
def get_sync_settings(
    ch: ChClientDependency,
    settings: SettingsDependency,
    auth: AdminAuth,
    request: Request,
    marketplace: str = "ym",
) -> dict[str, Any]:
    return {
        "items": SyncService(
            ch, settings, auth.organization_id, _redis_from_request(request, settings)
        ).get_settings(marketplace=marketplace)
    }


@router.put("/settings")
def update_sync_settings(
    payload: SyncSettingsUpdateRequest,
    ch: ChClientDependency,
    settings: SettingsDependency,
    auth: AdminAuth,
    request: Request,
) -> dict[str, Any]:
    return {
        "items": SyncService(
            ch, settings, auth.organization_id, _redis_from_request(request, settings)
        ).update_settings(
            [item.model_dump() for item in payload.items],
            marketplace=payload.marketplace,
        )
    }
