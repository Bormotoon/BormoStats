"""REST API for BormoBridge v1 (BormoStats <-> BormoSklad)."""

from __future__ import annotations

import hashlib
import json
import time
from typing import Annotated, Any

import clickhouse_connect
from app.core.auth import (
    ROLE_SCOPES,
    AdminAuth,
    ApiKeyHeader,
    AuthContext,
    AuthMethod,
    ManagerAuth,
    OrganizationHeader,
    Scope,
    ViewerAuth,
    resolve_auth_context,
)
from app.core.config import Settings
from app.core.deps import QueryCacheDependency, get_app_settings, get_ch_client
from app.models.bridge import (
    BridgeCogsPushBatch,
    BridgeConnectRequest,
    BridgeDiscoverResponse,
    BridgeErpDraftCreateRequest,
    BridgeOpexPushBatch,
    BridgePairingCodeResponse,
    BridgeRealizationPushRequest,
    BridgeStatusRead,
    BridgeSyncOptions,
    BridgeSyncSummary,
)
from app.models.organization import OrgMemberRole
from app.services.bridge_service import BridgeService
from fastapi import APIRouter, Depends, Header, HTTPException, Request, status

from common.bridge import BridgeProtocolError, generate_pairing_code, verify_bridge_signature

router = APIRouter(prefix="/bridge", tags=["bridge"])
integrations_router = APIRouter(prefix="/integrations/bridge", tags=["bridge"])

_HMAC_REPLAY_TTL_SECONDS = 310
_HMAC_REPLAY_MAX_ENTRIES = 10_000
_hmac_replay_seen: dict[str, int] = {}


def _check_and_record_hmac_replay(org_id: str, ts: int, signature: str) -> None:
    now = int(time.time())
    if len(_hmac_replay_seen) >= _HMAC_REPLAY_MAX_ENTRIES:
        expired = [k for k, exp in _hmac_replay_seen.items() if exp <= now]
        for k in expired:
            _hmac_replay_seen.pop(k, None)
    key = hashlib.sha256(f"{org_id}:{ts}:{signature}".encode()).hexdigest()
    exp = _hmac_replay_seen.get(key)
    if exp is not None and exp > now:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="BormoBridge HMAC replay detected",
        )
    _hmac_replay_seen[key] = now + _HMAC_REPLAY_TTL_SECONDS


def _extract_bearer(authorization: str | None) -> str:
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return ""


async def _resolve_bridge_inbound_auth(
    request: Request,
    ch: Annotated[clickhouse_connect.driver.Client, Depends(get_ch_client)],
    settings: Annotated[Settings, Depends(get_app_settings)],
    x_api_key: ApiKeyHeader = "",
    x_organization_id: OrganizationHeader = "",
    authorization: Annotated[str | None, Header(alias="Authorization")] = None,
    x_bridge_signature: Annotated[str | None, Header(alias="X-BormoBridge-Signature")] = None,
    x_bridge_timestamp: Annotated[str | None, Header(alias="X-BormoBridge-Timestamp")] = None,
    *,
    required_role: OrgMemberRole,
    required_scope: Scope,
) -> AuthContext:
    if x_bridge_signature is not None and x_bridge_timestamp is not None:
        body = await request.body()
        org_id = x_organization_id.strip()
        if not org_id and body:
            try:
                parsed = json.loads(body)
                if isinstance(parsed, dict) and parsed.get("organization_id"):
                    org_id = str(parsed["organization_id"]).strip()
            except ValueError:
                pass
        org_id = org_id or "default"
        try:
            ts = int(x_bridge_timestamp.strip())
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid X-BormoBridge-Timestamp",
            ) from exc

        bridge_svc = BridgeService(ch, settings, org_id)
        conn = bridge_svc.get_connection()
        if not conn or conn.get("status") != "active":
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="BormoBridge connection is not active",
            )
        secrets_dict = bridge_svc.get_secrets(conn)
        hmac_secret = secrets_dict.get("hmac_secret", "")
        if not verify_bridge_signature(hmac_secret, ts, body, x_bridge_signature):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid BormoBridge HMAC signature",
            )
        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            _check_and_record_hmac_replay(org_id, ts, x_bridge_signature)
        ctx = AuthContext(
            principal_id="bormosklad-bridge-hmac",
            organization_id=org_id,
            role=OrgMemberRole.admin,
            auth_method=AuthMethod.user_key,
            scopes=ROLE_SCOPES[OrgMemberRole.admin],
            name="BormoSklad Bridge (HMAC)",
        )
        request.state.auth = ctx
        return ctx

    key = x_api_key or _extract_bearer(authorization)
    ctx = resolve_auth_context(
        request,
        ch,
        settings,
        key,
        x_organization_id,
        allow_anonymous=False,
    )
    request.state.auth = ctx
    if not ctx.allows(required_role) or not ctx.has_scope(required_scope):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="insufficient permissions",
        )
    return ctx


async def require_bridge_catalog_inbound(
    request: Request,
    ch: Annotated[clickhouse_connect.driver.Client, Depends(get_ch_client)],
    settings: Annotated[Settings, Depends(get_app_settings)],
    x_api_key: ApiKeyHeader = "",
    x_organization_id: OrganizationHeader = "",
    authorization: Annotated[str | None, Header(alias="Authorization")] = None,
    x_bridge_signature: Annotated[str | None, Header(alias="X-BormoBridge-Signature")] = None,
    x_bridge_timestamp: Annotated[str | None, Header(alias="X-BormoBridge-Timestamp")] = None,
) -> AuthContext:
    return await _resolve_bridge_inbound_auth(
        request,
        ch,
        settings,
        x_api_key,
        x_organization_id,
        authorization,
        x_bridge_signature,
        x_bridge_timestamp,
        required_role=OrgMemberRole.manager,
        required_scope=Scope.write_catalog,
    )


async def require_bridge_admin_inbound(
    request: Request,
    ch: Annotated[clickhouse_connect.driver.Client, Depends(get_ch_client)],
    settings: Annotated[Settings, Depends(get_app_settings)],
    x_api_key: ApiKeyHeader = "",
    x_organization_id: OrganizationHeader = "",
    authorization: Annotated[str | None, Header(alias="Authorization")] = None,
    x_bridge_signature: Annotated[str | None, Header(alias="X-BormoBridge-Signature")] = None,
    x_bridge_timestamp: Annotated[str | None, Header(alias="X-BormoBridge-Timestamp")] = None,
) -> AuthContext:
    return await _resolve_bridge_inbound_auth(
        request,
        ch,
        settings,
        x_api_key,
        x_organization_id,
        authorization,
        x_bridge_signature,
        x_bridge_timestamp,
        required_role=OrgMemberRole.admin,
        required_scope=Scope.write_settings,
    )


BridgeInboundCatalogAuth = Annotated[AuthContext, Depends(require_bridge_catalog_inbound)]
BridgeInboundAdminAuth = Annotated[AuthContext, Depends(require_bridge_admin_inbound)]


def _register_routes(target: APIRouter) -> None:
    @target.get("/discover", response_model=BridgeDiscoverResponse)
    def discover_bridge(
        auth: ViewerAuth,
        settings: Annotated[Settings, Depends(get_app_settings)],
    ) -> BridgeDiscoverResponse:
        _ = auth
        return BridgeDiscoverResponse(
            auto_link_ready=bool(settings.bormosklad_peer_url.strip()),
        )

    @target.get("/status", response_model=BridgeStatusRead)
    def get_bridge_status(
        auth: ViewerAuth,
        ch: Annotated[clickhouse_connect.driver.Client, Depends(get_ch_client)],
        settings: Annotated[Settings, Depends(get_app_settings)],
    ) -> BridgeStatusRead:
        return BridgeService(ch, settings, auth.organization_id).get_status()

    @target.post("/pairing-code", response_model=BridgePairingCodeResponse)
    def create_pairing_code(
        request: Request,
        auth: AdminAuth,
        settings: Annotated[Settings, Depends(get_app_settings)],
    ) -> BridgePairingCodeResponse:
        base_url = settings.bridge_self_url.strip().rstrip("/") or str(request.base_url).rstrip("/")
        secret = settings.bridge_shared_secret or settings.webhook_secret_key
        try:
            code, expires_at = generate_pairing_code(
                auth.organization_id,
                base_url,
                secret,
            )
        except BridgeProtocolError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return BridgePairingCodeResponse(pairing_code=code, expires_at=expires_at)

    @target.post("/connect", response_model=BridgeStatusRead)
    def connect_bridge(
        payload: BridgeConnectRequest,
        auth: AdminAuth,
        ch: Annotated[clickhouse_connect.driver.Client, Depends(get_ch_client)],
        settings: Annotated[Settings, Depends(get_app_settings)],
    ) -> BridgeStatusRead:
        try:
            return BridgeService(ch, settings, auth.organization_id).connect(payload)
        except BridgeProtocolError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @target.put("/options", response_model=BridgeStatusRead)
    def update_bridge_options(
        options: BridgeSyncOptions,
        auth: BridgeInboundAdminAuth,
        ch: Annotated[clickhouse_connect.driver.Client, Depends(get_ch_client)],
        settings: Annotated[Settings, Depends(get_app_settings)],
        x_bridge_origin: Annotated[str | None, Header(alias="X-BormoBridge-Origin")] = None,
    ) -> BridgeStatusRead:
        notify_peer = (
            x_bridge_origin != "bormosklad" and auth.principal_id != "bormosklad-bridge-hmac"
        )
        try:
            return BridgeService(ch, settings, auth.organization_id).update_options(
                options, notify_peer=notify_peer
            )
        except BridgeProtocolError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @target.post("/sync-now", response_model=BridgeSyncSummary)
    def sync_bridge_now(
        auth: ManagerAuth,
        ch: Annotated[clickhouse_connect.driver.Client, Depends(get_ch_client)],
        settings: Annotated[Settings, Depends(get_app_settings)],
        cache: QueryCacheDependency,
    ) -> BridgeSyncSummary:
        try:
            return BridgeService(ch, settings, auth.organization_id).sync_now(cache=cache)
        except BridgeProtocolError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @target.post("/disconnect", response_model=BridgeStatusRead)
    def disconnect_bridge(
        auth: BridgeInboundAdminAuth,
        ch: Annotated[clickhouse_connect.driver.Client, Depends(get_ch_client)],
        settings: Annotated[Settings, Depends(get_app_settings)],
        cache: QueryCacheDependency,
        x_bridge_origin: Annotated[str | None, Header(alias="X-BormoBridge-Origin")] = None,
    ) -> BridgeStatusRead:
        notify_peer = (
            x_bridge_origin != "bormosklad" and auth.principal_id != "bormosklad-bridge-hmac"
        )
        return BridgeService(ch, settings, auth.organization_id).disconnect(
            notify_peer=notify_peer,
            cache=cache,
        )

    @target.post("/cogs")
    def ingest_bridge_cogs(
        payload: BridgeCogsPushBatch,
        auth: BridgeInboundCatalogAuth,
        ch: Annotated[clickhouse_connect.driver.Client, Depends(get_ch_client)],
        settings: Annotated[Settings, Depends(get_app_settings)],
        cache: QueryCacheDependency,
    ) -> dict[str, Any]:
        service = BridgeService(ch, settings, auth.organization_id)
        count = service.ingest_cogs_batch(payload.items, cache=cache)
        return {"status": "ok", "ingested": count}

    @target.post("/opex")
    def ingest_bridge_opex(
        payload: BridgeOpexPushBatch,
        auth: BridgeInboundCatalogAuth,
        ch: Annotated[clickhouse_connect.driver.Client, Depends(get_ch_client)],
        settings: Annotated[Settings, Depends(get_app_settings)],
        cache: QueryCacheDependency,
    ) -> dict[str, Any]:
        service = BridgeService(ch, settings, auth.organization_id)
        count = service.ingest_opex_batch(payload.items, cache=cache)
        return {"status": "ok", "ingested": count}

    @target.post("/realization-push")
    def push_bridge_realization(
        payload: BridgeRealizationPushRequest,
        auth: ManagerAuth,
        ch: Annotated[clickhouse_connect.driver.Client, Depends(get_ch_client)],
        settings: Annotated[Settings, Depends(get_app_settings)],
    ) -> dict[str, Any]:
        try:
            return BridgeService(ch, settings, auth.organization_id).push_realization_to_sklad(
                payload
            )
        except BridgeProtocolError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @target.post("/erp-drafts")
    def create_bridge_erp_draft(
        payload: BridgeErpDraftCreateRequest,
        auth: ManagerAuth,
        ch: Annotated[clickhouse_connect.driver.Client, Depends(get_ch_client)],
        settings: Annotated[Settings, Depends(get_app_settings)],
    ) -> dict[str, Any]:
        try:
            return BridgeService(ch, settings, auth.organization_id).create_erp_draft_in_sklad(
                payload
            )
        except BridgeProtocolError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @target.get("/catalog-cards")
    def get_bridge_catalog_cards(
        auth: BridgeInboundCatalogAuth,
        ch: Annotated[clickhouse_connect.driver.Client, Depends(get_ch_client)],
        settings: Annotated[Settings, Depends(get_app_settings)],
        limit: int = 5000,
    ) -> dict[str, Any]:
        cards = BridgeService(ch, settings, auth.organization_id).list_catalog_cards(limit=limit)
        return {"items": cards, "count": len(cards)}

    @target.get("/unmatched-skus")
    def get_bridge_unmatched_skus(
        auth: ViewerAuth,
        ch: Annotated[clickhouse_connect.driver.Client, Depends(get_ch_client)],
        settings: Annotated[Settings, Depends(get_app_settings)],
        limit: int = 200,
    ) -> dict[str, Any]:
        items = BridgeService(ch, settings, auth.organization_id).list_unmatched_skus(limit=limit)
        return {"items": items, "count": len(items)}

    @target.post("/ping")
    def ping_bridge_peer(
        auth: ViewerAuth,
        ch: Annotated[clickhouse_connect.driver.Client, Depends(get_ch_client)],
        settings: Annotated[Settings, Depends(get_app_settings)],
    ) -> dict[str, Any]:
        return BridgeService(ch, settings, auth.organization_id).ping_peer()


_register_routes(router)
_register_routes(integrations_router)
