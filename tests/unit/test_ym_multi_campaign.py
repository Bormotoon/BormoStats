"""Unit tests for multi-Campaign YM support and 3-marketplace parity."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from app.api.v1 import marketplace_credentials as mc_api
from app.api.v1 import organizations as org_api
from app.core.config import Settings
from app.models.integrations import StockUpdateItem
from app.models.organization import OrgMemberRole, ShopAccountCreate
from app.services.article_economics_service import ArticleEconomicsService
from app.services.daily_pnl_service import DailyPnlService
from app.services.integrations_service import IntegrationsService
from app.services.marketplace_credentials import (
    CredentialConflictError,
    CredentialExternalAuthError,
    CredentialForbiddenError,
    discover_ym_campaigns,
    save_connection,
)
from app.services.pricing_service import PricingService
from app.services.review_service import ReviewService
from app.services.sync_service import SyncService
from fastapi import HTTPException

from common.env_validation import normalize_ym_campaign_ids, parse_ym_campaign_ids
from common.marketplace_credentials import (
    Connection,
    build_ym_campaign_accounts,
    credential_issues,
    decode,
    encode,
    legacy_account,
    load_connections,
)
from scripts import check_tokens


class _FakeResult:
    def __init__(self, rows: list[tuple[Any, ...]] | None = None, cols: list[str] | None = None):
        self.result_rows = rows or []
        self.column_names = cols or []

    def named_results(self) -> list[dict[str, Any]]:
        return [dict(zip(self.column_names, row, strict=False)) for row in self.result_rows]


# ---------------------------------------------------------------------------
# 6.1.1 Parsing, mapping stability, encode/decode backward compatibility
# ---------------------------------------------------------------------------


def test_parse_ym_campaign_ids_and_normalize() -> None:
    assert parse_ym_campaign_ids(None) == ()
    assert parse_ym_campaign_ids("   ") == ()
    assert parse_ym_campaign_ids("11111") == ("11111",)
    assert parse_ym_campaign_ids("11111, 22222;33333\n44444\t11111") == (
        "11111",
        "22222",
        "33333",
        "44444",
    )
    assert normalize_ym_campaign_ids(" 11111 ; 22222 , 11111 ") == "11111,22222"

    for bad in ("abc", "0", "-5", "11111,abc", "11111,0"):
        with pytest.raises(ValueError):
            parse_ym_campaign_ids(bad)

    too_many = ",".join(str(1000 + i) for i in range(21))
    with pytest.raises(ValueError, match="20"):
        parse_ym_campaign_ids(too_many)


def test_build_ym_campaign_accounts_preserves_legacy_and_order_changes() -> None:
    # Legacy single campaign bound to 'default', then user adds second campaign
    m1 = build_ym_campaign_accounts(("11111", "22222"), legacy_account_id="default")
    assert m1 == {"11111": "default", "22222": "22222"}

    # Scenario B: user reorders input to "22222, 11111" -> 'default' MUST stay on 11111
    m2 = build_ym_campaign_accounts(
        ("22222", "11111"), legacy_account_id="default", existing_map=m1
    )
    assert m2 == {"22222": "22222", "11111": "default"}

    # Explicit env mapping syntax
    m3 = build_ym_campaign_accounts(("11111", "22222"), legacy_account_id="11111:fby,22222:fbs")
    assert m3 == {"11111": "fby", "22222": "fbs"}

    # Collision check
    with pytest.raises(ValueError, match="Duplicate"):
        build_ym_campaign_accounts(("11111", "22222"), legacy_account_id="11111:same,22222:same")


def test_encode_decode_new_and_legacy_records() -> None:
    master = "super-secret-master-key-123456"
    # New record with campaign_accounts
    conn = Connection(
        "ym",
        "default",
        "org1",
        "managed",
        {
            "YM_API_KEY": "k1",
            "YM_BUSINESS_ID": "999",
            "YM_CAMPAIGN_ID": "11111,22222",
            "YM_API_KEY_PRICING": "",
            "YM_API_KEY_REVIEWS": "",
        },
        revision=42,
        campaign_accounts={"11111": "default", "22222": "22222"},
    )
    token = encode(conn, master)
    decoded = decode("ym", "default", "org1", token, 42, master)
    assert decoded.campaign_accounts == {"11111": "default", "22222": "22222"}
    assert decoded.account_ids == ("default", "22222")
    assert decoded.campaign_id_for("default") == "11111"
    assert decoded.campaign_id_for("22222") == "22222"
    assert decoded.permits("default", "org1")
    assert decoded.permits("22222", "org1")
    assert not decoded.permits("22222", "org2")

    # Legacy record WITHOUT campaign_accounts in encrypted JSON
    legacy_conn = Connection(
        "ym",
        "default",
        "org1",
        "managed",
        {
            "YM_API_KEY": "k1",
            "YM_BUSINESS_ID": "999",
            "YM_CAMPAIGN_ID": "11111",
            "YM_API_KEY_PRICING": "",
            "YM_API_KEY_REVIEWS": "",
        },
        revision=7,
    )
    legacy_token = encode(legacy_conn, master)
    decoded_legacy = decode("ym", "default", "org1", legacy_token, 7, master)
    assert decoded_legacy.campaign_accounts == {"11111": "default"}
    assert decoded_legacy.permits("default", "org1")

    # legacy_account must never return raw "11111,22222"
    assert legacy_account("ym", {"YM_CAMPAIGN_ID": "11111,22222"}) == "11111"
    assert credential_issues(
        "ym", {"YM_API_KEY": "k", "YM_BUSINESS_ID": "99", "YM_CAMPAIGN_ID": "bad"}
    )


# ---------------------------------------------------------------------------
# 6.1.2 save_connection, load_connections, tenant isolation, disconnect, cache
# ---------------------------------------------------------------------------


def test_save_connection_add_second_campaign_and_tenant_isolation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    master = "test-master-key-0123456789"
    settings = Settings(
        CH_USER="app",
        CH_PASSWORD="pw",
        ADMIN_API_KEY="admin-key-123456",
        WEBHOOK_SECRET_KEY=master,
        REDIS_PASSWORD="rp",
    )

    class FakeRedisLock:
        def acquire(self, blocking: bool = False) -> bool:
            return True

        def release(self) -> None:
            pass

    class FakeRedis:
        def __enter__(self) -> FakeRedis:
            return self

        def __exit__(self, *args: Any) -> None:
            pass

        def lock(self, *args: Any, **kwargs: Any) -> FakeRedisLock:
            return FakeRedisLock()

    monkeypatch.setattr(
        "app.services.marketplace_credentials.Redis.from_url", lambda *a, **k: FakeRedis()
    )
    monkeypatch.setattr("app.api.v1.organizations.Redis.from_url", lambda *a, **k: FakeRedis())

    dim_accounts: dict[tuple[str, str], str] = {}
    conn_rows: list[tuple[Any, ...]] = []

    class FakeCH:
        def query(
            self, sql: str, parameters: dict[str, Any] | None = None, **kwargs: Any
        ) -> _FakeResult:
            p = parameters or {}
            if "FROM dim_account" in sql and "account_id = {aid:String}" in sql:
                aid = p.get("aid", "")
                mp = p.get("mp", "ym")
                if (mp, aid) in dim_accounts:
                    return _FakeResult(
                        [(aid, mp, dim_accounts[(mp, aid)], f"YM {aid}", True, datetime.now(UTC))],
                        [
                            "account_id",
                            "marketplace",
                            "organization_id",
                            "title",
                            "is_active",
                            "created_at",
                        ],
                    )
                return _FakeResult([])
            if "FROM dim_account" in sql:
                return _FakeResult([(mp, aid, org) for (mp, aid), org in dim_accounts.items()])
            if "FROM sys_marketplace_connection" in sql:
                return _FakeResult(conn_rows[-1:] if conn_rows else [])
            return _FakeResult([])

        def command(self, sql: str, parameters: dict[str, Any] | None = None) -> None:
            p = parameters or {}
            if "INSERT INTO dim_account" in sql:
                mp_val = str(p.get("mp") or p.get("marketplace") or "")
                aid_val = str(p.get("aid") or p.get("account_id") or "")
                org_val = str(p.get("oid") or p.get("org_id") or p.get("organization_id") or "")
                dim_accounts[(mp_val, aid_val)] = org_val

        def insert(
            self, table: str, data: list[list[Any]], column_names: list[str] | None = None
        ) -> None:
            if table == "sys_marketplace_connection":
                conn_rows.append(tuple(data[0]))
            elif table == "dim_account":
                for row in data:
                    dim_accounts[(row[1], row[2])] = row[0]

    ch = FakeCH()
    # 1. Save initial FBY campaign
    c1 = save_connection(
        ch,
        settings,
        "default",
        "ym",
        {"YM_API_KEY": "secret-1", "YM_BUSINESS_ID": "500", "YM_CAMPAIGN_ID": "11111"},
        0,
    )
    assert c1.campaign_ids == ("11111",)
    assert ("ym", "11111") in dim_accounts

    # 2. Cannot change YM_BUSINESS_ID
    with pytest.raises(CredentialConflictError, match="already bound"):
        save_connection(ch, settings, "default", "ym", {"YM_BUSINESS_ID": "999"}, c1.revision)

    # 3. Can add FBS campaign 22222 in same business + cache invalidated via API
    cache = MagicMock()
    auth = SimpleNamespace(
        role=OrgMemberRole.owner, is_platform_admin=False, organization_id="default"
    )
    res_api = mc_api.update_connection(
        "ym",
        mc_api.ConnectionUpdate(
            revision=str(c1.revision), values={"YM_CAMPAIGN_ID": "11111, 22222"}
        ),
        ch,
        cache,
        settings,
        auth,
    )
    assert res_api["campaign_ids"] == ["11111", "22222"]
    assert res_api["account_ids"] == ["11111", "22222"]
    assert "secret-1" not in str(res_api)
    cache.invalidate.assert_called_once()
    assert ("ym", "22222") in dim_accounts

    # 4. Tenant isolation: another org cannot steal secondary YM account_id via organizations API
    with pytest.raises(HTTPException) as exc_info:
        org_api.create_shop_account(
            "org2",
            ShopAccountCreate(account_id="22222", marketplace="ym", title="Stolen"),
            ch,
            None,
            settings,
        )
    assert exc_info.value.status_code == 409

    # 5. Another org cannot add a campaign owned by default
    dim_accounts[("ym", "33333")] = "org2"
    loaded = load_connections(ch, {}, master)["ym"]
    with pytest.raises(CredentialForbiddenError):
        save_connection(
            ch,
            settings,
            "default",
            "ym",
            {"YM_CAMPAIGN_ID": "11111,22222,33333"},
            loaded.revision,
        )

    # 6. Disconnect preserves YM_BUSINESS_ID, YM_CAMPAIGN_ID, campaign_accounts, clears secrets
    disconnected = save_connection(
        ch, settings, "default", "ym", {}, loaded.revision, disconnect=True
    )
    assert disconnected.value("YM_API_KEY") == ""
    assert disconnected.value("YM_BUSINESS_ID") == "500"
    assert disconnected.value("YM_CAMPAIGN_ID") == "11111,22222"
    assert disconnected.campaign_accounts == {"11111": "11111", "22222": "22222"}


# ---------------------------------------------------------------------------
# 6.1.3 IntegrationsService._push_ym_stock (FBY blocked, FBS allowed, partner isolated)
# ---------------------------------------------------------------------------


def test_push_ym_stock_fby_blocked_fbs_allowed_and_partner_isolated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pushed_calls: list[tuple[str, int, list[tuple[str, int]]]] = []

    class FakeYmActions:
        def __init__(
            self, *, api_key: str, business_id: str, campaign_id: str, stock_mode: str
        ) -> None:
            self._cid = campaign_id

        def __enter__(self) -> FakeYmActions:
            return self

        def __exit__(self, *args: Any) -> None:
            pass

        def set_stocks(self, warehouse_id: int, stocks: list[tuple[str, int]]) -> Any:
            pushed_calls.append((self._cid, warehouse_id, stocks))
            return SimpleNamespace(ok=True, status_code=200, body={})

    monkeypatch.setattr("app.services.integrations_service.YmActionsClient", FakeYmActions)

    ym_conn = Connection(
        "ym",
        "11111",
        "default",
        "managed",
        {
            "YM_API_KEY": "k",
            "YM_BUSINESS_ID": "500",
            "YM_CAMPAIGN_ID": "11111,22222",
            "YM_API_KEY_PRICING": "",
            "YM_API_KEY_REVIEWS": "",
        },
        campaign_accounts={"11111": "11111", "22222": "22222"},
    )
    settings = Settings(
        CH_USER="app",
        CH_PASSWORD="pw",
        ADMIN_API_KEY="adm",
        WEBHOOK_SECRET_KEY="sec",
        REDIS_PASSWORD="rp",
        MARKETPLACE_ACTIONS_ENABLED=True,
        YM_API_KEY="k",
        YM_BUSINESS_ID="500",
        YM_CAMPAIGN_ID="11111,22222",
        YM_STOCK_MODE="partner",
    )

    class FakeCH:
        def query(
            self, sql: str, parameters: dict[str, Any] | None = None, **kwargs: Any
        ) -> _FakeResult:
            p = parameters or {}
            if "FROM raw_ym_campaigns" in sql:
                return _FakeResult([("11111", "FBY"), ("22222", "FBS")])
            if "FROM dim_account" in sql:
                return _FakeResult([(1,)])
            if "FROM raw_ym_stocks" in sql:
                aid = p.get("aid")
                return _FakeResult([(777,)] if aid == "22222" else [(888,)])
            return _FakeResult([])

    svc = IntegrationsService(FakeCH(), settings, "default")  # type: ignore[arg-type]

    # 1. Explicit FBY -> blocked
    res_fby = svc._push_ym_stock(
        [StockUpdateItem(sku="SKU-1", stock=10, warehouse_id=888)],
        account_id="11111",
        ym_conn=ym_conn,
    )
    assert not res_fby.success
    assert "FBY" in res_fby.errors[0]

    # 2. Explicit FBS with wrong warehouse (belongs to 11111, not 22222) -> rejected
    res_wrong_wh = svc._push_ym_stock(
        [StockUpdateItem(sku="SKU-1", stock=10, warehouse_id=888)],
        account_id="22222",
        ym_conn=ym_conn,
    )
    assert not res_wrong_wh.success
    assert "warehouse" in res_wrong_wh.errors[0]

    # 3. Explicit FBS with own warehouse 777 -> succeeds with exact campaign_id 22222
    res_fbs = svc._push_ym_stock(
        [StockUpdateItem(sku="SKU-1", stock=10, warehouse_id=777)],
        account_id="22222",
        ym_conn=ym_conn,
    )
    assert res_fbs.success
    assert pushed_calls == [("22222", 777, [("SKU-1", 10)])]

    # 4. Ambiguous push with 2 non-FBY campaigns and no account_id -> rejected
    class TwoFbsCH(FakeCH):
        def query(self, sql: str, parameters: dict[str, Any] | None = None) -> _FakeResult:
            if "FROM raw_ym_campaigns" in sql:
                return _FakeResult([("11111", "FBS"), ("22222", "EXPRESS")])
            return super().query(sql, parameters)

    svc2 = IntegrationsService(TwoFbsCH(), settings, "default")  # type: ignore[arg-type]
    res_ambig = svc2._push_ym_stock(
        [StockUpdateItem(sku="SKU-1", stock=10, warehouse_id=777)],
        account_id=None,
        ym_conn=ym_conn,
    )
    assert not res_ambig.success
    assert "account_id" in res_ambig.errors[0]


# ---------------------------------------------------------------------------
# 6.1.4 ArticleEconomicsService: empty secondary account must NOT cause missing
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("mp", ["ym", "wb", "ozon"])
def test_economics_empty_secondary_account_does_not_mark_finance_missing(mp: str) -> None:
    d_from = date(2026, 11, 1)
    d_to = date(2026, 11, 1)

    class FakeCH:
        def query_df(self, *args: Any, **kwargs: Any) -> Any:
            return None

        def query_row_block_stream(self, *args: Any, **kwargs: Any) -> Any:
            ozon_payload = json.dumps(
                {
                    "operation_id": 1,
                    "operation_type": "OperationAgentDeliveredToCustomer",
                    "operation_type_name": "Доставка покупателю",
                    "operation_date": f"{d_from.isoformat()} 10:00:00",
                    "posting": {
                        "posting_number": "post1",
                        "order_date": f"{d_from.isoformat()} 09:00:00",
                    },
                    "items": [{"sku": "P1", "name": "Item 1"}],
                    "accruals_for_sale": 2000.0,
                    "sale_commission": -150.0,
                    "delivery_charge": 0.0,
                    "return_delivery_charge": 0.0,
                    "amount": 1800.0,
                    "services": [],
                }
            )

            class _Stream:
                def __enter__(self) -> _Stream:
                    return self

                def __iter__(self) -> Any:
                    return iter([[("acc1", ozon_payload)]])

                def __exit__(self, *exc: Any) -> None:
                    return None

            return _Stream()

        def query(self, sql: str, parameters: dict[str, Any] | None = None) -> _FakeResult:
            if "FROM dim_account" in sql:
                return _FakeResult([(mp, "acc1"), (mp, "acc2")])
            if "FROM dim_organization_settings" in sql:
                return _FakeResult([])
            if "FROM dim_offer_cost" in sql or "FROM dim_sku_cost" in sql:
                return _FakeResult([])
            if "FROM dim_product" in sql and "title" in sql:
                return _FakeResult(
                    [(mp, "acc1", "P1", "SKU-1", "Item 1", "", 100.0)],
                    [
                        "marketplace",
                        "account_id",
                        "product_id",
                        "offer_id",
                        "title",
                        "image_url",
                        "cost_price",
                    ],
                )
            if "FROM dim_offer_cost" in sql:
                return _FakeResult([], ["offer_id", "cost_price_rub"])
            if "FROM stg_sales" in sql:
                if "SELECT DISTINCT account_id" in sql:
                    return _FakeResult([("acc1",)])
                if mp == "ym":
                    return _FakeResult(
                        [
                            (
                                "acc1",
                                d_from,
                                "ord1",
                                "SKU-1",
                                "P1",
                                2,
                                1000.0,
                                2000.0,
                                0,
                                1800.0,
                                "{}",
                            )
                        ],
                        [
                            "account_id",
                            "day",
                            "order_id",
                            "offer_id",
                            "product_id",
                            "qty",
                            "price_gross",
                            "revenue",
                            "is_return",
                            "payout",
                            "meta_json",
                        ],
                    )
                if mp == "wb":
                    return _FakeResult(
                        [(d_from, "acc1", "P1", 2, 2000.0, 10.0, 20.0, 50.0)],
                        [
                            "day",
                            "account_id",
                            "product_id",
                            "qty",
                            "revenue",
                            "commission_pct",
                            "acquiring_rub",
                            "logistics_rub",
                        ],
                    )
            if "FROM raw_ym_finance" in sql:
                return _FakeResult(
                    [
                        (
                            "acc1",
                            d_from,
                            "tx1",
                            "ord1",
                            "SKU-1",
                            "accrual",
                            "",
                            "S1",
                            "",
                            "",
                            1800.0,
                            1800.0,
                            "{}",
                        )
                    ],
                    [
                        "account_id",
                        "event_date",
                        "transaction_id",
                        "order_id",
                        "offer_id",
                        "transaction_type",
                        "service_type",
                        "service_name",
                        "transaction_source",
                        "payment_status",
                        "amount",
                        "payout",
                        "payload",
                    ],
                )
            if "FROM raw_wb_sales_report" in sql:
                wb_payload = json.dumps(
                    {
                        "nm_id": "P1",
                        "rrd_id": 1,
                        "doc_type_name": "Продажа",
                        "quantity": 2,
                        "retail_price_withdisc_rub": 1000.0,
                        "retail_amount": 2000.0,
                        "ppvz_for_pay": 1800.0,
                        "delivery_rub": 50.0,
                        "penalty": 0.0,
                        "storage_fee": 0.0,
                        "acquiring_fee": 20.0,
                        "acceptance": 0.0,
                        "date_from": d_from.isoformat(),
                        "sale_dt": d_from.isoformat(),
                    }
                )
                return _FakeResult(
                    [(d_from, "acc1", wb_payload)],
                    ["day", "account_id", "payload"],
                )
            if "FROM raw_ozon_finance" in sql:
                return _FakeResult(
                    [
                        (
                            "acc1",
                            d_from,
                            "op1",
                            "OperationAgentDeliveredToCustomer",
                            "post1",
                            "P1",
                            2,
                            2000.0,
                            -150.0,
                            -50.0,
                            0.0,
                            1800.0,
                            "{}",
                        )
                    ],
                    [
                        "account_id",
                        "operation_date",
                        "operation_id",
                        "operation_type",
                        "posting_number",
                        "product_id",
                        "qty",
                        "accruals_for_sale",
                        "sale_commission",
                        "services_total",
                        "delivery_charge",
                        "amount",
                        "payload",
                    ],
                )
            if "FROM mrt_finance_daily" in sql:
                return _FakeResult(
                    [("acc1", 1800.0, 1, d_from)],
                    ["account_id", "total_net_accrued", "fin_days", "last_day"],
                )
            return _FakeResult([])

    res = ArticleEconomicsService(FakeCH(), "default").build(d_from, d_to, marketplace=mp)  # type: ignore[arg-type]
    assert res["errors"] == []
    assert not any("Не удалось загрузить" in w for w in res.get("warnings", []))
    assert res["finance_status"] == "complete"
    assert "reconciliation_unavailable_accounts" not in res or f"{mp}:acc2" not in (
        res.get("reconciliation_unavailable_accounts") or []
    )


# ---------------------------------------------------------------------------
# 6.1.5 PricingService, 6.1.6 SyncService, 6.1.7 ReviewService, 6.1.8 check_tokens
# ---------------------------------------------------------------------------


def test_pricing_service_account_scoping_and_compare_determinism() -> None:
    captured_sql: list[tuple[str, dict[str, Any]]] = []

    class FakeCH:
        def query(
            self, sql: str, parameters: dict[str, Any] | None = None, **kwargs: Any
        ) -> _FakeResult:
            captured_sql.append((sql, parameters or {}))
            if "FROM mrt_price_current" in sql and "DISTINCT" in sql:
                return _FakeResult([("22222", "SKU-1")], ["account_id", "offer_id"])
            if "FROM mrt_price_current" in sql or "FROM dim_price_rule" in sql:
                return _FakeResult([])
            if "FROM dim_account" in sql:
                return _FakeResult([(1,)])
            return _FakeResult([])

        def insert(self, *args: Any, **kwargs: Any) -> None:
            pass

    svc = PricingService(FakeCH(), "default")  # type: ignore[arg-type]
    svc.compare()
    assert any(
        "argMinIf(p.seller_price, p.account_id, p.marketplace = 'ym')" in s for s, _ in captured_sql
    )

    res = svc.import_targets("ym", "SKU-1;950", account_id="22222")
    assert res.imported == 1
    assert any(p.get("aid") == "22222" for _, p in captured_sql)


def test_sync_service_worst_status_across_campaigns() -> None:
    class FakeCH:
        def query(
            self, sql: str, parameters: dict[str, Any] | None = None, **kwargs: Any
        ) -> _FakeResult:
            if "SELECT account_id FROM dim_account" in sql:
                return _FakeResult([("11111",), ("22222",)])
            if "FROM dim_account" in sql:
                return _FakeResult([("ym", "11111"), ("ym", "22222")])
            if "FROM sys_task_runs" in sql:
                return _FakeResult(
                    [
                        (
                            "tasks.ym_collect.ym_orders_recent",
                            "r2",
                            "success",
                            "2026-11-01 10:01:00",
                            "2026-11-01 10:01:05",
                            10,
                            "ok",
                            '{"account_id": "22222"}',
                        ),
                        (
                            "tasks.ym_collect.ym_orders_recent",
                            "r1",
                            "rate_limited",
                            "2026-11-01 10:00:00",
                            "2026-11-01 10:00:05",
                            0,
                            "HTTP 420",
                            '{"account_id": "11111"}',
                        ),
                    ]
                )
            return _FakeResult([])

    settings = Settings(
        CH_USER="app",
        CH_PASSWORD="pw",
        ADMIN_API_KEY="adm",
        WEBHOOK_SECRET_KEY="sec",
        REDIS_PASSWORD="rp",
    )
    st = SyncService(FakeCH(), settings, "default").status("ym")  # type: ignore[arg-type]
    assert st["overall_status"] == "partial"
    orders_ds = next(d for d in st["datasets"] if d["dataset"] == "orders")
    assert orders_ds["status"] == "rate_limited"
    assert len(orders_ds["accounts"]) == 2


def test_review_service_child_ym_account_includes_primary_business_reviews(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: list[dict[str, Any]] = []
    ym_conn = Connection(
        "ym",
        "11111",
        "default",
        "managed",
        {
            "YM_API_KEY": "k",
            "YM_BUSINESS_ID": "500",
            "YM_CAMPAIGN_ID": "11111,22222",
            "YM_API_KEY_PRICING": "",
            "YM_API_KEY_REVIEWS": "",
        },
        campaign_accounts={"11111": "11111", "22222": "22222"},
    )
    monkeypatch.setattr("app.services.review_service.connections", lambda *a, **k: {"ym": ym_conn})

    class FakeCH:
        def query(
            self, sql: str, parameters: dict[str, Any] | None = None, **kwargs: Any
        ) -> _FakeResult:
            captured.append(parameters or {})
            return _FakeResult([])

    settings = Settings(
        CH_USER="app",
        CH_PASSWORD="pw",
        ADMIN_API_KEY="adm",
        WEBHOOK_SECRET_KEY="sec",
        REDIS_PASSWORD="rp",
    )
    ReviewService(FakeCH(), "default", settings).list_reviews(marketplace="ym", account_id="22222")  # type: ignore[arg-type]
    assert any(p.get("aids") == ["22222", "11111"] for p in captured)


def test_check_tokens_verifies_all_ym_campaigns(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("YM_API_KEY", "k")
    monkeypatch.setenv("YM_BUSINESS_ID", "500")
    monkeypatch.setenv("YM_CAMPAIGN_ID", "11111,22222")

    def fake_req(method: str, url: str, **kwargs: Any) -> tuple[int, Any]:
        if "/v2/campaigns" in url:
            return 200, {
                "campaigns": [
                    {"id": 11111, "placementType": "FBY", "business": {"id": 500}},
                    {"id": 22222, "placementType": "FBS", "business": {"id": 500}},
                ],
                "pager": {"pagesCount": 1},
            }
        return 200, {"status": "OK"}

    monkeypatch.setattr(check_tokens, "_request_json", fake_req)
    ok_res = check_tokens._check_yandex_market(5.0)
    assert ok_res.ok
    assert "11111:FBY, 22222:FBS" in ok_res.detail

    monkeypatch.setenv("YM_CAMPAIGN_ID", "11111,99999")
    bad_res = check_tokens._check_yandex_market(5.0)
    assert not bad_res.ok
    assert "99999" in bad_res.detail


def test_save_connection_managed_reorder_replace_and_legacy_preserve(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeRedisLock:
        def acquire(self, blocking: bool = False) -> bool:
            return True

        def release(self) -> None:
            pass

    class FakeRedis:
        def __enter__(self) -> FakeRedis:
            return self

        def __exit__(self, *args: Any) -> None:
            pass

        def lock(self, *args: Any, **kwargs: Any) -> FakeRedisLock:
            return FakeRedisLock()

    monkeypatch.setattr(
        "app.services.marketplace_credentials.Redis.from_url", lambda *a, **k: FakeRedis()
    )
    monkeypatch.delenv("YM_ACCOUNT_ID", raising=False)
    settings = Settings(
        CH_USER="app",
        CH_PASSWORD="pw",
        ADMIN_API_KEY="adm",
        WEBHOOK_SECRET_KEY="sec",
        REDIS_PASSWORD="rp",
    )
    conn_rows: list[tuple[Any, ...]] = []
    accounts: dict[tuple[str, str], str] = {}

    class FakeCH:
        def query(self, sql: str, parameters: dict[str, Any] | None = None) -> _FakeResult:
            if "FROM sys_marketplace_connection" in sql:
                return _FakeResult(conn_rows[-1:] if conn_rows else [])
            if "FROM dim_account" in sql:
                aid = (parameters or {}).get("aid") or (parameters or {}).get("account_id")
                if aid and ("ym", aid) in accounts:
                    return _FakeResult(
                        [(aid, "ym", accounts[("ym", aid)], f"YM {aid}", True, datetime.now(UTC))],
                        [
                            "account_id",
                            "marketplace",
                            "organization_id",
                            "title",
                            "is_active",
                            "created_at",
                        ],
                    )
                if not aid:
                    return _FakeResult([("ym", a, o) for (_, a), o in accounts.items()])
                return _FakeResult([])
            return _FakeResult([])

        def command(self, sql: str, parameters: dict[str, Any] | None = None) -> None:
            p = parameters or {}
            if "INSERT INTO dim_account" in sql:
                aid_val = str(p.get("aid") or p.get("account_id") or "")
                org_val = str(p.get("oid") or p.get("org_id") or p.get("organization_id") or "")
                accounts[("ym", aid_val)] = org_val

        def insert(
            self, table: str, data: list[list[Any]], column_names: list[str] | None = None
        ) -> None:
            if table == "sys_marketplace_connection" and data:
                conn_rows.append(tuple(data[0]))
            elif table == "dim_account":
                for row in data:
                    accounts[(row[1], row[2])] = row[0]

    ch = FakeCH()
    # 1) Managed "11111" -> save "22222, 11111" succeeds (no 409) with {"22222": "22222", ...}
    conn1 = save_connection(
        ch,  # type: ignore[arg-type]
        settings,
        "default",
        "ym",
        {"YM_API_KEY": "k1", "YM_BUSINESS_ID": "500", "YM_CAMPAIGN_ID": "11111"},
        0,
    )
    assert conn1.campaign_accounts == {"11111": "11111"}
    conn2 = save_connection(
        ch,  # type: ignore[arg-type]
        settings,
        "default",
        "ym",
        {"YM_API_KEY": "k1", "YM_BUSINESS_ID": "500", "YM_CAMPAIGN_ID": "22222, 11111"},
        conn1.revision,
    )
    assert conn2.campaign_accounts == {"22222": "22222", "11111": "11111"}

    # 2) Managed "11111" -> replace with "22222" yields {"22222": "22222"} and account_id="22222"
    conn_rows.clear()
    accounts.clear()
    conn_init = save_connection(
        ch,  # type: ignore[arg-type]
        settings,
        "default",
        "ym",
        {"YM_API_KEY": "k1", "YM_BUSINESS_ID": "500", "YM_CAMPAIGN_ID": "11111"},
        0,
    )
    conn_rep = save_connection(
        ch,  # type: ignore[arg-type]
        settings,
        "default",
        "ym",
        {"YM_API_KEY": "k1", "YM_BUSINESS_ID": "500", "YM_CAMPAIGN_ID": "22222"},
        conn_init.revision,
    )
    assert conn_rep.campaign_accounts == {"22222": "22222"}
    assert conn_rep.account_id == "22222"

    # 3) Legacy "11111" -> "default", saving "22222, 11111" keeps "11111"->"default"
    monkeypatch.setenv("YM_ACCOUNT_ID", "default")
    conn_rows.clear()
    accounts.clear()
    accounts[("ym", "default")] = "default"
    conn_rows.append(
        (
            "ym",
            "default",
            "default",
            encode(
                Connection(
                    marketplace="ym",
                    account_id="default",
                    organization_id="default",
                    values={
                        "YM_API_KEY": "k1",
                        "YM_API_KEY_PRICING": "",
                        "YM_API_KEY_REVIEWS": "",
                        "YM_BUSINESS_ID": "500",
                        "YM_CAMPAIGN_ID": "11111",
                    },
                    source="managed",
                    revision=1,
                    available=True,
                ),
                settings.webhook_secret_key,
            ),
            1,
        )
    )
    conn_leg = save_connection(
        ch,  # type: ignore[arg-type]
        settings,
        "default",
        "ym",
        {"YM_API_KEY": "k1", "YM_BUSINESS_ID": "500", "YM_CAMPAIGN_ID": "22222, 11111"},
        1,
    )
    assert conn_leg.campaign_accounts == {"11111": "default", "22222": "22222"}


def test_sync_service_not_run_account_and_business_task_meta_indexing() -> None:
    class FakeCH:
        def query(
            self, sql: str, parameters: dict[str, Any] | None = None, **kwargs: Any
        ) -> _FakeResult:
            if "FROM dim_account" in sql:
                return _FakeResult([("ym", "11111"), ("ym", "22222")])
            if "FROM sys_task_runs" in sql:
                return _FakeResult(
                    [
                        (
                            "tasks.ym_collect.ym_orders_recent",
                            "r1",
                            "success",
                            "2026-11-01 10:00:00",
                            "2026-11-01 10:00:05",
                            5,
                            "ok",
                            '{"account_id": "11111"}',
                        ),
                        (
                            "tasks.ym_collect.ym_finance_recent",
                            "r2",
                            "success",
                            "2026-11-01 10:01:00",
                            "2026-11-01 10:01:05",
                            10,
                            "ok",
                            json.dumps(
                                {
                                    "account_ids": ["11111", "22222"],
                                    "accounts": {
                                        "11111": {"status": "success"},
                                        "22222": {"status": "success"},
                                    },
                                }
                            ),
                        ),
                        (
                            "tasks.ym_collect.ym_stocks_snapshot",
                            "r3",
                            "success",
                            "2026-11-01 10:02:00",
                            "2026-11-01 10:02:05",
                            7,
                            "ok",
                            '{"account_id": "11111"}',
                        ),
                        (
                            "tasks.ym_collect.ym_stocks_snapshot",
                            "r4",
                            "success",
                            "2026-11-01 10:03:00",
                            "2026-11-01 10:03:05",
                            8,
                            "ok",
                            '{"account_id": "22222"}',
                        ),
                    ]
                )
            return _FakeResult([])

    settings = Settings(
        CH_USER="app",
        CH_PASSWORD="pw",
        ADMIN_API_KEY="adm",
        WEBHOOK_SECRET_KEY="sec",
        REDIS_PASSWORD="rp",
    )
    svc = SyncService(FakeCH(), settings, "default")  # type: ignore[arg-type]
    st_all = svc.status("ym")
    assert st_all["overall_status"] == "partial"
    orders_ds = next(d for d in st_all["datasets"] if d["dataset"] == "orders")
    assert {a["account_id"]: a["status"] for a in orders_ds["accounts"]} == {
        "11111": "completed",
        "22222": "not_run",
    }

    fin_ds_all = next(d for d in st_all["datasets"] if d["dataset"] == "finance")
    assert fin_ds_all["rows_ingested"] == 10
    stocks_ds_all = next(d for d in st_all["datasets"] if d["dataset"] == "stocks")
    assert stocks_ds_all["rows_ingested"] == 15

    st_22222 = svc.status("ym", account_id="22222")
    fin_ds = next(d for d in st_22222["datasets"] if d["dataset"] == "finance")
    assert fin_ds["status"] == "completed"


def test_discover_ym_campaigns_validation_and_error_mapping(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from collectors.ym.errors import YmAuthError

    settings = Settings(
        CH_USER="app",
        CH_PASSWORD="pw",
        ADMIN_API_KEY="adm",
        WEBHOOK_SECRET_KEY="sec",
        REDIS_PASSWORD="rp",
    )
    enc = encode(
        Connection(
            marketplace="ym",
            account_id="11111",
            organization_id="default",
            source="managed",
            values={
                "YM_API_KEY": "secret-key",
                "YM_API_KEY_PRICING": "",
                "YM_API_KEY_REVIEWS": "",
                "YM_BUSINESS_ID": "500",
                "YM_CAMPAIGN_ID": "11111",
            },
            revision=1,
            available=True,
            campaign_accounts={"11111": "11111"},
        ),
        settings.webhook_secret_key,
    )

    class FakeCH:
        def query(self, sql: str, parameters: dict[str, Any] | None = None) -> _FakeResult:
            if "FROM sys_marketplace_connection" in sql:
                return _FakeResult([("ym", "11111", "default", enc, 1)])
            if "FROM dim_account" in sql:
                return _FakeResult([("ym", "11111", "default")])
            return _FakeResult([])

    class FakeYmClient:
        mode = "ok"

        def __init__(self, api_key: str) -> None:
            self.api_key = api_key

        def campaigns(self) -> list[dict[str, Any]]:
            if self.mode == "auth_err":
                raise YmAuthError("bad token")
            return [
                {"id": 11111, "placementType": "FBY", "business": {"id": 500}, "domain": "a"},
                {"id": 22222, "placementType": "FBS", "business": {"id": 500}, "domain": "b"},
                {"id": 99999, "placementType": "DBS", "business": {"id": 999}, "domain": "c"},
            ]

        def close(self) -> None:
            pass

    monkeypatch.setattr("collectors.ym.client.YmClient", FakeYmClient)
    ch = FakeCH()

    found = discover_ym_campaigns(ch, settings, "default")  # type: ignore[arg-type]
    assert [c["campaign_id"] for c in found] == ["11111", "22222"]
    assert "secret-key" not in json.dumps(found)

    with pytest.raises(CredentialConflictError):
        discover_ym_campaigns(ch, settings, "default", business_id_override="999")  # type: ignore[arg-type]

    FakeYmClient.mode = "auth_err"
    with pytest.raises(CredentialExternalAuthError):
        discover_ym_campaigns(ch, settings, "default")  # type: ignore[arg-type]

    auth = SimpleNamespace(organization_id="default", role=OrgMemberRole.owner)
    with pytest.raises(HTTPException) as exc_info:
        mc_api.discover_campaigns(
            mc_api.YmDiscoverRequest(),
            ch,  # type: ignore[arg-type]
            settings,
            auth,
        )
    assert exc_info.value.status_code == 401


def test_daily_pnl_multi_account_partial_vs_empty_secondary() -> None:
    d = date(2026, 11, 1)

    def make_ch(fbs_has_sales: bool) -> Any:
        class FakeCH:
            def query(
                self, sql: str, parameters: dict[str, Any] | None = None, **kwargs: Any
            ) -> _FakeResult:
                if "FROM dim_organization_settings" in sql:
                    return _FakeResult([])
                if "FROM stg_sales" in sql:
                    rows: list[tuple[Any, ...]] = [
                        (d, "ym", "11111", 2, 100.0, 0, 0.0, 2000.0, 0.0, 1800.0)
                    ]
                    if fbs_has_sales:
                        rows.append((d, "ym", "22222", 1, 50.0, 0, 0.0, 1000.0, 0.0, 900.0))
                    return _FakeResult(
                        rows,
                        [
                            "day",
                            "marketplace",
                            "account_id",
                            "qty",
                            "cogs",
                            "missing_costs",
                            "net_buyer_revenue",
                            "sales_revenue",
                            "returns_amount",
                            "payout_after_commission",
                        ],
                    )
                if "FROM raw_ym_finance" in sql:
                    return _FakeResult(
                        [(d, "11111", "tx1", "ord1", "accrual", "", 1800.0, 1800.0, "{}")],
                        [
                            "day",
                            "account_id",
                            "transaction_id",
                            "order_id",
                            "transaction_type",
                            "service_type",
                            "amount",
                            "payout",
                            "payload",
                        ],
                    )
                if "FROM mrt_finance_daily" in sql:
                    return _FakeResult(
                        [(d, "ym", "11111", 2000.0, 1800.0, 0.0, 0.0)],
                        [
                            "day",
                            "marketplace",
                            "account_id",
                            "revenue",
                            "net_accrued",
                            "financing",
                            "ads",
                        ],
                    )
                if "FROM mrt_" in sql or "FROM fct_" in sql or "FROM sys_" in sql:
                    return _FakeResult([])
                if "FROM dim_account" in sql:
                    return _FakeResult([("ym", "11111"), ("ym", "22222")])
                return _FakeResult([])

        return FakeCH()

    res_partial = DailyPnlService(make_ch(True), "default").build(d, d, marketplace="ym")
    assert res_partial["finance_status"] == "partial"
    assert res_partial["items"][0]["profit"] is None

    res_complete = DailyPnlService(make_ch(False), "default").build(d, d, marketplace="ym")
    assert res_complete["finance_status"] == "complete"
    assert res_complete["items"][0]["profit"] is not None


def test_economics_mixed_three_marketplaces_parity() -> None:
    d_from = date(2026, 11, 1)
    d_to = date(2026, 11, 1)

    class FakeCH:
        def query_df(self, *args: Any, **kwargs: Any) -> Any:
            return None

        def query_row_block_stream(self, *args: Any, **kwargs: Any) -> Any:
            ozon_payload = json.dumps(
                {
                    "accrual_id": 1,
                    "unit_number": "post1",
                    "operation_type": "OperationAgentDeliveredToCustomer",
                    "operation_type_name": "Доставка покупателю",
                    "date": d_from.isoformat(),
                    "posting": {
                        "posting_number": "post1",
                        "order_date": f"{d_from.isoformat()} 09:00:00",
                        "products": [{"sku": "OZ1", "name": "Ozon Item", "quantity": 1}],
                    },
                    "accruals_for_sale": 1000.0,
                    "sale_commission": -100.0,
                    "delivery_charge": 0.0,
                    "return_delivery_charge": 0.0,
                    "total_amount": 900.0,
                    "services": [],
                }
            )

            class _Stream:
                def __enter__(self) -> _Stream:
                    return self

                def __iter__(self) -> Any:
                    return iter([[("oz1", ozon_payload)]])

                def __exit__(self, *exc: Any) -> None:
                    return None

            return _Stream()

        def query(self, sql: str, parameters: dict[str, Any] | None = None) -> _FakeResult:
            if "FROM dim_account" in sql:
                return _FakeResult(
                    [("wb", "wb1"), ("ozon", "oz1"), ("ym", "11111"), ("ym", "22222")]
                )
            if "FROM dim_organization_settings" in sql:
                return _FakeResult([])
            if "FROM dim_offer_cost" in sql or "FROM dim_sku_cost" in sql:
                return _FakeResult([])
            if "FROM dim_product" in sql and "title" in sql:
                return _FakeResult(
                    [
                        ("wb", "wb1", "WB1", "SKU-WB", "WB Item", "", 100.0),
                        ("ozon", "oz1", "OZ1", "SKU-OZ", "Ozon Item", "", 100.0),
                        ("ym", "11111", "YM1", "SKU-YM", "YM FBY", "", 100.0),
                        ("ym", "22222", "YM1", "SKU-YM", "YM FBS", "", 100.0),
                    ],
                    [
                        "marketplace",
                        "account_id",
                        "product_id",
                        "offer_id",
                        "title",
                        "image_url",
                        "cost_price",
                    ],
                )
            if "FROM dim_offer_cost" in sql:
                return _FakeResult([], ["offer_id", "cost_price_rub"])
            if "FROM stg_sales" in sql:
                if "SELECT DISTINCT account_id" in sql:
                    return _FakeResult([("11111",), ("22222",)])
                if "marketplace = 'ym'" in sql or "marketplace='ym'" in sql:
                    return _FakeResult(
                        [
                            (
                                "11111",
                                d_from,
                                "o1",
                                "SKU-YM",
                                "YM1",
                                1,
                                1000.0,
                                1000.0,
                                0,
                                900.0,
                                "{}",
                            ),
                            (
                                "22222",
                                d_from,
                                "o2",
                                "SKU-YM",
                                "YM1",
                                1,
                                1200.0,
                                1200.0,
                                0,
                                1050.0,
                                "{}",
                            ),
                        ],
                        [
                            "account_id",
                            "day",
                            "order_id",
                            "offer_id",
                            "product_id",
                            "qty",
                            "price_gross",
                            "revenue",
                            "is_return",
                            "payout",
                            "meta_json",
                        ],
                    )
                if "marketplace = 'wb'" in sql or "marketplace='wb'" in sql:
                    return _FakeResult(
                        [(d_from, "wb1", "WB1", 1, 1000.0, 10.0, 10.0, 40.0)],
                        [
                            "day",
                            "account_id",
                            "product_id",
                            "qty",
                            "revenue",
                            "commission_pct",
                            "acquiring_rub",
                            "logistics_rub",
                        ],
                    )
            if "FROM raw_wb_sales_report" in sql:
                wb_payload = json.dumps(
                    {
                        "nm_id": "WB1",
                        "rrd_id": 1,
                        "doc_type_name": "Продажа",
                        "quantity": 1,
                        "retail_price_withdisc_rub": 1000.0,
                        "retail_amount": 1000.0,
                        "ppvz_for_pay": 900.0,
                        "delivery_rub": 40.0,
                        "penalty": 0.0,
                        "storage_fee": 0.0,
                        "acquiring_fee": 10.0,
                        "acceptance": 0.0,
                        "date_from": d_from.isoformat(),
                        "sale_dt": d_from.isoformat(),
                    }
                )
                return _FakeResult([(d_from, "wb1", wb_payload)], ["day", "account_id", "payload"])
            if "FROM raw_ym_finance" in sql:
                return _FakeResult(
                    [
                        (
                            "11111",
                            d_from,
                            "tx1",
                            "o1",
                            "SKU-YM",
                            "accrual",
                            "",
                            "S1",
                            "",
                            "",
                            900.0,
                            900.0,
                            "{}",
                        ),
                        (
                            "22222",
                            d_from,
                            "tx2",
                            "o2",
                            "SKU-YM",
                            "accrual",
                            "",
                            "S1",
                            "",
                            "",
                            1050.0,
                            1050.0,
                            "{}",
                        ),
                        (
                            "11111",
                            d_from,
                            "tx-biz",
                            "",
                            "",
                            "service",
                            "boost_impressions",
                            "Boost",
                            "",
                            "",
                            -50.0,
                            -50.0,
                            "{}",
                        ),
                    ],
                    [
                        "account_id",
                        "event_date",
                        "transaction_id",
                        "order_id",
                        "offer_id",
                        "transaction_type",
                        "service_type",
                        "service_name",
                        "transaction_source",
                        "payment_status",
                        "amount",
                        "payout",
                        "payload",
                    ],
                )
            return _FakeResult([])

    res = ArticleEconomicsService(FakeCH(), "default").build(d_from, d_to, marketplace="")  # type: ignore[arg-type]
    assert res["errors"] == []
    assert not any("Не удалось загрузить" in w for w in res.get("warnings", []))
    assert res["finance_status"] == "complete"
    seen_accounts = {(row["marketplace"], row["account_id"]) for row in res["items"]}
    assert seen_accounts == {("wb", "wb1"), ("ozon", "oz1"), ("ym", "11111"), ("ym", "22222")}
