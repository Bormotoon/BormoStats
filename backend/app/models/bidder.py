from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

MARKETPLACE_PATTERN = r"^(wb|ozon|ym)$"
ACCOUNT_ID_PATTERN = r"^[A-Za-z0-9._:-]{1,64}$"
PLACEMENT_PATTERN = r"^(combined|search|recommendations)$"
STRATEGY_PATTERN = (
    r"^(fixed_cpm|target_drr|target_cpo|target_position|position_range|beat_competitor)$"
)
BID_MODE_PATTERN = r"^(|cpm|cpc|boost_pct)$"
_SCHEDULE_KEY_RE = re.compile(r"^[0-6]_(?:[01][0-9]|2[0-3])$")

YM_SUPPORTED_STRATEGIES = frozenset({"fixed_cpm", "target_drr", "target_cpo"})


class ScheduleSlotModel(BaseModel):
    mode: Literal["active", "standby", "paused"] = "active"
    multiplier: float = Field(default=1.0, ge=0.0, le=5.0)


class AutoMinusConfigModel(BaseModel):
    enabled: bool = False
    min_views: int = Field(default=500, ge=0)
    min_clicks: int = Field(default=15, ge=0)
    max_spend_no_orders_rub: float = Field(default=300.0, ge=0)
    max_cpo_multiplier: float = Field(default=2.0, ge=0)
    min_ctr_pct: float = Field(default=0.3, ge=0, le=100)
    whitelist_phrases: list[str] = Field(default_factory=list)
    above_target_cooldown_minutes: int = Field(default=60, ge=0)
    max_gap_enable_per_tick: int = Field(default=1, ge=0, le=20)
    auto_shelf_exhausted_pause: bool = False
    pause_on_empty_keywords: bool = False


class AdCampaign(BaseModel):
    campaign_id: str = Field(min_length=1, max_length=128)
    marketplace: str = Field(pattern=MARKETPLACE_PATTERN)
    account_id: str = Field(pattern=ACCOUNT_ID_PATTERN)
    title: str = Field(default="", max_length=500)
    status: str = Field(default="", max_length=64)
    daily_budget: float | None = Field(default=None, ge=0)
    current_cpm: float | None = Field(default=None, ge=0)
    current_cpc: float | None = Field(default=None, ge=0)
    created_at: datetime | None = None
    updated_at: datetime | None = None


class AdRule(BaseModel):
    rule_id: str
    campaign_id: str
    marketplace: str
    account_id: str
    target_cpm: float = 0
    max_cpm: float = 0
    target_position: int = 0
    product_id: str = ""
    placement: str = "combined"
    is_active: bool = True
    dry_run: bool = True
    strategy: str = Field(default="fixed_cpm", pattern=STRATEGY_PATTERN)
    bid_mode: Literal["", "cpm", "cpc", "boost_pct"] = ""
    min_bid: float = Field(default=0.0, ge=0)
    max_bid: float = Field(default=0.0, ge=0)
    standby_bid: float = Field(default=0.0, ge=0)
    step_bid: float = Field(default=0.0, ge=0)
    max_step_pct: float = Field(default=20.0, ge=0, le=500)
    target_drr_pct: float = Field(default=0.0, ge=0, le=500)
    max_drr_pct: float = Field(default=0.0, ge=0, le=500)
    target_cpo_rub: float = Field(default=0.0, ge=0)
    max_cpo_rub: float = Field(default=0.0, ge=0)
    target_pos_min: int = Field(default=0, ge=0, le=1000)
    target_pos_max: int = Field(default=0, ge=0, le=1000)
    competitor_product_id: str = Field(default="", max_length=128)
    organic_top_guard_pos: int = Field(default=0, ge=0, le=1000)
    min_stock_days_guard: float = Field(default=0.0, ge=0)
    use_rnp_plan_pacing: bool = False
    schedule: dict[str, ScheduleSlotModel] = Field(default_factory=dict)
    ab_hold_note_id: str = Field(default="", max_length=128)
    auto_minus_config: AutoMinusConfigModel = Field(default_factory=AutoMinusConfigModel)
    auto_paused: bool = False
    auto_pause_reason: str = ""
    auto_paused_at: datetime | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


class AdRuleCreate(BaseModel):
    campaign_id: str = Field(min_length=1, max_length=128)
    marketplace: str = Field(min_length=2, max_length=10, pattern=MARKETPLACE_PATTERN)
    account_id: str = Field(default="default", pattern=ACCOUNT_ID_PATTERN)
    target_cpm: float = Field(default=0, ge=0)
    max_cpm: float = Field(default=0, ge=0)
    target_position: int = Field(default=0, ge=0, le=100)
    product_id: str = Field(
        default="", max_length=128, description="SKU/article managed by the rule"
    )
    placement: str = Field(default="combined", pattern=PLACEMENT_PATTERN)
    dry_run: bool = Field(
        default=True,
        description="New rules only simulate bid changes until explicitly switched off",
    )
    strategy: str = Field(default="fixed_cpm", pattern=STRATEGY_PATTERN)
    bid_mode: Literal["", "cpm", "cpc", "boost_pct"] = ""
    min_bid: float = Field(default=0.0, ge=0)
    max_bid: float = Field(default=0.0, ge=0)
    standby_bid: float = Field(default=0.0, ge=0)
    step_bid: float = Field(default=0.0, ge=0)
    max_step_pct: float = Field(default=20.0, ge=0, le=500)
    target_drr_pct: float = Field(default=0.0, ge=0, le=500)
    max_drr_pct: float = Field(default=0.0, ge=0, le=500)
    target_cpo_rub: float = Field(default=0.0, ge=0)
    max_cpo_rub: float = Field(default=0.0, ge=0)
    target_pos_min: int = Field(default=0, ge=0, le=1000)
    target_pos_max: int = Field(default=0, ge=0, le=1000)
    competitor_product_id: str = Field(default="", max_length=128)
    organic_top_guard_pos: int = Field(default=0, ge=0, le=1000)
    min_stock_days_guard: float = Field(default=0.0, ge=0)
    use_rnp_plan_pacing: bool = False
    schedule: dict[str, ScheduleSlotModel] = Field(default_factory=dict)
    ab_hold_note_id: str = Field(default="", max_length=128)
    auto_minus_config: AutoMinusConfigModel = Field(default_factory=AutoMinusConfigModel)

    @model_validator(mode="after")
    def _validate_marketplace_fields(self) -> AdRuleCreate:
        validate_rule_for_marketplace(self)
        return self

    @model_validator(mode="before")
    @classmethod
    def _defaults_for_ym_ui(cls, values: object) -> object:
        if isinstance(values, dict) and values.get("marketplace") == "ym":
            strategy = values.get("strategy") or "fixed_cpm"
            if strategy == "fixed_cpm":
                return {"target_cpm": 0.5, **values}
        return values


class AdRuleUpdate(BaseModel):
    target_cpm: float | None = Field(default=None, ge=0)
    max_cpm: float | None = Field(default=None, ge=0)
    target_position: int | None = Field(default=None, ge=0, le=100)
    placement: str | None = Field(default=None, pattern=PLACEMENT_PATTERN)
    is_active: bool | None = None
    dry_run: bool | None = None
    strategy: str | None = Field(default=None, pattern=STRATEGY_PATTERN)
    bid_mode: Literal["", "cpm", "cpc", "boost_pct"] | None = None
    min_bid: float | None = Field(default=None, ge=0)
    max_bid: float | None = Field(default=None, ge=0)
    standby_bid: float | None = Field(default=None, ge=0)
    step_bid: float | None = Field(default=None, ge=0)
    max_step_pct: float | None = Field(default=None, ge=0, le=500)
    target_drr_pct: float | None = Field(default=None, ge=0, le=500)
    max_drr_pct: float | None = Field(default=None, ge=0, le=500)
    target_cpo_rub: float | None = Field(default=None, ge=0)
    max_cpo_rub: float | None = Field(default=None, ge=0)
    target_pos_min: int | None = Field(default=None, ge=0, le=1000)
    target_pos_max: int | None = Field(default=None, ge=0, le=1000)
    competitor_product_id: str | None = Field(default=None, max_length=128)
    organic_top_guard_pos: int | None = Field(default=None, ge=0, le=1000)
    min_stock_days_guard: float | None = Field(default=None, ge=0)
    use_rnp_plan_pacing: bool | None = None
    schedule: dict[str, ScheduleSlotModel] | None = None
    ab_hold_note_id: str | None = Field(default=None, max_length=128)
    auto_minus_config: AutoMinusConfigModel | None = None


class ClusterExcludeRequest(BaseModel):
    marketplace: Literal["wb", "ozon", "ym"]
    account_id: str = Field(default="default", pattern=ACCOUNT_ID_PATTERN)
    campaign_id: str = Field(min_length=1, max_length=128)
    norm_query: str = Field(min_length=1, max_length=256)
    action: Literal["exclude", "whitelist", "restore"]
    rule_id: str | None = Field(default=None, max_length=64)
    immediate: bool = False


class ClusterExcludeResponse(BaseModel):
    status: str
    cluster_id: str
    marketplace: str
    campaign_id: str | None = None
    norm_query: str | None = None
    action: str | None = None
    reason: str | None = None
    rule_id: str | None = None


class AdClusterItem(BaseModel):
    day: str
    marketplace: str
    account_id: str
    campaign_id: str
    product_id: str = ""
    cluster_id: str
    norm_query: str = ""
    impressions: int = 0
    clicks: int = 0
    adds_to_cart: int = 0
    orders: int = 0
    cost_rub: float = 0.0
    revenue_rub: float = 0.0
    ctr_pct: float = 0.0
    cr_pct: float = 0.0
    cpo_rub: float | None = None
    drr_pct: float | None = None
    avg_pos: float | None = None
    current_bid: float | None = None
    status: str = "active"
    maturity_tier: str = "GAP"


class AdClustersResponse(BaseModel):
    applicable: bool = True
    reason: str | None = None
    items: list[AdClusterItem] = Field(default_factory=list)


class BidderDecisionItem(BaseModel):
    decision_id: str
    run_id: str
    organization_id: str
    marketplace: str
    account_id: str
    campaign_id: str
    product_id: str = ""
    cluster_id: str = ""
    rule_id: str
    strategy: str
    action_type: str
    before_bid: float | None = None
    after_bid: float | None = None
    resolve_cpo_rub: float | None = None
    estimated_ctr: float | None = None
    estimated_cr: float | None = None
    window_days_used: int = 0
    maturity_tier: str = "GAP"
    reason_code: str
    reason_human: str
    metrics_snapshot: dict[str, Any] = Field(default_factory=dict)
    dry_run: bool = True
    status: str
    created_at: datetime | None = None


class BidderSimulateResponse(BaseModel):
    rule_id: str
    marketplace: str
    account_id: str
    campaign_id: str
    strategy: str
    bid_mode: str
    action_type: str
    before_bid: float | None = None
    after_bid: float | None = None
    resolve_cpo_rub: float | None = None
    estimated_ctr: float | None = None
    estimated_cr: float | None = None
    window_days_used: int = 0
    maturity_tier: str = "GAP"
    reason_code: str
    reason_human: str
    ab_hold_applied: bool = False
    metrics_snapshot: dict[str, Any] = Field(default_factory=dict)
    dry_run: bool = True


def _validate_schedule_keys(schedule: dict[str, ScheduleSlotModel]) -> None:
    for key in schedule:
        if not _SCHEDULE_KEY_RE.fullmatch(key):
            raise ValueError(f"invalid schedule slot key: {key}")


def validate_rule_for_marketplace(rule: AdRule | AdRuleCreate) -> None:
    marketplace = rule.marketplace.lower()
    value = rule.product_id or ""
    _validate_schedule_keys(rule.schedule)

    if rule.min_bid > 0 and rule.max_bid > 0 and rule.max_bid < rule.min_bid:
        raise ValueError("max_bid must not be below min_bid")
    if (
        rule.target_pos_min > 0
        and rule.target_pos_max > 0
        and rule.target_pos_min > rule.target_pos_max
    ):
        raise ValueError("target_pos_min must not exceed target_pos_max")

    if marketplace == "ym":
        if not value:
            raise ValueError("YM product_id is required")
        if rule.placement != "combined":
            raise ValueError("YM supports only combined placement without target_position")
        if rule.strategy not in YM_SUPPORTED_STRATEGIES:
            raise ValueError("YM supports only fixed_cpm, target_drr, or target_cpo strategies")
        if rule.bid_mode not in ("", "boost_pct"):
            raise ValueError("YM bid_mode must be '' or 'boost_pct'")
        if rule.strategy == "fixed_cpm" and not 0.5 <= rule.target_cpm <= 99.99:
            raise ValueError("YM bids must be between 0.5 and 99.99 percent")
        for field_name in ("max_cpm", "min_bid", "max_bid", "standby_bid"):
            val = float(getattr(rule, field_name))
            if val != 0 and not 0.5 <= val <= 99.99:
                raise ValueError(f"YM {field_name} must be 0 (unbounded) or between 0.5 and 99.99")
        if rule.max_cpm > 0 and rule.target_cpm > 0 and rule.max_cpm < rule.target_cpm:
            raise ValueError("YM max bid must not be below target bid")
        if (
            rule.target_position != 0
            or rule.target_pos_min > 0
            or rule.target_pos_max > 0
            or rule.competitor_product_id != ""
        ):
            raise ValueError("YM does not support positional or competitor-tracking fields")
    elif marketplace == "wb":
        if rule.bid_mode not in ("", "cpm"):
            raise ValueError("WB bid_mode must be '' or 'cpm'")
        if value and not value.isdigit():
            raise ValueError("product_id must be numeric for this marketplace")
        if value and len(value) > 128:
            raise ValueError("product_id too long")
    elif marketplace == "ozon":
        if rule.bid_mode not in ("", "cpc", "cpm"):
            raise ValueError("Ozon bid_mode must be '', 'cpc', or 'cpm'")
        if value and not value.isdigit():
            raise ValueError("product_id must be numeric for this marketplace")
        if value and len(value) > 128:
            raise ValueError("product_id too long")
    else:
        if value and not value.isdigit():
            raise ValueError("product_id must be numeric for this marketplace")
        if value and len(value) > 128:
            raise ValueError("product_id too long")
