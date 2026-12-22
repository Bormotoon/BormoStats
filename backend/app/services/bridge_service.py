"""BormoBridge v1 service: 1-Click Link/Unlink, COGS/OPEX ingest, FBO/Realization/ERP sync."""

from __future__ import annotations

import json
import os
import secrets
import time
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import httpx
import structlog
from app.core.auth import invalidate_auth_cache
from app.core.config import Settings
from app.db.ch import insert_values_sql, query_dicts, utc_now
from app.models.bridge import (
    BridgeCogsPushItem,
    BridgeConnectRequest,
    BridgeErpDraftCreateRequest,
    BridgeOpexPushItem,
    BridgeRealizationPushRequest,
    BridgeStatusRead,
    BridgeSyncOptions,
    BridgeSyncSummary,
)
from app.models.organization import OrgMemberRole
from app.models.user import UserCreate, UserRole
from app.services.query_cache import QueryCache
from app.services.user_service import UserService
from clickhouse_connect.driver import Client

from common.bridge import (
    BridgeProtocolError,
    compute_bridge_signature,
    decode_bridge_secrets,
    decode_pairing_code,
    encode_bridge_secrets,
    resolve_bridge_peer_url,
    validate_bridge_peer_url,
)
from common.url_safety import pinned_request

LOGGER = structlog.get_logger(__name__)

_PEER_PRODUCT = "bormosklad"
_MINOR_SCALE = Decimal("10000")

_CONN_COLUMNS: tuple[tuple[str, str], ...] = (
    ("organization_id", "String"),
    ("peer_product", "String"),
    ("peer_base_url", "String"),
    ("peer_tenant_id", "String"),
    ("status", "String"),
    ("service_user_id", "String"),
    ("encrypted_payload", "String"),
    ("sync_options_json", "String"),
    ("linked_skus_count", "UInt32"),
    ("fbo_mirror_warehouses_count", "UInt32"),
    ("last_synced_at", "Nullable(DateTime)"),
    ("last_error", "String"),
    ("revision", "UInt64"),
    ("updated_at", "DateTime"),
)
_CONN_COLS = ", ".join(name for name, _ in _CONN_COLUMNS)
_CONN_INSERT = insert_values_sql("sys_bridge_connection", _CONN_COLUMNS)


def _to_minor_money(rub: float) -> int:
    return int((Decimal(str(rub)) * _MINOR_SCALE).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _parse_sync_options(raw: str | None) -> BridgeSyncOptions:
    if not raw:
        return BridgeSyncOptions()
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            return BridgeSyncOptions(**data)
    except Exception:
        LOGGER.warning("bridge_invalid_sync_options_json", raw=raw)
    return BridgeSyncOptions()


class BridgeService:
    def __init__(self, ch: Client, settings: Settings, organization_id: str) -> None:
        self._ch = ch
        self._settings = settings
        self._org = organization_id

    # -- Connection state -------------------------------------------------------

    def get_connection(self) -> dict[str, Any] | None:
        rows = query_dicts(
            self._ch,
            f"SELECT {_CONN_COLS} FROM sys_bridge_connection FINAL"
            " WHERE organization_id = {oid:String} AND peer_product = 'bormosklad' LIMIT 1",
            {"oid": self._org},
        )
        return rows[0] if rows else None

    def get_secrets(self, conn: dict[str, Any] | None = None) -> dict[str, str]:
        row = conn if conn is not None else self.get_connection()
        if not row:
            return {}
        encrypted = str(row.get("encrypted_payload") or "")
        if not encrypted:
            return {}
        return decode_bridge_secrets(encrypted, self._settings.webhook_secret_key)

    def get_status(self) -> BridgeStatusRead:
        conn = self.get_connection()
        auto_url = self._settings.bormosklad_peer_url.strip() or None
        cogs_rows = self._ch.query(
            "SELECT count() FROM dim_offer_cost FINAL"
            " WHERE organization_id = {oid:String} AND source = 'bormosklad_fifo'",
            parameters={"oid": self._org},
        ).result_rows
        opex_rows = self._ch.query(
            "SELECT count() FROM dim_additional_expense FINAL"
            " WHERE organization_id = {oid:String} AND source = 'bormosklad_opex'",
            parameters={"oid": self._org},
        ).result_rows
        synced_cogs_count = int(cogs_rows[0][0]) if cogs_rows else 0
        synced_opex_count = int(opex_rows[0][0]) if opex_rows else 0

        if not conn:
            return BridgeStatusRead(
                connected=False,
                status="disconnected",
                auto_discovered_peer_url=auto_url,
                synced_cogs_count=synced_cogs_count,
                synced_opex_count=synced_opex_count,
            )

        status_val = str(conn.get("status") or "disconnected")
        if status_val not in {"active", "paused", "disconnected"}:
            status_val = "disconnected"
        return BridgeStatusRead(
            connected=status_val == "active",
            status=status_val,  # type: ignore[arg-type]
            peer_base_url=str(conn.get("peer_base_url") or "") or None,
            peer_tenant_id=str(conn.get("peer_tenant_id") or "") or None,
            auto_discovered_peer_url=auto_url,
            sync_options=_parse_sync_options(conn.get("sync_options_json")),
            linked_skus_count=int(conn.get("linked_skus_count") or 0),
            fbo_mirror_warehouses_count=int(conn.get("fbo_mirror_warehouses_count") or 0),
            synced_cogs_count=synced_cogs_count,
            synced_opex_count=synced_opex_count,
            last_synced_at=conn.get("last_synced_at"),
            last_error=str(conn.get("last_error") or "") or None,
        )

    def _prepare_peer_request(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> tuple[str, dict[str, str], dict[str, Any]]:
        """Validate peer URL, resolve DNS and pin the connection IP to prevent DNS rebinding."""
        target = resolve_bridge_peer_url(
            url,
            allow_private=self._settings.bridge_allow_private_targets,
            resolve=(transport is None),
        )
        req_headers = dict(headers) if headers else {}
        extensions: dict[str, Any] = {}
        final_url = target.url
        if target.addresses:
            final_url, req_headers["Host"], extensions = pinned_request(
                target.url, target.addresses[0]
            )
        return final_url, req_headers, extensions

    def _peer_request(
        self,
        method: str,
        url: str,
        *,
        timeout: float,
        transport: httpx.BaseTransport | None = None,
        headers: dict[str, str] | None = None,
        json: Any = None,
        content: bytes | None = None,
        params: dict[str, Any] | None = None,
    ) -> httpx.Response:
        final_url, req_headers, extensions = self._prepare_peer_request(
            url, headers=headers, transport=transport
        )
        with httpx.Client(timeout=timeout, follow_redirects=False, transport=transport) as client:
            return client.request(
                method,
                final_url,
                headers=req_headers,
                json=json,
                content=content,
                params=params,
                extensions=extensions,
            )

    def _write_connection(
        self,
        *,
        peer_base_url: str,
        peer_tenant_id: str,
        status: str,
        service_user_id: str,
        encrypted_payload: str,
        sync_options: BridgeSyncOptions,
        linked_skus_count: int,
        fbo_mirror_warehouses_count: int,
        last_synced_at: datetime | None,
        last_error: str,
        revision: int,
    ) -> None:
        self._ch.command(
            _CONN_INSERT,
            parameters={
                "organization_id": self._org,
                "peer_product": _PEER_PRODUCT,
                "peer_base_url": peer_base_url,
                "peer_tenant_id": peer_tenant_id,
                "status": status,
                "service_user_id": service_user_id,
                "encrypted_payload": encrypted_payload,
                "sync_options_json": sync_options.model_dump_json(),
                "linked_skus_count": linked_skus_count,
                "fbo_mirror_warehouses_count": fbo_mirror_warehouses_count,
                "last_synced_at": last_synced_at,
                "last_error": last_error,
                "revision": revision,
                "updated_at": utc_now(),
            },
        )

    def connect(
        self,
        payload: BridgeConnectRequest,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> BridgeStatusRead:
        existing = self.get_connection()
        current_rev = int(existing.get("revision") or 0) if existing else 0

        pairing_data: dict[str, Any] = {}
        if payload.pairing_code:
            shared_secret = self._settings.bridge_shared_secret.strip()
            if shared_secret:
                pairing_data = decode_pairing_code(
                    payload.pairing_code,
                    secret=shared_secret,
                    verify_signature=True,
                )
            else:
                # Without a shared secret, only accept BormoSklad-issued codes (`tid`)
                # which BormoSklad cryptographically verifies during the handshake POST.
                pairing_data = decode_pairing_code(
                    payload.pairing_code,
                    secret=None,
                    verify_signature=False,
                )
                if "tid" not in pairing_data:
                    raise BridgeProtocolError(
                        "BORMO_BRIDGE_SHARED_SECRET is required for non-BormoSklad pairing codes"
                    )

        raw_url = (
            payload.peer_base_url
            or str(pairing_data.get("url") or "")
            or self._settings.bormosklad_peer_url
        )
        peer_base_url = validate_bridge_peer_url(
            raw_url,
            allow_private=self._settings.bridge_allow_private_targets,
            resolve=(transport is None),
        )

        # Provision or rotate service user for inbound BormoSklad calls
        user_service = UserService(self._ch)
        service_email = f"bormosklad-bridge@{self._org}.local"
        existing_user_id = str(existing.get("service_user_id") or "") if existing else ""
        if not existing_user_id:
            for u in user_service.list_users(self._org):
                if u.email == service_email:
                    existing_user_id = u.user_id
                    break

        issued = (
            user_service.rotate_api_key(existing_user_id, self._org) if existing_user_id else None
        )
        if issued is None:
            issued = user_service.create_user(
                UserCreate(
                    name="BormoSklad Bridge",
                    email=service_email,
                    role=UserRole.admin,
                    org_role=OrgMemberRole.admin,
                ),
                self._org,
            )
        invalidate_auth_cache()

        hmac_secret = payload.hmac_secret or secrets.token_hex(32)
        sklad_token = payload.peer_bridge_token or ""
        local_token_jti = ""
        peer_tenant_id = payload.peer_tenant_id or str(
            pairing_data.get("tid") or pairing_data.get("org_id") or ""
        )
        linked_skus_count = int(existing.get("linked_skus_count") or 0) if existing else 0
        fbo_warehouses_count = (
            int(existing.get("fbo_mirror_warehouses_count") or 0) if existing else 0
        )

        if not sklad_token:
            headers: dict[str, str] = {"Content-Type": "application/json"}
            if self._settings.bridge_shared_secret:
                headers["X-BormoBridge-Shared-Secret"] = self._settings.bridge_shared_secret
                if peer_tenant_id:
                    headers["X-Tenant-Id"] = peer_tenant_id
            own_base_url = (
                self._settings.bridge_self_url.strip()
                or os.getenv("PUBLIC_BASE_URL", "").strip()
                or "http://localhost:8000"
            )
            handshake_body = {
                "peer_base_url": own_base_url,
                "peer_organization_id": self._org,
                "peer_api_key": issued.api_key,
                "hmac_secret": hmac_secret,
                "pairing_code": payload.pairing_code,
                "sync_options": payload.sync_options.model_dump(),
            }
            try:
                resp = self._peer_request(
                    "POST",
                    f"{peer_base_url}/api/v2/integrations/bridge/connect",
                    timeout=15.0,
                    transport=transport,
                    json=handshake_body,
                    headers=headers,
                )
                resp.raise_for_status()
                data = resp.json()
                sklad_token = str(data.get("bridge_token") or data.get("peer_bridge_token") or "")
                if data.get("hmac_secret"):
                    hmac_secret = str(data["hmac_secret"])
                if data.get("local_token_jti"):
                    local_token_jti = str(data["local_token_jti"])
                peer_tenant_id = str(
                    data.get("tenant_id") or data.get("peer_tenant_id") or peer_tenant_id
                )
                linked_skus_count = int(data.get("linked_skus_count") or linked_skus_count)
                fbo_warehouses_count = int(
                    data.get("fbo_mirror_warehouses_count") or fbo_warehouses_count
                )
            except httpx.HTTPError as exc:
                raise BridgeProtocolError(f"BormoSklad handshake failed: {exc}") from exc

        secret_payload: dict[str, str] = {
            "sklad_bridge_token": sklad_token,
            "hmac_secret": hmac_secret,
            "service_api_key": issued.api_key,
            "peer_tenant_id": peer_tenant_id,
        }
        if local_token_jti:
            secret_payload["local_token_jti"] = local_token_jti
        encrypted_payload = encode_bridge_secrets(
            secret_payload,
            self._settings.webhook_secret_key,
        )
        self._write_connection(
            peer_base_url=peer_base_url,
            peer_tenant_id=peer_tenant_id,
            status="active",
            service_user_id=issued.user_id,
            encrypted_payload=encrypted_payload,
            sync_options=payload.sync_options,
            linked_skus_count=linked_skus_count,
            fbo_mirror_warehouses_count=fbo_warehouses_count,
            last_synced_at=existing.get("last_synced_at") if existing else None,
            last_error="",
            revision=current_rev + 1,
        )
        return self.get_status()

    def update_options(
        self,
        options: BridgeSyncOptions,
        *,
        notify_peer: bool = True,
        transport: httpx.BaseTransport | None = None,
    ) -> BridgeStatusRead:
        existing = self.get_connection()
        if not existing:
            raise BridgeProtocolError("BormoBridge is not connected")
        self._write_connection(
            peer_base_url=str(existing.get("peer_base_url") or ""),
            peer_tenant_id=str(existing.get("peer_tenant_id") or ""),
            status=str(existing.get("status") or "active"),
            service_user_id=str(existing.get("service_user_id") or ""),
            encrypted_payload=str(existing.get("encrypted_payload") or ""),
            sync_options=options,
            linked_skus_count=int(existing.get("linked_skus_count") or 0),
            fbo_mirror_warehouses_count=int(existing.get("fbo_mirror_warehouses_count") or 0),
            last_synced_at=existing.get("last_synced_at"),
            last_error=str(existing.get("last_error") or ""),
            revision=int(existing.get("revision") or 0) + 1,
        )
        if notify_peer and str(existing.get("status") or "") == "active":
            peer_url = str(existing.get("peer_base_url") or "")
            if peer_url:
                try:
                    secrets_dict = self.get_secrets(existing)
                    body_bytes = options.model_dump_json().encode("utf-8")
                    headers = self._peer_headers(secrets_dict, body_bytes)
                    headers["X-BormoBridge-Origin"] = "bormostats"
                    self._peer_request(
                        "PUT",
                        f"{peer_url}/api/v2/integrations/bridge/options",
                        timeout=10.0,
                        transport=transport,
                        content=body_bytes,
                        headers=headers,
                    )
                except Exception as exc:
                    LOGGER.warning("bridge_peer_options_sync_failed", error=str(exc))
        return self.get_status()

    def disconnect(
        self,
        *,
        notify_peer: bool = True,
        cache: QueryCache | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> BridgeStatusRead:
        existing = self.get_connection()
        current_rev = int(existing.get("revision") or 0) if existing else 0
        service_user_id = str(existing.get("service_user_id") or "") if existing else ""
        peer_base_url = str(existing.get("peer_base_url") or "") if existing else ""
        peer_tenant_id = str(existing.get("peer_tenant_id") or "") if existing else ""

        if service_user_id:
            UserService(self._ch).revoke_api_key(service_user_id, self._org)
            invalidate_auth_cache()

        if notify_peer and peer_base_url:
            try:
                secrets_dict = self.get_secrets(existing)
                body_bytes = json.dumps({"organization_id": self._org}).encode("utf-8")
                headers = self._peer_headers(secrets_dict, body_bytes)
                headers["X-BormoBridge-Origin"] = "bormostats"
                self._peer_request(
                    "POST",
                    f"{peer_base_url}/api/v2/integrations/bridge/disconnect",
                    timeout=10.0,
                    transport=transport,
                    content=body_bytes,
                    headers=headers,
                )
            except Exception as exc:
                LOGGER.warning("bridge_peer_disconnect_notify_failed", error=str(exc))

        # ZERO DATA LOSS: convert bormosklad_fifo rows to bormosklad_snapshot
        fifo_rows = query_dicts(
            self._ch,
            "SELECT offer_id, cost_price_rub, replacement_cost_rub,"
            " erp_available_qty, erp_intransit_qty, assortment_id"
            " FROM dim_offer_cost FINAL"
            " WHERE organization_id = {oid:String} AND source = 'bormosklad_fifo'",
            {"oid": self._org},
        )
        if fifo_rows:
            now = utc_now()
            self._ch.insert(
                "dim_offer_cost",
                [
                    [
                        self._org,
                        str(r["offer_id"]),
                        float(r["cost_price_rub"]),
                        r.get("replacement_cost_rub"),
                        r.get("erp_available_qty"),
                        r.get("erp_intransit_qty"),
                        "bormosklad_snapshot",
                        str(r.get("assortment_id") or ""),
                        now,
                    ]
                    for r in fifo_rows
                ],
                column_names=[
                    "organization_id",
                    "offer_id",
                    "cost_price_rub",
                    "replacement_cost_rub",
                    "erp_available_qty",
                    "erp_intransit_qty",
                    "source",
                    "assortment_id",
                    "updated_at",
                ],
            )

        sync_opts = _parse_sync_options(existing.get("sync_options_json") if existing else None)
        self._write_connection(
            peer_base_url=peer_base_url,
            peer_tenant_id=peer_tenant_id,
            status="disconnected",
            service_user_id="",
            encrypted_payload="",
            sync_options=sync_opts,
            linked_skus_count=int(existing.get("linked_skus_count") or 0) if existing else 0,
            fbo_mirror_warehouses_count=(
                int(existing.get("fbo_mirror_warehouses_count") or 0) if existing else 0
            ),
            last_synced_at=existing.get("last_synced_at") if existing else None,
            last_error="",
            revision=current_rev + 1,
        )
        if cache is not None:
            cache.invalidate()
        return self.get_status()

    # -- Data ingestion (COGS & OPEX) -------------------------------------------

    def ingest_cogs_batch(
        self,
        items: list[BridgeCogsPushItem],
        *,
        cache: QueryCache | None = None,
    ) -> int:
        if not items:
            return 0
        deduped: dict[str, BridgeCogsPushItem] = {}
        for item in items:
            deduped[item.offer_id] = item
        unique_items = list(deduped.values())
        now = utc_now()
        today = datetime.now(UTC).date()

        self._ch.insert(
            "dim_offer_cost",
            [
                [
                    self._org,
                    it.offer_id,
                    float(it.cost_price_rub),
                    float(it.replacement_cost_rub) if it.replacement_cost_rub is not None else None,
                    float(it.erp_available_qty),
                    float(it.erp_intransit_qty),
                    "bormosklad_fifo",
                    it.assortment_id,
                    now,
                ]
                for it in unique_items
            ],
            column_names=[
                "organization_id",
                "offer_id",
                "cost_price_rub",
                "replacement_cost_rub",
                "erp_available_qty",
                "erp_intransit_qty",
                "source",
                "assortment_id",
                "updated_at",
            ],
        )

        self._ch.insert(
            "dim_offer_cost_history",
            [
                [
                    self._org,
                    it.offer_id,
                    it.effective_day or today,
                    float(it.cost_price_rub),
                    float(it.replacement_cost_rub) if it.replacement_cost_rub is not None else None,
                    "bormosklad_fifo",
                    now,
                ]
                for it in unique_items
            ],
            column_names=[
                "organization_id",
                "offer_id",
                "effective_day",
                "cost_price_rub",
                "replacement_cost_rub",
                "source",
                "updated_at",
            ],
        )

        if cache is not None:
            cache.invalidate()
        return len(unique_items)

    def ingest_opex_batch(
        self,
        items: list[BridgeOpexPushItem],
        *,
        cache: QueryCache | None = None,
    ) -> int:
        if not items:
            return 0
        now = utc_now()
        deleted_refs = sorted({it.external_ref for it in items if it.is_deleted})
        active_items = [it for it in items if not it.is_deleted]

        if deleted_refs:
            self._ch.command(
                "ALTER TABLE dim_additional_expense DELETE"
                " WHERE organization_id = {oid:String}"
                " AND source = 'bormosklad_opex'"
                " AND external_ref IN {refs:Array(String)}"
                " SETTINGS mutations_sync = 1",
                parameters={"oid": self._org, "refs": deleted_refs},
            )

        if active_items:
            active_by_ref = {
                it.external_ref: date.fromisoformat(f"{it.month}-01") for it in active_items
            }
            existing_rows = query_dicts(
                self._ch,
                "SELECT external_ref, month FROM dim_additional_expense FINAL"
                " WHERE organization_id = {oid:String}"
                " AND source = 'bormosklad_opex'"
                " AND external_ref IN {refs:Array(String)}",
                {"oid": self._org, "refs": list(active_by_ref.keys())},
            )
            for row in existing_rows:
                ref = str(row.get("external_ref") or "")
                old_month = row.get("month")
                new_month = active_by_ref.get(ref)
                if (
                    ref
                    and new_month is not None
                    and old_month is not None
                    and old_month != new_month
                ):
                    self._ch.command(
                        "ALTER TABLE dim_additional_expense DELETE"
                        " WHERE organization_id = {oid:String}"
                        " AND source = 'bormosklad_opex'"
                        " AND external_ref = {ref:String}"
                        " AND month = {old_month:Date}"
                        " SETTINGS mutations_sync = 1",
                        parameters={"oid": self._org, "ref": ref, "old_month": old_month},
                    )

            self._ch.insert(
                "dim_additional_expense",
                [
                    [
                        it.external_ref,
                        self._org,
                        it.category,
                        float(it.amount_rub),
                        date.fromisoformat(f"{it.month}-01"),
                        it.expense_date,
                        it.description,
                        "bormosklad_opex",
                        it.external_ref,
                        now,
                        now,
                    ]
                    for it in active_items
                ],
                column_names=[
                    "expense_id",
                    "organization_id",
                    "category",
                    "amount_rub",
                    "month",
                    "expense_date",
                    "description",
                    "source",
                    "external_ref",
                    "created_at",
                    "updated_at",
                ],
            )
        if cache is not None:
            cache.invalidate()
        return len(active_items) + len(deleted_refs)

    # -- Outbound calls to BormoSklad -------------------------------------------

    def _require_active_peer(self) -> tuple[dict[str, Any], str, dict[str, str]]:
        conn = self.get_connection()
        if not conn or conn.get("status") != "active":
            raise BridgeProtocolError("BormoBridge is not active")
        peer_url = str(conn.get("peer_base_url") or "")
        if not peer_url:
            raise BridgeProtocolError("BormoSklad peer URL is not configured")
        secrets_dict = self.get_secrets(conn)
        return conn, peer_url, secrets_dict

    def _peer_headers(
        self, secrets_dict: dict[str, str], body_bytes: bytes = b""
    ) -> dict[str, str]:
        headers: dict[str, str] = {"Content-Type": "application/json"}
        token = secrets_dict.get("sklad_bridge_token", "")
        if token:
            headers["Authorization"] = f"Bearer {token}"
        peer_tenant_id = secrets_dict.get("peer_tenant_id", "")
        if peer_tenant_id:
            headers["X-Tenant-Id"] = peer_tenant_id
        hmac_secret = secrets_dict.get("hmac_secret", "")
        if hmac_secret and body_bytes:
            ts = int(datetime.now(UTC).timestamp())
            headers["X-BormoBridge-Timestamp"] = str(ts)
            headers["X-BormoBridge-Signature"] = compute_bridge_signature(
                hmac_secret, ts, body_bytes
            )
        return headers

    def pull_cogs_from_sklad(
        self,
        *,
        cache: QueryCache | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> int:
        _, peer_url, secrets_dict = self._require_active_peer()
        resp = self._peer_request(
            "GET",
            f"{peer_url}/api/v2/integrations/bridge/cogs",
            timeout=30.0,
            transport=transport,
            headers=self._peer_headers(secrets_dict),
        )
        resp.raise_for_status()
        payload = resp.json()
        raw_items = payload.get("items", []) if isinstance(payload, dict) else payload
        items = [BridgeCogsPushItem.model_validate(item) for item in raw_items]
        return self.ingest_cogs_batch(items, cache=cache)

    def pull_opex_from_sklad(
        self,
        *,
        updated_since: datetime | None = None,
        cache: QueryCache | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> int:
        _, peer_url, secrets_dict = self._require_active_peer()
        params: dict[str, str] = {"include_deleted": "true"}
        if updated_since is not None:
            params["updated_since"] = updated_since.isoformat()
        resp = self._peer_request(
            "GET",
            f"{peer_url}/api/v2/integrations/bridge/opex",
            timeout=30.0,
            transport=transport,
            params=params,
            headers=self._peer_headers(secrets_dict),
        )
        resp.raise_for_status()
        payload = resp.json()
        raw_items = payload.get("items", []) if isinstance(payload, dict) else payload
        items = [BridgeOpexPushItem.model_validate(item) for item in raw_items]
        return self.ingest_opex_batch(items, cache=cache)

    def pull_batches_from_sklad(
        self,
        *,
        cache: QueryCache | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> dict[str, Any]:
        """Pull supply batches from BormoSklad (/batches with fallback to /cogs)."""
        from app.services.supply_batch_service import SupplyBatchService

        _, peer_url, secrets_dict = self._require_active_peer()
        headers = self._peer_headers(secrets_dict)
        raw_items: list[dict[str, Any]] = []
        used_fallback_cogs = False

        batches_url, batches_headers, batches_ext = self._prepare_peer_request(
            f"{peer_url}/api/v2/integrations/bridge/batches",
            headers=headers,
            transport=transport,
        )
        with httpx.Client(timeout=30.0, follow_redirects=False, transport=transport) as client:
            resp = client.get(batches_url, headers=batches_headers, extensions=batches_ext)
            if resp.status_code in (404, 405, 501):
                used_fallback_cogs = True
                cogs_url, cogs_headers, cogs_ext = self._prepare_peer_request(
                    f"{peer_url}/api/v2/integrations/bridge/cogs",
                    headers=headers,
                    transport=transport,
                )
                cogs_resp = client.get(cogs_url, headers=cogs_headers, extensions=cogs_ext)
                cogs_resp.raise_for_status()
                payload = cogs_resp.json()
                raw_items = payload.get("items", []) if isinstance(payload, dict) else payload
            else:
                resp.raise_for_status()
                payload = resp.json()
                raw_items = payload.get("items", []) if isinstance(payload, dict) else payload

        def _norm_sklad_mp(val: Any) -> str:
            s = str(val or "").strip().lower()
            if s in ("", "*", "all", "none"):
                return ""
            return s if s in ("wb", "ozon", "ym") else ""

        today = datetime.now(UTC).date()
        normalized: list[dict[str, Any]] = []
        if used_fallback_cogs:
            cogs_items = [BridgeCogsPushItem.model_validate(item) for item in raw_items]
            for it in cogs_items:
                mp = _norm_sklad_mp(it.marketplace)
                b_date = it.effective_day or today
                unit_cost = float(it.cost_price_rub)
                if it.erp_available_qty > 0:
                    normalized.append(
                        {
                            "marketplace": mp,
                            "account_id": "",
                            "product_id": "",
                            "offer_id": it.offer_id,
                            "batch_date": b_date,
                            "stage": "own_warehouse",
                            "qty_initial": float(it.erp_available_qty),
                            "qty_remaining": float(it.erp_available_qty),
                            "purchase_rub": round(float(it.erp_available_qty) * unit_cost, 2),
                            "unit_landed_cost_rub": unit_cost,
                            "external_ref": f"bormosklad:{it.offer_id}:own_warehouse",
                            "comment": "Синхронизация из BormoSklad (COGS/остатки)",
                        }
                    )
                if it.erp_intransit_qty > 0:
                    normalized.append(
                        {
                            "marketplace": mp,
                            "account_id": "",
                            "product_id": "",
                            "offer_id": it.offer_id,
                            "batch_date": b_date,
                            "stage": "in_transit",
                            "qty_initial": float(it.erp_intransit_qty),
                            "qty_remaining": float(it.erp_intransit_qty),
                            "purchase_rub": round(float(it.erp_intransit_qty) * unit_cost, 2),
                            "unit_landed_cost_rub": unit_cost,
                            "external_ref": f"bormosklad:{it.offer_id}:in_transit",
                            "comment": "Синхронизация из BormoSklad (в пути)",
                        }
                    )
        else:
            for item in raw_items:
                offer_id = str(item.get("offer_id") or "").strip()
                if not offer_id:
                    continue
                stage = str(item.get("stage") or "own_warehouse").strip().lower()
                ext_ref = str(
                    item.get("external_ref")
                    or item.get("batch_id")
                    or f"bormosklad:{offer_id}:{stage}"
                ).strip()
                normalized.append(
                    {
                        "marketplace": _norm_sklad_mp(item.get("marketplace")),
                        "account_id": str(item.get("account_id") or "").strip(),
                        "product_id": str(item.get("product_id") or "").strip(),
                        "offer_id": offer_id,
                        "size": str(item.get("size") or "").strip(),
                        "batch_date": item.get("batch_date") or today,
                        "stage": stage,
                        "qty_initial": float(item.get("qty_initial") or 0),
                        "qty_remaining": (
                            float(item["qty_remaining"])
                            if item.get("qty_remaining") is not None
                            else float(item.get("qty_initial") or 0)
                        ),
                        "purchase_rub": float(item.get("purchase_rub") or 0),
                        "inbound_logistics_rub": float(item.get("inbound_logistics_rub") or 0),
                        "fulfillment_rub": float(item.get("fulfillment_rub") or 0),
                        "packaging_rub": float(item.get("packaging_rub") or 0),
                        "other_cost_rub": float(item.get("other_cost_rub") or 0),
                        "unit_landed_cost_rub": item.get("unit_landed_cost_rub"),
                        "external_ref": ext_ref,
                        "comment": str(item.get("comment") or "Синхронизация из BormoSklad"),
                    }
                )

        svc = SupplyBatchService(self._ch, self._org)
        created, updated = svc.upsert_external_batches(normalized, source="bormosklad_bridge")
        if cache is not None:
            cache.invalidate()
        synced = created + updated
        return {
            "synced": synced,
            "created": created,
            "updated": updated,
            "status": "ok",
            "detail": (
                f"Синхронизировано партий: {synced} (новых: {created}, обновлено: {updated})"
                if synced
                else "Новых партий в BormoSklad не найдено"
            ),
        }

    def push_fbo_stocks_to_sklad(
        self,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> int:
        _, peer_url, secrets_dict = self._require_active_peer()
        rows = query_dicts(
            self._ch,
            "WITH org_accounts AS ("
            "  SELECT marketplace, account_id FROM dim_account FINAL"
            "  WHERE organization_id = {oid:String}"
            "),"
            " latest AS ("
            "  SELECT s.marketplace, s.account_id, max(s.day) AS max_day"
            "  FROM mrt_stock_daily AS s FINAL"
            "  INNER JOIN org_accounts AS a"
            "    ON a.marketplace = s.marketplace AND a.account_id = s.account_id"
            "  GROUP BY s.marketplace, s.account_id"
            ")"
            " SELECT p.offer_id AS offer_id, s.marketplace AS marketplace,"
            " s.account_id AS account_id, sum(s.stock_end) AS qty"
            " FROM mrt_stock_daily AS s FINAL"
            " INNER JOIN latest AS l"
            " ON l.marketplace = s.marketplace AND l.account_id = s.account_id"
            " AND s.day = l.max_day"
            " INNER JOIN dim_product AS p FINAL"
            " ON p.marketplace = s.marketplace AND p.account_id = s.account_id"
            " AND p.product_id = s.product_id"
            " GROUP BY p.offer_id, s.marketplace, s.account_id"
            " HAVING p.offer_id != ''",
            {"oid": self._org},
        )
        items = [
            {
                "marketplace": str(r["marketplace"]),
                "account_id": str(r["account_id"]),
                "offer_id": str(r["offer_id"]),
                "external_warehouse_name": "",
                "stock_qty": str(max(0, int(float(r["qty"] or 0)))),
            }
            for r in rows
        ]
        body_bytes = json.dumps(items).encode("utf-8")
        resp = self._peer_request(
            "POST",
            f"{peer_url}/api/v2/integrations/bridge/fbo-stocks",
            timeout=30.0,
            transport=transport,
            content=body_bytes,
            headers=self._peer_headers(secrets_dict, body_bytes),
        )
        resp.raise_for_status()
        return len(items)

    def push_realization_to_sklad(
        self,
        req: BridgeRealizationPushRequest,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> dict[str, Any]:
        _, peer_url, secrets_dict = self._require_active_peer()
        rows = query_dicts(
            self._ch,
            "SELECT"
            " p.offer_id AS offer_id,"
            " sumIf(s.qty, s.is_return = 0) AS qty_sold,"
            " sumIf(abs(s.qty), s.is_return = 1) AS qty_returned,"
            " sumIf(abs(s.price_gross * s.qty), s.is_return = 0) AS gross_sales_rub,"
            " sumIf("
            "   greatest("
            "     0.0, abs(s.price_gross * s.qty) - abs(ifNull(s.payout, s.price_gross * s.qty))"
            "   ),"
            "   s.is_return = 0"
            " ) AS commission_rub"
            " FROM stg_sales AS s FINAL"
            " INNER JOIN dim_account AS a FINAL"
            " ON a.marketplace = s.marketplace AND a.account_id = s.account_id"
            " LEFT JOIN dim_product AS p FINAL"
            " ON p.marketplace = s.marketplace AND p.account_id = s.account_id"
            " AND p.product_id = s.product_id"
            " WHERE a.organization_id = {oid:String}"
            " AND s.marketplace = {mp:String} AND s.account_id = {aid:String}"
            " AND s.day >= {dfrom:Date} AND s.day <= {dto:Date}"
            " GROUP BY p.offer_id"
            " HAVING p.offer_id != ''",
            {
                "oid": self._org,
                "mp": req.marketplace,
                "aid": req.account_id,
                "dfrom": req.date_from,
                "dto": req.date_to,
            },
        )
        # Fetch period logistics + reverse_logistics from mrt_finance_daily (scoped to org)
        fin_rows = query_dicts(
            self._ch,
            "SELECT sum(abs(f.logistics) + abs(f.reverse_logistics)) AS logistics_rub"
            " FROM mrt_finance_daily AS f FINAL"
            " INNER JOIN dim_account AS a FINAL"
            " ON a.marketplace = f.marketplace AND a.account_id = f.account_id"
            " WHERE a.organization_id = {oid:String}"
            " AND f.marketplace = {mp:String} AND f.account_id = {aid:String}"
            " AND f.day >= {dfrom:Date} AND f.day <= {dto:Date}",
            {
                "oid": self._org,
                "mp": req.marketplace,
                "aid": req.account_id,
                "dfrom": req.date_from,
                "dto": req.date_to,
            },
        )
        total_logistics_minor = _to_minor_money(
            float(fin_rows[0].get("logistics_rub") or 0) if fin_rows else 0.0
        )
        total_gross = sum(max(0.0, float(r.get("gross_sales_rub") or 0)) for r in rows)
        allocated_logistics = 0
        lines: list[dict[str, Any]] = []
        for idx, r in enumerate(rows):
            if total_logistics_minor > 0 and rows:
                if idx == len(rows) - 1:
                    line_logistics = max(0, total_logistics_minor - allocated_logistics)
                elif total_gross > 0:
                    share = max(0.0, float(r.get("gross_sales_rub") or 0)) / total_gross
                    line_logistics = round(total_logistics_minor * share)
                else:
                    line_logistics = total_logistics_minor // len(rows)
                allocated_logistics += line_logistics
            else:
                line_logistics = 0
            lines.append(
                {
                    "external_sku": str(r["offer_id"]),
                    "qty_sold": str(r["qty_sold"] or 0),
                    "qty_returned": str(r["qty_returned"] or 0),
                    "gross_sales_minor": _to_minor_money(float(r["gross_sales_rub"] or 0)),
                    "commission_minor": _to_minor_money(float(r["commission_rub"] or 0)),
                    "logistics_minor": line_logistics,
                }
            )
        payload = {
            "marketplace": req.marketplace,
            "account_id": req.account_id,
            "doc_date": req.date_to.isoformat(),
            "date_from": req.date_from.isoformat(),
            "date_to": req.date_to.isoformat(),
            "period_key": req.period_key
            or f"{req.marketplace}:{req.account_id}:{req.date_from}:{req.date_to}",
            "lines": lines,
        }
        body_bytes = json.dumps(payload).encode("utf-8")
        resp = self._peer_request(
            "POST",
            f"{peer_url}/api/v2/integrations/bridge/realization-report",
            timeout=30.0,
            transport=transport,
            content=body_bytes,
            headers=self._peer_headers(secrets_dict, body_bytes),
        )
        resp.raise_for_status()
        result = resp.json()
        return dict(result) if isinstance(result, dict) else {"status": "ok", "lines": len(lines)}

    def create_erp_draft_in_sklad(
        self,
        req: BridgeErpDraftCreateRequest,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> dict[str, Any]:
        _, peer_url, secrets_dict = self._require_active_peer()
        raw_lines: list[dict[str, Any]] = []
        if req.lines:
            for ln in req.lines:
                raw_lines.append(
                    {
                        "offer_id": ln.offer_id,
                        "assortment_id": ln.assortment_id or "",
                        "quantity": ln.quantity,
                        "price_rub": ln.price_rub,
                        "plan_id": ln.plan_id or req.plan_id,
                    }
                )
        elif req.offer_id:
            raw_lines.append(
                {
                    "offer_id": req.offer_id,
                    "assortment_id": req.assortment_id or "",
                    "quantity": req.quantity,
                    "price_rub": req.price_rub,
                    "plan_id": req.plan_id,
                }
            )
        else:
            raise BridgeProtocolError("offer_id or non-empty lines is required")

        if req.draft_type == "productiontask" and not raw_lines[0].get("plan_id"):
            raise BridgeProtocolError("productiontask draft requires plan_id")

        missing_offers = sorted(
            {ln["offer_id"] for ln in raw_lines if not ln["assortment_id"] and ln["offer_id"]}
        )
        resolved_aids: dict[str, str] = {}
        if missing_offers:
            if len(missing_offers) == 1:
                rows = query_dicts(
                    self._ch,
                    "SELECT assortment_id FROM dim_offer_cost FINAL"
                    " WHERE organization_id = {oid:String} AND offer_id = {offer:String} LIMIT 1",
                    {"oid": self._org, "offer": missing_offers[0]},
                )
            else:
                rows = query_dicts(
                    self._ch,
                    "SELECT offer_id, assortment_id FROM dim_offer_cost FINAL"
                    " WHERE organization_id = {oid:String} AND offer_id IN {offers:Array(String)}",
                    {"oid": self._org, "offers": missing_offers},
                )
            for row in rows:
                aid = str(row.get("assortment_id") or "")
                oid_key = str(
                    row.get("offer_id") or (missing_offers[0] if len(missing_offers) == 1 else "")
                )
                if aid and oid_key:
                    resolved_aids[oid_key] = aid

        out_lines: list[dict[str, Any]] = []
        for raw_ln in raw_lines:
            aid = str(raw_ln["assortment_id"]) or resolved_aids.get(str(raw_ln["offer_id"]), "")
            entry: dict[str, Any] = {
                "offer_id": raw_ln["offer_id"],
                "quantity": str(raw_ln["quantity"]),
                "price_minor": _to_minor_money(float(raw_ln["price_rub"])),
            }
            if aid:
                entry["assortment_id"] = aid
            if raw_ln.get("plan_id"):
                entry["plan_id"] = str(raw_ln["plan_id"])
            out_lines.append(entry)

        payload: dict[str, Any] = {
            "draft_type": req.draft_type,
            "lines": out_lines,
        }
        if req.warehouse_id:
            payload["warehouse_id"] = req.warehouse_id
        if req.target_wh_id:
            payload["target_wh_id"] = req.target_wh_id
        if req.counterparty_id:
            payload["counterparty_id"] = req.counterparty_id

        body_bytes = json.dumps(payload).encode("utf-8")
        resp = self._peer_request(
            "POST",
            f"{peer_url}/api/v2/integrations/bridge/erp-drafts",
            timeout=20.0,
            transport=transport,
            content=body_bytes,
            headers=self._peer_headers(secrets_dict, body_bytes),
        )
        resp.raise_for_status()
        result = resp.json()
        return dict(result) if isinstance(result, dict) else {"status": "created"}

    def list_catalog_cards(self, limit: int = 5000) -> list[dict[str, Any]]:
        """Export marketplace catalog cards for PIM enrichment & SKU auto-linking in BormoSklad."""
        rows = query_dicts(
            self._ch,
            "SELECT"
            " p.marketplace AS marketplace,"
            " p.offer_id AS offer_id,"
            " toString(p.product_id) AS external_product_id,"
            " ifNull(p.sku, '') AS barcode,"
            " ifNull(p.title, '') AS title"
            " FROM dim_product AS p FINAL"
            " INNER JOIN dim_account AS a FINAL"
            " ON a.marketplace = p.marketplace AND a.account_id = p.account_id"
            " WHERE a.organization_id = {oid:String}"
            " AND p.offer_id IS NOT NULL AND p.offer_id != ''"
            " LIMIT {lim:UInt32}",
            {"oid": self._org, "lim": max(1, min(limit, 20_000))},
        )
        return [
            {
                "marketplace": str(r.get("marketplace") or "*"),
                "offer_id": str(r.get("offer_id") or ""),
                "external_product_id": str(r.get("external_product_id") or ""),
                "barcode": str(r.get("barcode") or ""),
                "title": str(r.get("title") or ""),
            }
            for r in rows
            if r.get("offer_id")
        ]

    def list_unmatched_skus(self, limit: int = 200) -> list[dict[str, Any]]:
        """Return marketplace offer_ids not yet linked to BormoSklad FIFO COGS."""
        rows = query_dicts(
            self._ch,
            "SELECT"
            " p.marketplace AS marketplace,"
            " p.offer_id AS offer_id,"
            " anyLast(ifNull(p.title, '')) AS title,"
            " anyLast(ifNull(p.sku, '')) AS barcode"
            " FROM dim_product AS p FINAL"
            " INNER JOIN dim_account AS a FINAL"
            " ON a.marketplace = p.marketplace AND a.account_id = p.account_id"
            " LEFT JOIN ("
            "   SELECT offer_id FROM dim_offer_cost FINAL"
            "   WHERE organization_id = {oid:String} AND source = 'bormosklad_fifo'"
            " ) AS c ON c.offer_id = p.offer_id"
            " WHERE a.organization_id = {oid:String}"
            " AND p.offer_id IS NOT NULL AND p.offer_id != ''"
            " AND (c.offer_id IS NULL OR c.offer_id = '')"
            " GROUP BY p.marketplace, p.offer_id"
            " ORDER BY p.offer_id ASC"
            " LIMIT {lim:UInt32}",
            {"oid": self._org, "lim": max(1, min(limit, 2000))},
        )
        return [
            {
                "marketplace": str(r.get("marketplace") or ""),
                "offer_id": str(r.get("offer_id") or ""),
                "title": str(r.get("title") or ""),
                "barcode": str(r.get("barcode") or ""),
            }
            for r in rows
        ]

    def ping_peer(
        self,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> dict[str, Any]:
        """Check live connectivity to BormoSklad peer and measure roundtrip latency."""
        conn = self.get_connection()
        peer_url = str(conn.get("peer_base_url") or "") if conn else ""
        if not peer_url:
            peer_url = self._settings.bormosklad_peer_url.strip()
        if not peer_url:
            return {"ok": False, "error": "BormoSklad peer URL is not configured"}
        t0 = time.perf_counter()
        try:
            validated = validate_bridge_peer_url(
                peer_url,
                allow_private=self._settings.bridge_allow_private_targets,
                resolve=(transport is None),
            )
            resp = self._peer_request(
                "GET",
                f"{validated}/api/v2/integrations/bridge/discover",
                timeout=8.0,
                transport=transport,
            )
            resp.raise_for_status()
            data = resp.json()
            latency_ms = round((time.perf_counter() - t0) * 1000, 1)
            return {"ok": True, "latency_ms": latency_ms, "peer": data}
        except Exception as exc:
            latency_ms = round((time.perf_counter() - t0) * 1000, 1)
            return {"ok": False, "latency_ms": latency_ms, "error": str(exc)[:300]}

    def delegate_fbs_stock_to_sklad(
        self,
        items: list[dict[str, Any]],
        *,
        marketplace: str | None = None,
        account_id: str | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> dict[str, Any]:
        _, peer_url, secrets_dict = self._require_active_peer()
        targets = [marketplace] if marketplace else ["wb", "ozon", "ym"]
        batch: list[dict[str, Any]] = []
        for item in items:
            for mp in targets:
                entry: dict[str, Any] = {
                    "marketplace": mp,
                    "account_id": str(item.get("account_id") or account_id or "default"),
                    "offer_id": str(item["sku"]),
                    "target_qty": int(item["stock"]),
                }
                if item.get("warehouse_id"):
                    entry["warehouse_id"] = str(item["warehouse_id"])
                batch.append(entry)
        if not batch:
            return {"status": "delegated", "delegated": 0}
        if len(batch) == 1:
            body_bytes = json.dumps(batch[0]).encode("utf-8")
            resp = self._peer_request(
                "POST",
                f"{peer_url}/api/v2/integrations/bridge/fbs-stock-delegate",
                timeout=20.0,
                transport=transport,
                content=body_bytes,
                headers=self._peer_headers(secrets_dict, body_bytes),
            )
            resp.raise_for_status()
        else:
            body_bytes = json.dumps(batch).encode("utf-8")
            resp = self._peer_request(
                "POST",
                f"{peer_url}/api/v2/integrations/bridge/fbs-stock-delegate-batch",
                timeout=20.0,
                transport=transport,
                content=body_bytes,
                headers=self._peer_headers(secrets_dict, body_bytes),
            )
            resp.raise_for_status()
        return {"status": "delegated", "delegated": len(batch)}

    def sync_now(
        self,
        *,
        cache: QueryCache | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> BridgeSyncSummary:
        conn, _, _ = self._require_active_peer()
        opts = _parse_sync_options(conn.get("sync_options_json"))
        cogs_synced = 0
        opex_synced = 0
        fbo_pushed = 0
        errors: list[str] = []

        if opts.sync_cogs or opts.sync_supply_planning:
            try:
                cogs_synced = self.pull_cogs_from_sklad(cache=cache, transport=transport)
            except Exception as exc:
                LOGGER.warning("bridge_sync_cogs_failed", organization_id=self._org, error=str(exc))
                errors.append(f"cogs: {exc}")

        if opts.sync_opex_expenses:
            try:
                last_sync = conn.get("last_synced_at")
                opex_synced = self.pull_opex_from_sklad(
                    updated_since=last_sync if isinstance(last_sync, datetime) else None,
                    cache=cache,
                    transport=transport,
                )
            except Exception as exc:
                LOGGER.warning("bridge_sync_opex_failed", organization_id=self._org, error=str(exc))
                errors.append(f"opex: {exc}")

        if opts.sync_fbo_stocks:
            try:
                fbo_pushed = self.push_fbo_stocks_to_sklad(transport=transport)
            except Exception as exc:
                LOGGER.warning("bridge_sync_fbo_failed", organization_id=self._org, error=str(exc))
                errors.append(f"fbo: {exc}")

        error_msg = "; ".join(errors)[:500]
        self._write_connection(
            peer_base_url=str(conn.get("peer_base_url") or ""),
            peer_tenant_id=str(conn.get("peer_tenant_id") or ""),
            status=str(conn.get("status") or "active"),
            service_user_id=str(conn.get("service_user_id") or ""),
            encrypted_payload=str(conn.get("encrypted_payload") or ""),
            sync_options=opts,
            linked_skus_count=(
                cogs_synced if cogs_synced > 0 else int(conn.get("linked_skus_count") or 0)
            ),
            fbo_mirror_warehouses_count=int(conn.get("fbo_mirror_warehouses_count") or 0),
            last_synced_at=utc_now() if not error_msg else conn.get("last_synced_at"),
            last_error=error_msg,
            revision=int(conn.get("revision") or 0) + 1,
        )
        return BridgeSyncSummary(
            status="error" if error_msg else "ok",
            cogs_synced=cogs_synced,
            opex_synced=opex_synced,
            fbo_stocks_pushed=fbo_pushed,
            error=error_msg or None,
        )
