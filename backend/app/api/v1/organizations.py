from __future__ import annotations

import structlog
from app.api.errors import API_ERROR_RESPONSES
from app.core.auth import invalidate_auth_cache, require_platform_admin
from app.core.deps import ChClientDependency, QueryCacheDependency, SettingsDependency
from app.models.organization import (
    Organization,
    OrganizationCreate,
    OrganizationMember,
    OrganizationMemberCreate,
    OrganizationMemberUpdate,
    OrganizationUpdate,
    ShopAccount,
    ShopAccountCreate,
    ShopAccountUpdate,
)
from app.services.marketplace_credentials import connections as load_marketplace_connections
from app.services.organization_service import OrganizationService
from fastapi import APIRouter, Depends, HTTPException, status
from redis import Redis
from redis.exceptions import LockError

LOGGER = structlog.get_logger(__name__)

router = APIRouter(
    prefix="/organizations",
    tags=["organizations"],
    responses=API_ERROR_RESPONSES,
    dependencies=[Depends(require_platform_admin)],
)


def _svc(ch: ChClientDependency) -> OrganizationService:
    return OrganizationService(ch)


def _invalidate_analytics(cache: QueryCacheDependency) -> None:
    # Analytics queries are scoped through dim_account; reassigning accounts changes them.
    if cache is not None:
        cache.invalidate()


# Global account listing (all orgs)
@router.get("/accounts/all")
def list_all_shop_accounts(
    ch: ChClientDependency,
) -> list[ShopAccount]:
    return _svc(ch).list_shop_accounts()


@router.get("")
def list_organizations(
    ch: ChClientDependency,
) -> list[Organization]:
    return _svc(ch).list_organizations()


@router.get("/{org_id}")
def get_organization(
    org_id: str,
    ch: ChClientDependency,
) -> Organization:
    org = _svc(ch).get_organization(org_id)
    if org is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="organization not found")
    return org


@router.post("", status_code=status.HTTP_201_CREATED)
def create_organization(
    body: OrganizationCreate,
    ch: ChClientDependency,
) -> Organization:
    return _svc(ch).create_organization(body)


@router.patch("/{org_id}")
def update_organization(
    org_id: str,
    body: OrganizationUpdate,
    ch: ChClientDependency,
) -> Organization:
    org = _svc(ch).update_organization(org_id, body)
    if org is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="organization not found")
    return org


@router.delete("/{org_id}")
def delete_organization(
    org_id: str,
    ch: ChClientDependency,
    cache: QueryCacheDependency,
) -> dict[str, bool]:
    ok = _svc(ch).delete_organization(org_id)
    if not ok:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="organization not found")
    _invalidate_analytics(cache)
    invalidate_auth_cache()
    return {"deleted": True}


# Organization Members
@router.get("/{org_id}/members")
def list_members(
    org_id: str,
    ch: ChClientDependency,
) -> list[OrganizationMember]:
    return _svc(ch).list_members(org_id)


@router.post("/{org_id}/members", status_code=status.HTTP_201_CREATED)
def add_member(
    org_id: str,
    body: OrganizationMemberCreate,
    ch: ChClientDependency,
) -> OrganizationMember:
    member = _svc(ch).add_member(org_id, body)
    invalidate_auth_cache()
    return member


@router.patch("/{org_id}/members/{user_id}")
def update_member(
    org_id: str,
    user_id: str,
    body: OrganizationMemberUpdate,
    ch: ChClientDependency,
) -> OrganizationMember:
    member = _svc(ch).update_member(org_id, user_id, body)
    if member is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="member not found")
    invalidate_auth_cache()
    return member


@router.delete("/{org_id}/members/{user_id}")
def remove_member(
    org_id: str,
    user_id: str,
    ch: ChClientDependency,
) -> dict[str, bool]:
    ok = _svc(ch).remove_member(org_id, user_id)
    if not ok:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="member not found")
    invalidate_auth_cache()
    return {"deleted": True}


# Shop Accounts (scoped to org)
@router.get("/{org_id}/accounts")
def list_shop_accounts(
    org_id: str,
    ch: ChClientDependency,
) -> list[ShopAccount]:
    return _svc(ch).list_shop_accounts(organization_id=org_id)


@router.post("/{org_id}/accounts", status_code=status.HTTP_201_CREATED)
def create_shop_account(
    org_id: str,
    body: ShopAccountCreate,
    ch: ChClientDependency,
    cache: QueryCacheDependency,
    settings: SettingsDependency,
) -> ShopAccount:
    # Serialize account binding against UI credential configuration. Existing
    # managed records cannot be reassigned to another tenant, even disconnected.
    with Redis.from_url(
        settings.authenticated_redis_url, socket_timeout=5, socket_connect_timeout=5
    ) as redis:
        lock = redis.lock(
            f"bormostats:marketplace-connection:{body.marketplace}",
            timeout=30,
            blocking=False,
        )
        if not lock.acquire(blocking=False):
            raise HTTPException(status_code=409, detail="connection update in progress")
        try:
            managed = ch.query(
                "SELECT organization_id FROM sys_marketplace_connection FINAL"
                " WHERE marketplace = {mp:String} AND account_id = {aid:String}",
                parameters={"mp": body.marketplace, "aid": body.account_id},
            ).result_rows
            if managed and str(managed[0][0]) != org_id:
                raise HTTPException(status_code=409, detail="managed account cannot be reassigned")
            if getattr(settings, "webhook_secret_key", ""):
                conn = load_marketplace_connections(ch, settings).get(body.marketplace)
                if (
                    conn is not None
                    and conn.source == "managed"
                    and body.account_id in conn.account_ids
                    and conn.organization_id != org_id
                ):
                    raise HTTPException(
                        status_code=409, detail="managed account cannot be reassigned"
                    )
            account = _svc(ch).create_shop_account(body, organization_id=org_id)
        finally:
            try:
                lock.release()
            except LockError:
                LOGGER.warning(
                    "marketplace_connection_lock_release_failed",
                    marketplace=body.marketplace,
                    exc_info=True,
                )
    _invalidate_analytics(cache)
    return account


@router.patch("/{org_id}/accounts/{marketplace}/{account_id}")
def update_shop_account(
    org_id: str,
    marketplace: str,
    account_id: str,
    body: ShopAccountUpdate,
    ch: ChClientDependency,
    cache: QueryCacheDependency,
) -> ShopAccount:
    acct = _svc(ch).update_shop_account(account_id, marketplace, body, organization_id=org_id)
    if acct is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="shop account not found")
    _invalidate_analytics(cache)
    return acct
