"""Unit tests for common/bidder_engine.py (Pure Math Engine)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from common.bidder_engine import (
    BidderRuleConfig,
    MarketContext,
    MarketplaceType,
    ScheduleSlot,
    SerpObservation,
    evaluate_rule,
    parse_schedule_json,
)
from common.bidder_forecast import ForecastEstimate

NOW = datetime(2026, 12, 19, 10, 0, tzinfo=UTC)  # 13:00 Europe/Moscow, Saturday


def _forecast(
    *,
    ctr: float = 0.04,
    cr: float = 0.10,
    avg_check: float = 2000.0,
    window: int = 14,
) -> ForecastEstimate:
    return ForecastEstimate(
        ctr=ctr,
        cr=cr,
        avg_order_check_rub=avg_check,
        window_days_used=window,
        ctr_source_level="campaign",
        cr_source_level="campaign",
    )


def _rule(
    marketplace: MarketplaceType = "wb",
    **overrides: object,
) -> BidderRuleConfig:
    defaults: dict[str, object] = {
        "rule_id": "r-1",
        "organization_id": "org-1",
        "marketplace": marketplace,
        "account_id": "acc-1",
        "campaign_id": "1001",
        "product_id": "2002",
        "placement": "combined",
        "bid_mode": "",
        "strategy": "fixed_cpm",
        "target_cpm": 250.0 if marketplace != "ym" else 5.0,
        "max_cpm": 500.0 if marketplace != "ym" else 20.0,
        "min_bid": 100.0 if marketplace != "ym" else 1.0,
        "max_bid": 500.0 if marketplace != "ym" else 20.0,
        "standby_bid": 120.0 if marketplace != "ym" else 1.0,
        "step_bid": 10.0 if marketplace != "ym" else 0.5,
        "max_step_pct": 20.0,
    }
    defaults.update(overrides)
    return BidderRuleConfig(**defaults)  # type: ignore[arg-type]


def _ctx(**overrides: object) -> MarketContext:
    defaults: dict[str, object] = {
        "current_bid": 200.0,
        "campaign_status": "active",
        "forecast": _forecast(),
        "maturity_tier": "FULL",
        "turnover_days": 20.0,
        "unit_margin_before_ads_rub": 500.0,
        "rnp_pace_gap": 0.0,
        "serp": None,
        "now": NOW,
        "daily_spend_rub": 100.0,
        "daily_budget_rub": 2000.0,
    }
    defaults.update(overrides)
    return MarketContext(**defaults)  # type: ignore[arg-type]


@pytest.mark.parametrize("marketplace", ["wb", "ozon", "ym"])
def test_fixed_strategy_parity_and_step_clamp(marketplace: MarketplaceType) -> None:
    if marketplace == "ym":
        rule = _rule("ym", strategy="fixed_cpm", target_cpm=15.0, max_step_pct=20.0)
        ctx = _ctx(current_bid=10.0)
        dec = evaluate_rule(rule, ctx)
        # +20% of 10.0 = 12.0
        assert dec.action_type == "set_bid"
        assert dec.after_bid == 12.0
        assert dec.metrics_snapshot["step_clamped"] is True
    else:
        bid_mode = "cpc" if marketplace == "ozon" else "cpm"
        rule = _rule(
            marketplace,
            bid_mode=bid_mode,
            strategy="fixed_cpm",
            target_cpm=400.0,
            max_step_pct=20.0,
        )
        ctx = _ctx(current_bid=200.0)
        dec = evaluate_rule(rule, ctx)
        # +20% of 200.0 = 240.0
        assert dec.action_type == "set_bid"
        assert dec.after_bid == 240.0
        assert dec.metrics_snapshot["step_clamped"] is True


def test_drr_to_cpo_and_conversions_wb_ozon_ym() -> None:
    # avg_check=2000, target_drr=10% => resolve_cpo=200 RUB, ctr=0.04, cr=0.10
    # WB CPM = 200 * 0.04 * 0.10 * 1000 = 800 (clamped by max_bid=500, step_clamp from 450 -> 500)
    wb_rule = _rule("wb", strategy="target_drr", target_drr_pct=10.0, min_bid=50.0, max_bid=1000.0)
    wb_dec = evaluate_rule(wb_rule, _ctx(current_bid=750.0))
    assert wb_dec.resolve_cpo_rub == 200.0
    assert wb_dec.action_type == "set_bid"
    assert wb_dec.after_bid == 800.0

    # Ozon CPC = 200 * 0.10 = 20.0 RUB
    oz_cpc_rule = _rule(
        "ozon",
        bid_mode="cpc",
        strategy="target_drr",
        target_drr_pct=10.0,
        min_bid=5.0,
        max_bid=100.0,
    )
    oz_cpc_dec = evaluate_rule(oz_cpc_rule, _ctx(current_bid=18.0))
    assert oz_cpc_dec.resolve_cpo_rub == 200.0
    assert oz_cpc_dec.after_bid == 20.0

    # Ozon CPM = 200 * 0.04 * 0.10 * 1000 = 800 RUB
    oz_cpm_rule = _rule(
        "ozon",
        bid_mode="cpm",
        strategy="target_drr",
        target_drr_pct=10.0,
        min_bid=50.0,
        max_bid=1000.0,
    )
    oz_cpm_dec = evaluate_rule(oz_cpm_rule, _ctx(current_bid=750.0))
    assert oz_cpm_dec.after_bid == 800.0

    # YM boost_pct: 10% capped by unit_margin_pct = 500/2000*100 = 25% -> 10.0%
    ym_rule = _rule(
        "ym",
        strategy="target_drr",
        target_drr_pct=10.0,
        min_bid=0.5,
        max_bid=50.0,
    )
    ym_dec = evaluate_rule(ym_rule, _ctx(current_bid=9.0))
    assert ym_dec.after_bid == 10.0
    assert ym_dec.metrics_snapshot["unit_margin_pct"] == 25.0


def test_ym_boost_clamped_and_capped_by_unit_margin_pct() -> None:
    # unit_margin = 100 RUB, avg_check = 2000 RUB => unit_margin_pct = 5.0%
    # target_cpo = 300 RUB => capped to breakeven 100 RUB => 5.0%
    ym_rule = _rule("ym", strategy="target_cpo", target_cpo_rub=300.0, min_bid=0.5, max_bid=99.99)
    dec = evaluate_rule(ym_rule, _ctx(current_bid=4.5, unit_margin_before_ads_rub=100.0))
    assert dec.resolve_cpo_rub == 100.0
    assert dec.metrics_snapshot["breakeven_capped"] is True
    assert dec.after_bid == 5.0

    # Clamping to [0.5, 99.99]
    ym_high = _rule(
        "ym", strategy="fixed_cpm", target_cpm=150.0, min_bid=0.5, max_bid=120.0, max_cpm=120.0
    )
    dec_high = evaluate_rule(ym_high, _ctx(current_bid=90.0))
    assert dec_high.after_bid == 99.99


def test_rnp_pacing_interpolation() -> None:
    # target_cpo=100, max_cpo=200, pace_gap=-0.05 => alpha=0.5 => resolve_cpo=150
    rule = _rule(
        "ozon",
        bid_mode="cpc",
        strategy="target_cpo",
        target_cpo_rub=100.0,
        max_cpo_rub=200.0,
        use_rnp_plan_pacing=True,
        min_bid=1.0,
        max_bid=100.0,
    )
    dec = evaluate_rule(rule, _ctx(current_bid=14.0, rnp_pace_gap=-0.05))
    assert dec.resolve_cpo_rub == 150.0
    # 150 * 0.10 = 15.0
    assert dec.after_bid == 15.0

    # Without use_rnp_plan_pacing => stays at 100 * 0.10 = 10.0
    rule_no_rnp = _rule(
        "ozon",
        bid_mode="cpc",
        strategy="target_cpo",
        target_cpo_rub=100.0,
        max_cpo_rub=200.0,
        use_rnp_plan_pacing=False,
        min_bid=1.0,
        max_bid=100.0,
    )
    dec_no_rnp = evaluate_rule(rule_no_rnp, _ctx(current_bid=11.0, rnp_pace_gap=-0.05))
    assert dec_no_rnp.resolve_cpo_rub == 100.0
    assert dec_no_rnp.after_bid == 10.0


@pytest.mark.parametrize("marketplace", ["wb", "ozon", "ym"])
def test_negative_margin_guard_and_none_cost_price(marketplace: MarketplaceType) -> None:
    # Negative margin with standby=0, min_bid=0
    rule_no_standby = _rule(
        marketplace,
        strategy="target_cpo",
        target_cpo_rub=150.0,
        standby_bid=0.0,
        min_bid=0.0,
    )
    dec_neg = evaluate_rule(
        rule_no_standby,
        _ctx(current_bid=200.0, unit_margin_before_ads_rub=-25.0),
    )
    assert dec_neg.reason_code == "negative_margin_guard"
    if marketplace == "ym":
        assert dec_neg.action_type == "standby"
        assert dec_neg.after_bid == 0.5
    else:
        assert dec_neg.action_type == "pause"
        assert dec_neg.after_bid is None

    # Missing cost price (unit_margin_before_ads_rub=None) => breakeven_known=False, rule proceeds
    rule_ok = _rule(
        marketplace,
        strategy="target_cpo",
        target_cpo_rub=150.0,
        max_bid=1000.0 if marketplace != "ym" else 50.0,
        min_bid=1.0 if marketplace != "ym" else 0.5,
    )
    dec_none = evaluate_rule(
        rule_ok,
        _ctx(current_bid=None, unit_margin_before_ads_rub=None),
    )
    assert dec_none.metrics_snapshot["breakeven_known"] is False
    assert dec_none.action_type == "set_bid"


def test_target_drr_zero_orders_insufficient_data() -> None:
    rule = _rule("wb", strategy="target_drr", target_drr_pct=12.0)
    dec = evaluate_rule(rule, _ctx(forecast=_forecast(avg_check=0.0)))
    assert dec.action_type == "noop"
    assert dec.reason_code == "insufficient_order_data"


@pytest.mark.parametrize("marketplace", ["wb", "ozon", "ym"])
def test_out_of_stock_guard_parity(marketplace: MarketplaceType) -> None:
    standby_val = 80.0 if marketplace != "ym" else 0.8
    curr_val = 300.0 if marketplace != "ym" else 10.0
    rule_standby = _rule(marketplace, min_stock_days_guard=7.0, standby_bid=standby_val)
    dec = evaluate_rule(rule_standby, _ctx(current_bid=curr_val, turnover_days=3.5))
    assert dec.action_type == "standby"
    assert dec.reason_code == "out_of_stock_standby"

    rule_zero = _rule(marketplace, min_stock_days_guard=7.0, standby_bid=0.0, min_bid=0.0)
    dec_zero = evaluate_rule(rule_zero, _ctx(current_bid=curr_val, turnover_days=2.0))
    if marketplace == "ym":
        assert dec_zero.action_type == "standby"
        assert dec_zero.after_bid == 0.5
        assert dec_zero.reason_code == "out_of_stock_standby"
    else:
        assert dec_zero.action_type == "pause"
        assert dec_zero.after_bid is None
        assert dec_zero.reason_code == "out_of_stock_pause"


@pytest.mark.parametrize("marketplace", ["wb", "ozon", "ym"])
def test_schedule_7x24_moscow_and_empty_standby_fallback(marketplace: MarketplaceType) -> None:
    # NOW is 10:00 UTC => 13:00 Europe/Moscow, Saturday (weekday=5) -> key "5_13"
    schedule_standby = parse_schedule_json({"5_13": {"mode": "standby", "multiplier": 1.0}})
    rule_zero = _rule(marketplace, schedule=schedule_standby, standby_bid=0.0, min_bid=0.0)
    dec = evaluate_rule(rule_zero, _ctx())
    if marketplace == "ym":
        assert dec.action_type == "noop"
        assert dec.reason_code == "standby_bid_unconfigured"
    else:
        assert dec.action_type == "pause"
        assert dec.after_bid is None
        assert dec.reason_code == "schedule_standby_pause"

    # Matrix format {"days": ...} with multiplier 1.5
    days_matrix = [[{"mode": "active", "multiplier": 1.0} for _ in range(24)] for _ in range(7)]
    days_matrix[5][13] = {"mode": "active", "multiplier": 1.5}
    schedule_mult = parse_schedule_json({"days": days_matrix})
    rule_mult = _rule(
        marketplace,
        schedule=schedule_mult,
        strategy="fixed_cpm",
        target_cpm=200.0 if marketplace != "ym" else 10.0,
        max_bid=500.0 if marketplace != "ym" else 50.0,
        max_step_pct=100.0,
    )
    dec_mult = evaluate_rule(rule_mult, _ctx(current_bid=250.0 if marketplace != "ym" else 12.0))
    assert dec_mult.action_type == "set_bid"
    assert dec_mult.after_bid == (300.0 if marketplace != "ym" else 15.0)


@pytest.mark.parametrize("marketplace", ["wb", "ozon", "ym"])
def test_organic_top_guard_fresh_vs_stale_and_unconfigured(marketplace: MarketplaceType) -> None:
    fresh_serp = SerpObservation(
        observed_at=NOW - timedelta(minutes=30), organic_position=2, ad_position=4
    )
    rule_zero = _rule(marketplace, organic_top_guard_pos=3, standby_bid=0.0, min_bid=0.0)
    dec = evaluate_rule(rule_zero, _ctx(serp=fresh_serp))
    if marketplace == "ym":
        assert dec.action_type == "noop"
        assert dec.reason_code == "standby_bid_unconfigured"
    else:
        assert dec.action_type == "pause"
        assert dec.reason_code == "organic_top_guard_pause"

    # Stale SERP (>2h) must NOT trigger organic_top_guard
    stale_serp = SerpObservation(
        observed_at=NOW - timedelta(hours=3), organic_position=1, ad_position=2
    )
    target_val = 210.0 if marketplace != "ym" else 11.0
    curr_val = 200.0 if marketplace != "ym" else 10.0
    rule_with_target = _rule(
        marketplace, organic_top_guard_pos=3, strategy="fixed_cpm", target_cpm=target_val
    )
    dec_stale = evaluate_rule(rule_with_target, _ctx(current_bid=curr_val, serp=stale_serp))
    assert dec_stale.action_type == "set_bid"


def test_positional_strategies_and_stale_serp_fallback() -> None:
    fresh_serp = SerpObservation(
        observed_at=NOW - timedelta(minutes=45),
        ad_position=12,
        competitor_ad_position=5,
    )
    # target_position: step up
    r_pos = _rule(
        "wb", strategy="target_position", target_position=5, step_bid=15.0, max_step_pct=50.0
    )
    d_pos = evaluate_rule(r_pos, _ctx(current_bid=200.0, serp=fresh_serp))
    assert d_pos.action_type == "set_bid"
    assert d_pos.after_bid == 215.0

    # position_range: already in range
    serp_in = SerpObservation(observed_at=NOW - timedelta(minutes=10), ad_position=4)
    r_range = _rule(
        "ozon", bid_mode="cpc", strategy="position_range", target_pos_min=3, target_pos_max=6
    )
    d_range = evaluate_rule(r_range, _ctx(current_bid=25.0, serp=serp_in))
    assert d_range.action_type == "noop"
    assert d_range.reason_code == "position_in_target_range"

    # beat_competitor: comp_pos=5 -> target=4, actual=12 -> step up
    r_beat = _rule("wb", strategy="beat_competitor", step_bid=20.0, max_step_pct=50.0)
    d_beat = evaluate_rule(r_beat, _ctx(current_bid=200.0, serp=fresh_serp))
    assert d_beat.action_type == "set_bid"
    assert d_beat.after_bid == 220.0

    # Stale SERP (>2h) with target_drr_pct -> fallback to DRR/CPO
    stale_serp = SerpObservation(observed_at=NOW - timedelta(hours=3), ad_position=12)
    r_fb = _rule(
        "ozon",
        bid_mode="cpc",
        strategy="target_position",
        target_position=3,
        target_drr_pct=10.0,
        min_bid=1.0,
        max_bid=100.0,
    )
    d_fb = evaluate_rule(r_fb, _ctx(current_bid=18.0, serp=stale_serp))
    assert d_fb.reason_code == "stale_serp_fallback_drr_cpo"
    assert d_fb.action_type == "set_bid"
    assert d_fb.after_bid == 20.0

    # Stale SERP without DRR/CPO -> hold
    r_hold = _rule("wb", strategy="target_position", target_position=3)
    d_hold = evaluate_rule(r_hold, _ctx(current_bid=200.0, serp=stale_serp))
    assert d_hold.action_type == "noop"
    assert d_hold.reason_code == "stale_serp_hold"


def test_strict_guard_priority_chain() -> None:
    # auto_paused beats ab_hold, out_of_stock, schedule, organic_top
    sched_pause = {"5_13": ScheduleSlot(mode="paused")}
    fresh_top = SerpObservation(
        observed_at=NOW - timedelta(minutes=10), organic_position=1, ad_position=2
    )
    ctx_all_triggers = _ctx(
        turnover_days=1.0, serp=fresh_top, daily_spend_rub=5000.0, daily_budget_rub=1000.0
    )

    r_auto = _rule(
        "wb",
        auto_paused=True,
        ab_hold_active=True,
        strategy="target_position",
        target_position=2,
        min_stock_days_guard=7.0,
        schedule=sched_pause,
        organic_top_guard_pos=3,
    )
    assert evaluate_rule(r_auto, ctx_all_triggers).reason_code == "auto_paused"

    # ab_hold beats out_of_stock for positional strategy
    r_ab = _rule(
        "wb",
        ab_hold_active=True,
        strategy="target_position",
        target_position=2,
        min_stock_days_guard=7.0,
        schedule=sched_pause,
        organic_top_guard_pos=3,
    )
    d_ab = evaluate_rule(r_ab, ctx_all_triggers)
    assert d_ab.reason_code == "ab_hold_freeze"
    assert d_ab.ab_hold_applied is True

    # out_of_stock beats schedule_paused
    r_oos = _rule(
        "wb",
        strategy="fixed_cpm",
        min_stock_days_guard=7.0,
        standby_bid=110.0,
        schedule=sched_pause,
        organic_top_guard_pos=3,
    )
    assert evaluate_rule(r_oos, ctx_all_triggers).reason_code == "out_of_stock_standby"

    # schedule_paused beats organic_top_guard
    r_sch = _rule(
        "wb",
        strategy="fixed_cpm",
        schedule=sched_pause,
        organic_top_guard_pos=3,
    )
    assert evaluate_rule(r_sch, ctx_all_triggers).reason_code == "schedule_paused"

    # organic_top_guard beats daily_budget_exhausted
    r_org = _rule("wb", strategy="fixed_cpm", organic_top_guard_pos=3, standby_bid=110.0)
    assert evaluate_rule(r_org, ctx_all_triggers).reason_code == "organic_top_guard"

    # daily_budget_exhausted triggers when budget spent
    r_bgt = _rule("wb", strategy="fixed_cpm", standby_bid=110.0)
    assert evaluate_rule(r_bgt, ctx_all_triggers).reason_code == "daily_budget_exhausted"


def test_no_cross_marketplace_terminology_leakage() -> None:
    forbidden_for_ozon_ym = ("wb", "wildberries", "nm_id", "спп", "кластер")
    for mp in ("ozon", "ym"):
        rule = _rule(
            mp,  # type: ignore[arg-type]
            strategy="target_drr",
            target_drr_pct=10.0,
            standby_bid=0.0,
            min_bid=0.0,
        )
        for margin in (500.0, -10.0):
            dec = evaluate_rule(rule, _ctx(unit_margin_before_ads_rub=margin))
            text = dec.reason_human.lower()
            for term in forbidden_for_ozon_ym:
                assert term not in text, f"Leaked '{term}' in {mp} reason_human: {dec.reason_human}"
