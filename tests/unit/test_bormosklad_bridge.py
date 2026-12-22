"""Unit tests for BormoBridge v1 protocol, service, Zero Data Loss, and HTTP endpoints."""

from __future__ import annotations

import base64
import json
import time
from datetime import date
from typing import Any
from unittest.mock import MagicMock

import httpx
import pytest
from app.core.config import Settings
from app.core.deps import get_app_settings, get_ch_client, get_query_cache
from app.main import app
from app.models.bridge import (
    BridgeCogsPushItem,
    BridgeConnectRequest,
    BridgeErpDraftCreateRequest,
    BridgeOpexPushItem,
    BridgeRealizationPushRequest,
)
from app.services.bridge_service import BridgeService
from fastapi.testclient import TestClient

from common.bridge import (
    BridgeProtocolError,
    compute_bridge_signature,
    decode_pairing_code,
    encode_bridge_secrets,
    generate_pairing_code,
    validate_bridge_peer_url,
    verify_bridge_signature,
)
from tests.fakes import FakeClickHouse


def test_hmac_signature_roundtrip_and_replay_window() -> None:
    secret = "test-hmac-secret-123"
    body = b'{"items":[{"offer_id":"sku-1","cost_price_rub":150.0}]}'
    ts = 1_700_000_000
    sig = compute_bridge_signature(secret, ts, body)
    assert sig.startswith("v1=")
    assert len(sig) == 3 + 64

    assert verify_bridge_signature(secret, ts, body, sig, now_ts=ts + 10) is True
    # Expired beyond 300s skew
    assert verify_bridge_signature(secret, ts, body, sig, now_ts=ts + 301) is False
    # Tampered body
    assert verify_bridge_signature(secret, ts, body + b" ", sig, now_ts=ts + 10) is False
    # Wrong prefix
    assert verify_bridge_signature(secret, ts, body, sig[3:], now_ts=ts + 10) is False


def test_pairing_code_generation_and_bormosklad_payload_decoding() -> None:
    code, expires_at = generate_pairing_code("org-1", "https://stats.example.com/", "sec", 600)
    assert code.startswith("bbp_")
    assert expires_at.timestamp() > time.time()

    decoded = decode_pairing_code(code, secret="sec")
    assert decoded["org_id"] == "org-1"
    assert decoded["url"] == "https://stats.example.com"

    with pytest.raises(BridgeProtocolError):
        decode_pairing_code(code, secret="wrong-secret")

    # Empty secret must be rejected on generation and strict verification
    with pytest.raises(BridgeProtocolError):
        generate_pairing_code("org-1", "https://stats.example.com/", "", 600)

    # Simulate a BormoSklad-issued pairing code with tid + url (peek without signature verification)
    sklad_payload = {
        "tid": "tenant-42",
        "url": "https://sklad.internal",
        "exp": int(time.time()) + 300,
    }
    b64 = base64.urlsafe_b64encode(json.dumps(sklad_payload).encode()).decode().rstrip("=")
    sklad_code = f"bbp_{b64}.deadbeef"
    with pytest.raises(BridgeProtocolError):
        decode_pairing_code(sklad_code)
    decoded_sklad = decode_pairing_code(sklad_code, verify_signature=False)
    assert decoded_sklad["tid"] == "tenant-42"
    assert decoded_sklad["url"] == "https://sklad.internal"


@pytest.mark.parametrize(
    "bad_url",
    [
        "",
        "file:///etc/passwd",
        "http://169.254.169.254/latest/meta-data",
        "http://[::ffff:169.254.169.254]/latest/meta-data",
        "http://0.0.0.0:8000",
        "http://metadata.google.internal/computeMetadata/v1",
        "https://user:pass@sklad.example.com",
        "https://sklad.example.com\nX-Injected: 1",
    ],
)
def test_validate_bridge_peer_url_blocks_unsafe_targets(bad_url: str) -> None:
    with pytest.raises(BridgeProtocolError):
        validate_bridge_peer_url(bad_url, allow_private=True)


def test_bridge_lifecycle_cogs_opex_and_zero_data_loss(monkeypatch: pytest.MonkeyPatch) -> None:
    import app.services.bridge_service as bridge_mod

    auth_invalidations = 0

    def fake_invalidate_auth() -> None:
        nonlocal auth_invalidations
        auth_invalidations += 1

    monkeypatch.setattr(bridge_mod, "invalidate_auth_cache", fake_invalidate_auth)

    ch = FakeClickHouse()
    conn_state: dict[str, Any] = {}
    fifo_rows: list[dict[str, Any]] = []

    def respond_conn(sql: str, _params: dict[str, Any]) -> list[dict[str, Any]] | None:
        if "FROM sys_bridge_connection" in sql:
            return [conn_state] if conn_state else []
        if "FROM dim_offer_cost FINAL" in sql and "source = 'bormosklad_fifo'" in sql:
            if "SELECT count()" in sql:
                return [{"count()": len(fifo_rows)}]
            return fifo_rows
        if "FROM dim_additional_expense FINAL" in sql and "source = 'bormosklad_opex'" in sql:
            return [{"count()": 1}]
        if "FROM dim_user FINAL" in sql:
            return [
                {
                    "user_id": "svc-1",
                    "name": "BormoSklad Bridge",
                    "email": "bormosklad-bridge@org-a.local",
                    "role": 1,
                    "organization_id": "org-a",
                    "is_active": 1,
                    "api_key_id": "bsk_1",
                    "api_key_hash": "hash",
                    "api_key_created_at": None,
                    "api_key_expires_at": None,
                    "api_key_revoked_at": None,
                    "created_at": None,
                    "updated_at": None,
                }
            ]
        return None

    ch.responders.append(respond_conn)

    settings = Settings(
        webhook_secret_key="super-secret-master-key",
        BORMO_BRIDGE_ALLOW_PRIVATE_TARGETS=True,
    )
    cache = MagicMock()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v2/integrations/bridge/connect":
            body = json.loads(request.content.decode("utf-8"))
            assert "peer_api_key" in body
            assert body["peer_organization_id"] == "org-a"
            assert "peer_base_url" in body
            return httpx.Response(
                200,
                json={
                    "bridge_token": "sklad-tok-1",
                    "hmac_secret": "shared-hmac-secret",
                    "tenant_id": "sklad-tenant-1",
                    "local_token_jti": "jti-1",
                    "linked_skus_count": 2,
                    "fbo_mirror_warehouses_count": 1,
                },
            )
        if request.url.path == "/api/v2/integrations/bridge/disconnect":
            return httpx.Response(200, json={"status": "disconnected"})
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    service = BridgeService(ch, settings, "org-a")

    status = service.connect(
        BridgeConnectRequest(peer_base_url="http://bormosklad.local:8000"),
        transport=transport,
    )
    assert auth_invalidations == 1

    # Capture written connection row
    conn_cmds = ch.commands_matching("INSERT INTO sys_bridge_connection")
    assert len(conn_cmds) == 1
    conn_state.update(conn_cmds[0][1])
    assert conn_state["status"] == "active"
    assert status is not None

    # Ingest COGS
    cogs_count = service.ingest_cogs_batch(
        [
            BridgeCogsPushItem(
                assortment_id="assort-1",
                offer_id="ART-100",
                cost_price_rub=250.5,
                replacement_cost_rub=290.0,
                erp_available_qty=12.0,
                erp_intransit_qty=5.0,
                effective_day=date(2026, 12, 1),
            ),
            BridgeCogsPushItem(
                assortment_id="assort-1",
                offer_id="ART-100",
                cost_price_rub=260.0,
                replacement_cost_rub=300.0,
                erp_available_qty=10.0,
                erp_intransit_qty=5.0,
                effective_day=date(2026, 12, 2),
            ),
        ],
        cache=cache,
    )
    assert cogs_count == 1
    assert cache.invalidate.call_count == 1
    cost_inserts = [ins for ins in ch.inserts if ins[0] == "dim_offer_cost"]
    hist_inserts = [ins for ins in ch.inserts if ins[0] == "dim_offer_cost_history"]
    assert len(cost_inserts) == 1
    assert len(hist_inserts) == 1
    assert cost_inserts[0][1][0][2] == 260.0
    assert cost_inserts[0][1][0][3] == 300.0
    assert cost_inserts[0][1][0][6] == "bormosklad_fifo"

    fifo_rows.append(
        {
            "offer_id": "ART-100",
            "cost_price_rub": 260.0,
            "replacement_cost_rub": 300.0,
            "erp_available_qty": 10.0,
            "erp_intransit_qty": 5.0,
            "assortment_id": "assort-1",
        }
    )

    # Ingest OPEX
    opex_count = service.ingest_opex_batch(
        [
            BridgeOpexPushItem(
                external_ref="sklad_opex_99",
                category="Аренда склада",
                amount_rub=45000.0,
                expense_date=date(2026, 12, 5),
                month="2026-12",
                description="Банковская выписка",
            )
        ],
        cache=cache,
    )
    assert opex_count == 1
    assert cache.invalidate.call_count == 2
    opex_inserts = [ins for ins in ch.inserts if ins[0] == "dim_additional_expense"]
    assert len(opex_inserts) == 1
    assert opex_inserts[0][1][0][0] == "sklad_opex_99"
    assert opex_inserts[0][1][0][7] == "bormosklad_opex"

    # Disconnect -> Zero Data Loss
    ch.inserts.clear()
    service.disconnect(notify_peer=True, cache=cache, transport=transport)
    assert auth_invalidations == 2
    assert cache.invalidate.call_count == 3
    snapshot_inserts = [ins for ins in ch.inserts if ins[0] == "dim_offer_cost"]
    assert len(snapshot_inserts) == 1
    assert snapshot_inserts[0][1][0][2] == 260.0
    assert snapshot_inserts[0][1][0][3] == 300.0
    assert snapshot_inserts[0][1][0][6] == "bormosklad_snapshot"
    # Service API key revoked
    assert any("INSERT INTO dim_user" in sql for sql, _ in ch.commands)


def test_bridge_http_hmac_endpoints() -> None:
    hmac_secret = "http-hmac-secret"
    master_key = "test-master-key"
    encrypted = encode_bridge_secrets(
        {"hmac_secret": hmac_secret, "sklad_bridge_token": "tok"},
        master_key,
    )
    ch = FakeClickHouse()
    ch.on(
        "FROM sys_bridge_connection",
        [
            {
                "organization_id": "org-a",
                "peer_product": "bormosklad",
                "peer_base_url": "http://sklad.local",
                "peer_tenant_id": "t1",
                "status": "active",
                "service_user_id": "svc-1",
                "encrypted_payload": encrypted,
                "sync_options_json": "{}",
                "linked_skus_count": 0,
                "fbo_mirror_warehouses_count": 0,
                "last_synced_at": None,
                "last_error": "",
                "revision": 1,
                "updated_at": None,
            }
        ],
    )
    settings = Settings(webhook_secret_key=master_key, BORMO_BRIDGE_ALLOW_PRIVATE_TARGETS=True)
    cache = MagicMock()

    app.dependency_overrides[get_ch_client] = lambda: ch
    app.dependency_overrides[get_app_settings] = lambda: settings
    app.dependency_overrides[get_query_cache] = lambda: cache
    try:
        with TestClient(app) as client:
            cogs_body = json.dumps(
                {
                    "organization_id": "org-a",
                    "items": [{"offer_id": "SKU-1", "cost_price_rub": 120.0}],
                }
            ).encode("utf-8")
            ts = int(time.time())
            sig = compute_bridge_signature(hmac_secret, ts, cogs_body)

            # Valid HMAC
            res = client.post(
                "/api/v1/bridge/cogs",
                content=cogs_body,
                headers={
                    "Content-Type": "application/json",
                    "X-Organization-Id": "org-a",
                    "X-BormoBridge-Timestamp": str(ts),
                    "X-BormoBridge-Signature": sig,
                },
            )
            assert res.status_code == 200
            assert res.json() == {"status": "ok", "ingested": 1}

            # Invalid HMAC -> 401
            bad_res = client.post(
                "/api/v1/bridge/opex",
                content=cogs_body,
                headers={
                    "Content-Type": "application/json",
                    "X-Organization-Id": "org-a",
                    "X-BormoBridge-Timestamp": str(ts),
                    "X-BormoBridge-Signature": "v1=" + ("0" * 64),
                },
            )
            assert bad_res.status_code == 401
    finally:
        app.dependency_overrides.clear()


def test_bridge_outbound_contracts_match_bormosklad() -> None:
    master_key = "test-master-key"
    encrypted = encode_bridge_secrets(
        {
            "hmac_secret": "hmac-secret-1",
            "sklad_bridge_token": "sklad-tok-1",
            "peer_tenant_id": "tenant-uuid-1",
        },
        master_key,
    )
    ch = FakeClickHouse()
    ch.on(
        "FROM sys_bridge_connection",
        [
            {
                "organization_id": "org-a",
                "peer_product": "bormosklad",
                "peer_base_url": "http://sklad.local",
                "peer_tenant_id": "tenant-uuid-1",
                "status": "active",
                "service_user_id": "svc-1",
                "encrypted_payload": encrypted,
                "sync_options_json": "{}",
                "linked_skus_count": 0,
                "fbo_mirror_warehouses_count": 0,
                "last_synced_at": None,
                "last_error": "",
                "revision": 1,
                "updated_at": None,
            }
        ],
    )
    ch.on(
        "FROM mrt_stock_daily",
        [
            {
                "offer_id": "ART-1",
                "marketplace": "wb",
                "account_id": "default",
                "qty": 14.0,
            }
        ],
    )
    ch.on(
        "FROM stg_sales",
        [
            {
                "offer_id": "ART-1",
                "qty_sold": 10,
                "qty_returned": 1,
                "gross_sales_rub": 1500.0,
                "commission_rub": 225.0,
            }
        ],
    )
    ch.on(
        "SELECT assortment_id FROM dim_offer_cost",
        [{"assortment_id": "assort-uuid-1"}],
    )

    recorded: list[tuple[str, Any, dict[str, str]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("x-tenant-id") == "tenant-uuid-1"
        payload = json.loads(request.content.decode("utf-8"))
        recorded.append((request.url.path, payload, dict(request.headers)))
        return httpx.Response(200, json={"status": "ok"})

    transport = httpx.MockTransport(handler)
    service = BridgeService(
        ch,
        Settings(webhook_secret_key=master_key, BORMO_BRIDGE_ALLOW_PRIVATE_TARGETS=True),
        "org-a",
    )

    # 1. FBO stocks -> JSON list with stock_qty
    pushed = service.push_fbo_stocks_to_sklad(transport=transport)
    assert pushed == 1
    fbo_path, fbo_payload, _ = recorded[-1]
    assert fbo_path == "/api/v2/integrations/bridge/fbo-stocks"
    assert isinstance(fbo_payload, list)
    assert fbo_payload[0]["offer_id"] == "ART-1"
    assert fbo_payload[0]["stock_qty"] == "14"
    assert fbo_payload[0]["external_warehouse_name"] == ""

    # 2. Realization report -> doc_date, no organization_id, exact line keys
    service.push_realization_to_sklad(
        BridgeRealizationPushRequest(
            marketplace="wb",
            account_id="default",
            date_from=date(2026, 12, 1),
            date_to=date(2026, 12, 10),
        ),
        transport=transport,
    )
    real_path, real_payload, _ = recorded[-1]
    assert real_path == "/api/v2/integrations/bridge/realization-report"
    assert "organization_id" not in real_payload
    assert real_payload["doc_date"] == "2026-12-10"
    line = real_payload["lines"][0]
    assert line["external_sku"] == "ART-1"
    assert line["qty_sold"] == "10"
    assert line["qty_returned"] == "1"
    assert line["gross_sales_minor"] == 15_000_000
    assert line["commission_minor"] == 2_250_000
    assert line["logistics_minor"] == 0
    # Verify stg_sales SQL uses price_gross/payout and enforces org isolation via dim_account
    stg_queries = [sql for sql, _ in ch.queries if "FROM stg_sales" in sql]
    assert stg_queries and "price_gross" in stg_queries[0] and "payout" in stg_queries[0]
    assert "dim_account" in stg_queries[0] and "organization_id" in stg_queries[0]
    # Verify FBO SQL uses per-account latest day CTE
    fbo_queries = [sql for sql, _ in ch.queries if "FROM mrt_stock_daily" in sql]
    assert fbo_queries and "GROUP BY s.marketplace, s.account_id" in fbo_queries[0]

    # 3. ERP drafts -> draft_type + lines
    service.create_erp_draft_in_sklad(
        BridgeErpDraftCreateRequest(
            draft_type="purchaseorder",
            offer_id="ART-1",
            quantity=25.0,
            price_rub=100.0,
        ),
        transport=transport,
    )
    draft_path, draft_payload, _ = recorded[-1]
    assert draft_path == "/api/v2/integrations/bridge/erp-drafts"
    assert draft_payload["draft_type"] == "purchaseorder"
    assert isinstance(draft_payload["lines"], list)
    assert draft_payload["lines"][0]["offer_id"] == "ART-1"
    assert draft_payload["lines"][0]["assortment_id"] == "assort-uuid-1"
    assert draft_payload["lines"][0]["price_minor"] == 1_000_000

    # 4. FBS stock delegation -> /fbs-stock-delegate with offer_id & target_qty
    service.delegate_fbs_stock_to_sklad(
        [{"sku": "ART-1", "stock": 42, "account_id": "acc-1"}],
        marketplace="ozon",
        transport=transport,
    )
    fbs_path, fbs_payload, _ = recorded[-1]
    assert fbs_path == "/api/v2/integrations/bridge/fbs-stock-delegate"
    assert fbs_payload == {
        "marketplace": "ozon",
        "account_id": "acc-1",
        "offer_id": "ART-1",
        "target_qty": 42,
    }


def test_bridge_hmac_rejects_paused_connection() -> None:
    hmac_secret = "http-hmac-secret"
    master_key = "test-master-key"
    encrypted = encode_bridge_secrets({"hmac_secret": hmac_secret}, master_key)
    ch = FakeClickHouse()
    ch.on(
        "FROM sys_bridge_connection",
        [
            {
                "organization_id": "org-a",
                "peer_product": "bormosklad",
                "peer_base_url": "http://sklad.local",
                "peer_tenant_id": "t1",
                "status": "paused",
                "service_user_id": "svc-1",
                "encrypted_payload": encrypted,
                "sync_options_json": "{}",
                "linked_skus_count": 0,
                "fbo_mirror_warehouses_count": 0,
                "last_synced_at": None,
                "last_error": "",
                "revision": 1,
                "updated_at": None,
            }
        ],
    )
    settings = Settings(webhook_secret_key=master_key, BORMO_BRIDGE_ALLOW_PRIVATE_TARGETS=True)
    app.dependency_overrides[get_ch_client] = lambda: ch
    app.dependency_overrides[get_app_settings] = lambda: settings
    app.dependency_overrides[get_query_cache] = lambda: MagicMock()
    try:
        with TestClient(app) as client:
            body = json.dumps(
                {"organization_id": "org-a", "items": [{"offer_id": "SKU-1", "cost_price_rub": 10}]}
            ).encode("utf-8")
            ts = int(time.time())
            sig = compute_bridge_signature(hmac_secret, ts, body)
            res = client.post(
                "/api/v1/bridge/cogs",
                content=body,
                headers={
                    "Content-Type": "application/json",
                    "X-Organization-Id": "org-a",
                    "X-BormoBridge-Timestamp": str(ts),
                    "X-BormoBridge-Signature": sig,
                },
            )
            assert res.status_code == 401
    finally:
        app.dependency_overrides.clear()


def test_bridge_opex_tombstones_and_month_drift() -> None:
    ch = FakeClickHouse()
    ch.on(
        "SELECT external_ref, month FROM dim_additional_expense",
        [{"external_ref": "sklad_moved", "month": date(2026, 11, 1)}],
    )
    service = BridgeService(
        ch,
        Settings(webhook_secret_key="k", BORMO_BRIDGE_ALLOW_PRIVATE_TARGETS=True),
        "org-a",
    )
    cache = MagicMock()
    count = service.ingest_opex_batch(
        [
            BridgeOpexPushItem(
                external_ref="sklad_deleted",
                category="Аренда",
                amount_rub=0.0,
                expense_date=date(2026, 12, 1),
                month="2026-12",
                description="Отменено",
                is_deleted=True,
            ),
            BridgeOpexPushItem(
                external_ref="sklad_moved",
                category="Аренда",
                amount_rub=15000.0,
                expense_date=date(2026, 12, 2),
                month="2026-12",
                description="Перенесено в декабрь",
                is_deleted=False,
            ),
        ],
        cache=cache,
    )
    assert count == 2
    delete_cmds = ch.commands_matching("ALTER TABLE dim_additional_expense DELETE")
    assert len(delete_cmds) == 2
    assert any("sklad_deleted" in str(params) for _, params in delete_cmds)
    assert any("sklad_moved" in str(params) for _, params in delete_cmds)
    opex_inserts = [ins for ins in ch.inserts if ins[0] == "dim_additional_expense"]
    assert len(opex_inserts) == 1
    assert len(opex_inserts[0][1]) == 1
    assert opex_inserts[0][1][0][0] == "sklad_moved"


def test_bridge_hmac_replay_is_rejected_and_batch_fbs_uses_single_call() -> None:
    hmac_secret = "replay-hmac-secret"
    master_key = "test-master-key"
    encrypted = encode_bridge_secrets(
        {
            "hmac_secret": hmac_secret,
            "sklad_bridge_token": "tok-1",
            "peer_tenant_id": "t-1",
        },
        master_key,
    )
    ch = FakeClickHouse()
    ch.on(
        "FROM sys_bridge_connection",
        [
            {
                "organization_id": "org-replay",
                "peer_product": "bormosklad",
                "peer_base_url": "http://sklad.local",
                "peer_tenant_id": "t-1",
                "status": "active",
                "service_user_id": "svc-1",
                "encrypted_payload": encrypted,
                "sync_options_json": "{}",
                "linked_skus_count": 0,
                "fbo_mirror_warehouses_count": 0,
                "last_synced_at": None,
                "last_error": "",
                "revision": 1,
                "updated_at": None,
            }
        ],
    )
    settings = Settings(webhook_secret_key=master_key, BORMO_BRIDGE_ALLOW_PRIVATE_TARGETS=True)
    app.dependency_overrides[get_ch_client] = lambda: ch
    app.dependency_overrides[get_app_settings] = lambda: settings
    app.dependency_overrides[get_query_cache] = lambda: MagicMock()
    try:
        with TestClient(app) as client:
            body = json.dumps(
                {
                    "organization_id": "org-replay",
                    "items": [{"offer_id": "SKU-R1", "cost_price_rub": 50.0}],
                }
            ).encode("utf-8")
            ts = int(time.time())
            sig = compute_bridge_signature(hmac_secret, ts, body)
            hdrs = {
                "Content-Type": "application/json",
                "X-Organization-Id": "org-replay",
                "X-BormoBridge-Timestamp": str(ts),
                "X-BormoBridge-Signature": sig,
            }
            first = client.post("/api/v1/bridge/cogs", content=body, headers=hdrs)
            assert first.status_code == 200
            replay = client.post("/api/v1/bridge/cogs", content=body, headers=hdrs)
            assert replay.status_code == 401
    finally:
        app.dependency_overrides.clear()

    # Multi-item FBS delegation uses 1 batch call instead of N*3 calls
    calls: list[tuple[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.url.path, json.loads(request.content.decode("utf-8"))))
        return httpx.Response(200, json={"status": "queued", "channels": 1})

    svc = BridgeService(ch, settings, "org-replay")
    res = svc.delegate_fbs_stock_to_sklad(
        [{"sku": "A1", "stock": 5}, {"sku": "A2", "stock": 10}],
        transport=httpx.MockTransport(handler),
    )
    assert res == {"status": "delegated", "delegated": 6}
    assert len(calls) == 1
    assert calls[0][0] == "/api/v2/integrations/bridge/fbs-stock-delegate-batch"
    assert len(calls[0][1]) == 6


def test_bridge_pim_cards_unmatched_skus_ping_and_multiline_drafts() -> None:
    from app.models.bridge import BridgeErpDraftLineRequest

    master_key = "test-master-key"
    encrypted = encode_bridge_secrets(
        {"hmac_secret": "h-sec", "sklad_bridge_token": "tok-1", "peer_tenant_id": "t-1"},
        master_key,
    )
    ch = FakeClickHouse()
    ch.on(
        "FROM sys_bridge_connection",
        [
            {
                "organization_id": "org-3",
                "peer_product": "bormosklad",
                "peer_base_url": "http://sklad.local",
                "peer_tenant_id": "t-1",
                "status": "active",
                "service_user_id": "svc-1",
                "encrypted_payload": encrypted,
                "sync_options_json": "{}",
                "linked_skus_count": 0,
                "fbo_mirror_warehouses_count": 0,
                "last_synced_at": None,
                "last_error": "",
                "revision": 1,
                "updated_at": None,
            }
        ],
    )
    ch.on(
        "FROM dim_product AS p FINAL",
        [
            {
                "marketplace": "wb",
                "offer_id": "UNLINKED-1",
                "external_product_id": "999",
                "barcode": "4600000000001",
                "title": "Товар 1",
            }
        ],
    )
    ch.on(
        "SELECT offer_id, assortment_id FROM dim_offer_cost",
        [
            {"offer_id": "SKU-A", "assortment_id": "aid-a"},
            {"offer_id": "SKU-B", "assortment_id": "aid-b"},
        ],
    )
    svc = BridgeService(
        ch,
        Settings(webhook_secret_key=master_key, BORMO_BRIDGE_ALLOW_PRIVATE_TARGETS=True),
        "org-3",
    )

    cards = svc.list_catalog_cards()
    assert len(cards) == 1 and cards[0]["offer_id"] == "UNLINKED-1"

    unmatched = svc.list_unmatched_skus()
    assert len(unmatched) == 1 and unmatched[0]["offer_id"] == "UNLINKED-1"

    ping_res = svc.ping_peer(
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(200, json={"product": "bormosklad", "bridge_protocol": "v1"})
        )
    )
    assert ping_res["ok"] is True
    assert ping_res["peer"]["product"] == "bormosklad"

    # Multi-line move draft with target_wh_id
    captured: list[dict[str, Any]] = []

    def draft_handler(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(201, json={"status": "created", "id": "doc-1"})

    svc.create_erp_draft_in_sklad(
        BridgeErpDraftCreateRequest(
            draft_type="move",
            target_wh_id="wh-target-1",
            lines=[
                BridgeErpDraftLineRequest(offer_id="SKU-A", quantity=5, price_rub=100),
                BridgeErpDraftLineRequest(offer_id="SKU-B", quantity=3, price_rub=200),
            ],
        ),
        transport=httpx.MockTransport(draft_handler),
    )
    assert len(captured) == 1
    assert captured[0]["draft_type"] == "move"
    assert captured[0]["target_wh_id"] == "wh-target-1"
    assert len(captured[0]["lines"]) == 2
    assert captured[0]["lines"][0]["assortment_id"] == "aid-a"
    assert captured[0]["lines"][1]["assortment_id"] == "aid-b"

    # productiontask without plan_id must raise BridgeProtocolError
    with pytest.raises(BridgeProtocolError, match="plan_id"):
        svc.create_erp_draft_in_sklad(
            BridgeErpDraftCreateRequest(draft_type="productiontask", offer_id="SKU-A", quantity=2),
            transport=httpx.MockTransport(draft_handler),
        )


def test_bridge_blocks_dns_rebinding_and_defaults_private_false(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import socket

    from common.bridge import resolve_bridge_peer_url
    from common.url_safety import pinned_request

    assert Settings(webhook_secret_key="x" * 32).bridge_allow_private_targets is False

    # Even with allow_private=True, DNS resolving to cloud metadata or 0.0.0.0/8 is blocked.
    def fake_getaddrinfo(host: str, port: int, **_: Any) -> list[Any]:
        if "nip.io" in host:
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", port))]
        if "zero.test" in host:
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("0.1.2.3", port))]
        if "mapped.test" in host:
            return [
                (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("::ffff:169.254.169.254", port, 0, 0))
            ]
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)

    for bad_url in (
        "https://169.254.169.254.nip.io/api",
        "http://zero.test:8000",
        "https://mapped.test/api",
    ):
        with pytest.raises(BridgeProtocolError):
            resolve_bridge_peer_url(bad_url, allow_private=True, resolve=True)

    target = resolve_bridge_peer_url("https://sklad.example.com", allow_private=False, resolve=True)
    assert target.addresses == ("93.184.216.34",)
    pinned_url, host_hdr, exts = pinned_request(
        f"{target.url}/api/v2/integrations/bridge/cogs", target.addresses[0]
    )
    assert pinned_url == "https://93.184.216.34/api/v2/integrations/bridge/cogs"
    assert host_hdr == "sklad.example.com"
    assert exts == {"sni_hostname": "sklad.example.com"}
