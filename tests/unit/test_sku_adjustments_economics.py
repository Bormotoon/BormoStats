"""Unit tests for Track 1B SKU Adjustments (CRUD, Import, RBAC) and Economics/P&L Parity."""

from __future__ import annotations

import io
import json
import os
import zipfile
from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from typing import Any
from unittest.mock import patch

import pytest
from app.api.v1 import adjustments as adjustments_api
from app.core.auth import ROLE_SCOPES, AuthContext, AuthMethod
from app.core.deps import get_ch_client
from app.models.organization import OrgMemberRole
from app.services.article_economics_service import ArticleEconomicsService
from app.services.daily_pnl_service import DailyPnlService
from app.services.pnl_service import PnlService
from app.services.tenancy import AccountAccessError
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from common.article_economics import EXPENSES, ZERO, metric_row
from tests.fakes import FakeClickHouse, FakeResult


def _build_minimal_xlsx(rows: list[list[Any]]) -> bytes:
    """Create a minimal valid XLSX workbook in memory without external dependencies."""
    buf = io.BytesIO()
    ns_rel = "http://schemas.openxmlformats.org/package/2006/relationships"
    ns_ct = "http://schemas.openxmlformats.org/package/2006/content-types"
    ns_ss = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    ns_doc_rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    ct_main = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"
    ct_ws = "application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"
    ct_rels = "application/vnd.openxmlformats-package.relationships+xml"
    rel_doc = f"{ns_doc_rel}/officeDocument"
    rel_ws = f"{ns_doc_rel}/worksheet"
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            f'<Types xmlns="{ns_ct}">'
            f'<Default Extension="rels" ContentType="{ct_rels}"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            f'<Override PartName="/xl/workbook.xml" ContentType="{ct_main}"/>'
            f'<Override PartName="/xl/worksheets/sheet1.xml" ContentType="{ct_ws}"/>'
            "</Types>",
        )
        zf.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            f'<Relationships xmlns="{ns_rel}">'
            f'<Relationship Id="rId1" Type="{rel_doc}" Target="xl/workbook.xml"/>'
            "</Relationships>",
        )
        zf.writestr(
            "xl/workbook.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            f'<workbook xmlns="{ns_ss}">'
            '<sheets><sheet name="Adjustments" sheetId="1" r:id="rId1" '
            f'xmlns:r="{ns_doc_rel}"/></sheets>'
            "</workbook>",
        )
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            f'<Relationships xmlns="{ns_rel}">'
            f'<Relationship Id="rId1" Type="{rel_ws}" Target="worksheets/sheet1.xml"/>'
            "</Relationships>",
        )
        row_xml_parts: list[str] = []
        for r_idx, row in enumerate(rows, start=1):
            cells: list[str] = []
            for c_idx, val in enumerate(row):
                col = chr(65 + c_idx)
                ref = f"{col}{r_idx}"
                if isinstance(val, (int, float)) and not isinstance(val, bool):
                    cells.append(f'<c r="{ref}"><v>{val}</v></c>')
                else:
                    s_val = str(val).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
                    cells.append(f'<c r="{ref}" t="inlineStr"><is><t>{s_val}</t></is></c>')
            row_xml_parts.append(f'<row r="{r_idx}">{"".join(cells)}</row>')
        zf.writestr(
            "xl/worksheets/sheet1.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            f"<sheetData>{''.join(row_xml_parts)}</sheetData></worksheet>",
        )
    return buf.getvalue()


class InMemoryAdjustmentsCH(FakeClickHouse):
    def __init__(self) -> None:
        super().__init__()
        self.accounts = {
            ("org-a", "wb", "wb-1"),
            ("org-a", "ozon", "oz-1"),
            ("org-a", "ym", "ym-1"),
            ("org-b", "wb", "wb-other"),
        }
        self.adj_rows: dict[tuple[str, str], dict[str, Any]] = {}

    def query(self, sql: str, parameters: dict[str, Any] | None = None, **kwargs: Any) -> Any:
        res = super().query(sql, parameters, **kwargs)
        params = dict(parameters or {})
        if "FROM dim_account" in sql and "count()" in sql:
            key = (params["oid"], params["mp"], params["aid"])
            return FakeResult([{"cnt": 1 if key in self.accounts else 0}])
        if "FROM dim_sku_adjustment" in sql:
            oid = params["oid"]
            matched = []
            for (r_oid, _aid), row in self.adj_rows.items():
                if r_oid != oid or int(row.get("is_deleted") or 0) != 0:
                    continue
                if (oid, row["marketplace"], row["account_id"]) not in self.accounts:
                    continue
                if "adj_id" in params and row["adjustment_id"] != params["adj_id"]:
                    continue
                if "dfrom" in params and row["event_date"] < params["dfrom"]:
                    continue
                if "dto" in params and row["event_date"] > params["dto"]:
                    continue
                if "mp" in params and row["marketplace"] != params["mp"]:
                    continue
                if "aid" in params and row["account_id"] != params["aid"]:
                    continue
                if "pid" in params and row["product_id"] != params["pid"]:
                    continue
                if "kind" in params and row["kind"] != params["kind"]:
                    continue
                matched.append(dict(row))
            matched.sort(key=lambda r: (r["event_date"], str(r["updated_at"])), reverse=True)
            offset = int(params.get("off_n") or 0)
            limit = int(params.get("lim") or 5000)
            return FakeResult(matched[offset : offset + limit])
        return res

    def command(self, sql: str, parameters: dict[str, Any] | None = None, **kwargs: Any) -> None:
        super().command(sql, parameters, **kwargs)
        params = dict(parameters or {})
        if "INSERT INTO dim_sku_adjustment" in sql:
            key = (str(params["organization_id"]), str(params["adjustment_id"]))
            self.adj_rows[key] = dict(params)

    def insert(
        self,
        table: str,
        data: Any,
        column_names: Any = (),
        **kwargs: Any,
    ) -> None:
        super().insert(table, data, column_names, **kwargs)
        if table == "dim_sku_adjustment":
            cols = list(column_names)
            for values in data:
                row = dict(zip(cols, values, strict=True))
                self.adj_rows[(str(row["organization_id"]), str(row["adjustment_id"]))] = row


def _build_adj_app(ch: InMemoryAdjustmentsCH) -> FastAPI:
    test_app = FastAPI()
    test_app.include_router(adjustments_api.router, prefix="/api/v1")

    @test_app.exception_handler(AccountAccessError)
    async def _acc_err(_request: Request, exc: AccountAccessError) -> JSONResponse:
        return JSONResponse(status_code=403, content={"detail": str(exc)})

    test_app.dependency_overrides[get_ch_client] = lambda: ch
    return test_app


@pytest.fixture
def adj_auth(monkeypatch: pytest.MonkeyPatch) -> dict[str, AuthContext]:
    import app.core.auth as auth_module

    state = {
        "ctx": AuthContext(
            principal_id="u-mgr",
            organization_id="org-a",
            role=OrgMemberRole.manager,
            auth_method=AuthMethod.user_key,
            scopes=ROLE_SCOPES[OrgMemberRole.manager],
        )
    }
    monkeypatch.setattr(auth_module, "resolve_auth_context", lambda *a, **k: state["ctx"])
    return state


@pytest.fixture
def adj_client(
    adj_auth: dict[str, AuthContext],
) -> Iterator[tuple[TestClient, InMemoryAdjustmentsCH, dict[str, AuthContext]]]:
    ch = InMemoryAdjustmentsCH()
    app = _build_adj_app(ch)
    with TestClient(app) as client:
        yield client, ch, adj_auth
    app.dependency_overrides.clear()


@pytest.mark.parametrize(
    ("marketplace", "account_id", "product_id"),
    [
        ("wb", "wb-1", "111222"),
        ("ozon", "oz-1", "333444"),
        ("ym", "ym-1", "555666"),
    ],
)
def test_adjustments_crud_and_normalization(
    adj_client: tuple[TestClient, InMemoryAdjustmentsCH, dict[str, AuthContext]],
    marketplace: str,
    account_id: str,
    product_id: str,
) -> None:
    client, ch, _ = adj_client

    # Create external_ad
    r_ad = client.post(
        "/api/v1/adjustments",
        json={
            "marketplace": marketplace,
            "account_id": account_id,
            "product_id": product_id,
            "offer_id": "ART-X",
            "event_date": "2026-10-15",
            "kind": "external_ad",
            "channel": "Telegram",
            "qty": 5,  # normalized to 0
            "total_amount_rub": 1500.25,
        },
    )
    assert r_ad.status_code == 201
    ad_item = r_ad.json()
    assert ad_item["qty"] == 0
    assert ad_item["total_amount_rub"] == 1500.25

    # Create self_buyout (auto total_amount_rub)
    r_bo = client.post(
        "/api/v1/adjustments",
        json={
            "marketplace": marketplace,
            "account_id": account_id,
            "product_id": product_id,
            "offer_id": "ART-X",
            "event_date": "2026-10-16",
            "kind": "self_buyout",
            "qty": 2,
            "unit_buyout_rub": 1000.0,
            "extra_cost_rub": 250.5,
        },
    )
    assert r_bo.status_code == 201
    bo_item = r_bo.json()
    assert bo_item["total_amount_rub"] == 2250.5

    # List in all mode
    all_items = client.get("/api/v1/adjustments", params={"marketplace": "all"}).json()
    assert len(all_items) == 2
    assert any("dim_account" in sql for sql, _ in ch.queries)

    # Patch external_ad
    patched = client.patch(
        f"/api/v1/adjustments/{ad_item['adjustment_id']}",
        json={"total_amount_rub": 1800.0},
    )
    assert patched.status_code == 200
    assert patched.json()["total_amount_rub"] == 1800.0

    # Delete
    assert client.delete(f"/api/v1/adjustments/{ad_item['adjustment_id']}").status_code == 200
    remaining = client.get("/api/v1/adjustments", params={"marketplace": marketplace}).json()
    assert len(remaining) == 1
    assert remaining[0]["adjustment_id"] == bo_item["adjustment_id"]


def test_adjustments_rbac_validation_and_bulk_import(
    adj_client: tuple[TestClient, InMemoryAdjustmentsCH, dict[str, AuthContext]],
) -> None:
    client, _, state = adj_client

    # Invalid self_buyout qty < 1
    assert (
        client.post(
            "/api/v1/adjustments",
            json={
                "marketplace": "ozon",
                "account_id": "oz-1",
                "product_id": "333",
                "event_date": "2026-10-15",
                "kind": "self_buyout",
                "qty": 0,
            },
        ).status_code
        == 422
    )

    # Cross-org account rejected in JSON bulk import before inserting anything
    bad_batch = client.post(
        "/api/v1/adjustments/import",
        json={
            "rows": [
                {
                    "marketplace": "wb",
                    "account_id": "wb-1",
                    "product_id": "111",
                    "event_date": "2026-10-15",
                    "kind": "external_ad",
                    "total_amount_rub": 500,
                },
                {
                    "marketplace": "wb",
                    "account_id": "wb-other",
                    "product_id": "222",
                    "event_date": "2026-10-15",
                    "kind": "external_ad",
                    "total_amount_rub": 300,
                },
            ]
        },
    )
    assert bad_batch.status_code == 403
    assert client.get("/api/v1/adjustments").json() == []

    # Valid JSON bulk import across WB, Ozon, YM
    good_batch = client.post(
        "/api/v1/adjustments/import",
        json={
            "rows": [
                {
                    "marketplace": "wb",
                    "account_id": "wb-1",
                    "product_id": "111",
                    "event_date": "2026-10-15",
                    "kind": "external_ad",
                    "channel": "VK",
                    "total_amount_rub": 500,
                },
                {
                    "marketplace": "ozon",
                    "account_id": "oz-1",
                    "product_id": "222",
                    "event_date": "2026-10-15",
                    "kind": "self_buyout",
                    "qty": 2,
                    "unit_buyout_rub": 1200,
                    "extra_cost_rub": 180,
                },
                {
                    "marketplace": "ym",
                    "account_id": "ym-1",
                    "product_id": "333",
                    "event_date": "2026-10-15",
                    "kind": "external_ad",
                    "channel": "Яндекс Директ",
                    "total_amount_rub": 750,
                },
            ]
        },
    )
    assert good_batch.status_code == 200
    assert good_batch.json()["imported_count"] == 3

    # CSV multipart upload (Russian headers, semicolon delimiter)
    csv_bytes = (
        "Площадка;Кабинет;SKU;Дата;Тип;Канал;Количество;Цена выкупа;Доп. расходы;Сумма\n"
        "ozon;oz-1;901;17.10.2026;внешняя реклама;Блогер;0;0;0;900,50\n"
        "ym;ym-1;902;2026-10-18;самовыкуп;;3;800;120;\n"
    ).encode("utf-8-sig")
    csv_resp = client.post(
        "/api/v1/adjustments/import-file",
        files={"file": ("adj.csv", csv_bytes, "text/csv")},
    )
    assert csv_resp.status_code == 200
    assert csv_resp.json()["imported_count"] == 2

    # XLSX multipart upload
    xlsx_bytes = _build_minimal_xlsx(
        [
            ["marketplace", "account_id", "product_id", "event_date", "kind", "total_amount_rub"],
            ["wb", "wb-1", "903", "2026-10-19", "external_ad", 420.75],
        ]
    )
    xlsx_resp = client.post(
        "/api/v1/adjustments/import-file",
        files={
            "file": (
                "adj.xlsx",
                xlsx_bytes,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )
    assert xlsx_resp.status_code == 200
    assert xlsx_resp.json()["imported_count"] == 1

    # Viewer RBAC: GET allowed, write/import denied
    state["ctx"] = AuthContext(
        principal_id="u-view",
        organization_id="org-a",
        role=OrgMemberRole.viewer,
        auth_method=AuthMethod.user_key,
        scopes=ROLE_SCOPES[OrgMemberRole.viewer],
    )
    assert client.get("/api/v1/adjustments").status_code == 200
    assert len(client.get("/api/v1/adjustments").json()) == 6
    assert (
        client.post(
            "/api/v1/adjustments",
            json={
                "marketplace": "wb",
                "account_id": "wb-1",
                "product_id": "111",
                "event_date": "2026-10-15",
                "kind": "external_ad",
                "total_amount_rub": 100,
            },
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/v1/adjustments/import",
            json={
                "rows": [
                    {
                        "marketplace": "wb",
                        "account_id": "wb-1",
                        "product_id": "111",
                        "event_date": "2026-10-15",
                        "kind": "external_ad",
                        "total_amount_rub": 100,
                    }
                ]
            },
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/v1/adjustments/import-file",
            files={"file": ("adj.csv", csv_bytes, "text/csv")},
        ).status_code
        == 403
    )


def _make_parity_ch(adjustments: list[dict[str, Any]] | None = None) -> Any:
    """Mock ClickHouse covering WB, Ozon, and YM simultaneously for economics & P&L parity."""
    adj_list = adjustments or []

    class ParityCH:
        def query(self, sql: str, parameters: dict[str, Any] | None = None, **kwargs: Any) -> Any:
            params = dict(parameters or {})
            if sql.startswith("SELECT marketplace, account_id FROM dim_account") or sql.startswith(
                "SELECT marketplace,account_id FROM dim_account"
            ):
                mp = params.get("mp") or ""
                all_accts = [("wb", "wb-1"), ("ozon", "oz-1"), ("ym", "ym-1")]
                rows = [a for a in all_accts if not mp or a[0] == mp]
                return FakeResult([{"marketplace": m, "account_id": a} for m, a in rows])
            if "FROM dim_product" in sql and "dim_product_cost" not in sql:
                return FakeResult(
                    [
                        {
                            "marketplace": "wb",
                            "account_id": "wb-1",
                            "product_id": "101",
                            "offer_id": "ART-WB",
                            "title": "Товар WB",
                            "image_url": None,
                        },
                        {
                            "marketplace": "ozon",
                            "account_id": "oz-1",
                            "product_id": "202",
                            "offer_id": "ART-OZ",
                            "title": "Товар Ozon",
                            "image_url": None,
                        },
                        {
                            "marketplace": "ym",
                            "account_id": "ym-1",
                            "product_id": "303",
                            "offer_id": "ART-YM",
                            "title": "Товар YM",
                            "image_url": None,
                        },
                    ]
                )
            if "FROM v_offer_cost" in sql:
                return FakeResult(
                    [
                        {"mp": "wb", "aid": "wb-1", "pid": "101", "cost": 200},
                        {"mp": "ozon", "aid": "oz-1", "pid": "202", "cost": 300},
                        {"mp": "ym", "aid": "ym-1", "pid": "303", "cost": 250},
                    ]
                )
            if "FROM raw_wb_sales_report" in sql:
                if "retail_base" in sql:
                    return FakeResult(
                        [{"day": date(2026, 9, 10), "account_id": "wb-1", "retail_base": 1800}]
                    )
                return FakeResult(
                    [
                        {
                            "day": date(2026, 9, 10),
                            "account_id": "wb-1",
                            "payload": json.dumps(
                                {
                                    "rrd_id": 1,
                                    "nm_id": 101,
                                    "quantity": 2,
                                    "retail_price_withdisc_rub": 1000,
                                    "retail_amount": 900,
                                    "ppvz_for_pay": 1700,
                                    "delivery_rub": 100,
                                    "doc_type_name": "Продажа",
                                    "supplier_oper_name": "Продажа",
                                }
                            ),
                        }
                    ]
                )
            if "FROM raw_ozon_finance_ops" in sql:
                return FakeResult(
                    [
                        {
                            "account_id": "oz-1",
                            "payload": json.dumps(
                                {
                                    "date": "2026-09-10",
                                    "operation_id": "oz-op-1",
                                    "total_amount": 2400,
                                    "posting": {
                                        "posting_number": "P-1",
                                        "products": [
                                            {
                                                "sku": 202,
                                                "quantity": 2,
                                                "commission": {
                                                    "sale_amount": 3000,
                                                    "sale_price": 1400,
                                                    "commission": -450,
                                                },
                                                "delivery": {
                                                    "total_accrued": -150,
                                                    "services": [{"type_id": 32, "accrued": -150}],
                                                },
                                            }
                                        ],
                                    },
                                }
                            ),
                        }
                    ]
                )
            if "FROM raw_ozon_sku_ad_reports" in sql:
                return FakeResult(
                    [
                        {
                            "account_id": "oz-1",
                            "day": date(2026, 9, 10),
                            "campaign_id": "c-1",
                            "sku": "202",
                            "cost": 0,
                        }
                    ]
                )
            if "FROM raw_ym_ads" in sql:
                return FakeResult([{"account_id": "ym-1", "sku": "303", "cost": 60}])
            if "FROM raw_ym_offer_mappings" in sql:
                return FakeResult([{"aid": "ym-1", "off": "ART-YM", "sku": 303}])
            if "FROM stg_sales" in sql:
                if "is_return AS is_return" in sql:
                    return FakeResult(
                        [
                            {
                                "day": date(2026, 9, 10),
                                "account_id": "ym-1",
                                "order_id": "YM-1",
                                "offer_id": "ART-YM",
                                "product_id": "303",
                                "is_return": 0,
                                "qty": 2,
                                "price_gross": 1200,
                                "eff_buyer_price": 1100,
                                "os_qty": 2,
                                "os_rev_share": 1,
                                "os_fee": 200,
                                "os_acquiring": 20,
                                "os_logistics": 80,
                                "os_comm_arr": "[]",
                                "commission_pct": None,
                                "acquiring_rub": None,
                                "logistics_rub": None,
                            }
                        ]
                    )
                mp_f = params.get("mp") or ""
                sales_rows = [
                    {
                        "day": date(2026, 9, 10),
                        "marketplace": "wb",
                        "account_id": "wb-1",
                        "qty": 2,
                        "sales_revenue": 2000,
                        "returns_amount": 0,
                        "net_buyer_revenue": 1800,
                        "missing_buyer": 0,
                        "payout_after_commission": 1700,
                        "cogs": 400,
                        "missing_costs": 0,
                    },
                    {
                        "day": date(2026, 9, 10),
                        "marketplace": "ozon",
                        "account_id": "oz-1",
                        "qty": 2,
                        "sales_revenue": 3000,
                        "returns_amount": 0,
                        "net_buyer_revenue": 2800,
                        "missing_buyer": 0,
                        "payout_after_commission": 2400,
                        "cogs": 600,
                        "missing_costs": 0,
                    },
                    {
                        "day": date(2026, 9, 10),
                        "marketplace": "ym",
                        "account_id": "ym-1",
                        "qty": 2,
                        "sales_revenue": 2400,
                        "returns_amount": 0,
                        "net_buyer_revenue": 2200,
                        "missing_buyer": 0,
                        "payout_after_commission": 2100,
                        "cogs": 500,
                        "missing_costs": 0,
                    },
                ]
                return FakeResult([r for r in sales_rows if not mp_f or r["marketplace"] == mp_f])
            if "FROM raw_ym_finance" in sql:
                return FakeResult(
                    [
                        {
                            "account_id": "ym-1",
                            "transaction_id": "tx-1",
                            "event_date": date(2026, 9, 10),
                            "order_id": "YM-1",
                            "offer_id": "ART-YM",
                            "transaction_type": "FEE",
                            "service_type": "Размещение",
                            "transaction_source": "Маркет",
                            "payment_status": "PAID",
                            "service_name": "Размещение",
                            "amount": -200,
                            "payout": 0,
                        }
                    ]
                )
            if "FROM mrt_finance_daily" in sql:
                if "toStartOfMonth(day) AS month" in sql and "adjustment" in sql:
                    return FakeResult(
                        [{"month": date(2026, 9, 1), "account_id": "oz-1", "adjustment": 0.0}]
                    )
                if "sum(net_accrued)" in sql:
                    if "marketplace = 'wb'" in sql:
                        return FakeResult(
                            [
                                {
                                    "account_id": "wb-1",
                                    "total_net_accrued": 1600,
                                    "fin_days": 1,
                                    "last_day": date(2026, 9, 10),
                                }
                            ]
                        )
                    if "marketplace = 'ozon'" in sql:
                        return FakeResult(
                            [
                                {
                                    "account_id": "oz-1",
                                    "total_net_accrued": 2400,
                                    "fin_days": 1,
                                    "last_day": date(2026, 9, 10),
                                }
                            ]
                        )
                    if "marketplace = 'ym'" in sql:
                        return FakeResult(
                            [
                                {
                                    "account_id": "ym-1",
                                    "total_net_accrued": 2100,
                                    "fin_days": 1,
                                    "last_day": date(2026, 9, 10),
                                }
                            ]
                        )
                mp = params.get("mp") or ""
                all_fin = [
                    {
                        "day": date(2026, 9, 10),
                        "marketplace": "wb",
                        "account_id": "wb-1",
                        "revenue": 2000,
                        "net_accrued": 1600,
                        "financing": 0,
                        "ads": 0,
                    },
                    {
                        "day": date(2026, 9, 10),
                        "marketplace": "ozon",
                        "account_id": "oz-1",
                        "revenue": 3000,
                        "net_accrued": 2400,
                        "financing": 0,
                        "ads": 100,
                    },
                    {
                        "day": date(2026, 9, 10),
                        "marketplace": "ym",
                        "account_id": "ym-1",
                        "revenue": 2400,
                        "net_accrued": 2100,
                        "financing": 0,
                        "ads": 0,
                    },
                ]
                return FakeResult([r for r in all_fin if not mp or r["marketplace"] == mp])
            if "FROM mrt_ads_daily" in sql:
                if "marketplace = 'wb'" in sql:
                    return FakeResult([{"account_id": "wb-1", "total_cost": 50}])
                if "marketplace = 'ym'" in sql:
                    return FakeResult([{"account_id": "ym-1", "total_cost": 60}])
                return FakeResult(
                    [
                        {
                            "day": date(2026, 9, 10),
                            "marketplace": "wb",
                            "account_id": "wb-1",
                            "ads_cost": 50,
                        },
                        {
                            "day": date(2026, 9, 10),
                            "marketplace": "ym",
                            "account_id": "ym-1",
                            "ads_cost": 60,
                        },
                    ]
                )
            if "FROM dim_sku_adjustment" in sql:
                mp_f = params.get("mp") or ""
                accts = set(params.get("accounts") or [])
                out = []
                for a in adj_list:
                    if mp_f and a["marketplace"] != mp_f:
                        continue
                    if accts and (a["marketplace"], a["account_id"]) not in accts:
                        continue
                    out.append({**a, "m": str(a["event_date"])[:7]})
                return FakeResult(out)
            if "FROM mrt_pnl_monthly" in sql:
                return FakeResult(
                    [
                        {
                            "month": date(2026, 9, 1),
                            "organization_id": "org-a",
                            "marketplace": "wb",
                            "account_id": "wb-1",
                            "revenue_rub": 2000.0,
                            "commission_rub": 300.0,
                            "logistics_rub": 100.0,
                            "returns_cost_rub": 0.0,
                            "storage_rub": 0.0,
                            "other_costs_rub": 0.0,
                            "net_accrued_rub": 1600.0,
                            "cogs_rub": 400.0,
                            "gross_profit_rub": 1200.0,
                            "ad_cost_rub": 50.0,
                            "additional_expenses_rub": 0.0,
                            "operating_profit_rub": 1150.0,
                            "ebitda_rub": 1150.0,
                            "net_profit_rub": 1150.0,
                            "margin_pct": 60.0,
                        },
                        {
                            "month": date(2026, 9, 1),
                            "organization_id": "org-a",
                            "marketplace": "ozon",
                            "account_id": "oz-1",
                            "revenue_rub": 3000.0,
                            "commission_rub": 450.0,
                            "logistics_rub": 150.0,
                            "returns_cost_rub": 0.0,
                            "storage_rub": 0.0,
                            "other_costs_rub": 0.0,
                            "net_accrued_rub": 2400.0,
                            "cogs_rub": 600.0,
                            "gross_profit_rub": 1800.0,
                            "ad_cost_rub": 100.0,
                            "additional_expenses_rub": 0.0,
                            "operating_profit_rub": 1700.0,
                            "ebitda_rub": 1700.0,
                            "net_profit_rub": 1700.0,
                            "margin_pct": 60.0,
                        },
                        {
                            "month": date(2026, 9, 1),
                            "organization_id": "org-a",
                            "marketplace": "ym",
                            "account_id": "ym-1",
                            "revenue_rub": 2400.0,
                            "commission_rub": 200.0,
                            "logistics_rub": 80.0,
                            "returns_cost_rub": 0.0,
                            "storage_rub": 0.0,
                            "other_costs_rub": 0.0,
                            "net_accrued_rub": 2100.0,
                            "cogs_rub": 500.0,
                            "gross_profit_rub": 1600.0,
                            "ad_cost_rub": 60.0,
                            "additional_expenses_rub": 0.0,
                            "operating_profit_rub": 1540.0,
                            "ebitda_rub": 1540.0,
                            "net_profit_rub": 1540.0,
                            "margin_pct": 66.67,
                        },
                    ]
                )
            return FakeResult([])

        def query_row_block_stream(
            self, sql: str, parameters: dict[str, Any] | None = None, **_: Any
        ) -> Any:
            res = self.query(sql, parameters)

            class _Stream:
                def __enter__(self) -> Any:
                    return self

                def __exit__(self, *args: Any) -> None:
                    return None

                def __iter__(self) -> Any:
                    return iter([[(r["account_id"], r["payload"]) for r in res._rows]])

            return _Stream()

    return ParityCH()


@pytest.mark.parametrize("mp", ["wb", "ozon", "ym", None])
def test_penny_exact_invariance_when_zero_adjustments(mp: str | None) -> None:
    """Zero active adjustments must keep existing metrics identical to the penny."""
    ch = _make_parity_ch(adjustments=[])
    econ = ArticleEconomicsService(ch, "org-a").build(
        date(2026, 9, 10), date(2026, 9, 10), marketplace=mp
    )
    for row in econ["items"]:
        assert Decimal(str(row["external_ad_rub"])) == ZERO
        assert Decimal(str(row["self_buyout_revenue_rub"])) == ZERO
        assert Decimal(str(row["self_buyout_extra_cost_rub"])) == ZERO
        rev_diff = abs(Decimal(str(row["organic_revenue_rub"])) - Decimal(str(row["revenue"])))
        assert rev_diff <= Decimal("0.01")
        if row.get("profit") is not None:
            expected_op = (
                Decimal(str(row["net_accrued"]))
                - Decimal(str(row["cogs"]))
                - Decimal(str(row["marketing"]))
            )
            assert abs(Decimal(str(row["operating"])) - expected_op) <= Decimal("0.01")
            assert abs(Decimal(str(row["profit"])) - expected_op) <= Decimal("0.01")
        assert row["self_purchases"] is None

    assert any("журнала корректировок" in n for n in econ["notes"])
    assert not any("пока не настроены" in n for n in econ["notes"])

    daily = DailyPnlService(ch, "org-a").build(
        date(2026, 9, 10), date(2026, 9, 10), marketplace=mp or ""
    )
    day_item = daily["items"][0]
    assert day_item["external_ad_rub"] == 0.0
    assert day_item["self_buyout_revenue_rub"] == 0.0
    assert day_item["self_buyout_extra_cost_rub"] == 0.0
    assert day_item["organic_revenue_rub"] == day_item["revenue"]
    assert abs(
        Decimal(str(day_item["before_tax"]))
        - (
            Decimal(str(day_item["net_accrued"]))
            - Decimal(str(day_item["cogs"]))
            - Decimal(str(day_item.get("ads_unaccounted_rub") or 0))
        )
    ) <= Decimal("0.01")

    pnl_rows = PnlService(ch, "org-a").get_pnl(
        date(2026, 9, 1), date(2026, 9, 30), marketplace=mp or ""
    )
    for pr in pnl_rows:
        assert pr.external_ad_rub == 0.0
        assert pr.self_buyout_revenue_rub == 0.0
        assert pr.organic_revenue_rub == pr.revenue_rub
        assert pr.total_ad_spend_rub == pr.ad_cost_rub


def test_economics_and_pnl_zero_double_counting_and_orphan_sku() -> None:
    """Verify organic/buyout revenue split, deductions, orphan SKU seeding, and drill-down."""
    adjustments = [
        {
            "adjustment_id": "adj-wb-1",
            "marketplace": "wb",
            "account_id": "wb-1",
            "product_id": "101",
            "offer_id": "ART-WB",
            "event_date": date(2026, 9, 10),
            "kind": "external_ad",
            "channel": "Telegram",
            "qty": 0,
            "unit_buyout_rub": 0.0,
            "extra_cost_rub": 0.0,
            "total_amount_rub": 150.0,
        },
        {
            "adjustment_id": "adj-wb-2",
            "marketplace": "wb",
            "account_id": "wb-1",
            "product_id": "101",
            "offer_id": "ART-WB",
            "event_date": date(2026, 9, 10),
            "kind": "self_buyout",
            "channel": "",
            "qty": 1,
            "unit_buyout_rub": 500.0,
            "extra_cost_rub": 80.0,
            "total_amount_rub": 580.0,
        },
        {
            "adjustment_id": "adj-oz-1",
            "marketplace": "ozon",
            "account_id": "oz-1",
            "product_id": "202",
            "offer_id": "ART-OZ",
            "event_date": date(2026, 9, 10),
            "kind": "external_ad",
            "channel": "VK",
            "qty": 0,
            "unit_buyout_rub": 0.0,
            "extra_cost_rub": 0.0,
            "total_amount_rub": 300.0,
        },
        # Orphan SKU on YM with 0 marketplace operations
        {
            "adjustment_id": "adj-ym-orphan",
            "marketplace": "ym",
            "account_id": "ym-1",
            "product_id": "999",
            "offer_id": "ART-ORPHAN",
            "event_date": date(2026, 9, 10),
            "kind": "external_ad",
            "channel": "Директ",
            "qty": 0,
            "unit_buyout_rub": 0.0,
            "extra_cost_rub": 0.0,
            "total_amount_rub": 120.0,
        },
    ]

    ch_base = _make_parity_ch(adjustments=[])
    ch_adj = _make_parity_ch(adjustments=adjustments)

    base_econ = ArticleEconomicsService(ch_base, "org-a").build(
        date(2026, 9, 10), date(2026, 9, 10)
    )
    adj_econ = ArticleEconomicsService(ch_adj, "org-a").build(date(2026, 9, 10), date(2026, 9, 10))

    wb_base = next(r for r in base_econ["items"] if r["marketplace"] == "wb" and r["sku"] == "101")
    wb_adj = next(r for r in adj_econ["items"] if r["marketplace"] == "wb" and r["sku"] == "101")

    # Zero double-counting: revenue, net_accrued, cogs unchanged
    assert wb_adj["revenue"] == wb_base["revenue"]
    assert wb_adj["net_accrued"] == wb_base["net_accrued"]
    assert wb_adj["cogs"] == wb_base["cogs"]
    assert wb_adj["self_buyout_revenue_rub"] == 500.0
    assert wb_adj["organic_revenue_rub"] == wb_base["revenue"] - 500.0
    assert wb_adj["organic_revenue_rub"] + wb_adj["self_buyout_revenue_rub"] == wb_adj["revenue"]
    assert wb_adj["self_purchases"] == 1.0
    assert wb_adj["external_ad_rub"] == 150.0
    assert wb_adj["self_buyout_extra_cost_rub"] == 80.0
    assert wb_adj["operating"] == wb_base["operating"] - 150.0 - 80.0
    assert wb_adj["profit"] == wb_base["profit"] - 150.0 - 80.0
    assert wb_adj["preliminary_profit"] == wb_base["preliminary_profit"] - 150.0 - 80.0
    assert wb_adj["total_drr_pct"] == pytest.approx(150.0 / 1500.0 * 100.0, rel=1e-4)

    # Orphan SKU is seeded and has total_drr_pct = None (organic_revenue_rub <= 0)
    orphan = next(r for r in adj_econ["items"] if r["marketplace"] == "ym" and r["sku"] == "999")
    assert orphan["offer_id"] == "ART-ORPHAN"
    assert orphan["external_ad_rub"] == 120.0
    assert orphan["organic_revenue_rub"] == 0.0
    assert orphan["total_drr_pct"] is None
    assert orphan["operating"] == -120.0
    assert orphan["profit"] == -120.0

    # Drill-down operations()
    ops_a = ArticleEconomicsService(ch_adj, "org-a").operations(
        date(2026, 9, 10), date(2026, 9, 10), sku="101", bucket="A"
    )["operations"]
    assert any(
        op["source"] == "sku_adjustments" and op["bucket"] == "A" and op["amount"] == -150.0
        for op in ops_a
    )
    ops_ext = ArticleEconomicsService(ch_adj, "org-a").operations(
        date(2026, 9, 10), date(2026, 9, 10), sku="101", bucket="external"
    )["operations"]
    assert any(
        op["source"] == "sku_adjustments" and op["bucket"] == "A" and op["amount"] == -150.0
        for op in ops_ext
    )
    assert any(
        op["source"] == "sku_adjustments" and op["bucket"] == "external" and op["amount"] == -80.0
        for op in ops_ext
    )

    # DailyPnlService check
    daily_base = DailyPnlService(ch_base, "org-a").build(date(2026, 9, 10), date(2026, 9, 10))[
        "items"
    ][0]
    daily_adj = DailyPnlService(ch_adj, "org-a").build(date(2026, 9, 10), date(2026, 9, 10))[
        "items"
    ][0]
    assert daily_adj["revenue"] == daily_base["revenue"]
    assert daily_adj["net_accrued"] == daily_base["net_accrued"]
    assert daily_adj["ads"] == daily_base["ads"]
    assert daily_adj["external_ad_rub"] == 570.0  # 150 + 300 + 120
    assert daily_adj["self_buyout_revenue_rub"] == 500.0
    assert daily_adj["self_buyout_extra_cost_rub"] == 80.0
    assert daily_adj["organic_revenue_rub"] == daily_base["revenue"] - 500.0
    assert daily_adj["total_ad_spend_rub"] == daily_base["ads"] + 570.0
    assert daily_adj["before_tax"] == daily_base["before_tax"] - 570.0 - 80.0
    assert daily_adj["profit"] == daily_base["profit"] - 570.0 - 80.0

    # PnlService check
    pnl_rows = PnlService(ch_adj, "org-a").get_pnl(date(2026, 9, 1), date(2026, 9, 30))
    wb_pnl = next(r for r in pnl_rows if r.marketplace == "wb")
    assert wb_pnl.revenue_rub == 2000.0
    assert wb_pnl.external_ad_rub == 150.0
    assert wb_pnl.self_buyout_revenue_rub == 500.0
    assert wb_pnl.self_buyout_extra_cost_rub == 80.0
    assert wb_pnl.organic_revenue_rub == 1500.0
    assert wb_pnl.total_ad_spend_rub == 200.0  # 50 + 150
    assert wb_pnl.total_drr_pct == round(200.0 / 1500.0 * 100.0, 2)
    assert wb_pnl.operating_profit_rub == 1150.0 - 230.0
    assert wb_pnl.ebitda_rub == 1150.0 - 230.0
    assert wb_pnl.net_profit_rub == 1150.0 - 230.0


def test_metric_row_zero_organic_revenue_returns_none_drr() -> None:
    base = {k: ZERO for k in (*EXPENSES, "sales_qty", "returns_qty", "external", "tax")}
    row = metric_row(
        {
            **base,
            "sales_qty": Decimal("1"),
            "revenue": Decimal("500"),
            "commission": Decimal("50"),
            "cogs": Decimal("100"),
            "marketing": Decimal("25"),
            "external_ad_rub": Decimal("100"),
            "self_buyout_qty": Decimal("1"),
            "self_buyout_revenue_rub": Decimal("500"),
            "self_buyout_extra_cost_rub": Decimal("30"),
        }
    )
    assert row["organic_revenue_rub"] == ZERO
    assert row["total_drr_pct"] is None
    assert row["total_ad_spend_rub"] == Decimal("125")
    expected_op = Decimal("450") - Decimal("100") - Decimal("25") - Decimal("100") - Decimal("30")
    assert row["operating"] == expected_op


def test_daily_pnl_missing_finance_guard_keeps_before_tax_none() -> None:
    class MissingFinanceCH:
        def query(self, sql: str, parameters: dict[str, Any] | None = None, **_: Any) -> Any:
            if sql.startswith("SELECT marketplace,account_id FROM dim_account") or sql.startswith(
                "SELECT marketplace, account_id FROM dim_account"
            ):
                return FakeResult([{"marketplace": "ozon", "account_id": "oz-1"}])
            if "FROM mrt_finance_daily" in sql:
                return FakeResult([])
            if "FROM stg_sales" in sql:
                return FakeResult(
                    [
                        {
                            "day": date(2026, 9, 10),
                            "marketplace": "ozon",
                            "account_id": "oz-1",
                            "qty": 2,
                            "sales_revenue": 1000,
                            "returns_amount": 0,
                            "net_buyer_revenue": 900,
                            "missing_buyer": 0,
                            "payout_after_commission": 800,
                            "cogs": 400,
                            "missing_costs": 0,
                        }
                    ]
                )
            if "FROM dim_sku_adjustment" in sql:
                return FakeResult(
                    [
                        {
                            "m": "2026-09",
                            "event_date": date(2026, 9, 10),
                            "marketplace": "ozon",
                            "account_id": "oz-1",
                            "product_id": "202",
                            "kind": "external_ad",
                            "qty": 0,
                            "unit_buyout_rub": 0.0,
                            "extra_cost_rub": 0.0,
                            "total_amount_rub": 200.0,
                        }
                    ]
                )
            return FakeResult([])

    res = DailyPnlService(MissingFinanceCH(), "org-a").build(
        date(2026, 9, 10), date(2026, 9, 10), marketplace="ozon"
    )
    day = res["items"][0]
    assert day["before_tax"] is None
    assert day["profit"] is None
    assert day["external_ad_rub"] == 200.0


def test_pnl_service_synthesizes_month_and_applies_before_tax() -> None:
    class SynthPnlCH:
        def query(self, sql: str, parameters: dict[str, Any] | None = None, **_: Any) -> Any:
            if "FROM mrt_pnl_monthly" in sql:
                return FakeResult([])
            if sql.startswith("SELECT marketplace, account_id FROM dim_account"):
                return FakeResult([{"marketplace": "wb", "account_id": "default"}])
            if "FROM dim_sku_adjustment" in sql:
                return FakeResult(
                    [
                        {
                            "m": "2026-09",
                            "marketplace": "wb",
                            "account_id": "default",
                            "product_id": "101",
                            "kind": "external_ad",
                            "qty": 0,
                            "unit_buyout_rub": 0.0,
                            "extra_cost_rub": 0.0,
                            "total_amount_rub": 500.0,
                        },
                        {
                            "m": "2026-09",
                            "marketplace": "wb",
                            "account_id": "default",
                            "product_id": "101",
                            "kind": "self_buyout",
                            "qty": 1,
                            "unit_buyout_rub": 1000.0,
                            "extra_cost_rub": 100.0,
                            "total_amount_rub": 1100.0,
                        },
                    ]
                )
            if "FROM raw_wb_sales_report" in sql:
                return FakeResult([])
            if "FROM mrt_finance_daily" in sql:
                return FakeResult(
                    [
                        {
                            "account_id": "default",
                            "month": date(2026, 9, 1),
                            "revenue_base": Decimal("1000.00"),
                        }
                    ]
                )
            return FakeResult([])

    with patch.dict(
        os.environ,
        {
            "PNL_REALIZATION_TAX_ENABLED": "true",
            "PNL_TAX_ORGANIZATION_ID": "default",
            "PNL_TAX_ACCOUNT_ID": "default",
            "PNL_TAX_MARKETPLACES": "wb",
            "PNL_TAX_RATE_PCT": "8",
        },
    ):
        rows = PnlService(SynthPnlCH(), "default").get_pnl(
            date(2026, 9, 1), date(2026, 9, 30), marketplace="wb"
        )
    assert len(rows) == 1
    r = rows[0]
    assert r.month == "2026-09"
    assert r.external_ad_rub == 500.0
    assert r.self_buyout_revenue_rub == 1000.0
    assert r.self_buyout_extra_cost_rub == 100.0
    assert r.operating_profit_rub == -600.0
    assert r.ebitda_rub == -600.0
    assert r.profit_before_tax_rub == -600.0
    assert r.tax_rub == 80.0
    assert r.net_profit_rub == -680.0
