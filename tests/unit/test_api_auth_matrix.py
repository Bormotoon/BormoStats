"""Every API route must reject anonymous callers and scope tenants from the auth context."""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import date
from typing import Any

import pytest
from app.core.auth import AuthContext, AuthMethod, Scope, require_role
from app.core.config import get_settings
from app.core.deps import get_app_settings, get_ch_client
from app.main import app
from app.models.organization import OrgMemberRole
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from tests.fakes import FakeClickHouse

PUBLIC_PATHS = {
    "/health",
    "/health/live",
    "/ready",
    "/health/ready",
    "/health/dependencies",
}
# signing in is how a browser gets credentials; it is guarded by its own rate limit
PUBLIC_API_PATHS = {"/api/v1/auth/login"}


def _api_routes() -> list[tuple[str, str]]:
    routes: list[tuple[str, str]] = []
    for route in app.routes:
        if (
            isinstance(route, APIRoute)
            and route.path.startswith("/api/")
            and route.path not in PUBLIC_API_PATHS
        ):
            for method in sorted(route.methods - {"HEAD", "OPTIONS"}):
                if route.path == "/api/v1/auth/setup" and method == "GET":
                    continue
                routes.append((method, re.sub(r"\{[^}]+\}", "x1", route.path)))
    return routes


@pytest.fixture
def client() -> Iterator[TestClient]:
    ch = FakeClickHouse()
    app.dependency_overrides[get_ch_client] = lambda: ch
    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.clear()


def test_route_inventory_is_not_empty() -> None:
    assert len(_api_routes()) > 60


@pytest.mark.parametrize(("method", "path"), _api_routes())
def test_every_api_route_requires_credentials(client: TestClient, method: str, path: str) -> None:
    response = client.request(method, path, json={})
    assert response.status_code == 401, (method, path, response.text)
    assert response.headers["Cache-Control"] == "no-store"


def test_sign_in_with_unknown_credentials_is_rejected(client: TestClient) -> None:
    response = client.post(
        "/api/v1/auth/login", json={"email": "nobody@example.com", "password": "whatever1"}
    )
    assert response.status_code == 401
    assert response.headers["Cache-Control"] == "no-store"


@pytest.mark.parametrize(("method", "path"), _api_routes())
def test_every_api_route_rejects_unknown_keys(client: TestClient, method: str, path: str) -> None:
    response = client.request(method, path, json={}, headers={"X-API-Key": "not-a-real-key"})
    assert response.status_code == 401, (method, path, response.text)


def _context(role: OrgMemberRole, org: str = "org-a") -> AuthContext:
    from app.core.auth import ROLE_SCOPES

    return AuthContext(
        principal_id="u-1",
        organization_id=org,
        role=role,
        auth_method=AuthMethod.user_key,
        scopes=ROLE_SCOPES[role],
    )


@pytest.fixture
def as_role(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    import app.core.auth as auth_module

    original = auth_module.resolve_auth_context

    def apply(role: OrgMemberRole, org: str = "org-a") -> None:
        monkeypatch.setattr(
            auth_module, "resolve_auth_context", lambda *a, **k: _context(role, org)
        )

    yield apply
    auth_module.resolve_auth_context = original


@pytest.mark.parametrize(
    ("role", "method", "path", "expected"),
    [
        (OrgMemberRole.viewer, "GET", "/api/v1/sales/daily", 200),
        (OrgMemberRole.viewer, "GET", "/api/v1/bidder/rules", 403),
        (OrgMemberRole.manager, "GET", "/api/v1/bidder/rules", 200),
        (OrgMemberRole.manager, "DELETE", "/api/v1/bidder/rules/r1", 403),
        (OrgMemberRole.viewer, "GET", "/api/v1/pricing/breakdown", 403),
        (OrgMemberRole.manager, "PUT", "/api/v1/pricing/costs/x1", 403),
        (OrgMemberRole.manager, "PUT", "/api/v1/pricing/target/wb/x1", 403),
        (OrgMemberRole.manager, "POST", "/api/v1/pricing/targets/import", 403),
        (OrgMemberRole.manager, "POST", "/api/v1/pricing/targets/keep", 403),
        (OrgMemberRole.viewer, "GET", "/api/v1/reviews", 403),
        (OrgMemberRole.manager, "PUT", "/api/v1/reviews/settings", 403),
        (OrgMemberRole.manager, "POST", "/api/v1/reviews/templates", 403),
        (OrgMemberRole.manager, "PUT", "/api/v1/users/me/organization", 403),
        (OrgMemberRole.analyst, "PATCH", "/api/v1/insights/tasks/t1", 403),
        (OrgMemberRole.viewer, "GET", "/api/v1/users", 403),
        (OrgMemberRole.admin, "GET", "/api/v1/users", 200),
        (OrgMemberRole.owner, "GET", "/api/v1/admin/watermarks", 403),
        (OrgMemberRole.owner, "GET", "/api/v1/organizations", 403),
    ],
)
def test_role_requirements(
    client: TestClient,
    as_role: Any,
    role: OrgMemberRole,
    method: str,
    path: str,
    expected: int,
) -> None:
    as_role(role)
    response = client.request(
        method, path, headers={"X-API-Key": "user-key"}, json={"status": "resolved"}
    )
    assert response.status_code == expected, response.text


def test_analytics_queries_are_scoped_to_caller_org(client: TestClient, as_role: Any) -> None:
    as_role(OrgMemberRole.viewer, org="org-a")
    ch = FakeClickHouse()
    app.dependency_overrides[get_ch_client] = lambda: ch
    for path in (
        "/api/v1/sales/daily",
        "/api/v1/stocks/current",
        "/api/v1/funnel/daily",
        "/api/v1/ads/daily",
        "/api/v1/kpis",
    ):
        response = client.get(
            path, headers={"X-API-Key": "user-key"}, params={"account_id": "someone-elses"}
        )
        assert response.status_code == 200, path
    assert len(ch.queries) == 5
    for sql, params in ch.queries:
        assert params["organization_id"] == "org-a"
        assert "FROM dim_account FINAL WHERE organization_id = %(organization_id)s" in sql


def test_user_cannot_create_higher_role_than_own(client: TestClient, as_role: Any) -> None:
    as_role(OrgMemberRole.admin)
    response = client.post(
        "/api/v1/users",
        headers={"X-API-Key": "user-key"},
        json={"name": "Eve", "email": "eve@example.com", "org_role": OrgMemberRole.owner.value},
    )
    assert response.status_code == 403


def test_only_platform_admin_moves_users_between_orgs(client: TestClient, as_role: Any) -> None:
    as_role(OrgMemberRole.owner)
    response = client.patch(
        "/api/v1/users/u-2",
        headers={"X-API-Key": "user-key"},
        json={"organization_id": "org-b"},
    )
    assert response.status_code == 403


def test_disabling_dry_run_requires_marketplace_scope(client: TestClient, as_role: Any) -> None:
    scopes_without_execute = frozenset({Scope.read_analytics, Scope.write_settings})
    import app.core.auth as auth_module

    ctx = AuthContext(
        principal_id="u",
        organization_id="org-a",
        role=OrgMemberRole.admin,
        auth_method=AuthMethod.user_key,
        scopes=scopes_without_execute,
    )
    auth_module.resolve_auth_context = lambda *a, **k: ctx  # type: ignore[assignment]
    response = client.patch(
        "/api/v1/repricer/rules/r1", headers={"X-API-Key": "k"}, json={"dry_run": False}
    )
    assert response.status_code == 403
    assert "execute:marketplace" in response.json()["detail"]


def test_openapi_schema_requires_auth(client: TestClient) -> None:
    assert client.get("/api/v1/openapi.json").status_code == 401
    response = client.get("/api/v1/openapi.json", headers={"X-API-Key": "test-admin-key"})
    assert response.status_code == 200
    assert response.json()["info"]["title"] == "Marketplace Analytics API"


def test_metrics_requires_bearer_when_configured(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    import app.main as main_module

    monkeypatch.setattr(main_module.settings, "metrics_bearer_token", "scrape-token")
    assert client.get("/metrics").status_code == 401
    ok = client.get("/metrics", headers={"Authorization": "Bearer scrape-token"})
    assert ok.status_code == 200


def test_request_id_is_echoed(client: TestClient) -> None:
    response = client.get("/health", headers={"X-Request-ID": "abc-123"})
    assert response.headers["X-Request-ID"] == "abc-123"
    generated = client.get("/health").headers["X-Request-ID"]
    assert re.fullmatch(r"[0-9a-f]{32}", generated)


def test_settings_dependency_is_real_settings() -> None:
    assert get_app_settings() is get_settings()
    assert require_role(OrgMemberRole.viewer) is not None


def test_stocks_current_redacts_cost_for_non_managers(client: TestClient, as_role: Any) -> None:
    ch = FakeClickHouse()
    ch.on(
        "FROM scoped",
        [
            {
                "day": "2026-11-04",
                "marketplace": "ozon",
                "account_id": "acc-1",
                "product_id": "100",
                "warehouse_id": "1",
                "warehouse_name": "Main",
                "title": "Item 1",
                "offer_id": "art-1",
                "image_url": "",
                "stock_end": 10,
                "cost_price_rub": 150.0,
                "stock_value_rub": 1500.0,
            }
        ],
    )
    app.dependency_overrides[get_ch_client] = lambda: ch

    # Viewer cannot see cost_price_rub or stock_value_rub
    as_role(OrgMemberRole.viewer)
    res_viewer = client.get("/api/v1/stocks/current", headers={"X-API-Key": "user-key"})
    assert res_viewer.status_code == 200
    item_viewer = res_viewer.json()["items"][0]
    assert item_viewer["cost_price_rub"] is None
    assert item_viewer["stock_value_rub"] is None

    # Manager can see cost_price_rub and stock_value_rub
    as_role(OrgMemberRole.manager)
    res_manager = client.get("/api/v1/stocks/current", headers={"X-API-Key": "user-key"})
    assert res_manager.status_code == 200
    item_manager = res_manager.json()["items"][0]
    assert item_manager["cost_price_rub"] == 150.0
    assert item_manager["stock_value_rub"] == 1500.0


def test_stocks_current_accepts_as_of_param(client: TestClient, as_role: Any) -> None:
    ch = FakeClickHouse()
    app.dependency_overrides[get_ch_client] = lambda: ch
    as_role(OrgMemberRole.viewer)
    res = client.get(
        "/api/v1/stocks/current",
        headers={"X-API-Key": "user-key"},
        params={"as_of": "2026-10-15"},
    )
    assert res.status_code == 200
    assert res.json()["as_of"] == "2026-10-15"
    _sql, params = ch.queries[-1]
    assert params["as_of"] == date(2026, 10, 15)


def test_wave3_routes_registered_in_api_inventory() -> None:
    paths = {path for _method, path in _api_routes()}
    for expected in (
        "/api/v1/supplies/batches",
        "/api/v1/supplies/settings",
        "/api/v1/cashflow/monthly",
        "/api/v1/cashflow/operations",
        "/api/v1/cashflow/loans",
        "/api/v1/cashflow/calendar",
        "/api/v1/cashflow/export.xlsx",
        "/api/v1/balance",
        "/api/v1/balance/snapshot",
        "/api/v1/balance/history",
        "/api/v1/balance/export.xlsx",
    ):
        assert expected in paths


@pytest.mark.parametrize(
    ("method", "path", "payload"),
    [
        ("GET", "/api/v1/cashflow/monthly", None),
        ("GET", "/api/v1/cashflow/operations", None),
        ("GET", "/api/v1/cashflow/loans", None),
        ("GET", "/api/v1/cashflow/calendar", None),
        ("GET", "/api/v1/cashflow/export.xlsx", None),
        ("GET", "/api/v1/balance", None),
        ("POST", "/api/v1/balance/snapshot", {}),
        ("GET", "/api/v1/balance/history", None),
        ("GET", "/api/v1/balance/export.xlsx", None),
    ],
)
def test_wave3_cashflow_and_balance_admin_owner_only_rbac(
    client: TestClient,
    as_role: Any,
    method: str,
    path: str,
    payload: dict[str, Any] | None,
) -> None:
    for denied_role in (OrgMemberRole.manager, OrgMemberRole.analyst, OrgMemberRole.viewer):
        as_role(denied_role)
        resp = client.request(
            method,
            path,
            headers={"X-API-Key": "user-key"},
            json=payload,
        )
        assert resp.status_code == 403, (denied_role, method, path, resp.text)

    for allowed_role in (OrgMemberRole.owner, OrgMemberRole.admin):
        as_role(allowed_role)
        resp = client.request(
            method,
            path,
            headers={"X-API-Key": "user-key"},
            json=payload,
        )
        assert resp.status_code not in (401, 403), (allowed_role, method, path, resp.text)
        assert resp.status_code == 200, (allowed_role, method, path, resp.text)


@pytest.mark.parametrize(
    ("method", "path", "payload"),
    [
        ("GET", "/api/v1/supplies/batches", None),
        ("GET", "/api/v1/supplies/settings", None),
        (
            "POST",
            "/api/v1/supplies/batches",
            {"offer_id": "SKU-1", "batch_date": "2026-10-01", "qty_initial": 5},
        ),
        ("PUT", "/api/v1/supplies/settings", {"cogs_method": "flat"}),
        ("PATCH", "/api/v1/supplies/batches/b1", {"qty_remaining": 3}),
        ("DELETE", "/api/v1/supplies/batches/b1", None),
    ],
)
def test_wave3_supplies_rbac_matrix(
    client: TestClient,
    as_role: Any,
    method: str,
    path: str,
    payload: dict[str, Any] | None,
) -> None:
    for low_role in (OrgMemberRole.viewer, OrgMemberRole.analyst):
        as_role(low_role)
        resp = client.request(method, path, headers={"X-API-Key": "user-key"}, json=payload)
        assert resp.status_code == 403, (low_role, method, path, resp.text)

    as_role(OrgMemberRole.manager)
    mgr_resp = client.request(method, path, headers={"X-API-Key": "user-key"}, json=payload)
    if method == "GET":
        assert mgr_resp.status_code not in (401, 403), (method, path, mgr_resp.text)
        assert mgr_resp.status_code == 200
    else:
        assert mgr_resp.status_code == 403, (method, path, mgr_resp.text)

    for admin_role in (OrgMemberRole.owner, OrgMemberRole.admin):
        as_role(admin_role)
        resp = client.request(method, path, headers={"X-API-Key": "user-key"}, json=payload)
        assert resp.status_code not in (401, 403), (admin_role, method, path, resp.text)


@pytest.mark.parametrize("marketplace", ["wb", "ozon", "ym"])
def test_plugin_product_overlay_scopes_tenant_and_uses_final(
    monkeypatch: pytest.MonkeyPatch,
    marketplace: str,
) -> None:
    import app.core.auth as auth_module

    from tests.fakes import FakeResult

    queries: list[tuple[str, dict[str, Any]]] = []

    class _TenantAwareCh:
        def query(self, sql: str, parameters: dict[str, Any] | None = None, **_: Any) -> FakeResult:
            params = dict(parameters or {})
            queries.append((sql, params))
            if "dim_product FINAL" in sql:
                # Only org-a owns/tracks product 123456
                return FakeResult([{"ok": 1}] if params.get("oid") == "org-a" else [])
            if "raw_competitor_products FINAL" in sql:
                return FakeResult(
                    [
                        {
                            "name": "Test",
                            "brand": "Brand",
                            "category_name": "Cat",
                            "supplier_name": "Sup",
                            "rating": 4.9,
                            "review_count": 10,
                        }
                    ]
                )
            if "raw_competitor_prices FINAL" in sql:
                return FakeResult(
                    [
                        {
                            "price_rub": 1000.0,
                            "price_old_rub": 1200.0,
                            "sale_percent": 17,
                            "in_stock": 5,
                            "snapshot_ts": "2026-12-20 10:00:00",
                        }
                    ]
                )
            if "raw_competitor_search FINAL" in sql:
                return FakeResult(
                    [
                        {
                            "query": "test query",
                            "position": 3,
                            "price_rub": 1000.0,
                            "snapshot_ts": "2026-12-20 10:00:00",
                        }
                    ]
                )
            return FakeResult([])

    ch = _TenantAwareCh()
    app.dependency_overrides[get_ch_client] = lambda: ch
    try:
        with TestClient(app) as tc:
            # Org B viewer must get 404 (not allowed to read Org A's product)
            monkeypatch.setattr(
                auth_module,
                "resolve_auth_context",
                lambda *a, **k: _context(OrgMemberRole.viewer, "org-b"),
            )
            resp_b = tc.get(
                f"/api/v1/plugin/product/{marketplace}/123456",
                headers={"X-API-Key": "user-key-b"},
            )
            assert resp_b.status_code == 404, resp_b.text
            assert not any("raw_competitor_products" in sql for sql, _ in queries)

            # Org A viewer gets 200 and all raw_competitor_* reads use FINAL
            queries.clear()
            monkeypatch.setattr(
                auth_module,
                "resolve_auth_context",
                lambda *a, **k: _context(OrgMemberRole.viewer, "org-a"),
            )
            resp_a = tc.get(
                f"/api/v1/plugin/product/{marketplace}/123456",
                headers={"X-API-Key": "user-key-a"},
            )
            assert resp_a.status_code == 200, resp_a.text
            assert resp_a.json()["product_id"] == 123456
            comp_sqls = [
                sql for sql, _ in queries if "raw_competitor_" in sql and "tracker" not in sql
            ]
            assert len(comp_sqls) == 3
            for sql in comp_sqls:
                assert "FINAL" in sql
                assert "account_id" not in sql
    finally:
        app.dependency_overrides.clear()
