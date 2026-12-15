from __future__ import annotations

from typing import Annotated, Any

from app.api.errors import API_ERROR_RESPONSES
from app.core.auth import AdminAuth, AuthContext, ManagerAuth, MarketplaceExecuteAuth, ViewerAuth
from app.core.deps import ChClientDependency, SettingsDependency
from app.models.integrations import (
    MAX_STOCK_UPDATE_ITEMS,
    StockUpdateItem,
    StockUpdateResult,
    WebhookLog,
    WebhookSubscription,
    WebhookSubscriptionCreate,
    WebhookSubscriptionUpdate,
    WebhookSubscriptionWithSecret,
    WebhookTestResult,
)
from app.services.integrations_service import IntegrationsService
from app.services.marketplace_credentials import scoped_settings
from fastapi import APIRouter, Body, HTTPException, Query, status

from common.webhooks import EVENT_TYPES, WILDCARD_EVENT

router = APIRouter(prefix="/integrations", tags=["integrations"], responses=API_ERROR_RESPONSES)


def _svc(
    ch: ChClientDependency, settings: SettingsDependency, auth: AuthContext
) -> IntegrationsService:
    return IntegrationsService(ch, settings, auth.organization_id)


def _not_found() -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="subscription not found")


@router.post("/stock/update")
def stock_update(
    body: Annotated[list[StockUpdateItem], Body(min_length=1, max_length=MAX_STOCK_UPDATE_ITEMS)],
    ch: ChClientDependency,
    settings: SettingsDependency,
    auth: MarketplaceExecuteAuth,
    marketplace: str | None = Query(default=None, pattern=r"^(wb|ozon|ym)$"),
    account_id: str | None = Query(default=None, max_length=64),
) -> list[StockUpdateResult]:
    if not settings.marketplace_actions_enabled:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="marketplace actions are disabled",
        )
    return _svc(ch, settings, auth).push_stock(body, marketplace, account_id=account_id)


@router.get("/stock/config")
def stock_config(
    ch: ChClientDependency, settings: SettingsDependency, auth: ManagerAuth
) -> dict[str, Any]:
    resolved_settings, snapshots = scoped_settings(ch, settings, auth.organization_id)
    ym_conn = snapshots.get("ym")
    ym_accounts: list[dict[str, Any]] = []
    if (
        ym_conn is not None
        and ym_conn.available
        and ym_conn.account_ids
        and ym_conn.permits(ym_conn.account_ids[0], auth.organization_id)
    ):
        placement_by_aid: dict[str, str] = {}
        try:
            for aid, ctype in ch.query(
                "SELECT account_id, campaign_type FROM raw_ym_campaigns FINAL"
                " WHERE account_id IN {aids:Array(String)}",
                parameters={"aids": list(ym_conn.account_ids)},
            ).result_rows:
                if aid and ctype:
                    placement_by_aid[str(aid)] = str(ctype).upper()
        except Exception:
            pass
        for cid in ym_conn.campaign_ids:
            aid = ym_conn.account_id_for(cid)
            ptype = placement_by_aid.get(aid, "")
            ym_accounts.append(
                {
                    "account_id": aid,
                    "campaign_id": cid,
                    "placement_type": ptype,
                    "stock_push_supported": ptype != "FBY",
                }
            )
    wb_warehouses: list[dict[str, Any]] = []
    try:
        for aid, wid, name, dtype, model, is_del in ch.query(
            "SELECT w.account_id, w.warehouse_id, w.name, w.delivery_type, "
            "w.fulfillment_model, w.is_deleting "
            "FROM raw_wb_warehouses AS w FINAL "
            "INNER JOIN ("
            "  SELECT account_id FROM dim_account FINAL "
            "  WHERE marketplace = 'wb' AND organization_id = {oid:String}"
            ") AS a ON a.account_id = w.account_id "
            "ORDER BY w.account_id, w.warehouse_id",
            parameters={"oid": auth.organization_id},
        ).result_rows:
            wb_warehouses.append(
                {
                    "account_id": str(aid),
                    "warehouse_id": int(wid),
                    "name": str(name or ""),
                    "delivery_type": int(dtype or 0),
                    "fulfillment_model": str(model or "FBS"),
                    "stock_push_supported": not bool(is_del),
                }
            )
    except Exception:
        pass

    ozon_warehouses: list[dict[str, Any]] = []
    try:
        for aid, wid, name, is_rfbs, model, wh_status in ch.query(
            "SELECT w.account_id, w.warehouse_id, w.name, w.is_rfbs, "
            "w.fulfillment_model, w.status "
            "FROM raw_ozon_warehouses AS w FINAL "
            "INNER JOIN ("
            "  SELECT account_id FROM dim_account FINAL "
            "  WHERE marketplace = 'ozon' AND organization_id = {oid:String}"
            ") AS a ON a.account_id = w.account_id "
            "ORDER BY w.account_id, w.warehouse_id",
            parameters={"oid": auth.organization_id},
        ).result_rows:
            st = str(wh_status or "").lower()
            ozon_warehouses.append(
                {
                    "account_id": str(aid),
                    "warehouse_id": int(wid),
                    "name": str(name or ""),
                    "is_rfbs": bool(is_rfbs),
                    "fulfillment_model": str(model or ("RFBS" if is_rfbs else "FBS")),
                    "status": st,
                    "stock_push_supported": st not in ("disabled", "archived"),
                }
            )
    except Exception:
        pass

    return {
        "ym_stock_mode": resolved_settings.ym_stock_mode,
        "ym_campaign_id": resolved_settings.ym_campaign_id,
        "ym_account_id": (
            resolved_settings.ym_account_id
            or (ym_conn.account_id if ym_conn and ym_conn.available else "")
            or "default"
        ),
        "ym_accounts": ym_accounts,
        "wb_warehouses": wb_warehouses,
        "ozon_warehouses": ozon_warehouses,
    }


@router.get("/events")
def list_event_types(auth: ViewerAuth) -> list[str]:
    return [WILDCARD_EVENT, *sorted(EVENT_TYPES)]


@router.get("/subscriptions")
def list_subscriptions(
    ch: ChClientDependency, settings: SettingsDependency, auth: ViewerAuth
) -> list[WebhookSubscription]:
    return _svc(ch, settings, auth).list_subscriptions()


@router.post("/subscriptions", status_code=status.HTTP_201_CREATED)
def create_subscription(
    body: WebhookSubscriptionCreate,
    ch: ChClientDependency,
    settings: SettingsDependency,
    auth: AdminAuth,
) -> WebhookSubscriptionWithSecret:
    """Create a subscription. The signing secret is returned only in this response."""
    return _svc(ch, settings, auth).create_subscription(body)


@router.patch("/subscriptions/{subscription_id}")
def update_subscription(
    subscription_id: str,
    body: WebhookSubscriptionUpdate,
    ch: ChClientDependency,
    settings: SettingsDependency,
    auth: AdminAuth,
) -> WebhookSubscription:
    sub = _svc(ch, settings, auth).update_subscription(subscription_id, body)
    if sub is None:
        raise _not_found()
    return sub


@router.post("/subscriptions/{subscription_id}/rotate-secret")
def rotate_secret(
    subscription_id: str,
    ch: ChClientDependency,
    settings: SettingsDependency,
    auth: AdminAuth,
) -> WebhookSubscriptionWithSecret:
    sub = _svc(ch, settings, auth).rotate_secret(subscription_id)
    if sub is None:
        raise _not_found()
    return sub


@router.post("/subscriptions/{subscription_id}/test", status_code=status.HTTP_202_ACCEPTED)
def test_subscription(
    subscription_id: str,
    ch: ChClientDependency,
    settings: SettingsDependency,
    auth: AdminAuth,
) -> WebhookTestResult:
    event_id = _svc(ch, settings, auth).send_test(subscription_id)
    if event_id is None:
        raise _not_found()
    return WebhookTestResult(event_id=event_id, queued=True)


@router.delete("/subscriptions/{subscription_id}")
def delete_subscription(
    subscription_id: str,
    ch: ChClientDependency,
    settings: SettingsDependency,
    auth: AdminAuth,
) -> dict[str, bool]:
    if not _svc(ch, settings, auth).delete_subscription(subscription_id):
        raise _not_found()
    return {"ok": True}


@router.get("/logs")
def list_logs(
    ch: ChClientDependency,
    settings: SettingsDependency,
    auth: AdminAuth,
    limit: int = Query(default=200, ge=1, le=1000),
) -> list[WebhookLog]:
    return _svc(ch, settings, auth).list_logs(limit)
