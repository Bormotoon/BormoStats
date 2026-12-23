"""Bidder v2 — explainable multi-strategy bid, status, and cluster management."""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal, cast

import structlog
from app.utils import marketplace_credentials as credentials
from app.utils.celery_helpers import shared_task
from app.utils.events import emit_event
from app.utils.locking import LockNotAcquiredError, lock_scope
from app.utils.marketplace_actions import (
    STATUS_APPLIED,
    STATUS_BLOCKED,
    STATUS_FAILED,
    STATUS_SIMULATED,
    STATUS_UNSUPPORTED,
    AccountCircuitBreaker,
    PlannedAction,
    actions_enabled,
    execute_action,
    max_actions_per_run,
)
from app.utils.runtime import get_ch_client, get_redis_client, log_task_run, new_run_context
from clickhouse_connect.driver import Client

from automation.actions.telegram import TelegramAction
from collectors.marketplace_actions import (
    ActionResult,
    OzonAdsActionsClient,
    WbActionsClient,
    YmActionsClient,
)
from common.bidder_clusters import (
    ClusterDecision,
    ClusterStats,
    check_campaign_auto_pause,
    classify_maturity_tier,
    evaluate_cluster_exclusions,
    parse_auto_minus_config,
)
from common.bidder_engine import (
    BidderDecision,
    BidderRuleConfig,
    MarketContext,
    MarketplaceType,
    SerpObservation,
    StrategyType,
    evaluate_rule,
    parse_schedule_json,
)
from common.bidder_forecast import ADAPTIVE_WINDOWS, FunnelObservation, estimate_funnel_forecast
from common.rnp_math import compute_pacing, normalize_plan_month

LOGGER = structlog.get_logger(__name__)
TASK_NAME = "tasks.bidder.bidder_evaluate_rules"
MIN_BID_DELTA = 0.01


class BidderDataUnavailableError(RuntimeError):
    """Raised when ClickHouse lookup required for bidder safety guards fails."""


DECISION_COLUMNS: list[str] = [
    "decision_id",
    "run_id",
    "organization_id",
    "marketplace",
    "account_id",
    "campaign_id",
    "product_id",
    "cluster_id",
    "rule_id",
    "strategy",
    "action_type",
    "before_bid",
    "after_bid",
    "resolve_cpo_rub",
    "estimated_ctr",
    "estimated_cr",
    "window_days_used",
    "maturity_tier",
    "reason_code",
    "reason_human",
    "metrics_snapshot_json",
    "dry_run",
    "status",
    "created_at",
]


@dataclass(frozen=True)
class BidRule:
    rule_id: str
    organization_id: str
    campaign_id: str
    marketplace: str
    account_id: str
    target_cpm: float
    max_cpm: float
    product_id: str
    placement: str
    dry_run: bool
    strategy: str = "fixed_cpm"
    bid_mode: str = ""
    min_bid: float = 0.0
    max_bid: float = 0.0
    standby_bid: float = 0.0
    step_bid: float = 0.0
    max_step_pct: float = 20.0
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
    schedule_json: str = ""
    ab_hold_note_id: str = ""
    auto_minus_config_json: str = ""
    auto_paused: bool = False
    auto_pause_reason: str = ""

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> BidRule:
        return cls(
            rule_id=str(row["rule_id"]),
            organization_id=str(row["organization_id"]),
            campaign_id=str(row["campaign_id"]),
            marketplace=str(row["marketplace"]),
            account_id=str(row["account_id"]),
            target_cpm=float(row.get("target_cpm") or 0.0),
            max_cpm=float(row.get("max_cpm") or 0.0),
            product_id=str(row.get("product_id") or ""),
            placement=str(row.get("placement") or "combined"),
            dry_run=bool(row.get("dry_run", 1)),
            strategy=str(row.get("strategy") or "fixed_cpm"),
            bid_mode=str(row.get("bid_mode") or ""),
            min_bid=float(row.get("min_bid") or 0.0),
            max_bid=float(row.get("max_bid") or 0.0),
            standby_bid=float(row.get("standby_bid") or 0.0),
            step_bid=float(row.get("step_bid") or 0.0),
            max_step_pct=float(
                row["max_step_pct"] if row.get("max_step_pct") is not None else 20.0
            ),
            target_drr_pct=float(row.get("target_drr_pct") or 0.0),
            max_drr_pct=float(row.get("max_drr_pct") or 0.0),
            target_cpo_rub=float(row.get("target_cpo_rub") or 0.0),
            max_cpo_rub=float(row.get("max_cpo_rub") or 0.0),
            target_position=int(row.get("target_position") or 0),
            target_pos_min=int(row.get("target_pos_min") or 0),
            target_pos_max=int(row.get("target_pos_max") or 0),
            competitor_product_id=str(row.get("competitor_product_id") or ""),
            organic_top_guard_pos=int(row.get("organic_top_guard_pos") or 0),
            min_stock_days_guard=float(row.get("min_stock_days_guard") or 0.0),
            use_rnp_plan_pacing=bool(row.get("use_rnp_plan_pacing", 0)),
            schedule_json=str(row.get("schedule_json") or ""),
            ab_hold_note_id=str(row.get("ab_hold_note_id") or ""),
            auto_minus_config_json=str(row.get("auto_minus_config_json") or ""),
            auto_paused=bool(row.get("auto_paused", 0)),
            auto_pause_reason=str(row.get("auto_pause_reason") or ""),
        )


def fetch_active_rules(client: Client) -> list[BidRule]:
    rows = client.query(
        "SELECT r.rule_id AS rule_id, a.organization_id AS organization_id,"
        " r.campaign_id AS campaign_id, r.marketplace AS marketplace,"
        " r.account_id AS account_id, r.target_cpm AS target_cpm, r.max_cpm AS max_cpm,"
        " r.target_position AS target_position, r.product_id AS product_id,"
        " r.placement AS placement, r.dry_run AS dry_run,"
        " r.strategy AS strategy, r.bid_mode AS bid_mode,"
        " r.min_bid AS min_bid, r.max_bid AS max_bid, r.standby_bid AS standby_bid,"
        " r.step_bid AS step_bid, r.max_step_pct AS max_step_pct,"
        " r.target_drr_pct AS target_drr_pct, r.max_drr_pct AS max_drr_pct,"
        " r.target_cpo_rub AS target_cpo_rub, r.max_cpo_rub AS max_cpo_rub,"
        " r.target_pos_min AS target_pos_min, r.target_pos_max AS target_pos_max,"
        " r.competitor_product_id AS competitor_product_id,"
        " r.organic_top_guard_pos AS organic_top_guard_pos,"
        " r.min_stock_days_guard AS min_stock_days_guard,"
        " r.use_rnp_plan_pacing AS use_rnp_plan_pacing,"
        " r.schedule_json AS schedule_json, r.ab_hold_note_id AS ab_hold_note_id,"
        " r.auto_minus_config_json AS auto_minus_config_json,"
        " r.auto_paused AS auto_paused, r.auto_pause_reason AS auto_pause_reason"
        " FROM dim_ad_rule AS r FINAL"
        " INNER JOIN (SELECT marketplace, account_id, organization_id FROM dim_account FINAL) AS a"
        " ON a.marketplace = r.marketplace AND a.account_id = r.account_id"
        " WHERE r.is_active = 1"
        " ORDER BY a.organization_id, r.rule_id"
    )
    return [BidRule.from_row(row) for row in rows.named_results()]


def current_cpm(client: Client, rule: BidRule) -> float | None:
    rows = client.query(
        "SELECT current_cpm FROM dim_ad_campaign FINAL"
        " WHERE campaign_id = {cid:String} AND marketplace = {mp:String}"
        " AND account_id = {aid:String} LIMIT 1",
        parameters={"cid": rule.campaign_id, "mp": rule.marketplace, "aid": rule.account_id},
    )
    for row in rows.named_results():
        value = row.get("current_cpm")
        return None if value is None else float(value)
    return None


def current_campaign_state(
    client: Client, rule: BidRule
) -> tuple[float | None, str, str, float | None]:
    """Resolve ``(current_bid, bid_mode, status, daily_budget)`` from ``dim_ad_campaign``."""
    current_cpm_val: float | None = None
    current_cpc_val: float | None = None
    status = "active"
    daily_budget: float | None = None
    try:
        rows = client.query(
            "SELECT current_cpm, current_cpc, status, daily_budget FROM dim_ad_campaign FINAL"
            " WHERE campaign_id = {cid:String} AND marketplace = {mp:String}"
            " AND account_id = {aid:String} LIMIT 1",
            parameters={"cid": rule.campaign_id, "mp": rule.marketplace, "aid": rule.account_id},
        )
        for row in rows.named_results():
            raw_cpm = row.get("current_cpm")
            raw_cpc = row.get("current_cpc")
            raw_budget = row.get("daily_budget")
            current_cpm_val = None if raw_cpm is None else float(raw_cpm)
            current_cpc_val = None if raw_cpc is None else float(raw_cpc)
            status = str(row.get("status") or "active")
            daily_budget = None if raw_budget is None else float(raw_budget)
            break
    except Exception as exc:
        raise BidderDataUnavailableError(
            f"Failed to load campaign state for {rule.marketplace}/{rule.campaign_id}: {exc}"
        ) from exc

    if rule.marketplace == "ym":
        return current_cpm_val, "boost_pct", status, daily_budget
    if rule.marketplace == "wb":
        return current_cpm_val, "cpm", status, daily_budget

    # Ozon: support both CPC and CPM cleanly with safe None handling
    if rule.bid_mode == "cpc":
        return current_cpc_val, "cpc", status, daily_budget
    if rule.bid_mode == "cpm":
        return current_cpm_val, "cpm", status, daily_budget
    if current_cpc_val is None and current_cpm_val is not None:
        return current_cpm_val, "cpm", status, daily_budget
    return current_cpc_val, "cpc", status, daily_budget


def plan_bid_change(rule: BidRule, current: float | None) -> PlannedAction | None:
    if rule.target_cpm <= 0:
        return None
    new_cpm = rule.target_cpm
    if rule.max_cpm > 0:
        new_cpm = min(new_cpm, rule.max_cpm)
    if current is not None and abs(new_cpm - current) < MIN_BID_DELTA:
        return None
    return PlannedAction(
        organization_id=rule.organization_id,
        source="bidder",
        rule_id=rule.rule_id,
        marketplace=rule.marketplace,
        account_id=rule.account_id,
        target_type="bid_cpm",
        target_id=f"{rule.campaign_id}:{rule.product_id or '*'}:{rule.placement}",
        before_value=current,
        after_value=round(new_cpm, 2),
        dry_run=rule.dry_run,
    )


def bid_executor(
    wb: WbActionsClient,
    ym: YmActionsClient,
    rule: BidRule,
    action: PlannedAction,
    ozon: OzonAdsActionsClient | None = None,
) -> Callable[[], ActionResult] | None:
    if rule.marketplace == "ym":
        if not ym.configured:
            return None
        return lambda: ym.set_bids([(rule.product_id, action.after_value)])
    if rule.marketplace == "ozon":
        if ozon is None or not ozon.configured or not rule.campaign_id or not rule.product_id:
            return None
        bid_mode = "cpm" if action.target_type == "bid_cpm" and rule.bid_mode == "cpm" else "cpc"
        if action.target_type == "bid_cpm" and rule.bid_mode != "cpc":
            bid_mode = "cpm"
        elif action.target_type == "bid_cpc":
            bid_mode = "cpc"
        return lambda: ozon.set_product_bids(
            rule.campaign_id,
            [{"sku": rule.product_id, "bid": action.after_value, "bid_mode": bid_mode}],
            bid_mode=bid_mode,
        )
    if rule.marketplace != "wb" or not wb.can_set_bids:
        return None
    if not (rule.campaign_id.isdigit() and rule.product_id.isdigit()):
        return None
    return lambda: wb.set_bid(
        advert_id=int(rule.campaign_id),
        nm_id=int(rule.product_id),
        bid_kopecks=round(action.after_value * 100),
        placement=rule.placement,
    )


def action_executor(
    wb: WbActionsClient,
    ym: YmActionsClient,
    ozon: OzonAdsActionsClient | None,
    rule: BidRule,
    action: PlannedAction,
    *,
    phrases: Sequence[str] = (),
    campaign_type: str = "auto",
) -> Callable[[], ActionResult] | None:
    """Resolve an executor callable for bid, status, or minus-phrase actions."""
    if action.target_type in ("bid_cpm", "bid_cpc", "bid_boost_pct"):
        return bid_executor(wb, ym, rule, action, ozon=ozon)

    if action.target_type == "campaign_status":
        is_pause = action.after_value == 0.0
        if rule.marketplace == "wb":
            if not wb.can_set_bids or not rule.campaign_id.isdigit():
                return None
            cid = int(rule.campaign_id)
            return (
                (lambda: wb.pause_campaign(cid)) if is_pause else (lambda: wb.start_campaign(cid))
            )
        if rule.marketplace == "ozon":
            if ozon is None or not ozon.configured or not rule.campaign_id:
                return None
            return (
                (lambda: ozon.deactivate_campaign(rule.campaign_id))
                if is_pause
                else (lambda: ozon.activate_campaign(rule.campaign_id))
            )
        return None

    if action.target_type == "minus_phrases":
        cleaned = [p.strip() for p in phrases if p and p.strip()]
        if not cleaned:
            return None
        if rule.marketplace == "wb":
            if not wb.can_set_bids or not rule.campaign_id.isdigit():
                return None
            cid = int(rule.campaign_id)
            return lambda: wb.set_minus_phrases(cid, cleaned, campaign_type=campaign_type)
        if rule.marketplace == "ozon":
            if ozon is None or not ozon.configured or not rule.campaign_id or not rule.product_id:
                return None
            return lambda: ozon.set_search_stop_words(rule.campaign_id, rule.product_id, cleaned)
        return None

    return None


def build_bid_action(
    rule: BidRule,
    decision: BidderDecision,
    bid_mode: str,
) -> PlannedAction | None:
    if decision.action_type in ("set_bid", "standby") and decision.after_bid is not None:
        if bid_mode == "cpc":
            target_type = "bid_cpc"
        elif bid_mode == "boost_pct":
            target_type = "bid_boost_pct"
        else:
            target_type = "bid_cpm"
        return PlannedAction(
            organization_id=rule.organization_id,
            source="bidder",
            rule_id=rule.rule_id,
            marketplace=rule.marketplace,
            account_id=rule.account_id,
            target_type=target_type,
            target_id=f"{rule.campaign_id}:{rule.product_id or '*'}:{rule.placement}",
            before_value=decision.before_bid,
            after_value=round(decision.after_bid, 2),
            dry_run=rule.dry_run,
        )
    if decision.action_type in ("pause", "resume"):
        is_pause = decision.action_type == "pause"
        return PlannedAction(
            organization_id=rule.organization_id,
            source="bidder",
            rule_id=rule.rule_id,
            marketplace=rule.marketplace,
            account_id=rule.account_id,
            target_type="campaign_status",
            target_id=rule.campaign_id,
            before_value=1.0 if is_pause else 0.0,
            after_value=0.0 if is_pause else 1.0,
            dry_run=rule.dry_run,
        )
    return None


def build_minus_phrases_action(
    rule: BidRule,
    phrases: Sequence[str],
) -> tuple[PlannedAction, list[str]] | None:
    sorted_phrases = sorted({p.strip() for p in phrases if p and p.strip()})
    if not sorted_phrases:
        return None
    digest = hashlib.sha1("|".join(sorted_phrases).encode("utf-8")).hexdigest()[:12]
    action = PlannedAction(
        organization_id=rule.organization_id,
        source="bidder",
        rule_id=rule.rule_id,
        marketplace=rule.marketplace,
        account_id=rule.account_id,
        target_type="minus_phrases",
        target_id=f"{rule.campaign_id}:{digest}",
        before_value=None,
        after_value=float(len(sorted_phrases)),
        dry_run=rule.dry_run,
    )
    return action, sorted_phrases


def _load_funnel_observations(
    client: Client, rule: BidRule, today: date
) -> tuple[dict[str, list[FunnelObservation]], float]:
    by_level: dict[str, list[FunnelObservation]] = {
        "campaign": [],
        "product": [],
        "account": [],
    }
    daily_spend = 0.0

    for w in ADAPTIVE_WINDOWS:
        start_day = today - timedelta(days=w - 1)
        obs: FunnelObservation | None = None
        if rule.marketplace == "wb":
            try:
                rows = list(
                    client.query(
                        "SELECT toUInt64(sum(impressions)) AS imp, toUInt64(sum(clicks)) AS clk,"
                        " toUInt64(sum(orders)) AS ord, sum(cost) AS cost, sum(revenue) AS rev"
                        " FROM raw_wb_ads_daily FINAL"
                        " WHERE account_id = {aid:String} AND campaign_id = {cid:String}"
                        " AND day BETWEEN {d1:Date} AND {d2:Date}",
                        parameters={
                            "aid": rule.account_id,
                            "cid": rule.campaign_id,
                            "d1": start_day,
                            "d2": today,
                        },
                    ).named_results()
                )
                if rows and int(rows[0].get("imp") or 0) > 0:
                    r = rows[0]
                    obs = FunnelObservation(
                        window_days=w,
                        impressions=int(r.get("imp") or 0),
                        clicks=int(r.get("clk") or 0),
                        adds_to_cart=0,
                        orders=int(r.get("ord") or 0),
                        cost_rub=float(r.get("cost") or 0.0),
                        revenue_rub=float(r.get("rev") or 0.0),
                    )
            except Exception:
                pass
        elif rule.marketplace == "ozon" and rule.product_id.isdigit():
            try:
                rows = list(
                    client.query(
                        "SELECT toUInt64(sum(impressions)) AS imp, toUInt64(sum(clicks)) AS clk,"
                        " toUInt64(sum(orders)) AS ord, sum(cost) AS cost, sum(revenue) AS rev"
                        " FROM raw_ozon_sku_ad_reports FINAL"
                        " WHERE account_id = {aid:String} AND campaign_id = {cid:String}"
                        " AND sku = {sku:UInt64} AND day BETWEEN {d1:Date} AND {d2:Date}",
                        parameters={
                            "aid": rule.account_id,
                            "cid": rule.campaign_id,
                            "sku": int(rule.product_id),
                            "d1": start_day,
                            "d2": today,
                        },
                    ).named_results()
                )
                if rows and int(rows[0].get("imp") or 0) > 0:
                    r = rows[0]
                    obs = FunnelObservation(
                        window_days=w,
                        impressions=int(r.get("imp") or 0),
                        clicks=int(r.get("clk") or 0),
                        adds_to_cart=0,
                        orders=int(r.get("ord") or 0),
                        cost_rub=float(r.get("cost") or 0.0),
                        revenue_rub=float(r.get("rev") or 0.0),
                    )
            except Exception:
                pass
        elif rule.marketplace == "ym" and rule.product_id:
            try:
                rows = list(
                    client.query(
                        "SELECT toUInt64(sum(shows)) AS imp, toUInt64(sum(clicks)) AS clk,"
                        " toUInt64(sum(cart_additions)) AS carts,"
                        " toUInt64(sum(ordered_count)) AS ord,"
                        " sum(calculated_cost) AS cost, sum(ordered_amount) AS rev"
                        " FROM raw_ym_ads_offers FINAL"
                        " WHERE account_id = {aid:String} AND offer_id = {pid:String}"
                        " AND date_from >= {d1:Date} AND date_to <= {d2:Date}",
                        parameters={
                            "aid": rule.account_id,
                            "pid": rule.product_id,
                            "d1": start_day,
                            "d2": today,
                        },
                    ).named_results()
                )
                if rows and int(rows[0].get("imp") or 0) > 0:
                    r = rows[0]
                    obs = FunnelObservation(
                        window_days=w,
                        impressions=int(r.get("imp") or 0),
                        clicks=int(r.get("clk") or 0),
                        adds_to_cart=int(r.get("carts") or 0),
                        orders=int(r.get("ord") or 0),
                        cost_rub=float(r.get("cost") or 0.0),
                        revenue_rub=float(r.get("rev") or 0.0),
                    )
            except Exception:
                pass

        if obs is None:
            try:
                rows = list(
                    client.query(
                        "SELECT toUInt64(sum(impressions)) AS imp, toUInt64(sum(clicks)) AS clk,"
                        " toUInt64(sum(orders)) AS ord, sum(cost) AS cost, sum(revenue) AS rev"
                        " FROM mrt_ads_daily FINAL"
                        " WHERE marketplace = {mp:String} AND account_id = {aid:String}"
                        " AND campaign_id = {cid:String} AND day BETWEEN {d1:Date} AND {d2:Date}",
                        parameters={
                            "mp": rule.marketplace,
                            "aid": rule.account_id,
                            "cid": rule.campaign_id,
                            "d1": start_day,
                            "d2": today,
                        },
                    ).named_results()
                )
                if rows:
                    r = rows[0]
                    obs = FunnelObservation(
                        window_days=w,
                        impressions=int(r.get("imp") or 0),
                        clicks=int(r.get("clk") or 0),
                        adds_to_cart=0,
                        orders=int(r.get("ord") or 0),
                        cost_rub=float(r.get("cost") or 0.0),
                        revenue_rub=float(r.get("rev") or 0.0),
                    )
            except Exception:
                pass

        if obs is not None:
            by_level["campaign"].append(obs)

    try:
        spend_rows = list(
            client.query(
                "SELECT sum(cost) AS spend FROM mrt_ads_daily FINAL"
                " WHERE marketplace = {mp:String} AND account_id = {aid:String}"
                " AND campaign_id = {cid:String} AND day = {d:Date}",
                parameters={
                    "mp": rule.marketplace,
                    "aid": rule.account_id,
                    "cid": rule.campaign_id,
                    "d": today,
                },
            ).named_results()
        )
        if spend_rows:
            daily_spend = float(spend_rows[0].get("spend") or 0.0)
    except Exception as exc:
        raise BidderDataUnavailableError(
            f"Failed to load daily spend for {rule.marketplace}/{rule.campaign_id}: {exc}"
        ) from exc

    return by_level, daily_spend


def _resolve_mart_product_id(client: Client, rule: BidRule) -> str:
    if rule.marketplace != "ym" or not rule.product_id:
        return rule.product_id
    try:
        rows = list(
            client.query(
                "SELECT toString(product_id) AS product_id FROM dim_product FINAL"
                " WHERE marketplace = 'ym' AND account_id = {aid:String}"
                " AND (offer_id = {pid:String} OR toString(product_id) = {pid:String})"
                " LIMIT 1",
                parameters={"aid": rule.account_id, "pid": rule.product_id},
            ).named_results()
        )
        if rows:
            resolved = rows[0].get("product_id") or rows[0].get("pid")
            if resolved:
                return str(resolved)
    except Exception as exc:
        raise BidderDataUnavailableError(
            f"Failed to resolve mart product_id for ym/{rule.account_id}/{rule.product_id}: {exc}"
        ) from exc
    return rule.product_id


def _load_turnover_days(client: Client, rule: BidRule) -> float | None:
    if not rule.product_id:
        return None
    mart_pid = _resolve_mart_product_id(client, rule)
    try:
        stock_rows = list(
            client.query(
                "SELECT sum(stock_end) AS total_stock, count() AS row_cnt"
                " FROM mrt_stock_daily FINAL"
                " WHERE marketplace = {mp:String} AND account_id = {aid:String}"
                " AND product_id = {pid:String}"
                " AND day = (SELECT max(day) FROM mrt_stock_daily"
                " WHERE marketplace = {mp:String} AND account_id = {aid:String})",
                parameters={
                    "mp": rule.marketplace,
                    "aid": rule.account_id,
                    "pid": mart_pid,
                },
            ).named_results()
        )
        sales_rows = list(
            client.query(
                "SELECT sum(qty) AS sold_30d FROM mrt_sales_daily FINAL"
                " WHERE marketplace = {mp:String} AND account_id = {aid:String}"
                " AND product_id = {pid:String} AND day > toDate(now(), 'Europe/Moscow') - 30",
                parameters={
                    "mp": rule.marketplace,
                    "aid": rule.account_id,
                    "pid": mart_pid,
                },
            ).named_results()
        )
        if not stock_rows or not sales_rows:
            return None
        if "row_cnt" in stock_rows[0] and int(stock_rows[0].get("row_cnt") or 0) == 0:
            return None
        stock = float(stock_rows[0].get("total_stock") or 0.0)
        sold_30d = float(sales_rows[0].get("sold_30d") or 0.0)
        if sold_30d <= 0.0:
            return None
        return round(stock / (sold_30d / 30.0), 2)
    except BidderDataUnavailableError:
        raise
    except Exception as exc:
        raise BidderDataUnavailableError(
            f"Failed to load turnover days for {rule.marketplace}/{rule.product_id}: {exc}"
        ) from exc


def _load_unit_margin_and_check(client: Client, rule: BidRule) -> tuple[float | None, float]:
    if not rule.product_id:
        return None, 0.0
    try:
        rows = list(
            client.query(
                "SELECT seller_price, margin_rub, cost_price FROM mrt_price_current FINAL"
                " WHERE marketplace = {mp:String} AND account_id = {aid:String}"
                " AND (product_id = {pid:String} OR offer_id = {pid:String}) LIMIT 1",
                parameters={
                    "mp": rule.marketplace,
                    "aid": rule.account_id,
                    "pid": rule.product_id,
                },
            ).named_results()
        )
        if not rows:
            return None, 0.0
        r = rows[0]
        seller_price = float(r.get("seller_price") or 0.0)
        margin_rub = r.get("margin_rub")
        cost_price = r.get("cost_price")
        if margin_rub is not None and cost_price is not None:
            return float(margin_rub), seller_price
        return None, seller_price
    except Exception as exc:
        raise BidderDataUnavailableError(
            f"Failed to load unit margin for {rule.marketplace}/{rule.product_id}: {exc}"
        ) from exc


def _load_latest_serp(client: Client, rule: BidRule) -> SerpObservation | None:
    if not rule.product_id or not rule.product_id.isdigit():
        return None
    try:
        rows = list(
            client.query(
                "SELECT position, organic_position, ad_position, search_ts,"
                " competitor_positions_json"
                " FROM raw_serp_positions"
                " WHERE marketplace = {mp:String} AND account_id = {aid:String}"
                " AND product_id = {pid:UInt64}"
                " ORDER BY search_ts DESC LIMIT 1",
                parameters={
                    "mp": rule.marketplace,
                    "aid": rule.account_id,
                    "pid": int(rule.product_id),
                },
            ).named_results()
        )
        if not rows:
            return None
        r = rows[0]
        obs_ts = r.get("search_ts")
        if not isinstance(obs_ts, datetime):
            return None
        comp_pos: int | None = None
        if rule.competitor_product_id and rule.competitor_product_id.isdigit():
            comp_pid = int(rule.competitor_product_id)
            raw_comps = r.get("competitor_positions_json") or "[]"
            try:
                comps = json.loads(raw_comps) if isinstance(raw_comps, str) else raw_comps
                if isinstance(comps, list):
                    for entry in comps:
                        if (
                            isinstance(entry, dict)
                            and int(entry.get("product_id") or 0) == comp_pid
                        ):
                            raw_cp = entry.get("ad_position") or entry.get("position")
                            if raw_cp is not None:
                                comp_pos = int(raw_cp)
                            break
            except json.JSONDecodeError, TypeError, ValueError:
                pass
        return SerpObservation(
            observed_at=obs_ts if obs_ts.tzinfo else obs_ts.replace(tzinfo=UTC),
            position=int(r["position"]) if r.get("position") is not None else None,
            organic_position=(
                int(r["organic_position"]) if r.get("organic_position") is not None else None
            ),
            ad_position=int(r["ad_position"]) if r.get("ad_position") is not None else None,
            competitor_ad_position=comp_pos,
        )
    except Exception:
        return None


def _is_ab_hold_active(client: Client, rule: BidRule, today: date) -> bool:
    try:
        if rule.ab_hold_note_id:
            rows = client.query(
                "SELECT count() FROM dim_product_notes FINAL"
                " WHERE organization_id = {oid:String} AND note_id = {nid:String}"
                " AND is_deleted = 0 AND status = 'active' AND ab_hold_enabled = 1"
                " AND (ab_start_date IS NULL OR ab_start_date <= {today:Date})"
                " AND (ab_end_date IS NULL OR ab_end_date >= {today:Date})",
                parameters={
                    "oid": rule.organization_id,
                    "nid": rule.ab_hold_note_id,
                    "today": today,
                },
            ).result_rows
            return bool(rows and int(rows[0][0] or 0) > 0)
        if rule.product_id:
            rows = client.query(
                "SELECT count() FROM dim_product_notes FINAL"
                " WHERE organization_id = {oid:String}"
                " AND (marketplace = {mp:String} OR marketplace = 'all')"
                " AND (account_id = {aid:String} OR account_id = '')"
                " AND (product_id = {pid:String} OR offer_id = {pid:String})"
                " AND is_deleted = 0 AND status = 'active' AND ab_hold_enabled = 1"
                " AND (ab_start_date IS NULL OR ab_start_date <= {today:Date})"
                " AND (ab_end_date IS NULL OR ab_end_date >= {today:Date})",
                parameters={
                    "oid": rule.organization_id,
                    "mp": rule.marketplace,
                    "aid": rule.account_id,
                    "pid": rule.product_id,
                    "today": today,
                },
            ).result_rows
            return bool(rows and int(rows[0][0] or 0) > 0)
    except Exception as exc:
        raise BidderDataUnavailableError(
            f"Failed to check A/B hold state for {rule.marketplace}/{rule.rule_id}: {exc}"
        ) from exc
    return False


def _load_rnp_pace_gap(client: Client, rule: BidRule, today: date) -> float | None:
    if not rule.use_rnp_plan_pacing or not rule.product_id:
        return None
    plan_month = normalize_plan_month(today)
    mart_pid = _resolve_mart_product_id(client, rule)
    try:
        plan_rows = list(
            client.query(
                "SELECT plan_revenue_rub FROM dim_sales_plan FINAL"
                " WHERE organization_id = {oid:String} AND plan_month = {pm:Date}"
                " AND marketplace = {mp:String} AND account_id = {aid:String}"
                " AND (product_id = {pid:String} OR offer_id = {pid:String}"
                " OR product_id = {mpid:String})"
                " AND is_deleted = 0 LIMIT 1",
                parameters={
                    "oid": rule.organization_id,
                    "pm": plan_month,
                    "mp": rule.marketplace,
                    "aid": rule.account_id,
                    "pid": rule.product_id,
                    "mpid": mart_pid,
                },
            ).named_results()
        )
        if not plan_rows:
            return None
        month_plan = float(plan_rows[0].get("plan_revenue_rub") or 0.0)
        if month_plan <= 0.0:
            return None
        # FIN-13: evaluate pacing against the last closed day (yesterday) inside current month
        as_of = (
            today - timedelta(days=1)
            if today.day > 1 and today.month == plan_month.month
            else today
        )
        fact_rows = list(
            client.query(
                "SELECT sum(revenue) AS rev_mtd FROM mrt_sales_daily FINAL"
                " WHERE marketplace = {mp:String} AND account_id = {aid:String}"
                " AND product_id = {pid:String} AND day BETWEEN {d1:Date} AND {d2:Date}",
                parameters={
                    "mp": rule.marketplace,
                    "aid": rule.account_id,
                    "pid": mart_pid,
                    "d1": plan_month,
                    "d2": as_of,
                },
            ).named_results()
        )
        fact_mtd = float(fact_rows[0].get("rev_mtd") or 0.0) if fact_rows else 0.0
        pacing = compute_pacing(
            month_plan=month_plan,
            fact_mtd=fact_mtd,
            as_of_date=as_of,
            plan_month=plan_month,
        )
        return pacing["pace_gap"]
    except Exception:
        return None


def _load_clusters(client: Client, rule: BidRule) -> list[ClusterStats]:
    if rule.marketplace != "wb":
        return []
    try:
        rows = list(
            client.query(
                "SELECT cluster_id, norm_query, sum(impressions) AS impressions,"
                " sum(clicks) AS clicks, sum(adds_to_cart) AS adds_to_cart,"
                " sum(orders) AS orders, sum(cost_rub) AS cost_rub,"
                " sum(revenue_rub) AS revenue_rub, any(current_bid) AS current_bid,"
                " argMax(status, day) AS status"
                " FROM mrt_ad_cluster_stats FINAL"
                " WHERE marketplace = 'wb' AND account_id = {aid:String}"
                " AND campaign_id = {cid:String}"
                " GROUP BY cluster_id, norm_query",
                parameters={"aid": rule.account_id, "cid": rule.campaign_id},
            ).named_results()
        )
        if not rows:
            rows = list(
                client.query(
                    "SELECT cluster_id, norm_query, sum(impressions) AS impressions,"
                    " sum(clicks) AS clicks, sum(adds_to_cart) AS adds_to_cart,"
                    " sum(orders) AS orders, sum(cost) AS cost_rub,"
                    " sum(revenue) AS revenue_rub, any(current_bid) AS current_bid,"
                    " argMax(status, day) AS status"
                    " FROM raw_wb_ad_clusters_daily FINAL"
                    " WHERE account_id = {aid:String} AND campaign_id = {cid:String}"
                    " GROUP BY cluster_id, norm_query",
                    parameters={"aid": rule.account_id, "cid": rule.campaign_id},
                ).named_results()
            )
        return [
            ClusterStats(
                cluster_id=str(r["cluster_id"]),
                norm_query=str(r.get("norm_query") or r["cluster_id"]),
                impressions=int(r.get("impressions") or 0),
                clicks=int(r.get("clicks") or 0),
                adds_to_cart=int(r.get("adds_to_cart") or 0),
                orders=int(r.get("orders") or 0),
                cost_rub=float(r.get("cost_rub") or 0.0),
                revenue_rub=float(r.get("revenue_rub") or 0.0),
                current_bid=float(r["current_bid"]) if r.get("current_bid") is not None else None,
                status=str(r.get("status") or "active"),
            )
            for r in rows
        ]
    except Exception:
        return []


def _record_decision(
    client: Client,
    *,
    run_id: str,
    rule: BidRule,
    decision: BidderDecision,
    action_status: str,
    now: datetime,
    cluster_id: str = "",
) -> None:
    row = [
        str(uuid.uuid4()),
        run_id,
        rule.organization_id,
        rule.marketplace,
        rule.account_id,
        rule.campaign_id,
        rule.product_id,
        cluster_id,
        rule.rule_id,
        rule.strategy,
        decision.action_type,
        decision.before_bid,
        decision.after_bid,
        decision.resolve_cpo_rub,
        decision.estimated_ctr,
        decision.estimated_cr,
        int(decision.window_days_used),
        decision.maturity_tier,
        decision.reason_code,
        decision.reason_human,
        json.dumps(decision.metrics_snapshot, ensure_ascii=False),
        1 if rule.dry_run else 0,
        action_status,
        now.replace(microsecond=0),
    ]
    client.insert("fct_bidder_decisions", [row], column_names=DECISION_COLUMNS)


def _mark_clusters_excluded(
    client: Client, rule: BidRule, cluster_ids: Sequence[str], now: datetime
) -> None:
    ids = sorted({cid for cid in cluster_ids if cid})
    if not ids:
        return
    try:
        client.command(
            "ALTER TABLE mrt_ad_cluster_stats UPDATE status = 'excluded',"
            " updated_at = {ts:DateTime}"
            " WHERE marketplace = {mp:String} AND account_id = {aid:String}"
            " AND campaign_id = {cid:String} AND cluster_id IN {clids:Array(String)}",
            parameters={
                "ts": now.replace(microsecond=0),
                "mp": rule.marketplace,
                "aid": rule.account_id,
                "cid": rule.campaign_id,
                "clids": ids,
            },
        )
    except Exception:
        LOGGER.warning("bidder_mark_clusters_excluded_failed", rule_id=rule.rule_id)


def _mark_auto_paused(client: Client, rule: BidRule, reason: str, now: datetime) -> None:
    try:
        client.command(
            "ALTER TABLE dim_ad_rule UPDATE auto_paused = 1, auto_pause_reason = {rsn:String},"
            " auto_paused_at = {ts:DateTime}, updated_at = {ts:DateTime}"
            " WHERE rule_id = {rid:String}",
            parameters={"rsn": reason[:500], "ts": now.replace(microsecond=0), "rid": rule.rule_id},
        )
    except Exception:
        LOGGER.warning("bidder_mark_auto_paused_failed", rule_id=rule.rule_id)


def _send_telegram_alert(message: str) -> None:
    bot_token = os.getenv("TG_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TG_CHAT_ID", "").strip()
    if not bot_token or not chat_id:
        return
    tg = TelegramAction(bot_token=bot_token, chat_id=chat_id)
    try:
        tg.execute("bidder_v2", {}, message)
    except Exception:
        LOGGER.warning("bidder_telegram_alert_failed", exc_info=True)
    finally:
        tg.close()


def _evaluate_single_rule(
    client: Client,
    *,
    run_id: str,
    rule: BidRule,
    wb: WbActionsClient,
    ym: YmActionsClient,
    ozon: OzonAdsActionsClient,
    now: datetime,
) -> tuple[BidderDecision, PlannedAction | None, list[ClusterStats]]:
    today = now.date()
    current_bid, resolved_bid_mode, campaign_status, daily_budget = current_campaign_state(
        client, rule
    )
    funnel_by_level, daily_spend = _load_funnel_observations(client, rule, today)
    turnover_days = _load_turnover_days(client, rule)
    unit_margin, fallback_check = _load_unit_margin_and_check(client, rule)
    forecast = estimate_funnel_forecast(funnel_by_level, fallback_avg_check_rub=fallback_check)
    serp = _load_latest_serp(client, rule)
    ab_hold_active = _is_ab_hold_active(client, rule, today)
    rnp_pace_gap = _load_rnp_pace_gap(client, rule, today)
    clusters = _load_clusters(client, rule)

    camp_obs = funnel_by_level.get("campaign") or []
    maturity_tier = (
        classify_maturity_tier(
            camp_obs[-1].impressions,
            camp_obs[-1].clicks,
            camp_obs[-1].adds_to_cart,
            camp_obs[-1].orders,
        )
        if camp_obs
        else "GAP"
    )

    engine_rule = BidderRuleConfig(
        rule_id=rule.rule_id,
        organization_id=rule.organization_id,
        marketplace=cast(MarketplaceType, rule.marketplace),
        account_id=rule.account_id,
        campaign_id=rule.campaign_id,
        product_id=rule.product_id,
        placement=rule.placement,
        bid_mode=cast(Literal["", "cpm", "cpc", "boost_pct"], resolved_bid_mode),
        strategy=cast(StrategyType, rule.strategy),
        target_cpm=rule.target_cpm,
        max_cpm=rule.max_cpm,
        min_bid=rule.min_bid,
        max_bid=rule.max_bid,
        standby_bid=rule.standby_bid,
        step_bid=rule.step_bid,
        max_step_pct=rule.max_step_pct,
        target_drr_pct=rule.target_drr_pct,
        max_drr_pct=rule.max_drr_pct,
        target_cpo_rub=rule.target_cpo_rub,
        max_cpo_rub=rule.max_cpo_rub,
        target_position=rule.target_position,
        target_pos_min=rule.target_pos_min,
        target_pos_max=rule.target_pos_max,
        competitor_product_id=rule.competitor_product_id,
        organic_top_guard_pos=rule.organic_top_guard_pos,
        min_stock_days_guard=rule.min_stock_days_guard,
        use_rnp_plan_pacing=rule.use_rnp_plan_pacing,
        schedule=parse_schedule_json(rule.schedule_json),
        ab_hold_active=ab_hold_active,
        ab_hold_note_id=rule.ab_hold_note_id,
        auto_paused=rule.auto_paused,
        dry_run=rule.dry_run,
    )
    context = MarketContext(
        current_bid=current_bid,
        campaign_status=campaign_status,
        forecast=forecast,
        maturity_tier=maturity_tier,
        turnover_days=turnover_days,
        unit_margin_before_ads_rub=unit_margin,
        rnp_pace_gap=rnp_pace_gap,
        serp=serp,
        now=now,
        daily_spend_rub=daily_spend,
        daily_budget_rub=daily_budget,
    )
    decision = evaluate_rule(engine_rule, context)
    action = build_bid_action(rule, decision, engine_rule.effective_bid_mode())
    return decision, action, clusters


@shared_task(name=TASK_NAME)
@credentials.marketplace_task()
def bidder_evaluate_rules() -> dict[str, object]:
    """Evaluate active bid rules; simulate or apply bid/status/cluster changes with memory."""
    run_id, started_at = new_run_context()
    client = get_ch_client()
    stats: Counter[str] = Counter()
    alerts: list[str] = []
    try:
        with (
            lock_scope(get_redis_client(), source="bidder", account_id="all", ttl_seconds=900),
            WbActionsClient(promotion_token=credentials.value("WB_TOKEN_PROMOTION")) as wb,
            YmActionsClient(
                api_key=credentials.value("YM_API_KEY_PRICING") or credentials.value("YM_API_KEY"),
                business_id=credentials.value("YM_BUSINESS_ID"),
            ) as ym,
            OzonAdsActionsClient(
                client_id=credentials.value("OZON_PERF_CLIENT_ID"),
                client_secret=credentials.value("OZON_PERF_CLIENT_SECRET"),
            ) as ozon,
        ):
            budget = max_actions_per_run()
            breaker = AccountCircuitBreaker(failure_threshold=3)
            # API-01: group minus-phrases per (marketplace, account_id, campaign_id)
            # so multi-SKU rules inside the same campaign merge rather than overwrite.
            campaign_minus_batches: dict[tuple[str, str, str], dict[str, Any]] = {}
            now = datetime.now(UTC).replace(microsecond=0)
            for rule in fetch_active_rules(client):
                if not credentials.permits(rule.marketplace, rule.account_id, rule.organization_id):
                    stats[f"{rule.marketplace}_account_mismatch"] += 1
                    continue
                acct_key = (rule.marketplace, rule.account_id)
                if breaker.is_open(acct_key):
                    stats["deferred_circuit_open"] += 1
                    continue
                stats["checked"] += 1
                try:
                    decision, action, clusters = _evaluate_single_rule(
                        client,
                        run_id=run_id,
                        rule=rule,
                        wb=wb,
                        ym=ym,
                        ozon=ozon,
                        now=now,
                    )

                    if action is None:
                        default_status = (
                            STATUS_SIMULATED
                            if rule.dry_run
                            else (STATUS_BLOCKED if not actions_enabled() else "noop")
                        )
                        _record_decision(
                            client,
                            run_id=run_id,
                            rule=rule,
                            decision=decision,
                            action_status=default_status,
                            now=now,
                        )
                        stats["noop"] += 1
                    elif not action.dry_run and budget <= 0:
                        _record_decision(
                            client,
                            run_id=run_id,
                            rule=rule,
                            decision=decision,
                            action_status="deferred",
                            now=now,
                        )
                        stats["deferred"] += 1
                    else:
                        exec_fn, exec_holder = breaker.wrap(
                            action_executor(wb, ym, ozon, rule, action)
                        )
                        status = execute_action(client, action, exec_fn)
                        stats[status] += 1
                        _record_decision(
                            client,
                            run_id=run_id,
                            rule=rule,
                            decision=decision,
                            action_status=status,
                            now=now,
                        )
                        breaker.record(acct_key, status, exec_holder)
                        if status in (STATUS_APPLIED, STATUS_FAILED):
                            budget -= 1
                            emit_event(
                                rule.organization_id,
                                "marketplace.action",
                                {
                                    "source": "bidder",
                                    "status": status,
                                    "rule_id": rule.rule_id,
                                    "marketplace": rule.marketplace,
                                    "target_id": action.target_id,
                                    "before": action.before_value,
                                    "after": action.after_value,
                                    "reason_code": decision.reason_code,
                                },
                            )
                        if status == STATUS_FAILED:
                            alerts.append(
                                f"Ошибка биддера ({rule.marketplace}/{rule.campaign_id}): "
                                f"{decision.reason_code}"
                            )

                    if decision.reason_code == "daily_budget_exhausted":
                        emit_event(
                            rule.organization_id,
                            "bidder.budget_exhausted",
                            {
                                "rule_id": rule.rule_id,
                                "marketplace": rule.marketplace,
                                "campaign_id": rule.campaign_id,
                            },
                        )
                        alerts.append(
                            f"Исчерпан дневной бюджет ({rule.marketplace}/{rule.campaign_id})"
                        )

                    # Cluster manual queued exclusions + auto-minus & campaign auto-pause
                    auto_minus_cfg = parse_auto_minus_config(rule.auto_minus_config_json)
                    pending_clusters = [c for c in clusters if c.status == "pending_exclude"]
                    if (
                        clusters
                        and not rule.auto_paused
                        and (auto_minus_cfg.enabled or pending_clusters)
                    ):
                        whitelist_lower = {
                            w.strip().lower() for w in auto_minus_cfg.whitelist_phrases if w.strip()
                        }
                        pending_decisions: list[ClusterDecision] = [
                            ClusterDecision(
                                cluster_id=c.cluster_id,
                                norm_query=c.norm_query,
                                action="exclude_phrase",
                                reason_code="manual_exclude_queued",
                                reason_human=(
                                    f"Ручное исключение фразы «{c.norm_query}» из очереди."
                                ),
                                maturity_tier=classify_maturity_tier(
                                    c.impressions, c.clicks, c.adds_to_cart, c.orders
                                ),
                            )
                            for c in pending_clusters
                            if c.norm_query.strip()
                            and c.norm_query.strip().lower() not in whitelist_lower
                        ]
                        auto_decisions: list[ClusterDecision] = []
                        if auto_minus_cfg.enabled:
                            target_cpo = decision.resolve_cpo_rub or rule.target_cpo_rub
                            eligible_for_auto = [
                                c
                                for c in clusters
                                if c.status not in ("excluded", "pending_exclude")
                            ]
                            cluster_decisions = evaluate_cluster_exclusions(
                                eligible_for_auto,
                                target_cpo_rub=target_cpo,
                                config=auto_minus_cfg,
                                ab_hold_active=decision.ab_hold_applied,
                            )
                            auto_decisions = [
                                cd for cd in cluster_decisions if cd.action == "exclude_phrase"
                            ]

                        seen_exclude_ids: set[str] = set()
                        to_exclude: list[ClusterDecision] = []
                        for cd in [*pending_decisions, *auto_decisions]:
                            if cd.cluster_id not in seen_exclude_ids:
                                seen_exclude_ids.add(cd.cluster_id)
                                to_exclude.append(cd)

                        if to_exclude:
                            already_excluded = {
                                c.norm_query.strip()
                                for c in clusters
                                if c.status == "excluded" and c.norm_query.strip()
                            }
                            newly_excluded = {
                                cd.norm_query.strip() for cd in to_exclude if cd.norm_query.strip()
                            }
                            camp_key = (rule.marketplace, rule.account_id, rule.campaign_id)
                            batch = campaign_minus_batches.setdefault(
                                camp_key,
                                {
                                    "rule": rule,
                                    "phrases": set(),
                                    "whitelist": set(),
                                    "entries": [],
                                },
                            )
                            batch["phrases"].update(already_excluded | newly_excluded)
                            batch["whitelist"].update(whitelist_lower)
                            batch["entries"].append((rule, to_exclude, decision))

                        if auto_minus_cfg.enabled:
                            excluded_ids = {cd.cluster_id for cd in to_exclude}
                            active_count = sum(
                                1
                                for c in clusters
                                if c.status not in ("excluded", "pending_exclude")
                                and c.cluster_id not in excluded_ids
                            )
                            pause_decision = check_campaign_auto_pause(
                                active_clusters_count=active_count,
                                total_clusters_count=len(clusters),
                                config=auto_minus_cfg,
                                shelf_budget_exhausted=(
                                    decision.reason_code == "daily_budget_exhausted"
                                ),
                                marketplace=rule.marketplace,
                            )
                        else:
                            pause_decision = None
                        if pause_decision is not None and pause_decision.should_pause:
                            pause_action = PlannedAction(
                                organization_id=rule.organization_id,
                                source="bidder",
                                rule_id=rule.rule_id,
                                marketplace=rule.marketplace,
                                account_id=rule.account_id,
                                target_type="campaign_status",
                                target_id=rule.campaign_id,
                                before_value=1.0,
                                after_value=0.0,
                                dry_run=rule.dry_run,
                            )
                            pause_status = execute_action(
                                client,
                                pause_action,
                                action_executor(wb, ym, ozon, rule, pause_action),
                            )
                            stats[pause_status] += 1
                            if pause_status in (STATUS_APPLIED, STATUS_FAILED):
                                budget -= 1
                            if not rule.dry_run and pause_status in (
                                STATUS_APPLIED,
                                STATUS_UNSUPPORTED,
                            ):
                                _mark_auto_paused(client, rule, pause_decision.reason_human, now)
                                emit_event(
                                    rule.organization_id,
                                    "bidder.auto_paused",
                                    {
                                        "rule_id": rule.rule_id,
                                        "marketplace": rule.marketplace,
                                        "campaign_id": rule.campaign_id,
                                        "reason_code": pause_decision.reason_code,
                                    },
                                )
                                alerts.append(
                                    f"Авто-пауза ({rule.marketplace}/{rule.campaign_id}): "
                                    f"{pause_decision.reason_human}"
                                )
                            _record_decision(
                                client,
                                run_id=run_id,
                                rule=rule,
                                decision=BidderDecision(
                                    action_type="pause",
                                    before_bid=decision.before_bid,
                                    after_bid=None,
                                    resolve_cpo_rub=decision.resolve_cpo_rub,
                                    estimated_ctr=decision.estimated_ctr,
                                    estimated_cr=decision.estimated_cr,
                                    window_days_used=decision.window_days_used,
                                    maturity_tier=decision.maturity_tier,
                                    reason_code=pause_decision.reason_code,
                                    reason_human=pause_decision.reason_human,
                                    ab_hold_applied=decision.ab_hold_applied,
                                    metrics_snapshot={},
                                ),
                                action_status=pause_status,
                                now=now,
                            )
                except BidderDataUnavailableError as db_exc:
                    LOGGER.warning(
                        "bidder_rule_skipped_db_unavailable",
                        rule_id=rule.rule_id,
                        marketplace=rule.marketplace,
                        account_id=rule.account_id,
                        error=str(db_exc),
                    )
                    stats["skipped_db_unavailable"] += 1
                except Exception as rule_exc:
                    LOGGER.exception("bidder_rule_error", rule_id=rule.rule_id)
                    stats["errors"] += 1
                    alerts.append(
                        f"Сбой правила ({rule.marketplace}/{rule.campaign_id}): {rule_exc}"
                    )

            # Flush grouped minus-phrases once per (marketplace, account_id, campaign_id)
            for (mp_k, aid_k, _cid_k), batch in campaign_minus_batches.items():
                rep_rule: BidRule = batch["rule"]
                if breaker.is_open((mp_k, aid_k)):
                    stats["deferred_circuit_open"] += 1
                    continue
                wl: set[str] = batch["whitelist"]
                full_phrases = sorted(p for p in batch["phrases"] if p.lower() not in wl)
                built = build_minus_phrases_action(rep_rule, full_phrases)
                if built is None:
                    continue
                minus_action, phrases = built
                if not minus_action.dry_run and budget <= 0:
                    stats["deferred"] += 1
                    continue
                minus_exec, minus_holder = breaker.wrap(
                    action_executor(wb, ym, ozon, rep_rule, minus_action, phrases=phrases)
                )
                minus_status = execute_action(client, minus_action, minus_exec)
                stats[minus_status] += 1
                breaker.record((mp_k, aid_k), minus_status, minus_holder)
                if minus_status in (STATUS_APPLIED, STATUS_FAILED):
                    budget -= 1
                for entry_rule, entry_excludes, entry_decision in batch["entries"]:
                    if minus_status == STATUS_APPLIED:
                        _mark_clusters_excluded(
                            client,
                            entry_rule,
                            [cd.cluster_id for cd in entry_excludes],
                            now,
                        )
                    for cd in entry_excludes:
                        _record_decision(
                            client,
                            run_id=run_id,
                            rule=entry_rule,
                            decision=BidderDecision(
                                action_type="exclude_phrase",
                                before_bid=None,
                                after_bid=None,
                                resolve_cpo_rub=entry_decision.resolve_cpo_rub,
                                estimated_ctr=entry_decision.estimated_ctr,
                                estimated_cr=entry_decision.estimated_cr,
                                window_days_used=entry_decision.window_days_used,
                                maturity_tier=cd.maturity_tier,
                                reason_code=cd.reason_code,
                                reason_human=cd.reason_human,
                                ab_hold_applied=entry_decision.ab_hold_applied,
                                metrics_snapshot={"norm_query": cd.norm_query},
                            ),
                            action_status=minus_status,
                            now=now,
                            cluster_id=cd.cluster_id,
                        )
    except LockNotAcquiredError:
        LOGGER.warning("bidder_skipped_lock_held")
        return {"run_id": run_id, "status": "skipped"}
    except Exception as exc:
        log_task_run(client, TASK_NAME, run_id, started_at, "failed", 0, str(exc), meta=dict(stats))
        raise

    if alerts:
        _send_telegram_alert("\n".join(alerts[:10]))

    log_task_run(
        client, TASK_NAME, run_id, started_at, "success", 0, "bid rules evaluated", meta=dict(stats)
    )
    LOGGER.info("bidder_evaluate_complete", **stats)
    return {"run_id": run_id, "status": "success", **stats}
