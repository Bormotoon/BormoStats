"""Pure, I/O-free strategy evaluation, guard chain, and bid calculation for Bidder v2."""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

from common.bidder_forecast import ForecastEstimate

StrategyType = Literal[
    "fixed_cpm",
    "target_drr",
    "target_cpo",
    "target_position",
    "position_range",
    "beat_competitor",
]
ActionType = Literal["set_bid", "pause", "resume", "standby", "exclude_phrase", "noop"]
MarketplaceType = Literal["wb", "ozon", "ym"]
BidModeType = Literal["cpm", "cpc", "boost_pct"]

MOSCOW_TZ = ZoneInfo("Europe/Moscow")
SERP_FRESH_TTL = timedelta(hours=2)
MIN_BID_DELTA = 0.01

YM_MIN_BOOST_PCT = 0.5
YM_MAX_BOOST_PCT = 99.99

DEFAULT_CPM_STEP = 5.0
DEFAULT_CPC_STEP = 1.0
DEFAULT_MAX_STEP_PCT = 20.0

POSITIONAL_STRATEGIES: frozenset[str] = frozenset(
    {"target_position", "position_range", "beat_competitor"}
)


@dataclass(frozen=True)
class ScheduleSlot:
    mode: Literal["active", "standby", "paused"] = "active"
    multiplier: float = 1.0


@dataclass(frozen=True)
class SerpObservation:
    observed_at: datetime
    position: int | None = None
    organic_position: int | None = None
    ad_position: int | None = None
    competitor_ad_position: int | None = None


@dataclass(frozen=True)
class BidderRuleConfig:
    rule_id: str
    organization_id: str
    marketplace: MarketplaceType
    account_id: str
    campaign_id: str
    product_id: str = ""
    placement: str = "combined"
    bid_mode: BidModeType | Literal[""] = ""
    strategy: StrategyType = "fixed_cpm"
    target_cpm: float = 0.0
    max_cpm: float = 0.0
    min_bid: float = 0.0
    max_bid: float = 0.0
    standby_bid: float = 0.0
    step_bid: float = 0.0
    max_step_pct: float = DEFAULT_MAX_STEP_PCT
    target_drr_pct: float = 0.0
    max_drr_pct: float = 0.0
    target_cpo_rub: float = 0.0
    max_cpo_rub: float = 0.0
    target_position: int = 0
    target_pos_min: int = 0
    target_pos_max: int = 0
    competitor_product_id: str = ""
    organic_top_guard_pos: int = 0
    min_stock_days_guard: float = 0.0
    use_rnp_plan_pacing: bool = False
    schedule: Mapping[str, ScheduleSlot] = field(default_factory=dict)
    ab_hold_active: bool = False
    ab_hold_note_id: str = ""
    auto_paused: bool = False
    dry_run: bool = True

    def effective_bid_mode(self) -> BidModeType:
        if self.marketplace == "ym":
            return "boost_pct"
        if self.marketplace == "wb":
            return "cpm"
        if self.bid_mode in ("cpc", "cpm"):
            return self.bid_mode
        return "cpc"

    def effective_max_bid(self) -> float:
        if self.max_bid > 0.0 and math.isfinite(self.max_bid):
            return float(self.max_bid)
        if self.max_cpm > 0.0 and math.isfinite(self.max_cpm):
            return float(self.max_cpm)
        return 0.0

    def effective_min_bid(self) -> float:
        if self.min_bid > 0.0 and math.isfinite(self.min_bid):
            return float(self.min_bid)
        return 0.0


@dataclass(frozen=True)
class MarketContext:
    current_bid: float | None
    campaign_status: str
    forecast: ForecastEstimate
    maturity_tier: str
    turnover_days: float | None
    unit_margin_before_ads_rub: float | None
    rnp_pace_gap: float | None
    serp: SerpObservation | None
    now: datetime
    daily_spend_rub: float = 0.0
    daily_budget_rub: float | None = None


@dataclass(frozen=True)
class BidderDecision:
    action_type: ActionType
    before_bid: float | None
    after_bid: float | None
    resolve_cpo_rub: float | None
    estimated_ctr: float | None
    estimated_cr: float | None
    window_days_used: int
    maturity_tier: str
    reason_code: str
    reason_human: str
    ab_hold_applied: bool
    metrics_snapshot: dict[str, Any]


def _to_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _to_moscow(dt: datetime) -> datetime:
    return _to_utc(dt).astimezone(MOSCOW_TZ)


def _normalize_schedule_mode(raw_mode: str) -> Literal["active", "standby", "paused"]:
    if raw_mode == "standby":
        return "standby"
    if raw_mode == "paused":
        return "paused"
    return "active"


def _parse_slot(raw: Any) -> ScheduleSlot:
    if isinstance(raw, ScheduleSlot):
        return raw
    if isinstance(raw, str):
        return ScheduleSlot(mode=_normalize_schedule_mode(raw), multiplier=1.0)
    if isinstance(raw, Mapping):
        mode = _normalize_schedule_mode(str(raw.get("mode") or "active"))
        try:
            mult = float(raw.get("multiplier", 1.0))
        except TypeError, ValueError:
            mult = 1.0
        if not math.isfinite(mult) or mult < 0.0:
            mult = 1.0
        return ScheduleSlot(mode=mode, multiplier=mult)
    return ScheduleSlot()


def parse_schedule_json(raw: str | Mapping[str, Any] | None) -> dict[str, ScheduleSlot]:
    """Parse 7x24 schedule from either ``{"0_00": {...}}`` or ``{"days": [[...24]...7]}``."""
    if not raw:
        return {}
    data: Any
    if isinstance(raw, str):
        stripped = raw.strip()
        if not stripped:
            return {}
        try:
            data = json.loads(stripped)
        except json.JSONDecodeError:
            return {}
    else:
        data = raw

    if not isinstance(data, Mapping):
        return {}

    result: dict[str, ScheduleSlot] = {}
    days_matrix = data.get("days")
    if isinstance(days_matrix, list):
        for weekday, hours in enumerate(days_matrix[:7]):
            if not isinstance(hours, list):
                continue
            for hour, slot_raw in enumerate(hours[:24]):
                result[f"{weekday}_{hour:02d}"] = _parse_slot(slot_raw)
        return result

    for key, slot_raw in data.items():
        if isinstance(key, str) and "_" in key:
            result[key] = _parse_slot(slot_raw)
    return result


def resolve_schedule_slot(
    schedule: Mapping[str, ScheduleSlot] | None,
    now: datetime,
) -> ScheduleSlot | None:
    if not schedule:
        return None
    msk = _to_moscow(now)
    key = f"{msk.weekday()}_{msk.hour:02d}"
    return schedule.get(key)


def _bid_unit_label(marketplace: MarketplaceType, bid_mode: BidModeType) -> str:
    if marketplace == "ym" or bid_mode == "boost_pct":
        return "буст (%)"
    if bid_mode == "cpc":
        return "CPC (₽)"
    return "CPM (₽)"


def _mp_entity_label(marketplace: MarketplaceType) -> str:
    if marketplace == "ym":
        return "предложения"
    if marketplace == "ozon":
        return "товара/кампании"
    return "карточки/кампании"


def clamp_for_marketplace(
    value: float,
    marketplace: MarketplaceType,
    *,
    min_bid: float = 0.0,
    max_bid: float = 0.0,
) -> float:
    if not math.isfinite(value):
        val = YM_MIN_BOOST_PCT if marketplace == "ym" else 0.0
    else:
        val = float(value)

    if marketplace == "ym":
        val = min(YM_MAX_BOOST_PCT, max(YM_MIN_BOOST_PCT, val))
        if min_bid > 0.0 and math.isfinite(min_bid):
            val = max(val, min(YM_MAX_BOOST_PCT, max(YM_MIN_BOOST_PCT, min_bid)))
        if max_bid > 0.0 and math.isfinite(max_bid):
            ceil_val = min(YM_MAX_BOOST_PCT, max(YM_MIN_BOOST_PCT, max_bid))
            if min_bid <= 0.0 or ceil_val >= min_bid:
                val = min(val, ceil_val)
    else:
        val = max(0.0, val)
        if min_bid > 0.0 and math.isfinite(min_bid):
            val = max(val, min_bid)
        if max_bid > 0.0 and math.isfinite(max_bid) and (min_bid <= 0.0 or max_bid >= min_bid):
            val = min(val, max_bid)

    return round(val, 2)


def _is_serp_fresh(serp: SerpObservation | None, now: datetime) -> bool:
    if serp is None:
        return False
    delta = _to_utc(now) - _to_utc(serp.observed_at)
    return delta <= SERP_FRESH_TTL


def _safe_current_bid(current_bid: float | None) -> float | None:
    if current_bid is None or not math.isfinite(current_bid):
        return None
    return round(float(current_bid), 2)


def _base_snapshot(
    rule: BidderRuleConfig,
    context: MarketContext,
    bid_mode: BidModeType,
) -> dict[str, Any]:
    return {
        "marketplace": rule.marketplace,
        "bid_mode": bid_mode,
        "strategy": rule.strategy,
        "current_bid": _safe_current_bid(context.current_bid),
        "turnover_days": context.turnover_days,
        "unit_margin_before_ads_rub": context.unit_margin_before_ads_rub,
        "rnp_pace_gap": context.rnp_pace_gap,
        "daily_spend_rub": context.daily_spend_rub,
        "daily_budget_rub": context.daily_budget_rub,
        "ctr_source_level": context.forecast.ctr_source_level,
        "cr_source_level": context.forecast.cr_source_level,
        "avg_order_check_rub": context.forecast.avg_order_check_rub,
        "breakeven_known": context.unit_margin_before_ads_rub is not None
        and math.isfinite(context.unit_margin_before_ads_rub),
        "breakeven_capped": False,
    }


def _make_decision(
    rule: BidderRuleConfig,
    context: MarketContext,
    *,
    action_type: ActionType,
    after_bid: float | None,
    resolve_cpo_rub: float | None,
    reason_code: str,
    reason_human: str,
    ab_hold_applied: bool,
    snapshot: dict[str, Any],
) -> BidderDecision:
    return BidderDecision(
        action_type=action_type,
        before_bid=_safe_current_bid(context.current_bid),
        after_bid=after_bid,
        resolve_cpo_rub=None if resolve_cpo_rub is None else round(resolve_cpo_rub, 2),
        estimated_ctr=context.forecast.ctr,
        estimated_cr=context.forecast.cr,
        window_days_used=context.forecast.window_days_used,
        maturity_tier=context.maturity_tier,
        reason_code=reason_code,
        reason_human=reason_human,
        ab_hold_applied=ab_hold_applied,
        metrics_snapshot=snapshot,
    )


def _standby_or_pause(
    rule: BidderRuleConfig,
    context: MarketContext,
    *,
    standby_reason_code: str,
    pause_reason_code: str,
    standby_reason_human: str,
    pause_reason_human: str,
    allow_min_bid_fallback: bool,
    ym_unconfigured_as_noop: bool,
    ab_hold_applied: bool,
    snapshot: dict[str, Any],
) -> BidderDecision:
    eff_max = rule.effective_max_bid()
    configured_standby = rule.standby_bid if rule.standby_bid > 0.0 else 0.0
    if configured_standby <= 0.0 and allow_min_bid_fallback and rule.min_bid > 0.0:
        configured_standby = rule.min_bid

    if configured_standby > 0.0:
        target = clamp_for_marketplace(
            configured_standby,
            rule.marketplace,
            max_bid=eff_max,
        )
        curr = _safe_current_bid(context.current_bid)
        if curr is not None and abs(target - curr) < MIN_BID_DELTA:
            snapshot["guard_reason"] = standby_reason_code
            return _make_decision(
                rule,
                context,
                action_type="noop",
                after_bid=curr,
                resolve_cpo_rub=None,
                reason_code="below_min_delta",
                reason_human=f"{standby_reason_human}: целевое значение уже установлено ({curr}).",
                ab_hold_applied=ab_hold_applied,
                snapshot=snapshot,
            )
        return _make_decision(
            rule,
            context,
            action_type="standby",
            after_bid=target,
            resolve_cpo_rub=None,
            reason_code=standby_reason_code,
            reason_human=standby_reason_human,
            ab_hold_applied=ab_hold_applied,
            snapshot=snapshot,
        )

    if rule.marketplace == "ym":
        if ym_unconfigured_as_noop:
            return _make_decision(
                rule,
                context,
                action_type="noop",
                after_bid=_safe_current_bid(context.current_bid),
                resolve_cpo_rub=None,
                reason_code="standby_bid_unconfigured",
                reason_human=(
                    "Резервный буст (%) и минимальный буст не заданы; изменение пропущено."
                ),
                ab_hold_applied=ab_hold_applied,
                snapshot=snapshot,
            )
        target = YM_MIN_BOOST_PCT
        curr = _safe_current_bid(context.current_bid)
        if curr is not None and abs(target - curr) < MIN_BID_DELTA:
            snapshot["guard_reason"] = standby_reason_code
            return _make_decision(
                rule,
                context,
                action_type="noop",
                after_bid=curr,
                resolve_cpo_rub=None,
                reason_code="below_min_delta",
                reason_human=f"{standby_reason_human}: минимальный буст {target}% уже активен.",
                ab_hold_applied=ab_hold_applied,
                snapshot=snapshot,
            )
        return _make_decision(
            rule,
            context,
            action_type="standby",
            after_bid=target,
            resolve_cpo_rub=None,
            reason_code=standby_reason_code,
            reason_human=standby_reason_human,
            ab_hold_applied=ab_hold_applied,
            snapshot=snapshot,
        )

    return _make_decision(
        rule,
        context,
        action_type="pause",
        after_bid=None,
        resolve_cpo_rub=None,
        reason_code=pause_reason_code,
        reason_human=pause_reason_human,
        ab_hold_applied=ab_hold_applied,
        snapshot=snapshot,
    )


def _compute_drr_or_cpo_target(
    rule: BidderRuleConfig,
    context: MarketContext,
    bid_mode: BidModeType,
    *,
    mode: Literal["target_drr", "target_cpo"],
    ab_hold_applied: bool,
    snapshot: dict[str, Any],
) -> tuple[float | None, float | None, BidderDecision | None]:
    avg_check = context.forecast.avg_order_check_rub
    ctr = context.forecast.ctr
    cr = context.forecast.cr
    unit_label = _bid_unit_label(rule.marketplace, bid_mode)

    if mode == "target_drr":
        if bid_mode != "boost_pct" and (not math.isfinite(avg_check) or avg_check <= 0.0):
            return (
                None,
                None,
                _make_decision(
                    rule,
                    context,
                    action_type="noop",
                    after_bid=_safe_current_bid(context.current_bid),
                    resolve_cpo_rub=None,
                    reason_code="insufficient_order_data",
                    reason_human="Недостаточно данных о фактическом среднем чеке для расчёта ДРР.",
                    ab_hold_applied=ab_hold_applied,
                    snapshot=snapshot,
                ),
            )
        base_cpo = max(0.0, avg_check) * (max(0.0, rule.target_drr_pct) / 100.0)
        max_cpo_drr = (
            max(0.0, avg_check) * (max(0.0, rule.max_drr_pct) / 100.0)
            if rule.max_drr_pct > 0.0
            else 0.0
        )
        max_cpo_candidates = [v for v in (max_cpo_drr, rule.max_cpo_rub) if v > 0.0]
        effective_max_cpo = min(max_cpo_candidates) if max_cpo_candidates else 0.0
    else:
        base_cpo = max(0.0, rule.target_cpo_rub)
        max_cpo_drr = (
            max(0.0, avg_check) * (max(0.0, rule.max_drr_pct) / 100.0)
            if rule.max_drr_pct > 0.0 and avg_check > 0.0
            else 0.0
        )
        max_cpo_candidates = [v for v in (rule.max_cpo_rub, max_cpo_drr) if v > 0.0]
        effective_max_cpo = min(max_cpo_candidates) if max_cpo_candidates else 0.0

    resolve_cpo = base_cpo
    rnp_alpha = 0.0
    if (
        rule.use_rnp_plan_pacing
        and context.rnp_pace_gap is not None
        and math.isfinite(context.rnp_pace_gap)
        and context.rnp_pace_gap < -0.01
    ):
        rnp_alpha = min(1.0, abs(context.rnp_pace_gap) / 0.10)
        if effective_max_cpo > base_cpo:
            resolve_cpo = base_cpo + rnp_alpha * (effective_max_cpo - base_cpo)
    snapshot["rnp_alpha"] = round(rnp_alpha, 4)

    margin = context.unit_margin_before_ads_rub
    if margin is not None and math.isfinite(margin):
        snapshot["breakeven_known"] = True
        if margin <= 0.0:
            snapshot["negative_margin"] = True
            decision = _standby_or_pause(
                rule,
                context,
                standby_reason_code="negative_margin_guard",
                pause_reason_code="negative_margin_guard",
                standby_reason_human=(
                    f"Отрицательная или нулевая юнит-маржа до рекламы; "
                    f"значение ({unit_label}) снижено до резервного."
                ),
                pause_reason_human=(
                    "Отрицательная или нулевая юнит-маржа до рекламы; кампания приостановлена."
                ),
                allow_min_bid_fallback=True,
                ym_unconfigured_as_noop=False,
                ab_hold_applied=ab_hold_applied,
                snapshot=snapshot,
            )
            return None, 0.0, decision
        if resolve_cpo > margin:
            resolve_cpo = margin
            snapshot["breakeven_capped"] = True
    else:
        snapshot["breakeven_known"] = False

    if bid_mode == "cpm":
        raw_bid = resolve_cpo * ctr * cr * 1000.0
    elif bid_mode == "cpc":
        raw_bid = resolve_cpo * cr
    else:
        # boost_pct (Яндекс Маркет)
        if mode == "target_drr":
            if avg_check > 0.0:
                raw_bid = (resolve_cpo / avg_check) * 100.0
            else:
                base_drr = max(0.0, rule.target_drr_pct)
                max_drr = max(0.0, rule.max_drr_pct)
                if rnp_alpha > 0.0 and max_drr > base_drr:
                    raw_bid = base_drr + rnp_alpha * (max_drr - base_drr)
                else:
                    raw_bid = base_drr
        else:
            if not math.isfinite(avg_check) or avg_check <= 0.0:
                return (
                    None,
                    resolve_cpo,
                    _make_decision(
                        rule,
                        context,
                        action_type="noop",
                        after_bid=_safe_current_bid(context.current_bid),
                        resolve_cpo_rub=resolve_cpo,
                        reason_code="insufficient_order_data",
                        reason_human=(
                            "Недостаточно данных о фактическом среднем чеке "
                            "для перевода CPO в буст (%)."
                        ),
                        ab_hold_applied=ab_hold_applied,
                        snapshot=snapshot,
                    ),
                )
            raw_bid = (resolve_cpo / avg_check) * 100.0

        if margin is not None and math.isfinite(margin) and avg_check > 0.0:
            unit_margin_pct = (margin / avg_check) * 100.0
            snapshot["unit_margin_pct"] = round(unit_margin_pct, 2)
            raw_bid = min(raw_bid, max(YM_MIN_BOOST_PCT, unit_margin_pct))

        raw_bid = min(YM_MAX_BOOST_PCT, max(YM_MIN_BOOST_PCT, raw_bid))

    return raw_bid, resolve_cpo, None


def evaluate_rule(rule: BidderRuleConfig, context: MarketContext) -> BidderDecision:
    """Evaluate a single bidder rule deterministically through the strict guard priority chain."""
    bid_mode = rule.effective_bid_mode()
    snapshot = _base_snapshot(rule, context, bid_mode)
    unit_label = _bid_unit_label(rule.marketplace, bid_mode)
    entity_label = _mp_entity_label(rule.marketplace)
    ab_hold_applied = bool(rule.ab_hold_active)

    # 0) auto_paused
    if rule.auto_paused:
        return _make_decision(
            rule,
            context,
            action_type="noop",
            after_bid=_safe_current_bid(context.current_bid),
            resolve_cpo_rub=None,
            reason_code="auto_paused",
            reason_human="Правило находится на авто-паузе; корректировка ставок остановлена.",
            ab_hold_applied=ab_hold_applied,
            snapshot=snapshot,
        )

    # 1) ab_hold
    if ab_hold_applied and rule.strategy in POSITIONAL_STRATEGIES:
        return _make_decision(
            rule,
            context,
            action_type="noop",
            after_bid=_safe_current_bid(context.current_bid),
            resolve_cpo_rub=None,
            reason_code="ab_hold_freeze",
            reason_human=(
                "Активна A/B-гипотеза: позиционная корректировка и сдвиг целевых мест заморожены."
            ),
            ab_hold_applied=True,
            snapshot=snapshot,
        )

    # 2) out_of_stock_guard
    if (
        rule.min_stock_days_guard > 0.0
        and context.turnover_days is not None
        and math.isfinite(context.turnover_days)
        and context.turnover_days < rule.min_stock_days_guard
    ):
        return _standby_or_pause(
            rule,
            context,
            standby_reason_code="out_of_stock_standby",
            pause_reason_code="out_of_stock_pause",
            standby_reason_human=(
                f"Низкий остаток ({context.turnover_days:.1f} дн. < "
                f"{rule.min_stock_days_guard:.1f} дн.): "
                f"перевод в резервное значение ({unit_label})."
            ),
            pause_reason_human=(
                f"Низкий остаток ({context.turnover_days:.1f} дн. < "
                f"{rule.min_stock_days_guard:.1f} дн.): "
                "кампания переведена на паузу."
            ),
            allow_min_bid_fallback=False,
            ym_unconfigured_as_noop=False,
            ab_hold_applied=ab_hold_applied,
            snapshot=snapshot,
        )

    # 3) schedule_7x24 (Europe/Moscow)
    slot = resolve_schedule_slot(rule.schedule, context.now)
    schedule_multiplier = 1.0
    if slot is not None:
        snapshot["schedule_mode"] = slot.mode
        snapshot["schedule_multiplier"] = slot.multiplier
        if slot.mode == "paused":
            return _make_decision(
                rule,
                context,
                action_type="pause",
                after_bid=None,
                resolve_cpo_rub=None,
                reason_code="schedule_paused",
                reason_human="Почасовое расписание (МСК): кампания поставлена на паузу.",
                ab_hold_applied=ab_hold_applied,
                snapshot=snapshot,
            )
        if slot.mode == "standby":
            return _standby_or_pause(
                rule,
                context,
                standby_reason_code="schedule_standby",
                pause_reason_code="schedule_standby_pause",
                standby_reason_human=(
                    f"Почасовое расписание (МСК): режим ожидания ({unit_label})."
                ),
                pause_reason_human=(
                    "Почасовое расписание (МСК): резервная ставка не задана, "
                    "кампания поставлена на паузу."
                ),
                allow_min_bid_fallback=True,
                ym_unconfigured_as_noop=True,
                ab_hold_applied=ab_hold_applied,
                snapshot=snapshot,
            )
        schedule_multiplier = slot.multiplier

    # 4) organic_top_guard
    serp_fresh = _is_serp_fresh(context.serp, context.now)
    snapshot["serp_fresh"] = serp_fresh
    if (
        rule.organic_top_guard_pos > 0
        and serp_fresh
        and context.serp is not None
        and context.serp.organic_position is not None
        and 0 < context.serp.organic_position <= rule.organic_top_guard_pos
    ):
        return _standby_or_pause(
            rule,
            context,
            standby_reason_code="organic_top_guard",
            pause_reason_code="organic_top_guard_pause",
            standby_reason_human=(
                f"Органика в топе (позиция {context.serp.organic_position} <= "
                f"{rule.organic_top_guard_pos}): переход на резервное значение ({unit_label})."
            ),
            pause_reason_human=(
                f"Органика в топе (позиция {context.serp.organic_position} <= "
                f"{rule.organic_top_guard_pos}): резервная ставка не задана, кампания на паузе."
            ),
            allow_min_bid_fallback=True,
            ym_unconfigured_as_noop=True,
            ab_hold_applied=ab_hold_applied,
            snapshot=snapshot,
        )

    # 4b) daily budget overspend protection
    if (
        context.daily_budget_rub is not None
        and math.isfinite(context.daily_budget_rub)
        and context.daily_budget_rub > 0.0
        and math.isfinite(context.daily_spend_rub)
        and context.daily_spend_rub >= context.daily_budget_rub
    ):
        snapshot["budget_exhausted"] = True
        return _standby_or_pause(
            rule,
            context,
            standby_reason_code="daily_budget_exhausted",
            pause_reason_code="daily_budget_exhausted",
            standby_reason_human=(
                f"Дневной бюджет исчерпан ({context.daily_spend_rub:.0f} ₽ / "
                f"{context.daily_budget_rub:.0f} ₽): переход в режим ожидания ({unit_label})."
            ),
            pause_reason_human=(
                f"Дневной бюджет исчерпан ({context.daily_spend_rub:.0f} ₽ / "
                f"{context.daily_budget_rub:.0f} ₽): кампания приостановлена."
            ),
            allow_min_bid_fallback=True,
            ym_unconfigured_as_noop=True,
            ab_hold_applied=ab_hold_applied,
            snapshot=snapshot,
        )

    # 5) strategy_controller
    eff_min = rule.effective_min_bid()
    eff_max = rule.effective_max_bid()
    raw_bid: float | None = None
    resolve_cpo: float | None = None
    reason_code = "strategy_bid_update"
    reason_human = ""

    if rule.strategy == "fixed_cpm":
        raw_bid = rule.target_cpm if rule.target_cpm > 0.0 else eff_min
        if raw_bid <= 0.0 and rule.marketplace != "ym":
            return _make_decision(
                rule,
                context,
                action_type="noop",
                after_bid=_safe_current_bid(context.current_bid),
                resolve_cpo_rub=None,
                reason_code="target_bid_unconfigured",
                reason_human=f"Целевое значение ({unit_label}) не задано.",
                ab_hold_applied=ab_hold_applied,
                snapshot=snapshot,
            )
        reason_code = "fixed_bid_target"
        reason_human = f"Фиксированная стратегия ({unit_label}) для {entity_label}."

    elif rule.strategy in ("target_drr", "target_cpo"):
        raw_bid, resolve_cpo, early_decision = _compute_drr_or_cpo_target(
            rule,
            context,
            bid_mode,
            mode=rule.strategy,
            ab_hold_applied=ab_hold_applied,
            snapshot=snapshot,
        )
        if early_decision is not None:
            return early_decision
        reason_code = f"{rule.strategy}_update"
        strategy_name = "целевого ДРР" if rule.strategy == "target_drr" else "целевого CPO"
        reason_human = f"Расчёт по стратегии {strategy_name} ({unit_label}) для {entity_label}."

    elif rule.strategy in POSITIONAL_STRATEGIES:
        if rule.marketplace == "ym":
            return _make_decision(
                rule,
                context,
                action_type="noop",
                after_bid=_safe_current_bid(context.current_bid),
                resolve_cpo_rub=None,
                reason_code="unsupported_strategy",
                reason_human="Позиционные стратегии не поддерживаются для буста продаж (%).",
                ab_hold_applied=ab_hold_applied,
                snapshot=snapshot,
            )

        if not serp_fresh or context.serp is None:
            if rule.target_drr_pct > 0.0 or rule.target_cpo_rub > 0.0:
                fallback_mode: Literal["target_drr", "target_cpo"] = (
                    "target_drr" if rule.target_drr_pct > 0.0 else "target_cpo"
                )
                raw_bid, resolve_cpo, early_decision = _compute_drr_or_cpo_target(
                    rule,
                    context,
                    bid_mode,
                    mode=fallback_mode,
                    ab_hold_applied=ab_hold_applied,
                    snapshot=snapshot,
                )
                if early_decision is not None:
                    return early_decision
                reason_code = "stale_serp_fallback_drr_cpo"
                reason_human = (
                    "Данные поисковой выдачи устарели (>2 ч): применён резервный расчёт по ДРР/CPO "
                    f"({unit_label})."
                )
            else:
                return _make_decision(
                    rule,
                    context,
                    action_type="noop",
                    after_bid=_safe_current_bid(context.current_bid),
                    resolve_cpo_rub=None,
                    reason_code="stale_serp_hold",
                    reason_human=(
                        "Данные поисковой выдачи отсутствуют или устарели (>2 ч): ставка удержана."
                    ),
                    ab_hold_applied=ab_hold_applied,
                    snapshot=snapshot,
                )
        else:
            actual_pos = (
                context.serp.ad_position
                if context.serp.ad_position is not None
                else context.serp.position
            )
            if actual_pos is None or actual_pos <= 0:
                if rule.target_drr_pct > 0.0 or rule.target_cpo_rub > 0.0:
                    fallback_mode = "target_drr" if rule.target_drr_pct > 0.0 else "target_cpo"
                    raw_bid, resolve_cpo, early_decision = _compute_drr_or_cpo_target(
                        rule,
                        context,
                        bid_mode,
                        mode=fallback_mode,
                        ab_hold_applied=ab_hold_applied,
                        snapshot=snapshot,
                    )
                    if early_decision is not None:
                        return early_decision
                    reason_code = "stale_serp_fallback_drr_cpo"
                    reason_human = (
                        "Позиция в выдаче не определена: применён резервный расчёт "
                        f"по ДРР/CPO ({unit_label})."
                    )
                else:
                    return _make_decision(
                        rule,
                        context,
                        action_type="noop",
                        after_bid=_safe_current_bid(context.current_bid),
                        resolve_cpo_rub=None,
                        reason_code="stale_serp_hold",
                        reason_human="Позиция в поисковой выдаче отсутствует: ставка удержана.",
                        ab_hold_applied=ab_hold_applied,
                        snapshot=snapshot,
                    )
            else:
                if rule.strategy == "target_position":
                    target_pos = max(1, rule.target_position or 1)
                    low_pos, high_pos = target_pos, target_pos
                elif rule.strategy == "position_range":
                    low_pos = max(1, rule.target_pos_min or 1)
                    high_pos = max(low_pos, rule.target_pos_max or low_pos)
                else:
                    comp_pos = context.serp.competitor_ad_position
                    if comp_pos is None or comp_pos <= 0:
                        return _make_decision(
                            rule,
                            context,
                            action_type="noop",
                            after_bid=_safe_current_bid(context.current_bid),
                            resolve_cpo_rub=None,
                            reason_code="competitor_position_missing",
                            reason_human=(
                                "Позиция конкурента в выдаче отсутствует: ставка удержана."
                            ),
                            ab_hold_applied=ab_hold_applied,
                            snapshot=snapshot,
                        )
                    target_pos = max(1, comp_pos - 1)
                    low_pos, high_pos = target_pos, target_pos

                step = (
                    rule.step_bid
                    if rule.step_bid > 0.0
                    else (DEFAULT_CPC_STEP if bid_mode == "cpc" else DEFAULT_CPM_STEP)
                )
                curr = _safe_current_bid(context.current_bid)
                snapshot["actual_position"] = actual_pos
                snapshot["target_pos_low"] = low_pos
                snapshot["target_pos_high"] = high_pos
                if curr is None or curr <= 0.0:
                    raw_bid = eff_min if eff_min > 0.0 else step
                    reason_code = f"{rule.strategy}_init"
                    reason_human = (
                        f"Стартовая ставка ({unit_label}) для достижения "
                        f"позиции {low_pos}-{high_pos}."
                    )
                elif actual_pos > high_pos:
                    raw_bid = curr + step
                    reason_code = f"{rule.strategy}_step_up"
                    reason_human = (
                        f"Текущая позиция {actual_pos} ниже цели ({low_pos}-{high_pos}): "
                        f"повышение ({unit_label})."
                    )
                elif actual_pos < low_pos:
                    raw_bid = max(0.0, curr - step)
                    reason_code = f"{rule.strategy}_step_down"
                    reason_human = (
                        f"Текущая позиция {actual_pos} выше коридора ({low_pos}-{high_pos}): "
                        f"снижение ({unit_label})."
                    )
                else:
                    return _make_decision(
                        rule,
                        context,
                        action_type="noop",
                        after_bid=curr,
                        resolve_cpo_rub=None,
                        reason_code="position_in_target_range",
                        reason_human=(
                            f"Позиция {actual_pos} уже в целевом диапазоне {low_pos}-{high_pos}."
                        ),
                        ab_hold_applied=ab_hold_applied,
                        snapshot=snapshot,
                    )

    if raw_bid is None or not math.isfinite(raw_bid):
        return _make_decision(
            rule,
            context,
            action_type="noop",
            after_bid=_safe_current_bid(context.current_bid),
            resolve_cpo_rub=resolve_cpo,
            reason_code="invalid_bid_computed",
            reason_human="Не удалось вычислить корректное значение ставки.",
            ab_hold_applied=ab_hold_applied,
            snapshot=snapshot,
        )

    # 6) step_clamp_and_delta
    target_bid = raw_bid * schedule_multiplier
    target_bid = clamp_for_marketplace(
        target_bid,
        rule.marketplace,
        min_bid=eff_min,
        max_bid=eff_max,
    )

    curr = _safe_current_bid(context.current_bid)
    if curr is not None and curr > 0.0:
        step_pct = rule.max_step_pct if rule.max_step_pct > 0.0 else DEFAULT_MAX_STEP_PCT
        max_delta = curr * (step_pct / 100.0)
        clamped_by_step = min(curr + max_delta, max(curr - max_delta, target_bid))
        if abs(clamped_by_step - target_bid) >= MIN_BID_DELTA:
            snapshot["step_clamped"] = True
        target_bid = clamp_for_marketplace(
            clamped_by_step,
            rule.marketplace,
            min_bid=eff_min,
            max_bid=eff_max,
        )

    after_bid = round(target_bid, 2)
    if curr is not None and abs(after_bid - curr) < MIN_BID_DELTA:
        return _make_decision(
            rule,
            context,
            action_type="noop",
            after_bid=curr,
            resolve_cpo_rub=resolve_cpo,
            reason_code="below_min_delta",
            reason_human=f"Изменение ({unit_label}) меньше минимального шага {MIN_BID_DELTA}.",
            ab_hold_applied=ab_hold_applied,
            snapshot=snapshot,
        )

    return _make_decision(
        rule,
        context,
        action_type="set_bid",
        after_bid=after_bid,
        resolve_cpo_rub=resolve_cpo,
        reason_code=reason_code,
        reason_human=f"{reason_human} Новое значение: {after_bid:.2f} ({unit_label}).",
        ab_hold_applied=ab_hold_applied,
        snapshot=snapshot,
    )
