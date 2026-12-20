"""Pure, I/O-free search cluster maturity classification, auto-minus, and rebalancing."""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

MaturityTier = Literal["FULL", "PFO", "GAP"]
ClusterAction = Literal["exclude_phrase", "keep", "whitelisted", "ab_hold_freeze"]
RebalanceDirection = Literal["DOWN", "UP", "ENABLE_GAP", "HOLD"]


@dataclass(frozen=True)
class AutoMinusConfig:
    enabled: bool = False
    min_views: int = 500
    min_clicks: int = 15
    max_spend_no_orders_rub: float = 300.0
    max_cpo_multiplier: float = 2.0
    min_ctr_pct: float = 0.3
    whitelist_phrases: tuple[str, ...] = ()
    above_target_cooldown_minutes: int = 60
    max_gap_enable_per_tick: int = 1
    auto_shelf_exhausted_pause: bool = False
    pause_on_empty_keywords: bool = False


@dataclass(frozen=True)
class ClusterStats:
    cluster_id: str
    norm_query: str
    impressions: int
    clicks: int
    adds_to_cart: int
    orders: int
    cost_rub: float
    revenue_rub: float = 0.0
    current_bid: float | None = None
    status: str = "active"
    last_raised_at: datetime | None = None
    last_above_target_at: datetime | None = None


@dataclass(frozen=True)
class ClusterDecision:
    cluster_id: str
    norm_query: str
    action: ClusterAction
    reason_code: str
    reason_human: str
    maturity_tier: MaturityTier


@dataclass(frozen=True)
class RebalanceDecision:
    cluster_id: str
    norm_query: str
    direction: RebalanceDirection
    maturity_tier: MaturityTier
    before_bid: float | None
    after_bid: float | None
    reason_code: str
    reason_human: str


@dataclass(frozen=True)
class AutoPauseDecision:
    should_pause: bool
    reason_code: str
    reason_human: str


def _safe_int(val: Any, default: int = 0) -> int:
    try:
        num = int(val)
    except TypeError, ValueError:
        return default
    return max(0, num)


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        num = float(val)
    except TypeError, ValueError:
        return default
    if not math.isfinite(num) or num < 0.0:
        return default
    return num


def _to_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def parse_auto_minus_config(raw: str | Mapping[str, Any] | None) -> AutoMinusConfig:
    """Parse AutoMinusConfig safely from JSON string or dict."""
    if not raw:
        return AutoMinusConfig()
    data: Any
    if isinstance(raw, str):
        stripped = raw.strip()
        if not stripped:
            return AutoMinusConfig()
        try:
            data = json.loads(stripped)
        except json.JSONDecodeError:
            return AutoMinusConfig()
    else:
        data = raw

    if not isinstance(data, Mapping):
        return AutoMinusConfig()

    raw_wl = data.get("whitelist_phrases")
    wl: tuple[str, ...] = ()
    if isinstance(raw_wl, (list, tuple)):
        wl = tuple(str(item).strip() for item in raw_wl if str(item).strip())

    return AutoMinusConfig(
        enabled=bool(data.get("enabled", False)),
        min_views=_safe_int(data.get("min_views"), 500),
        min_clicks=_safe_int(data.get("min_clicks"), 15),
        max_spend_no_orders_rub=_safe_float(data.get("max_spend_no_orders_rub"), 300.0),
        max_cpo_multiplier=_safe_float(data.get("max_cpo_multiplier"), 2.0),
        min_ctr_pct=_safe_float(data.get("min_ctr_pct"), 0.3),
        whitelist_phrases=wl,
        above_target_cooldown_minutes=_safe_int(data.get("above_target_cooldown_minutes"), 60),
        max_gap_enable_per_tick=_safe_int(data.get("max_gap_enable_per_tick"), 1),
        auto_shelf_exhausted_pause=bool(data.get("auto_shelf_exhausted_pause", False)),
        pause_on_empty_keywords=bool(data.get("pause_on_empty_keywords", False)),
    )


def classify_maturity_tier(
    impressions: int,
    clicks: int,
    adds_to_cart: int,
    orders: int,
    *,
    full_min_orders: int = 3,
    pfo_min_clicks: int = 15,
    pfo_min_carts: int = 1,
) -> MaturityTier:
    """Classify cluster data sufficiency into FULL, PFO, or GAP."""
    safe_clicks = max(0, int(clicks))
    safe_carts = max(0, int(adds_to_cart))
    safe_orders = max(0, int(orders))
    _ = max(0, int(impressions))

    if safe_orders >= max(1, int(full_min_orders)):
        return "FULL"
    if (
        safe_carts >= max(1, int(pfo_min_carts))
        or safe_clicks >= max(1, int(pfo_min_clicks))
        or safe_orders > 0
    ):
        return "PFO"
    return "GAP"


def evaluate_cluster_exclusions(
    clusters: Sequence[ClusterStats],
    *,
    target_cpo_rub: float,
    config: AutoMinusConfig,
    ab_hold_active: bool = False,
) -> list[ClusterDecision]:
    """Evaluate search clusters against auto-minus rules with A/B hold and whitelist guards."""
    if not config.enabled:
        return []

    whitelist_set = {p.strip().lower() for p in config.whitelist_phrases if p.strip()}
    safe_target_cpo = _safe_float(target_cpo_rub, 0.0)
    decisions: list[ClusterDecision] = []

    for cluster in clusters:
        if cluster.status == "excluded":
            continue

        impressions = max(0, int(cluster.impressions))
        clicks = max(0, int(cluster.clicks))
        adds_to_cart = max(0, int(cluster.adds_to_cart))
        orders = max(0, int(cluster.orders))
        cost_rub = _safe_float(cluster.cost_rub, 0.0)
        tier = classify_maturity_tier(impressions, clicks, adds_to_cart, orders)

        normalized_phrase = cluster.norm_query.strip().lower()
        if normalized_phrase and normalized_phrase in whitelist_set:
            decisions.append(
                ClusterDecision(
                    cluster_id=cluster.cluster_id,
                    norm_query=cluster.norm_query,
                    action="whitelisted",
                    reason_code="whitelisted",
                    reason_human=f"Фраза «{cluster.norm_query}» защищена белым списком.",
                    maturity_tier=tier,
                )
            )
            continue

        if ab_hold_active:
            decisions.append(
                ClusterDecision(
                    cluster_id=cluster.cluster_id,
                    norm_query=cluster.norm_query,
                    action="ab_hold_freeze",
                    reason_code="ab_hold_freeze",
                    reason_human=(
                        "Активна A/B-гипотеза: авто-минусация поисковых кластеров заморожена."
                    ),
                    maturity_tier=tier,
                )
            )
            continue

        matched_code: str | None = None
        matched_human: str | None = None

        if (
            orders == 0
            and cost_rub >= config.max_spend_no_orders_rub
            and (impressions >= config.min_views or clicks >= config.min_clicks)
        ):
            matched_code = "no_orders_spend_limit"
            matched_human = (
                f"Расход {cost_rub:.0f} ₽ без заказов (показов: {impressions}, кликов: {clicks})."
            )
        elif (
            orders > 0
            and safe_target_cpo > 0.0
            and config.max_cpo_multiplier > 0.0
            and clicks >= config.min_clicks
            and (cost_rub / orders) > safe_target_cpo * config.max_cpo_multiplier
        ):
            actual_cpo = cost_rub / orders
            matched_code = "cpo_exceeds_limit"
            matched_human = (
                f"CPO {actual_cpo:.0f} ₽ превышает порог "
                f"{safe_target_cpo * config.max_cpo_multiplier:.0f} ₽."
            )
        elif (
            impressions >= config.min_views
            and impressions > 0
            and orders == 0
            and (clicks / impressions) * 100.0 < config.min_ctr_pct
        ):
            actual_ctr = (clicks / impressions) * 100.0
            matched_code = "low_ctr_no_orders"
            matched_human = (
                f"Низкий CTR {actual_ctr:.2f}% (< {config.min_ctr_pct:.2f}%) "
                f"при {impressions} показах и 0 заказах."
            )

        if matched_code is not None and matched_human is not None:
            decisions.append(
                ClusterDecision(
                    cluster_id=cluster.cluster_id,
                    norm_query=cluster.norm_query,
                    action="exclude_phrase",
                    reason_code=matched_code,
                    reason_human=matched_human,
                    maturity_tier=tier,
                )
            )

    return decisions


def _clamp_bid(value: float, min_bid: float, max_bid: float) -> float:
    res = max(0.0, value)
    if min_bid > 0.0:
        res = max(res, min_bid)
    if max_bid > 0.0 and (min_bid <= 0.0 or max_bid >= min_bid):
        res = min(res, max_bid)
    return round(res, 2)


def rebalance_clusters(
    clusters: Sequence[ClusterStats],
    *,
    target_cpo_rub: float,
    min_bid: float,
    max_bid: float,
    step_pct: float = 15.0,
    config: AutoMinusConfig | None = None,
    now: datetime | None = None,
) -> list[RebalanceDecision]:
    """Rebalance cluster bids (DOWN expensive, UP efficient, throttle GAP activations)."""
    cfg = config or AutoMinusConfig()
    safe_target_cpo = _safe_float(target_cpo_rub, 0.0)
    safe_min_bid = _safe_float(min_bid, 0.0)
    safe_max_bid = _safe_float(max_bid, 0.0)
    safe_step_pct = _safe_float(step_pct, 15.0)
    gap_budget = max(0, cfg.max_gap_enable_per_tick)
    gap_enabled = 0
    cooldown_delta = timedelta(minutes=max(0, cfg.above_target_cooldown_minutes))

    decisions: list[RebalanceDecision] = []
    for cluster in clusters:
        if cluster.status == "excluded":
            continue

        impressions = max(0, int(cluster.impressions))
        clicks = max(0, int(cluster.clicks))
        adds_to_cart = max(0, int(cluster.adds_to_cart))
        orders = max(0, int(cluster.orders))
        cost_rub = _safe_float(cluster.cost_rub, 0.0)
        curr_bid = (
            None
            if cluster.current_bid is None or not math.isfinite(cluster.current_bid)
            else round(float(cluster.current_bid), 2)
        )
        tier = classify_maturity_tier(impressions, clicks, adds_to_cart, orders)

        if tier == "GAP":
            needs_enable = cluster.status in ("paused", "inactive", "gap") or (
                curr_bid is None or curr_bid <= 0.0
            )
            if needs_enable:
                if gap_enabled < gap_budget:
                    gap_enabled += 1
                    start_bid = _clamp_bid(
                        safe_min_bid if safe_min_bid > 0.0 else 1.0,
                        safe_min_bid,
                        safe_max_bid,
                    )
                    decisions.append(
                        RebalanceDecision(
                            cluster_id=cluster.cluster_id,
                            norm_query=cluster.norm_query,
                            direction="ENABLE_GAP",
                            maturity_tier=tier,
                            before_bid=curr_bid,
                            after_bid=start_bid,
                            reason_code="gap_enable",
                            reason_human=(
                                f"Активация нового кластера ({gap_enabled}/{gap_budget}) "
                                f"на минимальной ставке {start_bid:.2f} ₽."
                            ),
                        )
                    )
                else:
                    decisions.append(
                        RebalanceDecision(
                            cluster_id=cluster.cluster_id,
                            norm_query=cluster.norm_query,
                            direction="HOLD",
                            maturity_tier=tier,
                            before_bid=curr_bid,
                            after_bid=curr_bid,
                            reason_code="max_gap_enable_per_tick_reached",
                            reason_human="Достигнут лимит активации GAP-кластеров за один цикл.",
                        )
                    )
            else:
                decisions.append(
                    RebalanceDecision(
                        cluster_id=cluster.cluster_id,
                        norm_query=cluster.norm_query,
                        direction="HOLD",
                        maturity_tier=tier,
                        before_bid=curr_bid,
                        after_bid=curr_bid,
                        reason_code="gap_collecting_data",
                        reason_human="Недостаточно статистики в кластере (GAP): ставка удержана.",
                    )
                )
            continue

        base_bid = curr_bid if curr_bid is not None and curr_bid > 0.0 else safe_min_bid

        if orders > 0 and safe_target_cpo > 0.0:
            cpo = cost_rub / orders
            if cpo > safe_target_cpo:
                new_bid = _clamp_bid(
                    base_bid * max(0.0, 1.0 - safe_step_pct / 100.0),
                    safe_min_bid,
                    safe_max_bid,
                )
                decisions.append(
                    RebalanceDecision(
                        cluster_id=cluster.cluster_id,
                        norm_query=cluster.norm_query,
                        direction="DOWN",
                        maturity_tier=tier,
                        before_bid=curr_bid,
                        after_bid=new_bid,
                        reason_code="cpo_above_target_down",
                        reason_human=(
                            f"CPO {cpo:.0f} ₽ выше целевого {safe_target_cpo:.0f} ₽: "
                            f"снижение ставки до {new_bid:.2f} ₽."
                        ),
                    )
                )
                continue

            # cpo <= target_cpo_rub -> candidate for UP, check cooldown first
            cooldown_ref = cluster.last_above_target_at or cluster.last_raised_at
            if (
                now is not None
                and cooldown_ref is not None
                and cfg.above_target_cooldown_minutes > 0
                and (_to_utc(now) - _to_utc(cooldown_ref)) < cooldown_delta
            ):
                decisions.append(
                    RebalanceDecision(
                        cluster_id=cluster.cluster_id,
                        norm_query=cluster.norm_query,
                        direction="HOLD",
                        maturity_tier=tier,
                        before_bid=curr_bid,
                        after_bid=curr_bid,
                        reason_code="above_target_min_bid_cooldown",
                        reason_human=(
                            "Действует пауза охлаждения после предыдущего превышения/повышения: "
                            "повышение ставки отложено."
                        ),
                    )
                )
                continue

            new_bid = _clamp_bid(
                base_bid * (1.0 + safe_step_pct / 100.0),
                safe_min_bid,
                safe_max_bid,
            )
            decisions.append(
                RebalanceDecision(
                    cluster_id=cluster.cluster_id,
                    norm_query=cluster.norm_query,
                    direction="UP",
                    maturity_tier=tier,
                    before_bid=curr_bid,
                    after_bid=new_bid,
                    reason_code="cpo_efficient_up",
                    reason_human=(
                        f"CPO {cpo:.0f} ₽ в пределах цели {safe_target_cpo:.0f} ₽: "
                        f"повышение ставки до {new_bid:.2f} ₽."
                    ),
                )
            )
            continue

        # PFO with 0 orders: reduce if spend already exceeded target_cpo_rub, else hold
        if safe_target_cpo > 0.0 and cost_rub > safe_target_cpo:
            new_bid = _clamp_bid(
                base_bid * max(0.0, 1.0 - safe_step_pct / 100.0),
                safe_min_bid,
                safe_max_bid,
            )
            decisions.append(
                RebalanceDecision(
                    cluster_id=cluster.cluster_id,
                    norm_query=cluster.norm_query,
                    direction="DOWN",
                    maturity_tier=tier,
                    before_bid=curr_bid,
                    after_bid=new_bid,
                    reason_code="spend_above_target_no_orders_down",
                    reason_human=(
                        f"Расход {cost_rub:.0f} ₽ без заказов превысил целевой CPO "
                        f"{safe_target_cpo:.0f} ₽: снижение ставки до {new_bid:.2f} ₽."
                    ),
                )
            )
        else:
            decisions.append(
                RebalanceDecision(
                    cluster_id=cluster.cluster_id,
                    norm_query=cluster.norm_query,
                    direction="HOLD",
                    maturity_tier=tier,
                    before_bid=curr_bid,
                    after_bid=curr_bid,
                    reason_code="collecting_orders",
                    reason_human="Накопление статистики заказов (PFO): ставка удержана.",
                )
            )

    return decisions


def check_campaign_auto_pause(
    *,
    active_clusters_count: int,
    total_clusters_count: int,
    config: AutoMinusConfig,
    shelf_budget_exhausted: bool = False,
    marketplace: str = "wb",
) -> AutoPauseDecision | None:
    """Check whether a campaign should be auto-paused based on cluster/shelf exhaustion."""
    if marketplace == "ym":
        return None
    if config.auto_shelf_exhausted_pause and shelf_budget_exhausted:
        return AutoPauseDecision(
            should_pause=True,
            reason_code="auto_shelf_exhausted_pause",
            reason_human=(
                "Бюджет рекламного размещения исчерпан: кампания переведена на авто-паузу."
            ),
        )
    if config.pause_on_empty_keywords and active_clusters_count <= 0 and total_clusters_count >= 0:
        return AutoPauseDecision(
            should_pause=True,
            reason_code="pause_on_empty_keywords",
            reason_human=(
                "Не осталось активных поисковых кластеров: кампания переведена на авто-паузу."
            ),
        )
    return None
