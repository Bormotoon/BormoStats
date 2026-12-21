"""Pure, I/O-free adaptive funnel forecasting and Bayesian smoothing for Bidder v2."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

ADAPTIVE_WINDOWS: tuple[int, ...] = (7, 14, 30, 60, 90)
HIERARCHY_LEVELS: tuple[str, ...] = ("cluster", "campaign", "product", "account")

DEFAULT_CTR_PRIOR: float = 0.025
DEFAULT_CR_PRIOR: float = 0.05
DEFAULT_CTR_PRIOR_STRENGTH: float = 200.0
DEFAULT_CR_PRIOR_STRENGTH: float = 20.0

RATE_FLOOR: float = 1e-6
RATE_CEIL: float = 0.9999


@dataclass(frozen=True)
class FunnelObservation:
    window_days: int
    impressions: int
    clicks: int
    adds_to_cart: int
    orders: int
    cost_rub: float
    revenue_rub: float


@dataclass(frozen=True)
class ForecastEstimate:
    ctr: float
    cr: float
    avg_order_check_rub: float
    window_days_used: int
    ctr_source_level: str
    cr_source_level: str


def _safe_non_neg_int(value: int | float | None) -> int:
    if value is None:
        return 0
    if isinstance(value, float) and not math.isfinite(value):
        return 0
    return max(0, int(value))


def _safe_non_neg_float(value: float | int | None) -> float:
    if value is None:
        return 0.0
    num = float(value)
    if not math.isfinite(num) or num <= 0.0:
        return 0.0
    return num


def _clamp_rate(value: float) -> float:
    if not math.isfinite(value):
        return RATE_FLOOR
    return min(RATE_CEIL, max(RATE_FLOOR, float(value)))


def _sanitize_observation(obs: FunnelObservation) -> FunnelObservation:
    impressions = _safe_non_neg_int(obs.impressions)
    clicks = min(_safe_non_neg_int(obs.clicks), impressions) if impressions > 0 else 0
    # Adds to cart and orders are kept non-negative; orders can technically exceed clicks in
    # post-view/cross-session attribution, so only clicks are bounded by impressions and
    # orders are sanitized independently, while CR smoothing bounds numerator safely.
    adds_to_cart = _safe_non_neg_int(obs.adds_to_cart)
    orders = _safe_non_neg_int(obs.orders)
    cost_rub = _safe_non_neg_float(obs.cost_rub)
    revenue_rub = _safe_non_neg_float(obs.revenue_rub)
    window_days = _safe_non_neg_int(obs.window_days)
    return FunnelObservation(
        window_days=window_days,
        impressions=impressions,
        clicks=clicks,
        adds_to_cart=adds_to_cart,
        orders=orders,
        cost_rub=cost_rub,
        revenue_rub=revenue_rub,
    )


def select_adaptive_window(
    observations: Sequence[FunnelObservation],
    *,
    min_orders: int = 3,
    min_carts: int = 5,
    windows: tuple[int, ...] = ADAPTIVE_WINDOWS,
) -> FunnelObservation:
    """Pick the shortest window meeting volume thresholds, else largest non-empty window."""
    if not observations:
        fallback_window = windows[-1] if windows else 90
        return FunnelObservation(
            window_days=fallback_window,
            impressions=0,
            clicks=0,
            adds_to_cart=0,
            orders=0,
            cost_rub=0.0,
            revenue_rub=0.0,
        )

    by_window: dict[int, FunnelObservation] = {}
    for raw_obs in observations:
        obs = _sanitize_observation(raw_obs)
        if obs.window_days not in by_window:
            by_window[obs.window_days] = obs

    safe_min_orders = max(1, int(min_orders))
    safe_min_carts = max(1, int(min_carts))

    for w in windows:
        candidate = by_window.get(w)
        if candidate is not None and (
            candidate.orders >= safe_min_orders or candidate.adds_to_cart >= safe_min_carts
        ):
            return candidate

    non_empty = [
        by_window[w]
        for w in windows
        if w in by_window
        and (
            by_window[w].impressions > 0
            or by_window[w].clicks > 0
            or by_window[w].adds_to_cart > 0
            or by_window[w].orders > 0
            or by_window[w].revenue_rub > 0.0
        )
    ]
    if non_empty:
        return non_empty[-1]

    # If observations used custom window sizes outside `windows`, pick largest non-empty or largest.
    sanitized_all = sorted(by_window.values(), key=lambda item: item.window_days)
    for obs in reversed(sanitized_all):
        if obs.impressions > 0 or obs.clicks > 0 or obs.orders > 0 or obs.revenue_rub > 0.0:
            return obs

    if windows and windows[-1] in by_window:
        return by_window[windows[-1]]
    return sanitized_all[-1]


def bayesian_smooth_rate(
    successes: int,
    trials: int,
    *,
    prior_rate: float,
    prior_strength: float,
) -> float:
    """Compute Bayesian smoothed rate (k + alpha) / (n + alpha + beta)."""
    safe_k = max(0, int(successes))
    safe_n = max(safe_k, int(trials))
    safe_prior = _clamp_rate(prior_rate)
    safe_strength = _safe_non_neg_float(prior_strength)
    if safe_strength <= 0.0:
        if safe_n == 0:
            return safe_prior
        return _clamp_rate(safe_k / safe_n)
    alpha = safe_prior * safe_strength
    beta = (1.0 - safe_prior) * safe_strength
    denom = safe_n + alpha + beta
    if denom <= 0.0 or not math.isfinite(denom):
        return safe_prior
    return _clamp_rate((safe_k + alpha) / denom)


def _normalize_level_observations(
    raw: FunnelObservation | Sequence[FunnelObservation] | None,
) -> list[FunnelObservation]:
    if raw is None:
        return []
    if isinstance(raw, FunnelObservation):
        return [raw]
    return list(raw)


def _actual_avg_check(obs: FunnelObservation) -> float | None:
    if obs.orders <= 0 or obs.revenue_rub <= 0.0:
        return None
    val = obs.revenue_rub / obs.orders
    if not math.isfinite(val) or val <= 0.0:
        return None
    return val


def estimate_funnel_forecast(
    observations_by_level: Mapping[str, FunnelObservation | Sequence[FunnelObservation] | None],
    *,
    min_orders: int = 3,
    min_carts: int = 5,
    ctr_prior: float = DEFAULT_CTR_PRIOR,
    cr_prior: float = DEFAULT_CR_PRIOR,
    ctr_prior_strength: float = DEFAULT_CTR_PRIOR_STRENGTH,
    cr_prior_strength: float = DEFAULT_CR_PRIOR_STRENGTH,
    fallback_avg_check_rub: float = 0.0,
) -> ForecastEstimate:
    """Estimate smoothed CTR, CR, and actual average order check across hierarchy levels.

    Hierarchy order: ``cluster -> campaign -> product -> account -> prior``.
    Average order check uses actual ``revenue_rub / orders`` from the nearest valid level
    (``campaign -> product -> account``, then ``cluster`` if upper levels have no orders,
    never catalog ``list_price``), falling back to ``fallback_avg_check_rub`` or ``0.0``.
    """
    selected_by_level: dict[str, FunnelObservation] = {}
    for level in HIERARCHY_LEVELS:
        level_obs = _normalize_level_observations(observations_by_level.get(level))
        if level_obs:
            selected_by_level[level] = select_adaptive_window(
                level_obs,
                min_orders=min_orders,
                min_carts=min_carts,
            )

    # Hierarchical CTR: account -> product -> campaign -> cluster (bottom-up priors).
    current_ctr = _clamp_rate(ctr_prior)
    ctr_source_level = "prior"
    for level in reversed(HIERARCHY_LEVELS):
        obs = selected_by_level.get(level)
        if obs is None or obs.impressions <= 0:
            continue
        current_ctr = bayesian_smooth_rate(
            obs.clicks,
            obs.impressions,
            prior_rate=current_ctr,
            prior_strength=ctr_prior_strength,
        )
        ctr_source_level = level

    # Hierarchical CR (orders / clicks): account -> product -> campaign -> cluster.
    current_cr = _clamp_rate(cr_prior)
    cr_source_level = "prior"
    for level in reversed(HIERARCHY_LEVELS):
        obs = selected_by_level.get(level)
        if obs is None or obs.clicks <= 0:
            continue
        current_cr = bayesian_smooth_rate(
            obs.orders,
            obs.clicks,
            prior_rate=current_cr,
            prior_strength=cr_prior_strength,
        )
        cr_source_level = level

    # Actual average order check: nearest valid level in campaign -> product -> account,
    # then cluster only if upper levels have zero orders.
    avg_check = 0.0
    for level in ("campaign", "product", "account", "cluster"):
        obs = selected_by_level.get(level)
        if obs is None:
            continue
        candidate = _actual_avg_check(obs)
        if candidate is not None:
            avg_check = candidate
            break
    if avg_check <= 0.0:
        avg_check = _safe_non_neg_float(fallback_avg_check_rub)

    # Window used corresponds to primary estimation level.
    window_days_used = ADAPTIVE_WINDOWS[-1]
    for level in HIERARCHY_LEVELS:
        obs = selected_by_level.get(level)
        if obs is not None and (
            obs.impressions > 0 or obs.clicks > 0 or obs.adds_to_cart > 0 or obs.orders > 0
        ):
            window_days_used = obs.window_days
            break

    return ForecastEstimate(
        ctr=round(current_ctr, 6),
        cr=round(current_cr, 6),
        avg_order_check_rub=round(avg_check, 2),
        window_days_used=window_days_used,
        ctr_source_level=ctr_source_level,
        cr_source_level=cr_source_level,
    )
