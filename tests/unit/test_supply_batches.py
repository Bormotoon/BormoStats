"""Unit tests for supply batches, Landed Cost, BormoBridge pull, RBAC, XLSX, and parity."""

from __future__ import annotations

import base64
import io
import json
import zipfile
from collections.abc import Iterator
from datetime import date
from typing import Any

import httpx
import pytest
from app.api.v1 import economics as economics_api
from app.api.v1 import pnl as pnl_api
from app.api.v1 import supplies as supplies_api
from app.core.auth import ROLE_SCOPES, AuthContext, AuthMethod
from app.core.config import Settings
from app.core.deps import get_app_settings, get_ch_client, get_query_cache
from app.main import (
    account_access_exception_handler,
    http_exception_handler,
    request_validation_exception_handler,
)
from app.models.organization import OrgMemberRole
from app.models.supplies import (
    OrgAccountingSettingsUpdate,
    SupplyBatchCreate,
    SupplyBatchUpdate,
)
from app.services.article_economics_service import ArticleEconomicsService
from app.services.bridge_service import BridgeService
from app.services.daily_pnl_service import DailyPnlService
from app.services.pnl_service import PnlService
from app.services.supply_batch_service import SupplyBatchService, _build_xlsx_stdlib
from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.testclient import TestClient
from starlette.exceptions import HTTPException as StarletteHTTPException

from common.bridge import BridgeProtocolError, encode_bridge_secrets
from tests.fakes import FakeClickHouse


def _make_test_app() -> FastAPI:
    test_app = FastAPI()
    test_app.add_exception_handler(RequestValidationError, request_validation_exception_handler)  # type: ignore[arg-type]
    test_app.add_exception_handler(StarletteHTTPException, http_exception_handler)  # type: ignore[arg-type]
    test_app.add_exception_handler(Exception, account_access_exception_handler)  # type: ignore[arg-type]
    test_app.include_router(supplies_api.router, prefix="/api/v1")
    test_app.include_router(economics_api.router, prefix="/api/v1")
    test_app.include_router(pnl_api.router, prefix="/api/v1")
    return test_app


class InMemorySupplyCH(FakeClickHouse):
    """ClickHouse fake backing dim_supply_batch and dim_org_accounting_settings in memory."""

    def __init__(self, *, accounts: list[tuple[str, str]] | None = None) -> None:
        super().__init__()
        self.batches: dict[str, dict[str, Any]] = {}
        self.settings_rows: dict[str, dict[str, Any]] = {}
        self.accounts = accounts or [("wb", "wb-1"), ("ozon", "oz-1"), ("ym", "ym-1")]
        self.responders.append(self._respond)

    def _respond(self, sql: str, params: dict[str, Any]) -> list[dict[str, Any]] | None:
        if (
            sql.lstrip().startswith("SELECT marketplace, account_id FROM dim_account")
            or sql.lstrip().startswith("SELECT marketplace,account_id FROM dim_account")
            or sql.lstrip().startswith("SELECT count() FROM dim_account")
        ):
            mp = params.get("mp", "")
            aid = params.get("aid", "")
            matched = [
                {"marketplace": m, "account_id": a}
                for m, a in self.accounts
                if (not mp or m == mp) and (not aid or a == aid)
            ]
            if "count()" in sql:
                return [{"count()": len(matched)}]
            return matched
        if "FROM dim_org_accounting_settings" in sql:
            oid = params.get("oid", "default")
            row = self.settings_rows.get(oid)
            return [row] if row else []
        if "FROM dim_supply_batch" in sql:
            oid = params.get("oid", "default")
            bid = params.get("bid")
            rows = [
                r
                for r in self.batches.values()
                if r["organization_id"] == oid
                and r["is_deleted"] == 0
                and (bid is None or r["batch_id"] == bid)
            ]
            rows.sort(key=lambda r: (r["batch_date"], r["batch_id"]))
            return rows
        return None

    def insert(
        self,
        table: str,
        data: Any,
        column_names: Any = (),
        **kwargs: Any,
    ) -> None:
        super().insert(table, data, column_names, **kwargs)
        cols = list(column_names)
        for row_vals in data:
            rec = dict(zip(cols, row_vals, strict=True))
            if table == "dim_org_accounting_settings":
                self.settings_rows[rec["organization_id"]] = rec
            elif table == "dim_supply_batch":
                self.batches[rec["batch_id"]] = rec

    def command(self, sql: str, parameters: dict[str, Any] | None = None, **kwargs: Any) -> None:
        super().command(sql, parameters, **kwargs)
        params = parameters or {}
        if "ALTER TABLE dim_supply_batch DELETE" in sql:
            bid = params.get("bid")
            old_ym = params.get("old_ym")
            if bid in self.batches:
                cur_ym = int(self.batches[bid]["batch_date"].strftime("%Y%m"))
                if old_ym is None or cur_ym == old_ym:
                    del self.batches[bid]


def _ctx(role: OrgMemberRole, org: str = "org-a") -> AuthContext:
    return AuthContext(
        principal_id="u-1",
        organization_id=org,
        role=role,
        auth_method=AuthMethod.user_key,
        scopes=ROLE_SCOPES[role],
    )


@pytest.fixture
def supplies_client(
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[tuple[TestClient, InMemorySupplyCH]]:
    import app.core.auth as auth_module

    test_app = _make_test_app()
    ch = InMemorySupplyCH()
    test_app.dependency_overrides[get_ch_client] = lambda: ch
    test_app.dependency_overrides[get_query_cache] = lambda: None
    test_app.dependency_overrides[get_app_settings] = lambda: Settings(
        webhook_secret_key="test-secret-key",
        bridge_allow_private_targets=True,
    )
    orig_resolve = auth_module.resolve_auth_context
    try:
        with TestClient(test_app) as client:
            yield client, ch
    finally:
        auth_module.resolve_auth_context = orig_resolve
        test_app.dependency_overrides.clear()


def test_supplies_rbac_and_401_precedence(
    supplies_client: tuple[TestClient, InMemorySupplyCH],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.core.auth as auth_module

    client, _ch = supplies_client
    endpoints = [
        ("GET", "/api/v1/supplies/settings"),
        ("PUT", "/api/v1/supplies/settings"),
        ("GET", "/api/v1/supplies/batches"),
        ("POST", "/api/v1/supplies/batches"),
        ("PATCH", "/api/v1/supplies/batches/b1"),
        ("DELETE", "/api/v1/supplies/batches/b1"),
        ("POST", "/api/v1/supplies/batches/import"),
        ("POST", "/api/v1/supplies/batches/sync-bridge"),
        ("GET", "/api/v1/supplies/export.xlsx"),
    ]
    # Unauthenticated calls with empty JSON body MUST return 401 before 422 validation
    for method, path in endpoints:
        resp = client.request(method, path, json={})
        assert resp.status_code == 401, (method, path, resp.text)

    def set_role(role: OrgMemberRole) -> None:
        monkeypatch.setattr(
            auth_module, "resolve_auth_context", lambda *a, **k: _ctx(role, "org-a")
        )

    # Viewer / Analyst -> 403 on all GET and mutating endpoints
    for low_role in (OrgMemberRole.viewer, OrgMemberRole.analyst):
        set_role(low_role)
        for method, path in endpoints:
            resp = client.request(
                method,
                path,
                headers={"X-API-Key": "k"},
                json={"offer_id": "A1", "batch_date": "2026-11-01", "qty_initial": 5},
            )
            assert resp.status_code == 403, (low_role, method, path, resp.text)

    # Manager -> 200 on GET, 403 on mutating
    set_role(OrgMemberRole.manager)
    assert client.get("/api/v1/supplies/settings", headers={"X-API-Key": "k"}).status_code == 200
    assert client.get("/api/v1/supplies/batches", headers={"X-API-Key": "k"}).status_code == 200
    assert client.get("/api/v1/supplies/export.xlsx", headers={"X-API-Key": "k"}).status_code == 200
    for method, path in (
        ("PUT", "/api/v1/supplies/settings"),
        ("POST", "/api/v1/supplies/batches"),
        ("PATCH", "/api/v1/supplies/batches/b1"),
        ("DELETE", "/api/v1/supplies/batches/b1"),
        ("POST", "/api/v1/supplies/batches/import"),
        ("POST", "/api/v1/supplies/batches/sync-bridge"),
    ):
        resp = client.request(
            method,
            path,
            headers={"X-API-Key": "k"},
            json={"offer_id": "A1", "batch_date": "2026-11-01", "qty_initial": 5},
        )
        assert resp.status_code == 403, (method, path, resp.text)

    # Admin -> full CRUD + validation checks + cross-tenant protection
    set_role(OrgMemberRole.admin)
    r_bad_qty = client.post(
        "/api/v1/supplies/batches",
        headers={"X-API-Key": "k"},
        json={"offer_id": "A1", "batch_date": "2026-11-01", "qty_initial": 0},
    )
    assert r_bad_qty.status_code == 422

    r_bad_rem = client.post(
        "/api/v1/supplies/batches",
        headers={"X-API-Key": "k"},
        json={
            "offer_id": "A1",
            "batch_date": "2026-11-01",
            "qty_initial": 10,
            "qty_remaining": 11,
        },
    )
    assert r_bad_rem.status_code == 422

    # Cross-tenant account_id -> 403
    r_foreign = client.post(
        "/api/v1/supplies/batches",
        headers={"X-API-Key": "k"},
        json={
            "marketplace": "ozon",
            "account_id": "other-org-acc",
            "offer_id": "A1",
            "batch_date": "2026-11-01",
            "qty_initial": 5,
        },
    )
    assert r_foreign.status_code == 403


def test_supply_batch_crud_partition_move_and_xlsx_export() -> None:
    ch = InMemorySupplyCH()
    svc = SupplyBatchService(ch, "org-a")  # type: ignore[arg-type]

    assert svc.get_settings().cogs_method == "flat"
    updated_s = svc.update_settings(
        OrgAccountingSettingsUpdate(cogs_method="fifo", ebitda_multiplier=3.5, headcount=4)
    )
    assert updated_s.cogs_method == "fifo"
    assert updated_s.ebitda_multiplier == 3.5
    assert updated_s.headcount == 4

    b = svc.create_batch(
        SupplyBatchCreate(
            marketplace="ozon",
            account_id="oz-1",
            product_id="2001",
            offer_id="OZ-1",
            batch_date=date(2026, 10, 15),
            stage="own_warehouse",
            qty_initial=10,
            purchase_rub=1000.0,
            inbound_logistics_rub=150.0,
            fulfillment_rub=50.0,
            packaging_rub=30.0,
            other_cost_rub=25.0,
        )
    )
    # (1000 + 150 + 50 + 30 + 25) / 10 = 125.50
    assert b.unit_landed_cost_rub == 125.5
    assert b.qty_remaining == 10.0

    # Partial write-off + cross-month partition move deletes old YYYY-MM row
    moved = svc.update_batch(
        b.batch_id,
        SupplyBatchUpdate(batch_date=date(2026, 11, 2), qty_remaining=6.0, stage="mp_warehouse"),
    )
    assert moved is not None
    assert moved.qty_remaining == 6.0
    assert moved.remaining_value_rub == 753.0
    del_cmds = ch.commands_matching("ALTER TABLE dim_supply_batch DELETE")
    assert len(del_cmds) == 1
    assert del_cmds[0][1]["old_ym"] == 202610

    # Import CSV + XLSX
    csv_res = svc.import_batches(
        supplies_api.SupplyBatchImportRequest(
            csv_text=(
                "offer_id;batch_date;qty_initial;purchase_rub;inbound_logistics_rub;marketplace\n"
                "YM-1;2026-11-05;5;500;50;ym\n"
                "WB-1;2026-11-06;4;400;40;wb\n"
            )
        )
    )
    assert csv_res.imported == 2
    assert csv_res.skipped == 0

    xlsx_bytes = _build_xlsx_stdlib(
        [
            (
                "Sheet1",
                [
                    ["offer_id", "batch_date", "qty_initial", "purchase_rub", "marketplace"],
                    ["ALL-1", "2026-11-07", 8, 800, "*"],
                ],
            )
        ]
    )
    xlsx_res = svc.import_batches(
        supplies_api.SupplyBatchImportRequest(
            xlsx_base64=base64.b64encode(xlsx_bytes).decode("ascii")
        )
    )
    assert xlsx_res.imported == 1

    # Export multi-sheet XLSX and verify zero WB terminology leakage on non-WB filtered export
    oz_xlsx = svc.export_xlsx(marketplace="ozon")
    with zipfile.ZipFile(io.BytesIO(oz_xlsx)) as zf:
        wb_xml = zf.read("xl/workbook.xml").decode("utf-8")
        assert "Партии поставок" in wb_xml
        assert "Сводка по этапам" in wb_xml
        assert "Настройки учёта" in wb_xml
        sheet1_xml = zf.read("xl/worksheets/sheet1.xml").decode("utf-8")
        assert "Wildberries" not in sheet1_xml
        assert "СПП WB" not in sheet1_xml
        assert "Склад МП" in sheet1_xml


def test_bridge_pull_batches_and_cogs_fallback() -> None:
    ch = InMemorySupplyCH()
    settings = Settings(
        webhook_secret_key="test-secret-key",
        bridge_allow_private_targets=True,
    )
    bridge = BridgeService(ch, settings, "org-a")  # type: ignore[arg-type]

    # Inactive bridge -> BridgeProtocolError
    with pytest.raises(BridgeProtocolError):
        bridge.pull_batches_from_sklad()

    enc = encode_bridge_secrets(
        {"sklad_bridge_token": "tok-1", "hmac_secret": "hmac-1", "peer_tenant_id": "t-1"},
        settings.webhook_secret_key,
    )
    conn_row = {
        "organization_id": "org-a",
        "peer_product": "bormosklad",
        "peer_base_url": "https://sklad.example.com",
        "peer_tenant_id": "t-1",
        "status": "active",
        "service_user_id": "u-svc",
        "encrypted_payload": enc,
        "sync_options_json": "{}",
        "linked_skus_count": 1,
        "fbo_mirror_warehouses_count": 0,
        "last_synced_at": None,
        "last_error": "",
        "revision": 1,
    }
    ch.responders.append(
        lambda sql, _p: [conn_row] if "FROM sys_bridge_connection" in sql else None
    )

    # 1) Peer supports /batches and sends marketplace="*"
    def handler_batches(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/batches"):
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "batch_id": "sk-1",
                            "offer_id": "SHARED-1",
                            "marketplace": "*",
                            "batch_date": "2026-11-01",
                            "stage": "own_warehouse",
                            "qty_initial": 12,
                            "qty_remaining": 10,
                            "purchase_rub": 1200,
                            "inbound_logistics_rub": 120,
                        }
                    ]
                },
            )
        return httpx.Response(404)

    res1 = bridge.pull_batches_from_sklad(transport=httpx.MockTransport(handler_batches))
    assert res1["synced"] == 1
    assert res1["created"] == 1
    assert res1["updated"] == 0
    saved = next(iter(ch.batches.values()))
    assert saved["marketplace"] == ""  # "*" normalized to ""
    assert saved["unit_landed_cost_rub"] == 110.0

    # Idempotent re-sync updates existing row
    res2 = bridge.pull_batches_from_sklad(transport=httpx.MockTransport(handler_batches))
    assert res2["created"] == 0
    assert res2["updated"] == 1

    # 2) Peer returns 404 on /batches -> fallback to /cogs
    def handler_cogs_fallback(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/batches"):
            return httpx.Response(404)
        if request.url.path.endswith("/cogs"):
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "offer_id": "COGS-1",
                            "marketplace": "*",
                            "cost_price_rub": 200.0,
                            "erp_available_qty": 7,
                            "erp_intransit_qty": 3,
                            "effective_day": "2026-11-02",
                        }
                    ]
                },
            )
        return httpx.Response(404)

    res3 = bridge.pull_batches_from_sklad(transport=httpx.MockTransport(handler_cogs_fallback))
    assert res3["synced"] == 2
    assert res3["created"] == 2


class _ParityBatchCH(InMemorySupplyCH):
    """Full 3-marketplace mock supporting Economics, PNL, and DailyPnl in flat/fifo/wa modes."""

    def __init__(self) -> None:
        super().__init__(accounts=[("wb", "wb-1"), ("ozon", "oz-1"), ("ym", "ym-1")])
        self.batch_queries = 0
        self.responders.insert(0, self._respond_analytics)

    def _respond_analytics(self, sql: str, params: dict[str, Any]) -> list[dict[str, Any]] | None:
        if "FROM dim_supply_batch" in sql:
            self.batch_queries += 1
            return None

        if "FROM dim_product" in sql:
            if "AS cost" in sql:
                return [{"product_id": "2001", "cost": 500.0, "is_confirmed_zero": 0}]
            return [
                {
                    "marketplace": "wb",
                    "account_id": "wb-1",
                    "product_id": "1001",
                    "pid": "1001",
                    "offer_id": "WB-1",
                    "title": "WB Item",
                    "image_url": "",
                },
                {
                    "marketplace": "ozon",
                    "account_id": "oz-1",
                    "product_id": "2001",
                    "pid": "2001",
                    "offer_id": "OZ-1",
                    "title": "Ozon Item",
                    "image_url": "",
                },
                {
                    "marketplace": "ym",
                    "account_id": "ym-1",
                    "product_id": "3001",
                    "pid": "3001",
                    "offer_id": "YM-1",
                    "title": "YM Item",
                    "image_url": "",
                },
            ]

        if "FROM v_offer_cost" in sql:
            return [
                {
                    "marketplace": "wb",
                    "account_id": "wb-1",
                    "product_id": "1001",
                    "cost_price_rub": 500.0,
                },
                {
                    "marketplace": "ozon",
                    "account_id": "oz-1",
                    "product_id": "2001",
                    "cost_price_rub": 500.0,
                },
                {
                    "marketplace": "ym",
                    "account_id": "ym-1",
                    "product_id": "3001",
                    "cost_price_rub": 500.0,
                },
            ]

        if "FROM dim_offer_cost FINAL" in sql:
            return [
                {"offer_id": "WB-1", "cost_price_rub": 500.0, "is_confirmed_zero": 0},
                {"offer_id": "OZ-1", "cost_price_rub": 500.0, "is_confirmed_zero": 0},
                {"offer_id": "YM-1", "cost_price_rub": 500.0, "is_confirmed_zero": 0},
            ]

        if "FROM mrt_stock_daily" in sql or "FROM mrt_ads_daily" in sql:
            return []

        if "FROM raw_wb_sales_report FINAL" in sql:
            if "retail_base" in sql:
                return []
            return [
                {
                    "day": date(2026, 12, 2),
                    "account_id": "wb-1",
                    "payload": json.dumps(
                        {
                            "nm_id": "1001",
                            "sa_name": "WB-1",
                            "srid": "wb-s-1",
                            "rrd_id": 1,
                            "doc_type_name": "Продажа",
                            "supplier_oper_name": "Продажа",
                            "quantity": 3,
                            "retail_price_withdisc_rub": "1000",
                            "retail_amount": "1000",
                            "ppvz_for_pay": "900",
                        }
                    ),
                },
                {
                    "day": date(2026, 12, 4),
                    "account_id": "wb-1",
                    "payload": json.dumps(
                        {
                            "nm_id": "1001",
                            "sa_name": "WB-1",
                            "srid": "wb-s-1",
                            "rrd_id": 2,
                            "doc_type_name": "Возврат",
                            "supplier_oper_name": "Возврат",
                            "quantity": 1,
                            "retail_price_withdisc_rub": "1000",
                            "retail_amount": "1000",
                            "ppvz_for_pay": "900",
                        }
                    ),
                },
            ]

        if "FROM raw_ozon_cis_buyouts FINAL" in sql:
            return [
                {
                    "account_id": "oz-1",
                    "day": date(2026, 12, 3),
                    "sku": "2001",
                    "offer_id": "OZ-1",
                    "product_name": "Ozon Item",
                    "seller_price": 1000.0,
                    "quantity": 2,
                    "amount": 1800.0,
                    "payload": json.dumps(
                        {
                            "products": [
                                {
                                    "sku": "2001",
                                    "posting_number": "cis-1",
                                    "offer_id": "OZ-1",
                                    "name": "Ozon Item",
                                    "quantity": 2,
                                    "seller_price_per_instance": 1000,
                                    "amount": 1800,
                                }
                            ]
                        }
                    ),
                    "posting_number": "cis-1",
                    "commission": 200.0,
                    "payout": 1800.0,
                }
            ]

        if "FROM raw_ym_offer_mappings FINAL" in sql:
            return [{"account_id": "ym-1", "offer_id": "YM-1", "market_sku": 3001}]

        if "FROM stg_sales AS s FINAL" in sql:
            if "os_qty" in sql:
                return [
                    {
                        "day": date(2026, 12, 5),
                        "account_id": "ym-1",
                        "order_id": "ym-ord-1",
                        "offer_id": "YM-1",
                        "product_id": "3001",
                        "is_return": 0,
                        "qty": 2,
                        "price_gross": 1000.0,
                        "eff_buyer_price": 950.0,
                        "os_qty": 2,
                        "os_rev_share": 1.0,
                        "os_fee": 100.0,
                        "os_acquiring": 20.0,
                        "os_logistics": 50.0,
                        "os_comm_arr": "[]",
                        "commission_pct": None,
                        "acquiring_rub": None,
                        "logistics_rub": None,
                    }
                ]
            mp_filter = params.get("mp", "")
            rows = [
                {
                    "day": date(2026, 12, 2),
                    "marketplace": "wb",
                    "account_id": "wb-1",
                    "product_id": "1001",
                    "offer_id": "WB-1",
                    "order_id": "wb-s-1",
                    "is_return": 0,
                    "qty": 3,
                    "flat_cost": 500.0,
                    "sales_revenue": 3000.0,
                    "returns_amount": 0.0,
                    "net_buyer_revenue": 3000.0,
                    "missing_buyer": 0,
                    "payout_after_commission": 2700.0,
                    "cogs": 1500.0,
                    "missing_costs": 0,
                },
                {
                    "day": date(2026, 12, 4),
                    "marketplace": "wb",
                    "account_id": "wb-1",
                    "product_id": "1001",
                    "offer_id": "WB-1",
                    "order_id": "wb-s-1",
                    "is_return": 1,
                    "qty": 1,
                    "flat_cost": 500.0,
                    "sales_revenue": 0.0,
                    "returns_amount": 1000.0,
                    "net_buyer_revenue": -1000.0,
                    "missing_buyer": 0,
                    "payout_after_commission": -900.0,
                    "cogs": -500.0,
                    "missing_costs": 0,
                },
                {
                    "day": date(2026, 12, 5),
                    "marketplace": "ym",
                    "account_id": "ym-1",
                    "product_id": "3001",
                    "offer_id": "YM-1",
                    "order_id": "ym-ord-1",
                    "is_return": 0,
                    "qty": 2,
                    "flat_cost": 500.0,
                    "sales_revenue": 2000.0,
                    "returns_amount": 0.0,
                    "net_buyer_revenue": 1900.0,
                    "missing_buyer": 0,
                    "payout_after_commission": 1830.0,
                    "cogs": 1000.0,
                    "missing_costs": 0,
                },
            ]
            return [r for r in rows if not mp_filter or r["marketplace"] == mp_filter]

        if "FROM mrt_pnl_monthly" in sql:
            return [
                {
                    "month": date(2026, 12, 1),
                    "organization_id": "org-a",
                    "marketplace": "wb",
                    "account_id": "wb-1",
                    "revenue_rub": 3000.0,
                    "commission_rub": 300.0,
                    "logistics_rub": 0.0,
                    "returns_cost_rub": 1000.0,
                    "storage_rub": 0.0,
                    "other_costs_rub": 0.0,
                    "net_accrued_rub": 1800.0,
                    "cogs_rub": 1000.0,  # net 2 units * 500 flat
                    "gross_profit_rub": 800.0,
                    "ad_cost_rub": 0.0,
                    "additional_expenses_rub": 0.0,
                    "operating_profit_rub": 800.0,
                    "ebitda_rub": 800.0,
                    "net_profit_rub": 800.0,
                    "margin_pct": 40.0,
                },
                {
                    "month": date(2026, 12, 1),
                    "organization_id": "org-a",
                    "marketplace": "ozon",
                    "account_id": "oz-1",
                    "revenue_rub": 0.0,
                    "commission_rub": 0.0,
                    "logistics_rub": 0.0,
                    "returns_cost_rub": 0.0,
                    "storage_rub": 0.0,
                    "other_costs_rub": 0.0,
                    "net_accrued_rub": 0.0,
                    "cogs_rub": 0.0,  # +1000 added by _apply_cis
                    "gross_profit_rub": 0.0,
                    "ad_cost_rub": 0.0,
                    "additional_expenses_rub": 0.0,
                    "operating_profit_rub": 0.0,
                    "ebitda_rub": 0.0,
                    "net_profit_rub": 0.0,
                    "margin_pct": 0.0,
                },
                {
                    "month": date(2026, 12, 1),
                    "organization_id": "org-a",
                    "marketplace": "ym",
                    "account_id": "ym-1",
                    "revenue_rub": 2000.0,
                    "commission_rub": 100.0,
                    "logistics_rub": 70.0,
                    "returns_cost_rub": 0.0,
                    "storage_rub": 0.0,
                    "other_costs_rub": 0.0,
                    "net_accrued_rub": 1830.0,
                    "cogs_rub": 1000.0,  # 2 * 500 flat
                    "gross_profit_rub": 830.0,
                    "ad_cost_rub": 0.0,
                    "additional_expenses_rub": 0.0,
                    "operating_profit_rub": 830.0,
                    "ebitda_rub": 830.0,
                    "net_profit_rub": 830.0,
                    "margin_pct": 41.5,
                },
            ]

        if "FROM mrt_finance_daily" in sql:
            if "AS adjustment" in sql:
                return []
            if "total_net_accrued" in sql:
                if "marketplace = 'wb'" in sql:
                    return [
                        {
                            "account_id": "wb-1",
                            "total_net_accrued": 1800.0,
                            "fin_days": 10,
                            "last_day": date(2026, 12, 10),
                        }
                    ]
                if "marketplace = 'ym'" in sql:
                    return [
                        {
                            "account_id": "ym-1",
                            "total_net_accrued": 1830.0,
                            "fin_days": 10,
                            "last_day": date(2026, 12, 10),
                        }
                    ]
                return []
            mp_f = params.get("mp", "")
            rows = [
                {
                    "day": date(2026, 12, 2),
                    "marketplace": "wb",
                    "account_id": "wb-1",
                    "revenue": 3000.0,
                    "net_accrued": 2700.0,
                    "ads": 0.0,
                    "financing": 0.0,
                },
                {
                    "day": date(2026, 12, 4),
                    "marketplace": "wb",
                    "account_id": "wb-1",
                    "revenue": -1000.0,
                    "net_accrued": -900.0,
                    "ads": 0.0,
                    "financing": 0.0,
                },
                {
                    "day": date(2026, 12, 5),
                    "marketplace": "ym",
                    "account_id": "ym-1",
                    "revenue": 2000.0,
                    "net_accrued": 1830.0,
                    "ads": 0.0,
                    "financing": 0.0,
                },
            ]
            return [r for r in rows if not mp_f or r["marketplace"] == mp_f]

        return None

    def query_row_block_stream(self, sql: str, **kwargs: Any) -> Any:
        class _EmptyStream:
            def __enter__(self) -> _EmptyStream:
                return self

            def __exit__(self, *args: Any) -> None:
                pass

            def __iter__(self) -> Iterator[Any]:
                return iter([])

        return _EmptyStream()


def test_four_mode_parity_economics_pnl_and_daily_pnl() -> None:
    ch = _ParityBatchCH()
    batch_svc = SupplyBatchService(ch, "org-a")  # type: ignore[arg-type]

    # WB-1: 2 batches -> 1 @ 100, 2 @ 200. Sale 3 (500), ret 1 (-200) -> FIFO 300; WA 333.33
    batch_svc.create_batch(
        SupplyBatchCreate(
            marketplace="wb",
            account_id="wb-1",
            product_id="1001",
            offer_id="WB-1",
            batch_date=date(2026, 11, 1),
            qty_initial=1,
            purchase_rub=100,
        )
    )
    batch_svc.create_batch(
        SupplyBatchCreate(
            marketplace="wb",
            account_id="wb-1",
            product_id="1001",
            offer_id="WB-1",
            batch_date=date(2026, 11, 10),
            qty_initial=2,
            purchase_rub=400,
        )
    )
    # OZ-1 (CIS 2 units): 1 unit @ 120, 1 fallback @ 500 -> FIFO 620
    batch_svc.create_batch(
        SupplyBatchCreate(
            marketplace="ozon",
            account_id="oz-1",
            product_id="2001",
            offer_id="OZ-1",
            batch_date=date(2026, 11, 1),
            qty_initial=1,
            purchase_rub=120,
        )
    )
    # YM-1 (2 units): 2 units @ 150 -> FIFO 300, WA 300
    batch_svc.create_batch(
        SupplyBatchCreate(
            marketplace="ym",
            account_id="ym-1",
            product_id="3001",
            offer_id="YM-1",
            batch_date=date(2026, 11, 1),
            qty_initial=2,
            purchase_rub=300,
        )
    )

    start, stop = date(2026, 12, 1), date(2026, 12, 10)
    econ = ArticleEconomicsService(ch, "org-a")  # type: ignore[arg-type]
    pnl = PnlService(ch, "org-a")  # type: ignore[arg-type]
    daily = DailyPnlService(ch, "org-a")  # type: ignore[arg-type]

    # 1) Flat mode: ZERO queries to dim_supply_batch
    ch.batch_queries = 0
    econ_flat = econ.build(start, stop, cogs_method="flat")
    pnl_flat = pnl.get_pnl(start, stop, cogs_method="flat")
    daily_flat = daily.build(start, stop, cogs_method="flat")
    assert ch.batch_queries == 0
    assert econ_flat["cogs_method"] == "flat"
    assert daily_flat["cogs_method"] == "flat"
    assert econ_flat["total"]["cogs"] == 3000.0  # WB 1000 + OZ 1000 + YM 1000
    assert round(sum(r.cogs_rub for r in pnl_flat), 2) == 3000.0
    assert round(sum(it["cogs"] for it in daily_flat["items"]), 2) == 3000.0

    # 2) FIFO mode across all 4 modes: wb, ozon (cis_qty), ym, all
    expected_fifo = {"wb": 300.0, "ozon": 620.0, "ym": 300.0}
    for mp_mode, exp_cogs in expected_fifo.items():
        e_res = econ.build(start, stop, marketplace=mp_mode, cogs_method="fifo")
        assert e_res["cogs_method"] == "fifo"
        assert round(e_res["total"]["cogs"], 2) == exp_cogs
        if mp_mode == "ozon":
            assert round(e_res["total"]["eaeu_cogs"], 2) == 620.0

        p_res = pnl.get_pnl(start, stop, marketplace=mp_mode, cogs_method="fifo")
        assert round(sum(r.cogs_rub for r in p_res), 2) == exp_cogs

        d_res = daily.build(start, stop, marketplace=mp_mode, cogs_method="fifo")
        assert round(sum(it["cogs"] for it in d_res["items"]), 2) == exp_cogs

    # Consolidated ("all" / empty filter)
    econ_all_fifo = econ.build(start, stop, cogs_method="fifo")
    pnl_all_fifo = pnl.get_pnl(start, stop, cogs_method="fifo")
    daily_all_fifo = daily.build(start, stop, cogs_method="fifo")
    assert round(econ_all_fifo["total"]["cogs"], 2) == 1220.0
    assert round(sum(r.cogs_rub for r in pnl_all_fifo), 2) == 1220.0
    assert round(sum(it["cogs"] for it in daily_all_fifo["items"]), 2) == 1220.0

    # 3) Weighted average mode consolidated ("all")
    econ_all_wa = econ.build(start, stop, cogs_method="weighted_avg")
    pnl_all_wa = pnl.get_pnl(start, stop, cogs_method="weighted_avg")
    daily_all_wa = daily.build(start, stop, cogs_method="weighted_avg")
    assert econ_all_wa["cogs_method"] == "weighted_avg"
    # WB WA=333.33 + OZ=620.00 + YM=300.00 = 1253.33
    assert round(econ_all_wa["total"]["cogs"], 2) == 1253.33
    assert round(sum(r.cogs_rub for r in pnl_all_wa), 2) == 1253.33
    assert round(sum(it["cogs"] for it in daily_all_wa["items"]), 2) == 1253.33
