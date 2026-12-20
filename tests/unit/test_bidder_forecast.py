"""Unit tests for common/bidder_forecast.py (Pure Math Engine)."""

from __future__ import annotations

import math

import pytest

from common.bidder_forecast import (
    ADAPTIVE_WINDOWS,
    DEFAULT_CR_PRIOR,
    DEFAULT_CTR_PRIOR,
    FunnelObservation,
    bayesian_smooth_rate,
    estimate_funnel_forecast,
    select_adaptive_window,
)


def _obs(
    window_days: int,
    *,
    impressions: int = 0,
    clicks: int = 0,
    adds_to_cart: int = 0,
    orders: int = 0,
    cost_rub: float = 0.0,
    revenue_rub: float = 0.0,
) -> FunnelObservation:
    return FunnelObservation(
        window_days=window_days,
        impressions=impressions,
        clicks=clicks,
        adds_to_cart=adds_to_cart,
        orders=orders,
        cost_rub=cost_rub,
        revenue_rub=revenue_rub,
    )


def test_adaptive_window_order_is_canonical() -> None:
    assert ADAPTIVE_WINDOWS == (7, 14, 30, 60, 90)


def test_select_adaptive_window_picks_shortest_meeting_orders_or_carts() -> None:
    observations = [
        _obs(7, impressions=500, clicks=10, adds_to_cart=1, orders=1, revenue_rub=1000.0),
        _obs(14, impressions=1200, clicks=30, adds_to_cart=3, orders=3, revenue_rub=3300.0),
        _obs(30, impressions=3000, clicks=90, adds_to_cart=10, orders=8, revenue_rub=8800.0),
    ]
    chosen = select_adaptive_window(observations)
    assert chosen.window_days == 14

    by_carts = [
        _obs(7, impressions=600, clicks=20, adds_to_cart=5, orders=0),
        _obs(14, impressions=1500, clicks=40, adds_to_cart=7, orders=3, revenue_rub=3000.0),
    ]
    chosen_carts = select_adaptive_window(by_carts)
    assert chosen_carts.window_days == 7


def test_select_adaptive_window_fallbacks_when_below_threshold_or_empty() -> None:
    low_volume = [
        _obs(7, impressions=100, clicks=2, adds_to_cart=0, orders=1, revenue_rub=900.0),
        _obs(30, impressions=400, clicks=8, adds_to_cart=1, orders=1, revenue_rub=950.0),
        _obs(90, impressions=0, clicks=0, adds_to_cart=0, orders=0, revenue_rub=0.0),
    ]
    chosen = select_adaptive_window(low_volume)
    assert chosen.window_days == 30

    empty_chosen = select_adaptive_window([])
    assert empty_chosen.window_days == 90
    assert empty_chosen.orders == 0


def test_bayesian_smooth_rate_handles_zero_and_single_order_safely() -> None:
    zero_clicks = bayesian_smooth_rate(0, 0, prior_rate=0.05, prior_strength=20.0)
    assert zero_clicks == pytest.approx(0.05, rel=1e-6)

    one_order = bayesian_smooth_rate(1, 10, prior_rate=0.05, prior_strength=20.0)
    # (1 + 0.05*20) / (10 + 20) = 2 / 30 = 0.0666667
    assert one_order == pytest.approx(2.0 / 30.0, rel=1e-5)


def test_bayesian_hierarchy_cluster_to_prior() -> None:
    # Full hierarchy present
    est = estimate_funnel_forecast(
        {
            "account": [
                _obs(
                    30,
                    impressions=10000,
                    clicks=400,
                    adds_to_cart=40,
                    orders=20,
                    revenue_rub=20000.0,
                )
            ],
            "product": [
                _obs(
                    14, impressions=2000, clicks=100, adds_to_cart=12, orders=6, revenue_rub=6600.0
                )
            ],
            "campaign": [
                _obs(7, impressions=1000, clicks=50, adds_to_cart=6, orders=4, revenue_rub=4800.0)
            ],
            "cluster": [
                _obs(7, impressions=400, clicks=20, adds_to_cart=3, orders=3, revenue_rub=3900.0)
            ],
        }
    )
    assert est.ctr_source_level == "cluster"
    assert est.cr_source_level == "cluster"
    assert est.window_days_used == 7
    # Avg check comes from campaign (4800 / 4 = 1200), not catalog list price
    assert est.avg_order_check_rub == 1200.0
    assert 0.0 < est.ctr < 1.0
    assert 0.0 < est.cr < 1.0


def test_forecast_zero_orders_and_zero_clicks_fallbacks() -> None:
    # 0 orders everywhere, 0 clicks in cluster/campaign -> falls back to prior + fallback_avg_check
    est = estimate_funnel_forecast(
        {
            "cluster": [_obs(30, impressions=200, clicks=0, adds_to_cart=0, orders=0)],
            "campaign": [_obs(30, impressions=500, clicks=0, adds_to_cart=0, orders=0)],
        },
        fallback_avg_check_rub=1500.0,
    )
    assert est.ctr_source_level == "cluster"
    assert est.cr_source_level == "prior"
    assert est.cr == pytest.approx(DEFAULT_CR_PRIOR, rel=1e-4)
    assert est.avg_order_check_rub == 1500.0

    # Cluster with 0 impressions falls back to campaign for CTR
    est_no_cluster_imp = estimate_funnel_forecast(
        {
            "cluster": [_obs(30, impressions=0, clicks=0, adds_to_cart=0, orders=0)],
            "campaign": [_obs(30, impressions=500, clicks=0, adds_to_cart=0, orders=0)],
        },
        fallback_avg_check_rub=1500.0,
    )
    assert est_no_cluster_imp.ctr_source_level == "campaign"
    assert est_no_cluster_imp.cr_source_level == "prior"

    # Empty everywhere -> pure prior and 0.0 avg check
    empty_est = estimate_funnel_forecast({})
    assert empty_est.ctr_source_level == "prior"
    assert empty_est.cr_source_level == "prior"
    assert empty_est.ctr == pytest.approx(DEFAULT_CTR_PRIOR, rel=1e-4)
    assert empty_est.cr == pytest.approx(DEFAULT_CR_PRIOR, rel=1e-4)
    assert empty_est.avg_order_check_rub == 0.0
    assert empty_est.window_days_used == 90


def test_forecast_single_order_and_nan_negative_guards() -> None:
    est = estimate_funnel_forecast(
        {
            "product": [
                _obs(
                    14,
                    impressions=-50,  # sanitized to 0
                    clicks=10,
                    adds_to_cart=-2,
                    orders=1,
                    cost_rub=float("nan"),
                    revenue_rub=float("inf"),
                ),
                _obs(
                    30,
                    impressions=300,
                    clicks=15,
                    adds_to_cart=2,
                    orders=1,
                    cost_rub=250.0,
                    revenue_rub=1850.0,
                ),
            ]
        }
    )
    assert math.isfinite(est.ctr)
    assert math.isfinite(est.cr)
    assert math.isfinite(est.avg_order_check_rub)
    assert est.ctr_source_level == "product"
    assert est.cr_source_level == "product"
    assert est.avg_order_check_rub == 1850.0
    assert est.window_days_used == 30


def test_forecast_determinism() -> None:
    payload = {
        "account": [
            _obs(30, impressions=5000, clicks=150, adds_to_cart=20, orders=8, revenue_rub=16000.0)
        ],
        "campaign": [
            _obs(14, impressions=1000, clicks=35, adds_to_cart=5, orders=3, revenue_rub=5400.0)
        ],
    }
    assert estimate_funnel_forecast(payload) == estimate_funnel_forecast(payload)
