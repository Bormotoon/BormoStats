from __future__ import annotations

from app.api.errors import API_ERROR_RESPONSES
from app.core.auth import AdminAuth, AuthContext, ManagerAuth, Scope, ensure_scope
from app.core.deps import ChClientDependency, SettingsDependency
from app.models.bidder import (
    AdCampaign,
    AdClustersResponse,
    AdRule,
    AdRuleCreate,
    AdRuleUpdate,
    BidderDecisionItem,
    BidderSimulateResponse,
    ClusterExcludeRequest,
    ClusterExcludeResponse,
)
from app.models.marketplace_actions import MarketplaceAction
from app.services.bidder_service import BidderService
from fastapi import APIRouter, HTTPException, Query, status

router = APIRouter(prefix="/bidder", tags=["bidder"], responses=API_ERROR_RESPONSES)


def _svc(ch: ChClientDependency, auth: AuthContext) -> BidderService:
    return BidderService(ch, auth.organization_id)


def _norm_mp(marketplace: str | None) -> str | None:
    if marketplace is None or marketplace == "all":
        return None
    return marketplace


@router.get("/campaigns")
def list_campaigns(
    ch: ChClientDependency,
    auth: ManagerAuth,
    marketplace: str | None = Query(default=None, pattern=r"^(wb|ozon|ym|all)$"),
    account_id: str | None = Query(default=None, max_length=64),
) -> list[AdCampaign]:
    return _svc(ch, auth).list_campaigns(_norm_mp(marketplace), account_id)


@router.post("/campaigns/sync")
def sync_campaigns(
    body: list[AdCampaign],
    ch: ChClientDependency,
    auth: AdminAuth,
) -> dict[str, object]:
    return {"status": "ok", "synced": _svc(ch, auth).sync_campaigns(body)}


@router.get("/rules")
def list_rules(
    ch: ChClientDependency,
    auth: ManagerAuth,
    marketplace: str | None = Query(default=None, pattern=r"^(wb|ozon|ym|all)$"),
    account_id: str | None = Query(default=None, max_length=64),
) -> list[AdRule]:
    return _svc(ch, auth).list_rules(_norm_mp(marketplace), account_id)


@router.post("/rules", status_code=status.HTTP_201_CREATED)
def create_rule(
    body: AdRuleCreate,
    ch: ChClientDependency,
    settings: SettingsDependency,
    auth: AdminAuth,
) -> AdRule:
    if not settings.marketplace_actions_enabled:
        body = body.model_copy(update={"dry_run": True})
    if body.dry_run is False:
        ensure_scope(auth, Scope.execute_marketplace, "disable dry-run")
    try:
        return _svc(ch, auth).create_rule(body)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc


@router.patch("/rules/{rule_id}")
def update_rule(
    rule_id: str,
    body: AdRuleUpdate,
    ch: ChClientDependency,
    settings: SettingsDependency,
    auth: AdminAuth,
) -> AdRule:
    existing = _svc(ch, auth).get_rule(rule_id)
    if existing is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="rule not found")
    merged_dry_run = body.dry_run if body.dry_run is not None else existing.dry_run
    if not settings.marketplace_actions_enabled and not merged_dry_run:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="marketplace actions are disabled; rule must remain dry-run",
        )
    if body.dry_run is False:
        ensure_scope(auth, Scope.execute_marketplace, "disable dry-run")
    try:
        rule = _svc(ch, auth).update_rule(rule_id, body)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc
    if rule is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="rule not found")
    return rule


@router.delete("/rules/{rule_id}")
def delete_rule(
    rule_id: str,
    ch: ChClientDependency,
    auth: AdminAuth,
) -> dict[str, bool]:
    ok = _svc(ch, auth).delete_rule(rule_id)
    if not ok:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="rule not found")
    return {"deleted": True}


@router.post("/rules/{rule_id}/reset-auto-pause")
def reset_auto_pause(
    rule_id: str,
    ch: ChClientDependency,
    auth: AdminAuth,
) -> AdRule:
    rule = _svc(ch, auth).reset_auto_pause(rule_id)
    if rule is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="rule not found")
    return rule


@router.post("/rules/{rule_id}/simulate")
def simulate_rule(
    rule_id: str,
    ch: ChClientDependency,
    auth: ManagerAuth,
) -> BidderSimulateResponse:
    result = _svc(ch, auth).simulate_rule(rule_id)
    if result is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="rule not found")
    return result


@router.get("/actions")
def list_actions(
    ch: ChClientDependency,
    auth: ManagerAuth,
    limit: int = Query(default=200, ge=1, le=2000),
) -> list[MarketplaceAction]:
    """Audit trail of simulated and executed bid changes (before/after, status)."""
    return _svc(ch, auth).list_actions(limit)


@router.get("/clusters")
def list_clusters(
    ch: ChClientDependency,
    auth: ManagerAuth,
    marketplace: str | None = Query(default=None, pattern=r"^(wb|ozon|ym|all)$"),
    account_id: str | None = Query(default=None, max_length=64),
    campaign_id: str | None = Query(default=None, max_length=128),
    product_id: str | None = Query(default=None, max_length=128),
    maturity_tier: str | None = Query(default=None, pattern=r"^(FULL|PFO|GAP)$"),
    cluster_status: str | None = Query(
        default=None, alias="status", pattern=r"^(active|excluded|paused|pending_exclude)$"
    ),
    limit: int = Query(default=200, ge=1, le=2000),
) -> AdClustersResponse:
    return _svc(ch, auth).list_clusters(
        marketplace=_norm_mp(marketplace),
        account_id=account_id,
        campaign_id=campaign_id,
        product_id=product_id,
        maturity_tier=maturity_tier,
        status=cluster_status,
        limit=limit,
    )


@router.post("/clusters/{cluster_id}/exclude")
def exclude_cluster(
    cluster_id: str,
    body: ClusterExcludeRequest,
    ch: ChClientDependency,
    settings: SettingsDependency,
    auth: AdminAuth,
) -> ClusterExcludeResponse:
    svc = _svc(ch, auth)
    if body.marketplace != "ym" and body.immediate:
        target_rule = (
            svc.get_rule(body.rule_id)
            if body.rule_id
            else svc.find_rule_for_campaign(body.marketplace, body.account_id, body.campaign_id)
        )
        if body.rule_id and target_rule is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="rule not found")
        if target_rule is None or not target_rule.dry_run:
            ensure_scope(auth, Scope.execute_marketplace, "exclude cluster immediately")
            if not settings.marketplace_actions_enabled:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=(
                        "marketplace actions are disabled; cannot execute immediate cluster action"
                    ),
                )
    try:
        return svc.exclude_cluster(cluster_id, body, settings=settings)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc


@router.get("/decisions")
def list_decisions(
    ch: ChClientDependency,
    auth: ManagerAuth,
    marketplace: str | None = Query(default=None, pattern=r"^(wb|ozon|ym|all)$"),
    account_id: str | None = Query(default=None, max_length=64),
    campaign_id: str | None = Query(default=None, max_length=128),
    rule_id: str | None = Query(default=None, max_length=64),
    action_type: str | None = Query(
        default=None, pattern=r"^(set_bid|pause|resume|standby|exclude_phrase|noop)$"
    ),
    limit: int = Query(default=200, ge=1, le=2000),
) -> list[BidderDecisionItem]:
    return _svc(ch, auth).list_decisions(
        marketplace=_norm_mp(marketplace),
        account_id=account_id,
        campaign_id=campaign_id,
        rule_id=rule_id,
        action_type=action_type,
        limit=limit,
    )
