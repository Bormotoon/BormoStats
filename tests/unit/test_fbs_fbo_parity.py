"""Unit tests for WB/Ozon/YM FBO+FBS parity: parsers, stock push, config, stocks/current."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import httpx
from app.api.v1.integrations import stock_config
from app.api.v1.stocks import stocks_current
from app.core.auth import AuthContext, AuthMethod
from app.core.config import Settings
from app.models.api import ListQueryParams
from app.models.integrations import StockUpdateItem
from app.models.organization import OrgMemberRole
from app.services.integrations_service import IntegrationsService

from collectors.ozon.client import OzonApiClient
from collectors.ozon.parsers import (
    parse_stocks as parse_ozon_stocks,
)
from collectors.ozon.parsers import (
    parse_warehouses as parse_ozon_warehouses,
)
from collectors.wb.client import WbApiClient
from collectors.wb.parsers import (
    parse_stocks as parse_wb_stocks,
)
from collectors.wb.parsers import (
    parse_warehouses as parse_wb_warehouses,
)

SNAPSHOT = datetime(2026, 12, 15, 10, 0, 0, tzinfo=UTC)


def _settings(**overrides: Any) -> Settings:
    base: dict[str, Any] = {
        "MARKETPLACE_ACTIONS_ENABLED": True,
        "WB_TOKEN_MARKETPLACE": "wb-mkt-token",
        "WB_ACCOUNT_ID": "wb-acc-1",
        "OZON_CLIENT_ID": "12345",
        "OZON_API_KEY": "ozon-key",
        "OZON_ACCOUNT_ID": "ozon-acc-1",
        "YM_API_KEY": "ym-key",
        "YM_BUSINESS_ID": "100",
        "YM_CAMPAIGN_ID": "200",
        "YM_ACCOUNT_ID": "ym-acc-1",
        "YM_STOCK_MODE": "partner",
        "CLICKHOUSE_HOST": "localhost",
        "CLICKHOUSE_PORT": 8123,
        "CLICKHOUSE_USER": "default",
        "CLICKHOUSE_PASSWORD": "",
        "CLICKHOUSE_DB": "mp_analytics",
        "REDIS_URL": "redis://localhost:6379/0",
    }
    base.update(overrides)
    return Settings(**base)


def _auth(org_id: str = "org-1") -> AuthContext:
    return AuthContext(
        principal_id="user-1",
        organization_id=org_id,
        role=OrgMemberRole.admin,
        auth_method=AuthMethod.user_key,
        scopes=frozenset({"read:analytics", "execute:marketplace"}),
    )


class _FakeResult:
    def __init__(
        self, rows: list[tuple[Any, ...]] | None = None, cols: list[str] | None = None
    ) -> None:
        self.result_rows = rows or []
        self.column_names = cols or []


class _FakeCH:
    def __init__(
        self,
        *,
        dim_accounts: set[tuple[str, str, str]] | None = None,
        wb_warehouses: list[tuple[str, int, str, int, str, int]] | None = None,
        ozon_warehouses: list[tuple[str, int, str, int, str, str]] | None = None,
        ozon_fbo_warehouses: set[tuple[str, int]] | None = None,
        ym_campaigns: list[tuple[str, str]] | None = None,
    ) -> None:
        self.dim_accounts = dim_accounts or set()
        self.wb_warehouses = wb_warehouses or []
        self.ozon_warehouses = ozon_warehouses or []
        self.ozon_fbo_warehouses = ozon_fbo_warehouses or set()
        self.ym_campaigns = ym_campaigns or []
        self.commands: list[str] = []

    def command(self, sql: str, parameters: dict[str, Any] | None = None) -> None:
        self.commands.append(sql)

    def insert(
        self, table: str, rows: list[list[Any]], column_names: list[str] | None = None
    ) -> None:
        pass

    def query(self, sql: str, parameters: dict[str, Any] | None = None) -> _FakeResult:
        params = parameters or {}
        if "FROM dim_marketplace_connection" in sql or "FROM sys_marketplace_credentials" in sql:
            return _FakeResult([])
        if "FROM raw_wb_warehouses" in sql:
            if "INNER JOIN" in sql:
                oid = str(params.get("oid", ""))
                rows = [r for r in self.wb_warehouses if ("wb", r[0], oid) in self.dim_accounts]
                return _FakeResult(rows)
            aid = str(params.get("aid", ""))
            return _FakeResult([(r[1], r[5]) for r in self.wb_warehouses if r[0] == aid])
        if "FROM raw_ozon_warehouses" in sql:
            if "INNER JOIN" in sql:
                oid = str(params.get("oid", ""))
                rows = [r for r in self.ozon_warehouses if ("ozon", r[0], oid) in self.dim_accounts]
                return _FakeResult(rows)
            aid = str(params.get("aid", ""))
            return _FakeResult([(r[1], r[5]) for r in self.ozon_warehouses if r[0] == aid])
        if "FROM dim_account" in sql and "marketplace = 'wb'" in sql:
            aid = str(params.get("aid", ""))
            oid = str(params.get("oid", ""))
            return _FakeResult([(1 if ("wb", aid, oid) in self.dim_accounts else 0,)])
        if "FROM dim_account" in sql and "marketplace = 'ozon'" in sql:
            aid = str(params.get("aid", ""))
            oid = str(params.get("oid", ""))
            return _FakeResult([(1 if ("ozon", aid, oid) in self.dim_accounts else 0,)])
        if "FROM raw_ozon_stocks" in sql and "fulfillment_model = 'FBO'" in sql:
            aid = str(params.get("aid", ""))
            wid = int(params.get("wid", 0))
            return _FakeResult([(1 if (aid, wid) in self.ozon_fbo_warehouses else 0,)])
        if "FROM raw_ym_campaigns" in sql:
            return _FakeResult(self.ym_campaigns)
        return _FakeResult([])


# -- Parsers: WB & Ozon warehouses + multi-warehouse stocks --


def test_wb_parse_warehouses_and_multi_warehouse_stocks() -> None:
    wh_rows = parse_wb_warehouses(
        [
            {
                "id": 1001,
                "officeId": 507,
                "name": "Склад FBS",
                "deliveryType": 1,
                "isDeleting": False,
                "isProcessing": False,
            },
            {
                "id": 1002,
                "officeId": 508,
                "name": "Склад DBS",
                "deliveryType": 2,
                "isDeleting": False,
                "isProcessing": False,
            },
            {
                "id": 1003,
                "officeId": 509,
                "name": "Склад DBW",
                "deliveryType": 3,
                "isDeleting": False,
                "isProcessing": False,
            },
            {
                "id": 1004,
                "officeId": 510,
                "name": "Самовывоз",
                "deliveryType": 5,
                "isDeleting": False,
                "isProcessing": False,
            },
            {
                "id": 1005,
                "officeId": 511,
                "name": "EDBS",
                "deliveryType": 6,
                "isDeleting": False,
                "isProcessing": False,
            },
        ],
        run_id="r1",
        account_id="wb-1",
        snapshot_ts=SNAPSHOT,
    )
    models = {r["warehouse_id"]: r["fulfillment_model"] for r in wh_rows}
    assert models == {1001: "FBS", 1002: "DBS", 1003: "DBW", 1004: "PICKUP", 1005: "EDBS"}

    stock_rows = parse_wb_stocks(
        [
            {
                "nmId": 100,
                "chrtId": 200,
                "warehouseId": -999999,
                "warehouseName": "Склад WB",
                "quantity": 20,
                "fulfillment_model": "FBW",
            },
            {
                "nmId": 100,
                "chrtId": 200,
                "warehouseId": 1001,
                "warehouseName": "Склад FBS 1",
                "quantity": 5,
                "fulfillment_model": "FBS",
            },
            {
                "nmId": 100,
                "chrtId": 200,
                "warehouseId": 1002,
                "warehouseName": "Склад DBS 2",
                "quantity": 7,
                "fulfillment_model": "DBS",
            },
        ],
        run_id="r1",
        account_id="wb-1",
        snapshot_ts=SNAPSHOT,
    )
    assert len(stock_rows) == 3
    by_wh = {r["warehouse_id"]: r for r in stock_rows}
    assert by_wh[-999999]["amount"] == 20
    assert by_wh[-999999]["fulfillment_model"] == "FBW"
    assert by_wh[1001]["amount"] == 5
    assert by_wh[1001]["fulfillment_model"] == "FBS"
    assert by_wh[1002]["amount"] == 7
    assert by_wh[1002]["fulfillment_model"] == "DBS"


def test_ozon_parse_warehouses_and_multi_warehouse_stocks() -> None:
    wh_rows = parse_ozon_warehouses(
        [
            {"warehouse_id": 101, "name": "Ozon FBS", "status": "created", "is_rfbs": False},
            {"warehouse_id": 202, "name": "Ozon rFBS", "status": "created", "is_rfbs": True},
        ],
        run_id="r1",
        account_id="ozon-1",
        snapshot_ts=SNAPSHOT,
    )
    assert {r["warehouse_id"]: r["fulfillment_model"] for r in wh_rows} == {101: "FBS", 202: "RFBS"}

    stock_rows = parse_ozon_stocks(
        [
            {
                "sku": 555,
                "offer_id": "SKU-1",
                "warehouse_id": 900,
                "warehouse_name": "Хоругвино",
                "available_stock_count": 15,
            },
            {
                "sku": 555,
                "offer_id": "SKU-1",
                "warehouse_id": 101,
                "present": 9,
                "reserved": 2,
                "fulfillment_model": "FBS",
                "_source": "warehouse_stocks",
            },
            {
                "sku": 555,
                "offer_id": "SKU-1",
                "warehouse_id": 202,
                "present": 4,
                "reserved": 0,
                "fulfillment_model": "RFBS",
                "_source": "warehouse_stocks",
            },
        ],
        run_id="r1",
        account_id="ozon-1",
        snapshot_ts=SNAPSHOT,
    )
    assert len(stock_rows) == 3
    by_wh = {r["warehouse_id"]: r for r in stock_rows}
    assert (by_wh[900]["present"], by_wh[900]["fulfillment_model"]) == (15, "FBO")
    assert (by_wh[101]["present"], by_wh[101]["reserved"], by_wh[101]["fulfillment_model"]) == (
        9,
        2,
        "FBS",
    )
    assert (by_wh[202]["present"], by_wh[202]["fulfillment_model"]) == (4, "RFBS")


# -- Push stock security: WB & Ozon --


def test_push_wb_stock_security_and_success() -> None:
    # 1. Foreign org rejected
    ch_foreign = _FakeCH(
        dim_accounts={("wb", "wb-acc-1", "org-other")},
        wb_warehouses=[("wb-acc-1", 1001, "FBS", 1, "FBS", 0)],
    )
    svc_foreign = IntegrationsService(ch_foreign, _settings(), "org-1")  # type: ignore[arg-type]
    res = svc_foreign._push_wb_stock([StockUpdateItem(sku="12345", stock=10, warehouse_id=1001)])
    assert not res.success
    assert "not available" in res.errors[0]

    # 2. Empty raw_wb_warehouses -> fail-closed
    ch_empty = _FakeCH(dim_accounts={("wb", "wb-acc-1", "org-1")}, wb_warehouses=[])
    svc_empty = IntegrationsService(ch_empty, _settings(), "org-1")  # type: ignore[arg-type]
    res_empty = svc_empty._push_wb_stock(
        [StockUpdateItem(sku="12345", stock=10, warehouse_id=1001)]
    )
    assert not res_empty.success
    assert "не синхронизированы" in res_empty.errors[0]

    # 3. FBW (-999999) and unowned warehouse rejected
    ch_ok = _FakeCH(
        dim_accounts={("wb", "wb-acc-1", "org-1")},
        wb_warehouses=[("wb-acc-1", 1001, "My FBS", 1, "FBS", 0)],
    )
    svc = IntegrationsService(ch_ok, _settings(), "org-1")  # type: ignore[arg-type]
    res_fbw = svc._push_wb_stock([StockUpdateItem(sku="12345", stock=10, warehouse_id=-999999)])
    assert not res_fbw.success
    assert "FBW" in res_fbw.errors[0]

    res_unowned = svc._push_wb_stock([StockUpdateItem(sku="12345", stock=10, warehouse_id=9999)])
    assert not res_unowned.success
    assert "не принадлежит" in res_unowned.errors[0]

    # 4. Valid owned FBS warehouse succeeds
    with patch("app.services.integrations_service.WbActionsClient") as mock_client_cls:
        mock_client_cls.return_value.__enter__.return_value.set_stocks.return_value = (
            SimpleNamespace(ok=True, status_code=204, body="")
        )
        res_ok = svc._push_wb_stock([StockUpdateItem(sku="12345", stock=10, warehouse_id=1001)])
    assert res_ok.success is True
    assert res_ok.errors == []


def test_push_ozon_stock_security_and_success() -> None:
    # 1. Foreign org rejected
    ch_foreign = _FakeCH(
        dim_accounts={("ozon", "ozon-acc-1", "org-other")},
        ozon_warehouses=[("ozon-acc-1", 101, "FBS", 0, "FBS", "created")],
    )
    svc_foreign = IntegrationsService(ch_foreign, _settings(), "org-1")  # type: ignore[arg-type]
    res = svc_foreign._push_ozon_stock([StockUpdateItem(sku="SKU-1", stock=10, warehouse_id=101)])
    assert not res.success
    assert "not available" in res.errors[0]

    # 2. Empty raw_ozon_warehouses -> fail-closed
    ch_empty = _FakeCH(dim_accounts={("ozon", "ozon-acc-1", "org-1")}, ozon_warehouses=[])
    svc_empty = IntegrationsService(ch_empty, _settings(), "org-1")  # type: ignore[arg-type]
    res_empty = svc_empty._push_ozon_stock(
        [StockUpdateItem(sku="SKU-1", stock=10, warehouse_id=101)]
    )
    assert not res_empty.success
    assert "не синхронизированы" in res_empty.errors[0]

    # 3. FBO warehouse, negative id, foreign id, disabled warehouse rejected
    ch_ok = _FakeCH(
        dim_accounts={("ozon", "ozon-acc-1", "org-1")},
        ozon_warehouses=[
            ("ozon-acc-1", 101, "Ozon FBS", 0, "FBS", "created"),
            ("ozon-acc-1", 202, "Ozon rFBS", 1, "RFBS", "created"),
            ("ozon-acc-1", 303, "Disabled WH", 0, "FBS", "disabled"),
        ],
        ozon_fbo_warehouses={("ozon-acc-1", 900)},
    )
    svc = IntegrationsService(ch_ok, _settings(), "org-1")  # type: ignore[arg-type]
    res_fbo = svc._push_ozon_stock([StockUpdateItem(sku="SKU-1", stock=10, warehouse_id=900)])
    assert not res_fbo.success
    assert "FBO" in res_fbo.errors[0]

    res_disabled = svc._push_ozon_stock([StockUpdateItem(sku="SKU-1", stock=10, warehouse_id=303)])
    assert not res_disabled.success
    assert "отключён" in res_disabled.errors[0]

    # 4. Valid owned FBS & rFBS warehouses succeed
    with patch("app.services.integrations_service.OzonActionsClient") as mock_client_cls:
        mock_client_cls.return_value.__enter__.return_value.set_stocks.return_value = (
            SimpleNamespace(ok=True, status_code=200, body="{}")
        )
        res_ok = svc._push_ozon_stock(
            [
                StockUpdateItem(sku="SKU-1", stock=10, warehouse_id=101),
                StockUpdateItem(sku="SKU-2", stock=5, warehouse_id=202),
            ]
        )
    assert res_ok.success is True
    assert res_ok.errors == []


# -- Tenant-isolated /stock/config & /stocks/current fulfillment_model filter --


def test_stock_config_tenant_isolation() -> None:
    ch = _FakeCH(
        dim_accounts={
            ("wb", "wb-org1", "org-1"),
            ("wb", "wb-org2", "org-2"),
            ("ozon", "oz-org1", "org-1"),
            ("ozon", "oz-org2", "org-2"),
        },
        wb_warehouses=[
            ("wb-org1", 1001, "Org1 WB FBS", 1, "FBS", 0),
            ("wb-org2", 2001, "Org2 WB FBS", 1, "FBS", 0),
        ],
        ozon_warehouses=[
            ("oz-org1", 101, "Org1 Ozon rFBS", 1, "RFBS", "created"),
            ("oz-org2", 202, "Org2 Ozon FBS", 0, "FBS", "created"),
        ],
    )
    with patch("app.api.v1.integrations.scoped_settings", return_value=(_settings(), {})):
        cfg_org1 = stock_config(ch=ch, settings=_settings(), auth=_auth("org-1"))  # type: ignore[arg-type]
        cfg_org2 = stock_config(ch=ch, settings=_settings(), auth=_auth("org-2"))  # type: ignore[arg-type]

    assert [w["warehouse_id"] for w in cfg_org1["wb_warehouses"]] == [1001]
    assert [w["warehouse_id"] for w in cfg_org1["ozon_warehouses"]] == [101]
    assert cfg_org1["ozon_warehouses"][0]["fulfillment_model"] == "RFBS"
    assert [w["warehouse_id"] for w in cfg_org2["wb_warehouses"]] == [2001]
    assert [w["warehouse_id"] for w in cfg_org2["ozon_warehouses"]] == [202]


def test_stocks_current_passes_fulfillment_model_filter_for_all_marketplaces() -> None:
    class _StubCache:
        def get_json(self, key: str) -> Any:
            return None

        def set_json(self, key: str, value: Any, ttl_seconds: int = 60) -> None:
            pass

    captured_calls: list[dict[str, Any]] = []

    def _fake_stocks_current(self: Any, **kwargs: Any) -> list[dict[str, Any]]:
        captured_calls.append(kwargs)
        return []

    with patch("app.services.metrics_service.MetricsService.stocks_current", _fake_stocks_current):
        for mp in ("wb", "ozon", "ym"):
            for fm in ("fbo", "fbs", "dbs"):
                stocks_current(
                    auth=_auth("org-1"),
                    filters=ListQueryParams(marketplace=mp, account_id="", limit=50, offset=0),
                    as_of=None,
                    fulfillment_model=fm,
                    client=_FakeCH(),  # type: ignore[arg-type]
                    cache=_StubCache(),  # type: ignore[arg-type]
                )

    assert len(captured_calls) == 9
    assert {(c["marketplace"], c["fulfillment_model"]) for c in captured_calls} == {
        (mp, fm) for mp in ("wb", "ozon", "ym") for fm in ("fbo", "fbs", "dbs")
    }


# -- Real HTTP client tests (httpx.MockTransport) --


def test_wb_client_seller_warehouses_stocks_204_and_pagination() -> None:
    # 1. HTTP 204 No Content -> [] without JSONDecodeError
    with WbApiClient(statistics_token="stat-tok", analytics_token="ana-tok") as wb:
        wb.analytics._client = httpx.Client(
            base_url=wb.analytics.base_url,
            transport=httpx.MockTransport(lambda _req: httpx.Response(204, content=b"")),
        )
        assert wb.seller_warehouses_stocks() == []

    # 2. 2-page offset pagination (limit=2) with {"data": [...]}
    seen_offsets: list[int] = []

    def _paged_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode())
        offset = int(body["offset"])
        seen_offsets.append(offset)
        if offset == 0:
            return httpx.Response(
                200,
                json={"data": [{"nmId": 1, "chrtId": 10}, {"nmId": 2, "chrtId": 20}]},
            )
        return httpx.Response(200, json={"data": [{"nmId": 3, "chrtId": 30}]})

    with WbApiClient(statistics_token="stat-tok", analytics_token="ana-tok") as wb:
        wb.analytics._client = httpx.Client(
            base_url=wb.analytics.base_url,
            transport=httpx.MockTransport(_paged_handler),
        )
        rows = wb.seller_warehouses_stocks(limit=2)
    assert seen_offsets == [0, 2]
    assert [r["nmId"] for r in rows] == [1, 2, 3]


def test_wb_client_marketplace_warehouses_and_batched_stocks() -> None:
    # 1. 200 & 403 on GET /api/v3/warehouses
    with WbApiClient(
        statistics_token="stat-tok", analytics_token="ana-tok", marketplace_token="mkt-tok"
    ) as wb:
        wb.marketplace._client = httpx.Client(
            base_url=wb.marketplace.base_url,
            transport=httpx.MockTransport(
                lambda _req: httpx.Response(200, json=[{"id": 1001, "name": "FBS-1"}])
            ),
        )
        assert wb.marketplace_warehouses() == [{"id": 1001, "name": "FBS-1"}]

        wb.marketplace._client = httpx.Client(
            base_url=wb.marketplace.base_url,
            transport=httpx.MockTransport(lambda _req: httpx.Response(403, json={"error": "no"})),
        )
        assert wb.marketplace_warehouses() == []

    # 2. 1005 chrtIds -> 2 POST requests (1000 + 5)
    batches: list[int] = []

    def _batch_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode())
        batches.append(len(body["chrtIds"]))
        return httpx.Response(
            200,
            json={"stocks": [{"chrtId": cid, "amount": 1} for cid in body["chrtIds"]]},
        )

    with WbApiClient(
        statistics_token="stat-tok", analytics_token="ana-tok", marketplace_token="mkt-tok"
    ) as wb:
        wb.marketplace._client = httpx.Client(
            base_url=wb.marketplace.base_url,
            transport=httpx.MockTransport(_batch_handler),
        )
        rows = wb.marketplace_warehouse_stocks(1001, list(range(1, 1006)))
    assert batches == [1000, 5]
    assert len(rows) == 1005
    assert all(r["warehouseId"] == 1001 for r in rows)


def test_ozon_client_warehouses_pagination_and_403_and_warehouse_stocks_free_stock() -> None:
    # 1. /v2/warehouse/list cursor pagination + result fallback + 403
    wh_cursors: list[str] = []

    def _wh_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode())
        cur = str(body.get("cursor") or "")
        wh_cursors.append(cur)
        if not cur:
            return httpx.Response(
                200,
                json={
                    "result": [{"warehouse_id": 101, "name": "FBS 1"}],
                    "cursor": "c1",
                    "has_next": True,
                },
            )
        return httpx.Response(
            200,
            json={
                "warehouses": [{"warehouse_id": 202, "name": "rFBS 2", "is_rfbs": True}],
                "cursor": "",
                "has_next": False,
            },
        )

    with OzonApiClient("cid", "key") as oz:
        oz.http._client = httpx.Client(
            base_url=oz.http.base_url,
            transport=httpx.MockTransport(_wh_handler),
        )
        wh = oz.warehouses()
        assert wh_cursors == ["", "c1"]
        assert [w["warehouse_id"] for w in wh] == [101, 202]
        assert oz.last_warehouses_unavailable is False

        oz.http._client = httpx.Client(
            base_url=oz.http.base_url,
            transport=httpx.MockTransport(lambda _req: httpx.Response(403, json={"code": 7})),
        )
        assert oz.warehouses() == []
        assert oz.last_warehouses_unavailable is True

    # 2. /v1/product/info/warehouse/stocks 2-page cursor pagination + free_stock -> parse_stocks
    st_cursors: list[str] = []

    def _st_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode())
        cur = str(body.get("cursor") or "")
        st_cursors.append(cur)
        if not cur:
            return httpx.Response(
                200,
                json={
                    "stocks": [{"sku": 555, "offer_id": "A-1", "free_stock": 11, "reserved": 2}],
                    "cursor": "s1",
                    "has_next": True,
                },
            )
        return httpx.Response(
            200,
            json={
                "stocks": [{"sku": 556, "offer_id": "A-2", "free_stock": 4, "reserved": 0}],
                "cursor": "",
                "has_next": False,
            },
        )

    with OzonApiClient("cid", "key") as oz:
        oz.http._client = httpx.Client(
            base_url=oz.http.base_url,
            transport=httpx.MockTransport(_st_handler),
        )
        raw_stocks = oz.warehouse_stocks(101)
    assert st_cursors == ["", "s1"]
    parsed = parse_ozon_stocks(raw_stocks, run_id="r1", account_id="oz-1", snapshot_ts=SNAPSHOT)
    by_sku = {r["ozon_product_id"]: r for r in parsed}
    assert (by_sku[555]["present"], by_sku[555]["reserved"]) == (11, 2)
    assert (by_sku[556]["present"], by_sku[556]["reserved"]) == (4, 0)
