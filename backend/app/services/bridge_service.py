"""BormoBridge v1 service: 1-Click Link/Unlink, COGS/OPEX ingest, FBO/Realization/ERP sync."""

from __future__ import annotations

import json
import os
import secrets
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
    validate_bridge_peer_url,
)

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
            pairing_data = decode_pairing_code(
                payload.pairing_code,
                secret=self._settings.bridge_shared_secret or None,
            )

        raw_url = (
            payload.peer_base_url
            or str(pairing_data.get("url") or "")
            or self._settings.bormosklad_peer_url
        )
        peer_base_url = validate_bridge_peer_url(
            raw_url,
            allow_private=self._settings.bridge_allow_private_targets,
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
            own_base_url = os.getenv("PUBLIC_BASE_URL", "").strip() or "http://localhost:8000"
            handshake_body = {
                "peer_base_url": own_base_url,
                "peer_organization_id": self._org,
                "peer_api_key": issued.api_key,
                "hmac_secret": hmac_secret,
                "pairing_code": payload.pairing_code,
                "sync_options": payload.sync_options.model_dump(),
            }
            try:
                with httpx.Client(timeout=15.0, transport=transport) as client:
                    resp = client.post(
                        f"{peer_base_url}/api/v2/integrations/bridge/connect",
                        json=handshake_body,
                        headers=headers,
                    )
                    resp.raise_for_status()
                    data = resp.json()
                    sklad_token = str(
                        data.get("bridge_token") or data.get("peer_bridge_token") or ""
                    )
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

    def update_options(self, options: BridgeSyncOptions) -> BridgeStatusRead:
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
                token = secrets_dict.get("sklad_bridge_token", "")
                headers = {"Authorization": f"Bearer {token}"} if token else {}
                with httpx.Client(timeout=10.0, transport=transport) as client:
                    client.post(
                        f"{peer_base_url}/api/v2/integrations/bridge/disconnect",
                        json={"organization_id": self._org},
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
                for it in items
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
        return len(items)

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
        with httpx.Client(timeout=30.0, transport=transport) as client:
            resp = client.get(
                f"{peer_url}/api/v2/integrations/bridge/cogs",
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
        cache: QueryCache | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> int:
        _, peer_url, secrets_dict = self._require_active_peer()
        with httpx.Client(timeout=30.0, transport=transport) as client:
            resp = client.get(
                f"{peer_url}/api/v2/integrations/bridge/opex",
                headers=self._peer_headers(secrets_dict),
            )
            resp.raise_for_status()
            payload = resp.json()
        raw_items = payload.get("items", []) if isinstance(payload, dict) else payload
        items = [BridgeOpexPushItem.model_validate(item) for item in raw_items]
        return self.ingest_opex_batch(items, cache=cache)

    def push_fbo_stocks_to_sklad(
        self,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> int:
        _, peer_url, secrets_dict = self._require_active_peer()
        rows = query_dicts(
            self._ch,
            "SELECT p.offer_id AS offer_id, s.marketplace AS marketplace,"
            " s.account_id AS account_id, sum(s.stock_end) AS qty"
            " FROM mrt_stock_daily AS s FINAL"
            " INNER JOIN dim_product AS p FINAL"
            " ON p.marketplace = s.marketplace AND p.account_id = s.account_id"
            " AND p.product_id = s.product_id"
            " INNER JOIN dim_account AS a FINAL"
            " ON a.marketplace = s.marketplace AND a.account_id = s.account_id"
            " WHERE a.organization_id = {oid:String}"
            " AND s.day = (SELECT max(day) FROM mrt_stock_daily FINAL)"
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
        with httpx.Client(timeout=30.0, transport=transport) as client:
            resp = client.post(
                f"{peer_url}/api/v2/integrations/bridge/fbo-stocks",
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
            " LEFT JOIN dim_product AS p FINAL"
            " ON p.marketplace = s.marketplace AND p.account_id = s.account_id"
            " AND p.product_id = s.product_id"
            " WHERE s.marketplace = {mp:String} AND s.account_id = {aid:String}"
            " AND s.day >= {dfrom:Date} AND s.day <= {dto:Date}"
            " GROUP BY p.offer_id"
            " HAVING p.offer_id != ''",
            {
                "mp": req.marketplace,
                "aid": req.account_id,
                "dfrom": req.date_from,
                "dto": req.date_to,
            },
        )
        lines = [
            {
                "external_sku": str(r["offer_id"]),
                "qty_sold": str(r["qty_sold"] or 0),
                "qty_returned": str(r["qty_returned"] or 0),
                "gross_sales_minor": _to_minor_money(float(r["gross_sales_rub"] or 0)),
                "commission_minor": _to_minor_money(float(r["commission_rub"] or 0)),
                "logistics_minor": 0,
            }
            for r in rows
        ]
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
        with httpx.Client(timeout=30.0, transport=transport) as client:
            resp = client.post(
                f"{peer_url}/api/v2/integrations/bridge/realization-report",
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
        assortment_id = req.assortment_id or ""
        if not assortment_id:
            rows = query_dicts(
                self._ch,
                "SELECT assortment_id FROM dim_offer_cost FINAL"
                " WHERE organization_id = {oid:String} AND offer_id = {offer:String} LIMIT 1",
                {"oid": self._org, "offer": req.offer_id},
            )
            if rows:
                assortment_id = str(rows[0].get("assortment_id") or "")

        line_item: dict[str, Any] = {
            "offer_id": req.offer_id,
            "quantity": str(req.quantity),
            "price_minor": _to_minor_money(req.price_rub),
        }
        if assortment_id:
            line_item["assortment_id"] = assortment_id
        payload = {
            "draft_type": req.draft_type,
            "lines": [line_item],
        }
        body_bytes = json.dumps(payload).encode("utf-8")
        with httpx.Client(timeout=20.0, transport=transport) as client:
            resp = client.post(
                f"{peer_url}/api/v2/integrations/bridge/erp-drafts",
                content=body_bytes,
                headers=self._peer_headers(secrets_dict, body_bytes),
            )
            resp.raise_for_status()
            result = resp.json()
        return dict(result) if isinstance(result, dict) else {"status": "created"}

    def delegate_fbs_stock_to_sklad(
        self,
        items: list[dict[str, Any]],
        *,
        marketplace: str | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> dict[str, Any]:
        _, peer_url, secrets_dict = self._require_active_peer()
        targets = [marketplace] if marketplace else ["wb", "ozon", "ym"]
        delegated = 0
        with httpx.Client(timeout=20.0, transport=transport) as client:
            for item in items:
                for mp in targets:
                    payload = {
                        "marketplace": mp,
                        "account_id": str(item.get("account_id") or "default"),
                        "offer_id": str(item["sku"]),
                        "target_qty": int(item["stock"]),
                    }
                    body_bytes = json.dumps(payload).encode("utf-8")
                    resp = client.post(
                        f"{peer_url}/api/v2/integrations/bridge/fbs-stock-delegate",
                        content=body_bytes,
                        headers=self._peer_headers(secrets_dict, body_bytes),
                    )
                    resp.raise_for_status()
                    delegated += 1
        return {"status": "delegated", "delegated": delegated}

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
        error_msg = ""
        try:
            if opts.sync_cogs or opts.sync_supply_planning:
                cogs_synced = self.pull_cogs_from_sklad(cache=cache, transport=transport)
            if opts.sync_opex_expenses:
                opex_synced = self.pull_opex_from_sklad(cache=cache, transport=transport)
            if opts.sync_fbo_stocks:
                fbo_pushed = self.push_fbo_stocks_to_sklad(transport=transport)
        except Exception as exc:
            error_msg = str(exc)
            LOGGER.warning("bridge_sync_now_failed", organization_id=self._org, error=error_msg)

        self._write_connection(
            peer_base_url=str(conn.get("peer_base_url") or ""),
            peer_tenant_id=str(conn.get("peer_tenant_id") or ""),
            status=str(conn.get("status") or "active"),
            service_user_id=str(conn.get("service_user_id") or ""),
            encrypted_payload=str(conn.get("encrypted_payload") or ""),
            sync_options=opts,
            linked_skus_count=max(int(conn.get("linked_skus_count") or 0), cogs_synced),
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
