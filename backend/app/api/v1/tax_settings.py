from __future__ import annotations

from typing import Literal

from app.api.errors import API_ERROR_RESPONSES
from app.core.auth import AdminAuth, ManagerAuth
from app.core.deps import ChClientDependency, QueryCacheDependency
from app.models.tax_settings import TaxSettingItem, TaxSettingsResponse, TaxSettingUpsert
from app.services.tax_settings_service import TaxSettingsService
from fastapi import APIRouter

router = APIRouter(
    prefix="/tax-settings",
    tags=["tax-settings"],
    responses=API_ERROR_RESPONSES,
)


@router.get("")
def get_tax_settings(
    ch: ChClientDependency,
    auth: ManagerAuth,
) -> TaxSettingsResponse:
    """List effective tax settings per marketplace account for the caller's organization."""
    return TaxSettingsService(ch, auth.organization_id).list_settings()


@router.put("")
def upsert_tax_setting(
    body: TaxSettingUpsert,
    ch: ChClientDependency,
    auth: AdminAuth,
    cache: QueryCacheDependency,
) -> TaxSettingItem:
    """Create or update tax regime, rate, and VAT settings for an account or organization."""
    item = TaxSettingsService(ch, auth.organization_id).upsert(
        body, updated_by=auth.principal_id
    )
    if cache is not None:
        cache.invalidate()
    return item


@router.delete("/{marketplace}/{account_id}")
def reset_account_tax_setting(
    marketplace: Literal["ozon", "wb", "ym"],
    account_id: str,
    ch: ChClientDependency,
    auth: AdminAuth,
    cache: QueryCacheDependency,
) -> dict[str, bool]:
    """Remove per-account override so the account inherits organization/ENV defaults."""
    TaxSettingsService(ch, auth.organization_id).reset_account(
        marketplace, account_id, updated_by=auth.principal_id
    )
    if cache is not None:
        cache.invalidate()
    return {"reset": True}
