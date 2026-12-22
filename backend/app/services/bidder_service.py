"""Bidder: ad campaigns, v2 bid rules, search clusters, decision memory, and simulation."""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal, cast

from app.db.ch import insert_values_sql, utc_now
from app.models.bidder import (
    AdCampaign,
    AdClusterItem,
    AdClustersResponse,
    AdRule,
    AdRuleCreate,
    AdRuleUpdate,
    AutoMinusConfigModel,
    BidderDecisionItem,
    BidderSimulateResponse,
    ClusterExcludeRequest,
    ClusterExcludeResponse,
    ScheduleSlotModel,
    validate_rule_for_marketplace,
)
from app.models.marketplace_actions import MarketplaceAction
from app.services.marketplace_actions import list_marketplace_actions
from app.services.tenancy import account_scope_sql, ensure_account_access
from clickhouse_connect.driver import Client

from collectors.marketplace_actions import WbActionsClient
from common.bidder_clusters import classify_maturity_tier
from common.bidder_engine import (
    BidderRuleConfig,
    MarketContext,
    MarketplaceType,
    ScheduleSlot,
    SerpObservation,
    StrategyType,
    evaluate_rule,
    parse_schedule_json,
)
from common.bidder_forecast import ADAPTIVE_WINDOWS, FunnelObservation, estimate_funnel_forecast
from common.rnp_math import compute_pacing, normalize_plan_month

if TYPE_CHECKING:
    from app.core.config import Settings

_CAMP_COLUMNS: tuple[tuple[str, str], ...] = (
    ("campaign_id", "String"),
    ("marketplace", "String"),
    ("account_id", "String"),
    ("title", "String"),
    ("status", "String"),
    ("daily_budget", "Nullable(Float64)"),
    ("current_cpm", "Nullable(Float64)"),
    ("current_cpc", "Nullable(Float64)"),
    ("created_at", "DateTime"),
    ("updated_at", "DateTime"),
)
_RULE_COLUMNS: tuple[tuple[str, str], ...] = (
    ("rule_id", "String"),
    ("campaign_id", "String"),
    ("marketplace", "String"),
    ("account_id", "String"),
    ("target_cpm", "Float64"),
    ("max_cpm", "Float64"),
    ("target_position", "UInt8"),
    ("product_id", "String"),
    ("placement", "String"),
    ("is_active", "UInt8"),
    ("dry_run", "UInt8"),
    ("strategy", "String"),
    ("bid_mode", "String"),
    ("min_bid", "Float64"),
    ("max_bid", "Float64"),
    ("standby_bid", "Float64"),
    ("step_bid", "Float64"),
    ("max_step_pct", "Float64"),
    ("target_drr_pct", "Float64"),
    ("max_drr_pct", "Float64"),
    ("target_cpo_rub", "Float64"),
    ("max_cpo_rub", "Float64"),
    ("target_pos_min", "UInt16"),
    ("target_pos_max", "UInt16"),
    ("competitor_product_id", "String"),
    ("organic_top_guard_pos", "UInt16"),
    ("min_stock_days_guard", "Float64"),
    ("use_rnp_plan_pacing", "UInt8"),
    ("schedule_json", "String"),
    ("ab_hold_note_id", "String"),
    ("auto_minus_config_json", "String"),
    ("auto_paused", "UInt8"),
    ("auto_pause_reason", "String"),
    ("auto_paused_at", "Nullable(DateTime)"),
    ("created_at", "DateTime"),
    ("updated_at", "DateTime"),
)
_CLUSTER_COLUMNS: tuple[str, ...] = (
    "day",
    "marketplace",
    "account_id",
    "campaign_id",
    "product_id",
    "cluster_id",
    "norm_query",
    "impressions",
    "clicks",
    "adds_to_cart",
    "orders",
    "cost_rub",
    "revenue_rub",
    "ctr_pct",
    "cr_pct",
    "cpo_rub",
    "drr_pct",
    "avg_pos",
    "current_bid",
    "status",
    "maturity_tier",
    "updated_at",
)
_DECISION_COLUMNS: tuple[str, ...] = (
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
)
_CAMP_COLS = ", ".join(name for name, _ in _CAMP_COLUMNS)
_RULE_COLS = ", ".join(name for name, _ in _RULE_COLUMNS)
_CLUSTER_COLS = ", ".join(_CLUSTER_COLUMNS)
_DECISION_COLS = ", ".join(_DECISION_COLUMNS)
_CAMP_INSERT = insert_values_sql("dim_ad_campaign", _CAMP_COLUMNS)
_RULE_INSERT = insert_values_sql("dim_ad_rule", _RULE_COLUMNS)

_UNSUPPORTED_CLUSTER_REASON = "Поисковые кластеры не применимы для данной площадки"
_UNSUPPORTED_EXCLUDE_REASON = "Исключение поисковых кластеров не поддерживается для данной площадки"


def _next_updated_at(existing_updated_at: datetime | None) -> datetime:
    from common.dates_msk import next_updated_at

    return next_updated_at(existing_updated_at)


def _parse_schedule_models(raw: Any) -> dict[str, ScheduleSlotModel]:
    if isinstance(raw, (dict, str)):
        parsed = parse_schedule_json(raw)
    else:
        return {}
    return {
        key: ScheduleSlotModel(mode=slot.mode, multiplier=slot.multiplier)
        for key, slot in parsed.items()
    }


def _parse_auto_minus_model(raw: Any) -> AutoMinusConfigModel:
    if isinstance(raw, AutoMinusConfigModel):
        return raw
    if isinstance(raw, str):
        stripped = raw.strip()
        if not stripped:
            return AutoMinusConfigModel()
        try:
            data = json.loads(stripped)
        except json.JSONDecodeError:
            return AutoMinusConfigModel()
    elif isinstance(raw, dict):
        data = raw
    else:
        return AutoMinusConfigModel()

    if not isinstance(data, dict):
        return AutoMinusConfigModel()
    try:
        return AutoMinusConfigModel.model_validate(data)
    except Exception:
        return AutoMinusConfigModel()


def _serialize_schedule(schedule: dict[str, ScheduleSlotModel]) -> str:
    if not schedule:
        return ""
    return json.dumps(
        {key: slot.model_dump() for key, slot in sorted(schedule.items())},
        ensure_ascii=False,
    )


def _serialize_auto_minus(cfg: AutoMinusConfigModel) -> str:
    return json.dumps(cfg.model_dump(), ensure_ascii=False)


def _parse_json_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str):
        stripped = raw.strip()
        if not stripped:
            return {}
        try:
            parsed = json.loads(stripped)
            return parsed if isinstance(parsed, dict) else {}
        except json.JSONDecodeError:
            return {}
    return {}


class BidderService:
    def __init__(self, ch: Client, organization_id: str) -> None:
        self._ch = ch
        self._org = organization_id

    def _filters(
        self, marketplace: str | None, account_id: str | None
    ) -> tuple[str, dict[str, object]]:
        where = [account_scope_sql("oid")]
        params: dict[str, object] = {"oid": self._org}
        if marketplace:
            where.append("marketplace = {mp:String}")
            params["mp"] = marketplace
        if account_id:
            where.append("account_id = {aid:String}")
            params["aid"] = account_id
        return " WHERE " + " AND ".join(where), params

    def list_campaigns(
        self, marketplace: str | None = None, account_id: str | None = None
    ) -> list[AdCampaign]:
        clause, params = self._filters(marketplace, account_id)
        rows = self._ch.query(
            f"SELECT {_CAMP_COLS} FROM dim_ad_campaign FINAL{clause} ORDER BY marketplace, title",
            parameters=params,
        )
        return [_row_to_campaign(r) for r in rows.named_results()]

    def list_rules(
        self, marketplace: str | None = None, account_id: str | None = None
    ) -> list[AdRule]:
        clause, params = self._filters(marketplace, account_id)
        rows = self._ch.query(
            f"SELECT {_RULE_COLS} FROM dim_ad_rule FINAL{clause} ORDER BY marketplace, campaign_id",
            parameters=params,
        )
        return [_row_to_rule(r) for r in rows.named_results()]

    def get_rule(self, rule_id: str) -> AdRule | None:
        clause, params = self._filters(None, None)
        rows = self._ch.query(
            f"SELECT {_RULE_COLS} FROM dim_ad_rule FINAL{clause} AND rule_id = {{rid:String}}"
            " LIMIT 1",
            parameters={**params, "rid": rule_id},
        )
        for r in rows.named_results():
            return _row_to_rule(r)
        return None

    def find_rule_for_campaign(
        self, marketplace: str, account_id: str, campaign_id: str
    ) -> AdRule | None:
        for rule in self.list_rules(marketplace, account_id):
            if rule.campaign_id == campaign_id:
                return rule
        return None

    def create_rule(self, data: AdRuleCreate) -> AdRule:
        ensure_account_access(self._ch, self._org, data.marketplace, data.account_id)
        now = utc_now()
        rule = AdRule(
            rule_id=str(uuid.uuid4()),
            campaign_id=data.campaign_id,
            marketplace=data.marketplace,
            account_id=data.account_id,
            target_cpm=data.target_cpm,
            max_cpm=data.max_cpm,
            target_position=data.target_position,
            product_id=data.product_id,
            placement=data.placement,
            is_active=True,
            dry_run=data.dry_run,
            strategy=data.strategy,
            bid_mode=data.bid_mode,
            min_bid=data.min_bid,
            max_bid=data.max_bid,
            standby_bid=data.standby_bid,
            step_bid=data.step_bid,
            max_step_pct=data.max_step_pct,
            target_drr_pct=data.target_drr_pct,
            max_drr_pct=data.max_drr_pct,
            target_cpo_rub=data.target_cpo_rub,
            max_cpo_rub=data.max_cpo_rub,
            target_pos_min=data.target_pos_min,
            target_pos_max=data.target_pos_max,
            competitor_product_id=data.competitor_product_id,
            organic_top_guard_pos=data.organic_top_guard_pos,
            min_stock_days_guard=data.min_stock_days_guard,
            use_rnp_plan_pacing=data.use_rnp_plan_pacing,
            schedule=data.schedule,
            ab_hold_note_id=data.ab_hold_note_id,
            auto_minus_config=data.auto_minus_config,
            auto_paused=False,
            auto_pause_reason="",
            auto_paused_at=None,
            created_at=now,
            updated_at=now,
        )
        self._write_rule(rule)
        return rule

    def update_rule(self, rule_id: str, data: AdRuleUpdate) -> AdRule | None:
        existing = self.get_rule(rule_id)
        if existing is None:
            return None
        changes = data.model_dump(exclude_none=True)
        if data.schedule is not None:
            changes["schedule"] = data.schedule
        if data.auto_minus_config is not None:
            changes["auto_minus_config"] = data.auto_minus_config
        next_ts = _next_updated_at(existing.updated_at)
        rule = existing.model_copy(
            update={
                **changes,
                "created_at": existing.created_at or next_ts,
                "updated_at": next_ts,
            }
        )
        validate_rule_for_marketplace(rule)
        self._write_rule(rule)
        return rule

    def reset_auto_pause(self, rule_id: str) -> AdRule | None:
        existing = self.get_rule(rule_id)
        if existing is None:
            return None
        next_ts = _next_updated_at(existing.updated_at)
        rule = existing.model_copy(
            update={
                "auto_paused": False,
                "auto_pause_reason": "",
                "auto_paused_at": None,
                "created_at": existing.created_at or next_ts,
                "updated_at": next_ts,
            }
        )
        self._write_rule(rule)
        return rule

    def delete_rule(self, rule_id: str) -> bool:
        existing = self.get_rule(rule_id)
        if existing is None:
            return False
        self._ch.command(
            "ALTER TABLE dim_ad_rule DELETE WHERE rule_id = {rid:String}",
            parameters={"rid": rule_id},
        )
        return True

    def sync_campaigns(self, campaigns: list[AdCampaign]) -> int:
        if not campaigns:
            return 0
        for account in {(c.marketplace, c.account_id) for c in campaigns}:
            ensure_account_access(self._ch, self._org, *account)
        now = utc_now()
        rows = [
            [
                c.campaign_id,
                c.marketplace,
                c.account_id,
                c.title,
                c.status,
                c.daily_budget,
                c.current_cpm,
                c.current_cpc,
                c.created_at or now,
                now,
            ]
            for c in campaigns
        ]
        self._ch.insert(
            "dim_ad_campaign",
            rows,
            column_names=[name for name, _ in _CAMP_COLUMNS],
        )
        return len(campaigns)

    def list_actions(self, limit: int = 200) -> list[MarketplaceAction]:
        return list_marketplace_actions(self._ch, self._org, source="bidder", limit=limit)

    def list_clusters(
        self,
        *,
        marketplace: str | None = None,
        account_id: str | None = None,
        campaign_id: str | None = None,
        product_id: str | None = None,
        maturity_tier: str | None = None,
        status: str | None = None,
        limit: int = 200,
    ) -> AdClustersResponse:
        if marketplace == "ym":
            return AdClustersResponse(
                applicable=False,
                reason=_UNSUPPORTED_CLUSTER_REASON,
                items=[],
            )

        where = [account_scope_sql("oid")]
        params: dict[str, Any] = {"oid": self._org, "lim": limit}
        if marketplace:
            where.append("marketplace = {mp:String}")
            params["mp"] = marketplace
        if account_id:
            where.append("account_id = {aid:String}")
            params["aid"] = account_id
        if campaign_id:
            where.append("campaign_id = {cid:String}")
            params["cid"] = campaign_id
        if product_id:
            where.append("product_id = {pid:String}")
            params["pid"] = product_id
        if maturity_tier:
            where.append("maturity_tier = {tier:String}")
            params["tier"] = maturity_tier
        if status:
            where.append("status = {st:String}")
            params["st"] = status

        sql = (
            f"SELECT {_CLUSTER_COLS} FROM mrt_ad_cluster_stats FINAL"
            f" WHERE {' AND '.join(where)}"
            " ORDER BY day DESC, cost_rub DESC, impressions DESC"
            " LIMIT {lim:UInt32}"
        )
        rows = self._ch.query(sql, parameters=params)
        items = [_row_to_cluster(r) for r in rows.named_results()]
        if marketplace == "ozon" and not items:
            return AdClustersResponse(
                applicable=False,
                reason=_UNSUPPORTED_CLUSTER_REASON,
                items=[],
            )
        return AdClustersResponse(applicable=True, reason=None, items=items)

    def exclude_cluster(
        self,
        cluster_id: str,
        body: ClusterExcludeRequest,
        *,
        settings: Settings | None = None,
    ) -> ClusterExcludeResponse:
        ensure_account_access(self._ch, self._org, body.marketplace, body.account_id)

        if body.marketplace == "ym":
            return ClusterExcludeResponse(
                status="unsupported",
                cluster_id=cluster_id,
                marketplace=body.marketplace,
                campaign_id=body.campaign_id,
                norm_query=body.norm_query,
                action=body.action,
                reason=_UNSUPPORTED_EXCLUDE_REASON,
            )

        if body.marketplace == "ozon":
            existing_ozon = list(
                self._ch.query(
                    f"SELECT {_CLUSTER_COLS} FROM mrt_ad_cluster_stats FINAL"
                    " WHERE marketplace = {mp:String} AND account_id = {aid:String}"
                    " AND campaign_id = {cid:String} AND cluster_id = {clid:String} LIMIT 1",
                    parameters={
                        "mp": "ozon",
                        "aid": body.account_id,
                        "cid": body.campaign_id,
                        "clid": cluster_id,
                    },
                ).named_results()
            )
            if not existing_ozon:
                return ClusterExcludeResponse(
                    status="unsupported",
                    cluster_id=cluster_id,
                    marketplace=body.marketplace,
                    campaign_id=body.campaign_id,
                    norm_query=body.norm_query,
                    action=body.action,
                    reason=_UNSUPPORTED_EXCLUDE_REASON,
                )

        rule: AdRule | None = None
        if body.rule_id:
            rule = self.get_rule(body.rule_id)
            if rule is None:
                raise LookupError("rule not found")
        else:
            rule = self.find_rule_for_campaign(body.marketplace, body.account_id, body.campaign_id)

        if body.action == "exclude":
            new_cluster_status = "excluded" if body.immediate else "pending_exclude"
        else:
            new_cluster_status = "active"

        resp_status = "applied" if body.immediate else "queued"
        resp_reason: str | None = None

        if (
            body.immediate
            and body.action in ("exclude", "restore")
            and body.marketplace == "wb"
            and rule is not None
        ):
            existing_excl = list(
                self._ch.query(
                    "SELECT norm_query FROM mrt_ad_cluster_stats FINAL"
                    " WHERE marketplace = 'wb' AND account_id = {aid:String}"
                    " AND campaign_id = {cid:String}"
                    " AND status IN ('excluded', 'pending_exclude')",
                    parameters={"aid": body.account_id, "cid": body.campaign_id},
                ).named_results()
            )
            merged_phrases = {
                str(r.get("norm_query") or "").strip()
                for r in existing_excl
                if str(r.get("norm_query") or "").strip()
            }
            target_phrase = body.norm_query.strip()
            if body.action == "exclude" and target_phrase:
                merged_phrases.add(target_phrase)
            elif body.action == "restore" and target_phrase:
                merged_phrases = {p for p in merged_phrases if p.lower() != target_phrase.lower()}
            wl_lower = {
                w.strip().lower() for w in rule.auto_minus_config.whitelist_phrases if w.strip()
            }
            sorted_phrases = sorted(p for p in merged_phrases if p.lower() not in wl_lower)
            digest = hashlib.sha1("|".join(sorted_phrases).encode("utf-8")).hexdigest()[:12]
            target_id = f"{body.campaign_id}:{digest}"
            after_val = float(len(sorted_phrases))
            now_ts = utc_now()
            day_str = now_ts.strftime("%Y-%m-%d")
            mode_tag = "dry" if rule.dry_run else "live"
            idem_raw = "|".join(
                (
                    "bidder",
                    rule.rule_id,
                    body.marketplace,
                    body.account_id,
                    "minus_phrases",
                    target_id,
                    f"{after_val:.2f}",
                    mode_tag,
                    day_str,
                )
            )
            idem_key = hashlib.sha256(idem_raw.encode("utf-8")).hexdigest()

            if rule.dry_run:
                self._record_cluster_action(
                    rule=rule,
                    target_id=target_id,
                    after_value=after_val,
                    dry_run=True,
                    status="simulated",
                    response_status=0,
                    response_body="",
                    idempotency_key=idem_key,
                    now_ts=now_ts,
                )
                resp_status = "simulated"
            elif settings is not None and not settings.marketplace_actions_enabled:
                self._record_cluster_action(
                    rule=rule,
                    target_id=target_id,
                    after_value=after_val,
                    dry_run=False,
                    status="blocked_kill_switch",
                    response_status=0,
                    response_body="",
                    idempotency_key=idem_key,
                    now_ts=now_ts,
                )
                resp_status = "blocked_kill_switch"
                if body.action == "exclude":
                    new_cluster_status = "pending_exclude"
            else:
                promo_token = ""
                if settings is not None:
                    try:
                        from app.services.marketplace_credentials import connections

                        promo_token = connections(self._ch, settings)["wb"].value(
                            "WB_TOKEN_PROMOTION"
                        )
                    except Exception:
                        promo_token = str(getattr(settings, "wb_promotion_token", "") or "")
                if not promo_token:
                    promo_token = os.getenv("WB_TOKEN_PROMOTION", "")

                if promo_token and body.campaign_id.isdigit():
                    with WbActionsClient(promotion_token=promo_token) as wb_client:
                        res = wb_client.set_minus_phrases(int(body.campaign_id), sorted_phrases)
                    action_st = "applied" if res.ok else "failed"
                    self._record_cluster_action(
                        rule=rule,
                        target_id=target_id,
                        after_value=after_val,
                        dry_run=False,
                        status=action_st,
                        response_status=res.status_code,
                        response_body=res.body,
                        idempotency_key=idem_key,
                        now_ts=now_ts,
                    )
                    if res.ok:
                        resp_status = "applied"
                    else:
                        resp_status = "failed"
                        resp_reason = res.body
                        if body.action == "exclude":
                            new_cluster_status = "pending_exclude"
                else:
                    self._record_cluster_action(
                        rule=rule,
                        target_id=target_id,
                        after_value=after_val,
                        dry_run=False,
                        status="unsupported",
                        response_status=0,
                        response_body="missing WB_TOKEN_PROMOTION or numeric campaign_id",
                        idempotency_key=idem_key,
                        now_ts=now_ts,
                    )
                    resp_status = "queued"
                    resp_reason = "WB promotion credentials not configured; queued for worker"
                    if body.action == "exclude":
                        new_cluster_status = "pending_exclude"

        cluster_rows = list(
            self._ch.query(
                f"SELECT {_CLUSTER_COLS} FROM mrt_ad_cluster_stats FINAL"
                " WHERE marketplace = {mp:String} AND account_id = {aid:String}"
                " AND campaign_id = {cid:String} AND cluster_id = {clid:String}",
                parameters={
                    "mp": body.marketplace,
                    "aid": body.account_id,
                    "cid": body.campaign_id,
                    "clid": cluster_id,
                },
            ).named_results()
        )
        if cluster_rows:
            updated_rows = []
            for cr in cluster_rows:
                next_ts = _next_updated_at(cr.get("updated_at"))
                updated_rows.append(
                    [
                        cr["day"],
                        cr["marketplace"],
                        cr["account_id"],
                        cr["campaign_id"],
                        cr.get("product_id") or "",
                        cr["cluster_id"],
                        cr.get("norm_query") or body.norm_query,
                        int(cr.get("impressions") or 0),
                        int(cr.get("clicks") or 0),
                        int(cr.get("adds_to_cart") or 0),
                        int(cr.get("orders") or 0),
                        float(cr.get("cost_rub") or 0.0),
                        float(cr.get("revenue_rub") or 0.0),
                        float(cr.get("ctr_pct") or 0.0),
                        float(cr.get("cr_pct") or 0.0),
                        cr.get("cpo_rub"),
                        cr.get("drr_pct"),
                        cr.get("avg_pos"),
                        cr.get("current_bid"),
                        new_cluster_status,
                        cr.get("maturity_tier") or "GAP",
                        next_ts,
                    ]
                )
            self._ch.insert(
                "mrt_ad_cluster_stats", updated_rows, column_names=list(_CLUSTER_COLUMNS)
            )
        else:
            self._ch.command(
                "ALTER TABLE mrt_ad_cluster_stats UPDATE status = {st:String},"
                " updated_at = {ts:DateTime}"
                " WHERE marketplace = {mp:String} AND account_id = {aid:String}"
                " AND campaign_id = {cid:String} AND cluster_id = {clid:String}",
                parameters={
                    "st": new_cluster_status,
                    "ts": utc_now(),
                    "mp": body.marketplace,
                    "aid": body.account_id,
                    "cid": body.campaign_id,
                    "clid": cluster_id,
                },
            )

        if rule is not None:
            phrase_clean = body.norm_query.strip()
            phrase_lower = phrase_clean.lower()
            existing_wl = list(rule.auto_minus_config.whitelist_phrases)
            if body.action == "whitelist":
                if phrase_clean and all(p.strip().lower() != phrase_lower for p in existing_wl):
                    existing_wl.append(phrase_clean)
            else:
                existing_wl = [p for p in existing_wl if p.strip().lower() != phrase_lower]

            next_cfg = rule.auto_minus_config.model_copy(update={"whitelist_phrases": existing_wl})
            next_ts = _next_updated_at(rule.updated_at)
            updated_rule = rule.model_copy(
                update={
                    "auto_minus_config": next_cfg,
                    "created_at": rule.created_at or next_ts,
                    "updated_at": next_ts,
                }
            )
            self._write_rule(updated_rule)

        return ClusterExcludeResponse(
            status=resp_status,
            cluster_id=cluster_id,
            marketplace=body.marketplace,
            campaign_id=body.campaign_id,
            norm_query=body.norm_query,
            action=body.action,
            reason=resp_reason,
            rule_id=rule.rule_id if rule is not None else body.rule_id,
        )

    def _record_cluster_action(
        self,
        *,
        rule: AdRule,
        target_id: str,
        after_value: float,
        dry_run: bool,
        status: str,
        response_status: int,
        response_body: str,
        idempotency_key: str,
        now_ts: datetime,
    ) -> None:
        self._ch.command(
            "INSERT INTO sys_marketplace_actions"
            " (action_id, organization_id, source, rule_id, marketplace, account_id, target_type,"
            " target_id, before_value, after_value, dry_run, status, response_status,"
            " response_body, idempotency_key, created_at)"
            " VALUES ({action_id:String}, {organization_id:String}, {source:String},"
            " {rule_id:String}, {marketplace:String}, {account_id:String}, {target_type:String},"
            " {target_id:String}, {before_value:Nullable(Float64)}, {after_value:Float64},"
            " {dry_run:UInt8}, {status:String}, {response_status:UInt16},"
            " {response_body:String}, {idempotency_key:String}, {created_at:DateTime})",
            parameters={
                "action_id": str(uuid.uuid4()),
                "organization_id": self._org,
                "source": "bidder",
                "rule_id": rule.rule_id,
                "marketplace": rule.marketplace,
                "account_id": rule.account_id,
                "target_type": "minus_phrases",
                "target_id": target_id,
                "before_value": None,
                "after_value": after_value,
                "dry_run": 1 if dry_run else 0,
                "status": status,
                "response_status": response_status,
                "response_body": response_body[:2000],
                "idempotency_key": idempotency_key,
                "created_at": now_ts,
            },
        )

    def list_decisions(
        self,
        *,
        marketplace: str | None = None,
        account_id: str | None = None,
        campaign_id: str | None = None,
        rule_id: str | None = None,
        action_type: str | None = None,
        limit: int = 200,
    ) -> list[BidderDecisionItem]:
        where = ["organization_id = {oid:String}"]
        params: dict[str, Any] = {"oid": self._org, "lim": limit}
        if marketplace:
            where.append("marketplace = {mp:String}")
            params["mp"] = marketplace
        if account_id:
            where.append("account_id = {aid:String}")
            params["aid"] = account_id
        if campaign_id:
            where.append("campaign_id = {cid:String}")
            params["cid"] = campaign_id
        if rule_id:
            where.append("rule_id = {rid:String}")
            params["rid"] = rule_id
        if action_type:
            where.append("action_type = {act:String}")
            params["act"] = action_type

        sql = (
            f"SELECT {_DECISION_COLS} FROM fct_bidder_decisions"
            f" WHERE {' AND '.join(where)}"
            " ORDER BY created_at DESC LIMIT {lim:UInt32}"
        )
        rows = self._ch.query(sql, parameters=params)
        return [_row_to_decision(r) for r in rows.named_results()]

    def simulate_rule(self, rule_id: str) -> BidderSimulateResponse | None:
        rule = self.get_rule(rule_id)
        if rule is None:
            return None

        now = utc_now()
        today = now.date()

        current_bid, resolved_bid_mode, campaign_status, daily_budget = self._load_campaign_state(
            rule
        )
        funnel_by_level, daily_spend = self._load_funnel_observations(rule, today)
        turnover_days = self._load_turnover_days(rule)
        unit_margin, fallback_check = self._load_unit_margin_and_check(rule)
        forecast = estimate_funnel_forecast(
            funnel_by_level,
            fallback_avg_check_rub=fallback_check,
        )
        serp = self._load_latest_serp(rule)
        ab_hold_active = self._is_ab_hold_active(rule, today)
        rnp_pace_gap = self._load_rnp_pace_gap(rule, today)
        maturity_tier = self._resolve_maturity_tier(rule, funnel_by_level)

        engine_rule = BidderRuleConfig(
            rule_id=rule.rule_id,
            organization_id=self._org,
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
            schedule={
                k: ScheduleSlot(mode=v.mode, multiplier=v.multiplier)
                for k, v in rule.schedule.items()
            },
            ab_hold_active=ab_hold_active,
            ab_hold_note_id=rule.ab_hold_note_id,
            auto_paused=rule.auto_paused,
            dry_run=True,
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
        return BidderSimulateResponse(
            rule_id=rule.rule_id,
            marketplace=rule.marketplace,
            account_id=rule.account_id,
            campaign_id=rule.campaign_id,
            strategy=rule.strategy,
            bid_mode=engine_rule.effective_bid_mode(),
            action_type=decision.action_type,
            before_bid=decision.before_bid,
            after_bid=decision.after_bid,
            resolve_cpo_rub=decision.resolve_cpo_rub,
            estimated_ctr=decision.estimated_ctr,
            estimated_cr=decision.estimated_cr,
            window_days_used=decision.window_days_used,
            maturity_tier=decision.maturity_tier,
            reason_code=decision.reason_code,
            reason_human=decision.reason_human,
            ab_hold_applied=decision.ab_hold_applied,
            metrics_snapshot=decision.metrics_snapshot,
            dry_run=True,
        )

    def _load_campaign_state(self, rule: AdRule) -> tuple[float | None, str, str, float | None]:
        current_cpm: float | None = None
        current_cpc: float | None = None
        status = "active"
        daily_budget: float | None = None
        try:
            rows = self._ch.query(
                "SELECT current_cpm, current_cpc, status, daily_budget"
                " FROM dim_ad_campaign FINAL"
                " WHERE campaign_id = {cid:String} AND marketplace = {mp:String}"
                " AND account_id = {aid:String} LIMIT 1",
                parameters={
                    "cid": rule.campaign_id,
                    "mp": rule.marketplace,
                    "aid": rule.account_id,
                },
            )
            for r in rows.named_results():
                raw_cpm = r.get("current_cpm")
                raw_cpc = r.get("current_cpc")
                raw_budget = r.get("daily_budget")
                current_cpm = None if raw_cpm is None else float(raw_cpm)
                current_cpc = None if raw_cpc is None else float(raw_cpc)
                status = str(r.get("status") or "active")
                daily_budget = None if raw_budget is None else float(raw_budget)
                break
        except Exception:
            pass

        if rule.marketplace == "ym":
            return current_cpm, "boost_pct", status, daily_budget
        if rule.marketplace == "wb":
            return current_cpm, "cpm", status, daily_budget
        # ozon
        if rule.bid_mode == "cpc":
            return current_cpc, "cpc", status, daily_budget
        if rule.bid_mode == "cpm":
            return current_cpm, "cpm", status, daily_budget
        if current_cpc is None and current_cpm is not None:
            return current_cpm, "cpm", status, daily_budget
        return current_cpc, "cpc", status, daily_budget

    def _load_funnel_observations(
        self, rule: AdRule, today: date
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
                        self._ch.query(
                            "SELECT toUInt64(sum(impressions)) AS imp,"
                            " toUInt64(sum(clicks)) AS clk,"
                            " toUInt64(sum(orders)) AS ord,"
                            " sum(cost) AS cost, sum(revenue) AS rev"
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
                        self._ch.query(
                            "SELECT toUInt64(sum(impressions)) AS imp,"
                            " toUInt64(sum(clicks)) AS clk,"
                            " toUInt64(sum(orders)) AS ord,"
                            " sum(cost) AS cost, sum(revenue) AS rev"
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
                        self._ch.query(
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
                        self._ch.query(
                            "SELECT toUInt64(sum(impressions)) AS imp,"
                            " toUInt64(sum(clicks)) AS clk,"
                            " toUInt64(sum(orders)) AS ord, sum(cost) AS cost,"
                            " sum(revenue) AS rev"
                            " FROM mrt_ads_daily FINAL"
                            " WHERE marketplace = {mp:String} AND account_id = {aid:String}"
                            " AND campaign_id = {cid:String}"
                            " AND day BETWEEN {d1:Date} AND {d2:Date}",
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
                self._ch.query(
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
        except Exception:
            pass

        return by_level, daily_spend

    def _resolve_mart_product_id(self, rule: AdRule) -> str:
        if rule.marketplace != "ym" or not rule.product_id:
            return rule.product_id
        try:
            rows = list(
                self._ch.query(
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
        except Exception:
            pass
        return rule.product_id

    def _load_turnover_days(self, rule: AdRule) -> float | None:
        if not rule.product_id:
            return None
        mart_pid = self._resolve_mart_product_id(rule)
        try:
            stock_rows = list(
                self._ch.query(
                    "SELECT sum(stock_end) AS total_stock FROM mrt_stock_daily FINAL"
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
                self._ch.query(
                    "SELECT sum(qty) AS sold_30d FROM mrt_sales_daily FINAL"
                    " WHERE marketplace = {mp:String} AND account_id = {aid:String}"
                    " AND product_id = {pid:String}"
                    " AND day > today() - 30",
                    parameters={
                        "mp": rule.marketplace,
                        "aid": rule.account_id,
                        "pid": mart_pid,
                    },
                ).named_results()
            )
            if not stock_rows or not sales_rows:
                return None
            stock = float(stock_rows[0].get("total_stock") or 0.0)
            sold_30d = float(sales_rows[0].get("sold_30d") or 0.0)
            if sold_30d <= 0.0:
                return None
            return round(stock / (sold_30d / 30.0), 2)
        except Exception:
            return None

    def _load_unit_margin_and_check(self, rule: AdRule) -> tuple[float | None, float]:
        if not rule.product_id:
            return None, 0.0
        try:
            rows = list(
                self._ch.query(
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
        except Exception:
            return None, 0.0

    def _load_latest_serp(self, rule: AdRule) -> SerpObservation | None:
        if not rule.product_id or not rule.product_id.isdigit():
            return None
        try:
            rows = list(
                self._ch.query(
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

    def _is_ab_hold_active(self, rule: AdRule, today: date) -> bool:
        try:
            if rule.ab_hold_note_id:
                rows = self._ch.query(
                    "SELECT count() FROM dim_product_notes FINAL"
                    " WHERE organization_id = {oid:String} AND note_id = {nid:String}"
                    " AND is_deleted = 0 AND status = 'active' AND ab_hold_enabled = 1"
                    " AND (ab_start_date IS NULL OR ab_start_date <= {today:Date})"
                    " AND (ab_end_date IS NULL OR ab_end_date >= {today:Date})",
                    parameters={"oid": self._org, "nid": rule.ab_hold_note_id, "today": today},
                ).result_rows
                return bool(rows and int(rows[0][0] or 0) > 0)
            if rule.product_id:
                rows = self._ch.query(
                    "SELECT count() FROM dim_product_notes FINAL"
                    " WHERE organization_id = {oid:String}"
                    " AND (marketplace = {mp:String} OR marketplace = 'all')"
                    " AND (account_id = {aid:String} OR account_id = '')"
                    " AND (product_id = {pid:String} OR offer_id = {pid:String})"
                    " AND is_deleted = 0 AND status = 'active' AND ab_hold_enabled = 1"
                    " AND (ab_start_date IS NULL OR ab_start_date <= {today:Date})"
                    " AND (ab_end_date IS NULL OR ab_end_date >= {today:Date})",
                    parameters={
                        "oid": self._org,
                        "mp": rule.marketplace,
                        "aid": rule.account_id,
                        "pid": rule.product_id,
                        "today": today,
                    },
                ).result_rows
                return bool(rows and int(rows[0][0] or 0) > 0)
        except Exception:
            return False
        return False

    def _load_rnp_pace_gap(self, rule: AdRule, today: date) -> float | None:
        if not rule.use_rnp_plan_pacing or not rule.product_id:
            return None
        plan_month = normalize_plan_month(today)
        mart_pid = self._resolve_mart_product_id(rule)
        try:
            plan_rows = list(
                self._ch.query(
                    "SELECT plan_revenue_rub FROM dim_sales_plan FINAL"
                    " WHERE organization_id = {oid:String} AND plan_month = {pm:Date}"
                    " AND marketplace = {mp:String} AND account_id = {aid:String}"
                    " AND (product_id = {pid:String} OR offer_id = {pid:String}"
                    " OR product_id = {mpid:String})"
                    " AND is_deleted = 0 LIMIT 1",
                    parameters={
                        "oid": self._org,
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
                self._ch.query(
                    "SELECT sum(revenue) AS rev_mtd FROM mrt_sales_daily FINAL"
                    " WHERE marketplace = {mp:String} AND account_id = {aid:String}"
                    " AND product_id = {pid:String}"
                    " AND day BETWEEN {d1:Date} AND {d2:Date}",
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

    def _resolve_maturity_tier(
        self, rule: AdRule, funnel_by_level: dict[str, list[FunnelObservation]]
    ) -> str:
        camp_obs = funnel_by_level.get("campaign") or []
        if camp_obs:
            last = camp_obs[-1]
            return classify_maturity_tier(
                last.impressions, last.clicks, last.adds_to_cart, last.orders
            )
        return "GAP"

    def _write_rule(self, rule: AdRule) -> None:
        self._ch.command(
            _RULE_INSERT,
            parameters={
                "rule_id": rule.rule_id,
                "campaign_id": rule.campaign_id,
                "marketplace": rule.marketplace,
                "account_id": rule.account_id,
                "target_cpm": rule.target_cpm,
                "max_cpm": rule.max_cpm,
                "target_position": rule.target_position,
                "product_id": rule.product_id,
                "placement": rule.placement,
                "is_active": 1 if rule.is_active else 0,
                "dry_run": 1 if rule.dry_run else 0,
                "strategy": rule.strategy,
                "bid_mode": rule.bid_mode,
                "min_bid": rule.min_bid,
                "max_bid": rule.max_bid,
                "standby_bid": rule.standby_bid,
                "step_bid": rule.step_bid,
                "max_step_pct": rule.max_step_pct,
                "target_drr_pct": rule.target_drr_pct,
                "max_drr_pct": rule.max_drr_pct,
                "target_cpo_rub": rule.target_cpo_rub,
                "max_cpo_rub": rule.max_cpo_rub,
                "target_pos_min": rule.target_pos_min,
                "target_pos_max": rule.target_pos_max,
                "competitor_product_id": rule.competitor_product_id,
                "organic_top_guard_pos": rule.organic_top_guard_pos,
                "min_stock_days_guard": rule.min_stock_days_guard,
                "use_rnp_plan_pacing": 1 if rule.use_rnp_plan_pacing else 0,
                "schedule_json": _serialize_schedule(rule.schedule),
                "ab_hold_note_id": rule.ab_hold_note_id,
                "auto_minus_config_json": _serialize_auto_minus(rule.auto_minus_config),
                "auto_paused": 1 if rule.auto_paused else 0,
                "auto_pause_reason": rule.auto_pause_reason,
                "auto_paused_at": rule.auto_paused_at,
                "created_at": rule.created_at,
                "updated_at": rule.updated_at,
            },
        )


def _row_to_campaign(r: dict[str, Any]) -> AdCampaign:
    return AdCampaign(
        campaign_id=r["campaign_id"],
        marketplace=r["marketplace"],
        account_id=r["account_id"],
        title=r["title"],
        status=r["status"],
        daily_budget=r.get("daily_budget"),
        current_cpm=r.get("current_cpm"),
        current_cpc=r.get("current_cpc"),
        created_at=r.get("created_at"),
        updated_at=r.get("updated_at"),
    )


def _row_to_rule(r: dict[str, Any]) -> AdRule:
    raw_bid_mode = str(r.get("bid_mode") or "")
    bid_mode: Literal["", "cpm", "cpc", "boost_pct"] = (
        cast(Literal["", "cpm", "cpc", "boost_pct"], raw_bid_mode)
        if raw_bid_mode in ("", "cpm", "cpc", "boost_pct")
        else ""
    )
    raw_max_step = r.get("max_step_pct")
    return AdRule(
        rule_id=r["rule_id"],
        campaign_id=r["campaign_id"],
        marketplace=r["marketplace"],
        account_id=r["account_id"],
        target_cpm=float(r.get("target_cpm") or 0.0),
        max_cpm=float(r.get("max_cpm") or 0.0),
        target_position=int(r.get("target_position") or 0),
        product_id=r.get("product_id") or "",
        placement=r.get("placement") or "combined",
        is_active=bool(r.get("is_active", 1)),
        dry_run=bool(r.get("dry_run", 1)),
        strategy=str(r.get("strategy") or "fixed_cpm"),
        bid_mode=bid_mode,
        min_bid=float(r.get("min_bid") or 0.0),
        max_bid=float(r.get("max_bid") or 0.0),
        standby_bid=float(r.get("standby_bid") or 0.0),
        step_bid=float(r.get("step_bid") or 0.0),
        max_step_pct=float(raw_max_step) if raw_max_step is not None else 20.0,
        target_drr_pct=float(r.get("target_drr_pct") or 0.0),
        max_drr_pct=float(r.get("max_drr_pct") or 0.0),
        target_cpo_rub=float(r.get("target_cpo_rub") or 0.0),
        max_cpo_rub=float(r.get("max_cpo_rub") or 0.0),
        target_pos_min=int(r.get("target_pos_min") or 0),
        target_pos_max=int(r.get("target_pos_max") or 0),
        competitor_product_id=str(r.get("competitor_product_id") or ""),
        organic_top_guard_pos=int(r.get("organic_top_guard_pos") or 0),
        min_stock_days_guard=float(r.get("min_stock_days_guard") or 0.0),
        use_rnp_plan_pacing=bool(r.get("use_rnp_plan_pacing", 0)),
        schedule=_parse_schedule_models(r.get("schedule_json")),
        ab_hold_note_id=str(r.get("ab_hold_note_id") or ""),
        auto_minus_config=_parse_auto_minus_model(r.get("auto_minus_config_json")),
        auto_paused=bool(r.get("auto_paused", 0)),
        auto_pause_reason=str(r.get("auto_pause_reason") or ""),
        auto_paused_at=r.get("auto_paused_at"),
        created_at=r.get("created_at"),
        updated_at=r.get("updated_at"),
    )


def _opt_float(val: Any) -> float | None:
    return float(val) if val is not None else None


def _row_to_cluster(r: dict[str, Any]) -> AdClusterItem:
    return AdClusterItem(
        day=str(r["day"])[:10],
        marketplace=str(r["marketplace"]),
        account_id=str(r["account_id"]),
        campaign_id=str(r["campaign_id"]),
        product_id=str(r.get("product_id") or ""),
        cluster_id=str(r["cluster_id"]),
        norm_query=str(r.get("norm_query") or ""),
        impressions=int(r.get("impressions") or 0),
        clicks=int(r.get("clicks") or 0),
        adds_to_cart=int(r.get("adds_to_cart") or 0),
        orders=int(r.get("orders") or 0),
        cost_rub=float(r.get("cost_rub") or 0.0),
        revenue_rub=float(r.get("revenue_rub") or 0.0),
        ctr_pct=float(r.get("ctr_pct") or 0.0),
        cr_pct=float(r.get("cr_pct") or 0.0),
        cpo_rub=_opt_float(r.get("cpo_rub")),
        drr_pct=_opt_float(r.get("drr_pct")),
        avg_pos=_opt_float(r.get("avg_pos")),
        current_bid=_opt_float(r.get("current_bid")),
        status=str(r.get("status") or "active"),
        maturity_tier=str(r.get("maturity_tier") or "GAP"),
    )


def _row_to_decision(r: dict[str, Any]) -> BidderDecisionItem:
    return BidderDecisionItem(
        decision_id=str(r["decision_id"]),
        run_id=str(r["run_id"]),
        organization_id=str(r["organization_id"]),
        marketplace=str(r["marketplace"]),
        account_id=str(r["account_id"]),
        campaign_id=str(r["campaign_id"]),
        product_id=str(r.get("product_id") or ""),
        cluster_id=str(r.get("cluster_id") or ""),
        rule_id=str(r["rule_id"]),
        strategy=str(r["strategy"]),
        action_type=str(r["action_type"]),
        before_bid=_opt_float(r.get("before_bid")),
        after_bid=_opt_float(r.get("after_bid")),
        resolve_cpo_rub=_opt_float(r.get("resolve_cpo_rub")),
        estimated_ctr=_opt_float(r.get("estimated_ctr")),
        estimated_cr=_opt_float(r.get("estimated_cr")),
        window_days_used=int(r.get("window_days_used") or 0),
        maturity_tier=str(r.get("maturity_tier") or "GAP"),
        reason_code=str(r["reason_code"]),
        reason_human=str(r["reason_human"]),
        metrics_snapshot=_parse_json_dict(r.get("metrics_snapshot_json")),
        dry_run=bool(r.get("dry_run", 1)),
        status=str(r["status"]),
        created_at=r.get("created_at"),
    )
