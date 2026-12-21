"""Unit tests for Bidder v2 & Extension v1.4.0 API endpoints, RBAC, and 4-mode parity."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from app.core.auth import ROLE_SCOPES, AuthContext, AuthMethod, Scope
from app.core.deps import get_app_settings, get_ch_client
from app.main import app
from app.models.bidder import AdRuleCreate, AdRuleUpdate, ClusterExcludeRequest
from app.models.organization import OrgMemberRole
from app.services.bidder_service import BidderService
from fastapi.testclient import TestClient

from tests.fakes import FakeClickHouse


def _auth_ctx(
    role: OrgMemberRole,
    org: str = "org-a",
    scopes: frozenset[Scope] | None = None,
) -> AuthContext:
    return AuthContext(
        principal_id="u-1",
        organization_id=org,
        role=role,
        auth_method=AuthMethod.user_key,
        scopes=ROLE_SCOPES[role] if scopes is None else scopes,
    )


@pytest.fixture
def api_client(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[TestClient, FakeClickHouse, Any]]:
    import app.core.auth as auth_module

    ch = FakeClickHouse().on("SELECT count() FROM dim_account", [{"count()": 1}])
    settings_override: dict[str, Any] = {"marketplace_actions_enabled": True}

    def _get_settings() -> Any:
        from app.core.config import get_settings

        base = get_settings()
        return base.model_copy(update=settings_override)

    app.dependency_overrides[get_ch_client] = lambda: ch
    app.dependency_overrides[get_app_settings] = _get_settings

    def set_role(
        role: OrgMemberRole,
        org: str = "org-a",
        scopes: frozenset[Scope] | None = None,
    ) -> None:
        monkeypatch.setattr(
            auth_module,
            "resolve_auth_context",
            lambda *a, **k: _auth_ctx(role, org, scopes),
        )

    try:
        with TestClient(app) as client:
            yield client, ch, (set_role, settings_override)
    finally:
        app.dependency_overrides.clear()


def _sample_rule_row(
    *,
    rule_id: str = "rule-1",
    marketplace: str = "wb",
    campaign_id: str = "1001",
    product_id: str = "777",
    dry_run: int = 1,
    strategy: str = "fixed_cpm",
    bid_mode: str = "",
    auto_paused: int = 0,
    updated_at: datetime | None = None,
) -> dict[str, Any]:
    ts = updated_at or datetime(2026, 12, 19, 12, 0, 0, tzinfo=UTC)
    return {
        "rule_id": rule_id,
        "campaign_id": campaign_id,
        "marketplace": marketplace,
        "account_id": "default",
        "target_cpm": 250.0 if marketplace != "ym" else 5.0,
        "max_cpm": 500.0 if marketplace != "ym" else 20.0,
        "target_position": 0,
        "product_id": product_id,
        "placement": "combined",
        "is_active": 1,
        "dry_run": dry_run,
        "strategy": strategy,
        "bid_mode": bid_mode,
        "min_bid": 0.0,
        "max_bid": 0.0,
        "standby_bid": 0.0,
        "step_bid": 0.0,
        "max_step_pct": 20.0,
        "target_drr_pct": 15.0 if strategy == "target_drr" else 0.0,
        "max_drr_pct": 25.0 if strategy == "target_drr" else 0.0,
        "target_cpo_rub": 0.0,
        "max_cpo_rub": 0.0,
        "target_pos_min": 0,
        "target_pos_max": 0,
        "competitor_product_id": "",
        "organic_top_guard_pos": 0,
        "min_stock_days_guard": 0.0,
        "use_rnp_plan_pacing": 0,
        "schedule_json": "",
        "ab_hold_note_id": "",
        "auto_minus_config_json": "{}",
        "auto_paused": auto_paused,
        "auto_pause_reason": "no keywords" if auto_paused else "",
        "auto_paused_at": ts if auto_paused else None,
        "created_at": ts - timedelta(days=1),
        "updated_at": ts,
    }


def test_extension_positions_accepts_v130_and_v140_payloads(
    api_client: tuple[TestClient, FakeClickHouse, Any],
) -> None:
    client, ch, (set_role, _) = api_client
    set_role(OrgMemberRole.manager)

    # 1.3.0 payload without optional fields
    resp_v130 = client.post(
        "/api/v1/extension/positions",
        headers={"X-API-Key": "k"},
        json=[
            {
                "account_id": "default",
                "marketplace": "wb",
                "keyword": "термос",
                "product_id": 123456,
                "position": 5,
            }
        ],
    )
    assert resp_v130.status_code == 201, resp_v130.text
    table, rows, cols = ch.inserts[-1]
    assert table == "raw_serp_positions"
    row_map = dict(zip(cols, rows[0], strict=True))
    assert row_map["organic_position"] is None
    assert row_map["ad_position"] is None
    assert row_map["is_promoted"] == 0
    assert row_map["competitor_positions_json"] == "[]"

    # 1.4.0 payload with organic/ad split and CompetitorSerpPosition list
    resp_v140 = client.post(
        "/api/v1/extension/positions",
        headers={"X-API-Key": "k"},
        json=[
            {
                "account_id": "default",
                "marketplace": "ozon",
                "keyword": "кружка",
                "product_id": 555001,
                "position": 2,
                "ad_position": 1,
                "is_promoted": True,
                "competitor_positions": [
                    {
                        "product_id": 555002,
                        "position": 1,
                        "organic_position": 1,
                        "is_promoted": False,
                    }
                ],
            }
        ],
    )
    assert resp_v140.status_code == 201, resp_v140.text
    _, rows2, cols2 = ch.inserts[-1]
    row_map2 = dict(zip(cols2, rows2[0], strict=True))
    assert row_map2["organic_position"] is None
    assert row_map2["ad_position"] == 1
    assert row_map2["is_promoted"] == 1
    parsed_comps = json.loads(row_map2["competitor_positions_json"])
    assert len(parsed_comps) == 1
    assert parsed_comps[0]["product_id"] == 555002
    assert parsed_comps[0]["organic_position"] == 1


def test_bidder_v2_rbac_matrix_and_kill_switch_409(
    api_client: tuple[TestClient, FakeClickHouse, Any],
) -> None:
    client, ch, (set_role, settings_override) = api_client

    # Anonymous -> 401
    assert client.get("/api/v1/bidder/clusters").status_code == 401
    assert client.get("/api/v1/bidder/decisions").status_code == 401

    # Viewer -> 403 on GET /clusters, GET /decisions, POST /simulate
    set_role(OrgMemberRole.viewer)
    assert client.get("/api/v1/bidder/clusters", headers={"X-API-Key": "k"}).status_code == 403
    assert client.get("/api/v1/bidder/decisions", headers={"X-API-Key": "k"}).status_code == 403
    assert (
        client.post("/api/v1/bidder/rules/rule-1/simulate", headers={"X-API-Key": "k"}).status_code
        == 403
    )

    # Manager -> 200 on GET and /simulate, 403 on mutating endpoints
    ch.on("FROM dim_ad_rule", [_sample_rule_row()])
    set_role(OrgMemberRole.manager)
    assert client.get("/api/v1/bidder/clusters", headers={"X-API-Key": "k"}).status_code == 200
    assert client.get("/api/v1/bidder/decisions", headers={"X-API-Key": "k"}).status_code == 200
    assert (
        client.post("/api/v1/bidder/rules/rule-1/simulate", headers={"X-API-Key": "k"}).status_code
        == 200
    )
    assert (
        client.post(
            "/api/v1/bidder/rules/rule-1/reset-auto-pause", headers={"X-API-Key": "k"}
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/v1/bidder/clusters/c1/exclude",
            headers={"X-API-Key": "k"},
            json={
                "marketplace": "wb",
                "account_id": "default",
                "campaign_id": "1001",
                "norm_query": "купить термос",
                "action": "exclude",
            },
        ).status_code
        == 403
    )

    # Admin without execute:marketplace -> 403 on immediate live exclude
    ch.responders = [ch.responders[0]]
    ch.on("FROM dim_ad_rule", [_sample_rule_row(dry_run=0)])
    set_role(
        OrgMemberRole.admin,
        scopes=frozenset({Scope.read_analytics, Scope.write_catalog, Scope.write_settings}),
    )
    res_no_exec = client.post(
        "/api/v1/bidder/clusters/c1/exclude",
        headers={"X-API-Key": "k"},
        json={
            "marketplace": "wb",
            "account_id": "default",
            "campaign_id": "1001",
            "norm_query": "купить термос",
            "action": "exclude",
            "rule_id": "rule-1",
            "immediate": True,
        },
    )
    assert res_no_exec.status_code == 403

    # Admin with full scopes + kill switch OFF -> 409 on immediate live exclude & live PATCH
    set_role(OrgMemberRole.admin)
    settings_override["marketplace_actions_enabled"] = False
    res_409_exclude = client.post(
        "/api/v1/bidder/clusters/c1/exclude",
        headers={"X-API-Key": "k"},
        json={
            "marketplace": "wb",
            "account_id": "default",
            "campaign_id": "1001",
            "norm_query": "купить термос",
            "action": "exclude",
            "rule_id": "rule-1",
            "immediate": True,
        },
    )
    assert res_409_exclude.status_code == 409

    res_409_patch = client.patch(
        "/api/v1/bidder/rules/rule-1",
        headers={"X-API-Key": "k"},
        json={"target_cpm": 300.0},
    )
    assert res_409_patch.status_code == 409


def test_next_updated_at_advances_monotonically_on_rule_updates_and_reset() -> None:
    future_ts = datetime.now(UTC).replace(microsecond=0) + timedelta(minutes=5)
    ch = FakeClickHouse().on("SELECT count() FROM dim_account", [{"count()": 1}])
    ch.on("FROM dim_ad_rule", [_sample_rule_row(auto_paused=1, updated_at=future_ts)])

    svc = BidderService(ch, "org-a")
    updated = svc.update_rule("rule-1", AdRuleUpdate(target_cpm=310.0))
    assert updated is not None
    assert updated.updated_at is not None and updated.updated_at > future_ts

    reset = svc.reset_auto_pause("rule-1")
    assert reset is not None
    assert reset.auto_paused is False
    assert reset.auto_pause_reason == ""
    assert reset.auto_paused_at is None
    assert reset.updated_at is not None and reset.updated_at > future_ts

    excl = svc.exclude_cluster(
        "cl-1",
        ClusterExcludeRequest(
            marketplace="wb",
            account_id="default",
            campaign_id="1001",
            norm_query="термос стальной",
            action="whitelist",
            rule_id="rule-1",
            immediate=False,
        ),
    )
    assert excl.status == "queued"
    _, insert_params = ch.commands_matching("INSERT INTO dim_ad_rule")[-1]
    assert insert_params["updated_at"] > future_ts
    assert "термос стальной" in insert_params["auto_minus_config_json"]


def test_clusters_decisions_and_simulate_parity_across_all_modes(
    api_client: tuple[TestClient, FakeClickHouse, Any],
) -> None:
    client, ch, (set_role, _) = api_client
    set_role(OrgMemberRole.admin)

    # YM clusters -> applicable=False
    ym_clusters = client.get(
        "/api/v1/bidder/clusters",
        headers={"X-API-Key": "k"},
        params={"marketplace": "ym"},
    )
    assert ym_clusters.status_code == 200
    assert ym_clusters.json()["applicable"] is False
    assert "не применимы" in ym_clusters.json()["reason"]

    # Ozon without cluster rows -> applicable=False
    ozon_clusters = client.get(
        "/api/v1/bidder/clusters",
        headers={"X-API-Key": "k"},
        params={"marketplace": "ozon"},
    )
    assert ozon_clusters.status_code == 200
    assert ozon_clusters.json()["applicable"] is False

    # WB clusters -> applicable=True with data
    ch.on(
        "FROM mrt_ad_cluster_stats",
        [
            {
                "day": "2026-12-19",
                "marketplace": "wb",
                "account_id": "default",
                "campaign_id": "1001",
                "product_id": "777",
                "cluster_id": "cl-1",
                "norm_query": "термос 1л",
                "impressions": 1000,
                "clicks": 50,
                "adds_to_cart": 10,
                "orders": 4,
                "cost_rub": 400.0,
                "revenue_rub": 4000.0,
                "ctr_pct": 5.0,
                "cr_pct": 8.0,
                "cpo_rub": 100.0,
                "drr_pct": 10.0,
                "avg_pos": 4.5,
                "current_bid": 250.0,
                "status": "active",
                "maturity_tier": "FULL",
            }
        ],
    )
    wb_clusters = client.get(
        "/api/v1/bidder/clusters",
        headers={"X-API-Key": "k"},
        params={"marketplace": "wb"},
    )
    assert wb_clusters.status_code == 200
    assert wb_clusters.json()["applicable"] is True
    assert wb_clusters.json()["items"][0]["maturity_tier"] == "FULL"

    # YM cluster exclude -> status="unsupported"
    ym_excl = client.post(
        "/api/v1/bidder/clusters/cl-1/exclude",
        headers={"X-API-Key": "k"},
        json={
            "marketplace": "ym",
            "account_id": "default",
            "campaign_id": "2001",
            "norm_query": "термос",
            "action": "exclude",
        },
    )
    assert ym_excl.status_code == 200
    assert ym_excl.json()["status"] == "unsupported"

    # Decisions endpoint
    ch.on(
        "FROM fct_bidder_decisions",
        [
            {
                "decision_id": "dec-1",
                "run_id": "run-1",
                "organization_id": "org-a",
                "marketplace": "ozon",
                "account_id": "default",
                "campaign_id": "3001",
                "product_id": "888",
                "cluster_id": "",
                "rule_id": "rule-ozon",
                "strategy": "target_drr",
                "action_type": "set_bid",
                "before_bid": 15.0,
                "after_bid": 18.0,
                "resolve_cpo_rub": 180.0,
                "estimated_ctr": 0.03,
                "estimated_cr": 0.08,
                "window_days_used": 14,
                "maturity_tier": "FULL",
                "reason_code": "target_drr_update",
                "reason_human": "Расчёт по стратегии целевого ДРР",
                "metrics_snapshot_json": '{"bid_mode":"cpc"}',
                "dry_run": 1,
                "status": "simulated",
                "created_at": datetime(2026, 12, 19, 12, 0, tzinfo=UTC),
            }
        ],
    )
    dec_res = client.get(
        "/api/v1/bidder/decisions",
        headers={"X-API-Key": "k"},
        params={"marketplace": "all"},
    )
    assert dec_res.status_code == 200
    assert dec_res.json()[0]["metrics_snapshot"] == {"bid_mode": "cpc"}

    # Simulate across wb, ozon (cpc), ym (boost_pct) without writing sys_marketplace_actions
    for mp, bid_mode in (("wb", "cpm"), ("ozon", "cpc"), ("ym", "boost_pct")):
        ch_sim = FakeClickHouse().on("SELECT count() FROM dim_account", [{"count()": 1}])
        ch_sim.on(
            "FROM dim_ad_rule",
            [_sample_rule_row(rule_id=f"r-{mp}", marketplace=mp, bid_mode=bid_mode)],
        )
        res_sim = BidderService(ch_sim, "org-a").simulate_rule(f"r-{mp}")
        assert res_sim is not None
        assert res_sim.dry_run is True
        assert res_sim.bid_mode == bid_mode
        assert not ch_sim.commands_matching("sys_marketplace_actions")


def test_v2_rule_validation_parity_across_marketplaces() -> None:
    # YM allows target_drr and boost_pct
    ym_ok = AdRuleCreate(
        campaign_id="ym-1",
        marketplace="ym",
        product_id="offer-abc",
        strategy="target_drr",
        bid_mode="boost_pct",
        target_drr_pct=12.0,
        min_bid=1.0,
        max_bid=25.0,
    )
    assert ym_ok.strategy == "target_drr"

    # YM rejects positional strategies and invalid bid_mode
    with pytest.raises(ValueError):
        AdRuleCreate(
            campaign_id="ym-1",
            marketplace="ym",
            product_id="offer-abc",
            strategy="target_position",
        )
    with pytest.raises(ValueError):
        AdRuleCreate(
            campaign_id="ym-1",
            marketplace="ym",
            product_id="offer-abc",
            bid_mode="cpm",
        )
    with pytest.raises(ValueError):
        AdRuleCreate(
            campaign_id="ym-1",
            marketplace="ym",
            product_id="offer-abc",
            competitor_product_id="999",
        )

    # Ozon accepts cpc and cpm, rejects boost_pct
    assert (
        AdRuleCreate(campaign_id="oz-1", marketplace="ozon", bid_mode="cpc", target_cpm=15).bid_mode
        == "cpc"
    )
    with pytest.raises(ValueError):
        AdRuleCreate(campaign_id="oz-1", marketplace="ozon", bid_mode="boost_pct")

    # WB rejects cpc and inverted position range
    with pytest.raises(ValueError):
        AdRuleCreate(campaign_id="wb-1", marketplace="wb", bid_mode="cpc")
    with pytest.raises(ValueError):
        AdRuleCreate(
            campaign_id="wb-1",
            marketplace="wb",
            strategy="position_range",
            target_pos_min=10,
            target_pos_max=3,
        )


def test_immediate_live_wb_exclude_merges_phrases_and_records_action(
    api_client: tuple[TestClient, FakeClickHouse, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from collectors.marketplace_actions import ActionResult

    sent_minus: list[tuple[int, list[str]]] = []

    class FakeWbActions:
        def __init__(self, **_: Any) -> None:
            pass

        def __enter__(self) -> FakeWbActions:
            return self

        def __exit__(self, *_: Any) -> None:
            pass

        def set_minus_phrases(self, advert_id: int, phrases: list[str], **_: Any) -> ActionResult:
            sent_minus.append((advert_id, list(phrases)))
            return ActionResult(True, 200, "{}")

    import app.services.bidder_service as bs_mod

    monkeypatch.setattr(bs_mod, "WbActionsClient", FakeWbActions)
    monkeypatch.setenv("WB_TOKEN_PROMOTION", "wb-promo-tok")

    client, ch, (set_role, _) = api_client
    set_role(OrgMemberRole.admin)
    ch.on("FROM dim_ad_rule", [_sample_rule_row(dry_run=0)])
    ch.on(
        "SELECT norm_query FROM mrt_ad_cluster_stats",
        [{"norm_query": "старая фраза"}],
    )

    resp = client.post(
        "/api/v1/bidder/clusters/cl-new/exclude",
        headers={"X-API-Key": "k"},
        json={
            "marketplace": "wb",
            "account_id": "default",
            "campaign_id": "1001",
            "norm_query": "новая фраза",
            "action": "exclude",
            "rule_id": "rule-1",
            "immediate": True,
        },
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "applied"
    assert sent_minus == [(1001, ["новая фраза", "старая фраза"])]
    assert ch.commands_matching("INSERT INTO sys_marketplace_actions")
