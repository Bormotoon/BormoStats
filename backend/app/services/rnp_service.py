"""Operational RNP service: sales plans, pacing, monitoring, daily pulse, and XLSX export."""

from __future__ import annotations

import calendar
import io
import uuid
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from zoneinfo import ZoneInfo

import clickhouse_connect
import structlog
from app.db.ch import PARTITION_LOCAL_FINAL, utc_now
from app.models.rnp import (
    AutofillPlanRequest,
    CopyPreviousPlanRequest,
    GroupByMode,
    MarketplaceOrAll,
    SalesPlanItem,
    SalesPlanUpsert,
)
from app.services.tax_settings_service import TaxSettingsService
from app.services.tenancy import ensure_account_access, filter_active_accounts

from common.pnl_tax import calculate_tax
from common.rnp_math import (
    compute_pacing,
    decompose_sales_plan,
    drr_by_buyouts_pct,
    drr_by_orders_pct,
    normalize_plan_month,
)
from common.xlsx_writer import build_xlsx_stdlib as _build_xlsx_stdlib

LOGGER = structlog.get_logger(__name__)

_MSK = ZoneInfo("Europe/Moscow")
_VALID_MPS = frozenset({"wb", "ozon", "ym"})

_PLAN_COLS = [
    "plan_id",
    "organization_id",
    "marketplace",
    "account_id",
    "plan_month",
    "product_id",
    "offer_id",
    "group_sku",
    "plan_margin_rub",
    "plan_avg_check_rub",
    "plan_buyout_pct",
    "plan_margin_pct",
    "plan_drr_pct",
    "plan_orders_qty",
    "plan_orders_rub",
    "plan_revenue_rub",
    "plan_ad_spend_rub",
    "competitor_ref_url",
    "competitor_monthly_qty",
    "competitor_avg_check_rub",
    "is_deleted",
    "updated_at",
]


def _f(value: Any) -> float:
    if value is None or isinstance(value, bool):
        return 0.0
    return float(value)


def _i(value: Any) -> int:
    if value is None or isinstance(value, bool):
        return 0
    return round(float(value))


def _r2(value: float) -> float:
    return float(Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _to_date(value: Any) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


def _to_iso(value: Any) -> str:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return str(value)[:10]


def _norm_mp(marketplace: str | None) -> str:
    raw = (marketplace or "").strip().lower()
    if raw in ("", "all"):
        return ""
    return raw


def _xlsx_val(value: Any, *, inapplicable: bool = False) -> Any:
    if value is None:
        return "Не применимо" if inapplicable else "—"
    return value


class RnpService:
    """Service layer for RNP planning, pacing, daily operational matrix, and XLSX export."""

    def __init__(self, ch: clickhouse_connect.driver.Client, organization_id: str) -> None:
        self._ch = ch
        self._org = organization_id
        self._tax_settings = TaxSettingsService(ch, organization_id)
        self._cols_cache: dict[str, set[str]] = {}

    # -- ClickHouse query helpers ---------------------------------------------------------

    def _query_named(
        self,
        sql: str,
        parameters: dict[str, Any] | None = None,
        *,
        settings: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        res = self._ch.query(sql, parameters=parameters or {}, settings=settings)
        col_names = getattr(res, "column_names", None)
        if col_names:
            return [dict(zip(col_names, row, strict=True)) for row in res.result_rows]
        named_fn = getattr(res, "named_results", None)
        if callable(named_fn):
            return list(named_fn())
        return []

    def _safe_query_named(
        self,
        sql: str,
        parameters: dict[str, Any] | None = None,
        *,
        settings: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        from app.db.ch import is_ch_schema_missing_error

        try:
            return self._query_named(sql, parameters, settings=settings)
        except Exception as exc:
            if not is_ch_schema_missing_error(exc):
                LOGGER.warning("rnp_query_failed", sql=sql[:80], error=str(exc))
                raise
            LOGGER.debug("rnp_optional_query_skipped", error=str(exc))
            return []

    def _table_columns(self, table: str) -> set[str]:
        if table in self._cols_cache:
            return self._cols_cache[table]
        rows = self._safe_query_named(
            "SELECT name FROM system.columns"
            " WHERE database = currentDatabase() AND table = {tbl:String}",
            {"tbl": table},
        )
        cols = {str(r["name"]) for r in rows if r.get("name")}
        self._cols_cache[table] = cols
        return cols

    def _resolve_accounts(
        self,
        marketplace: str | None = None,
        account_id: str | None = None,
    ) -> list[tuple[str, str]]:
        mp_filter = _norm_mp(marketplace)
        aid_filter = (account_id or "").strip()
        rows = self._ch.query(
            "SELECT marketplace, account_id FROM dim_account FINAL"
            " WHERE organization_id = {oid:String}"
            " AND ({mp:String} = '' OR marketplace = {mp:String})"
            " AND ({aid:String} = '' OR account_id = {aid:String})"
            " ORDER BY marketplace, account_id",
            parameters={"oid": self._org, "mp": mp_filter, "aid": aid_filter},
        ).result_rows
        raw_accounts = [(str(r[0]), str(r[1])) for r in rows]
        active = filter_active_accounts(self._ch, raw_accounts, self._org)
        return active if active else raw_accounts

    def _ensure_write_access(self, marketplace: str, account_id: str) -> None:
        if account_id and marketplace in _VALID_MPS:
            ensure_account_access(self._ch, self._org, marketplace, account_id)

    # -- Sales Plans CRUD -----------------------------------------------------------------

    def _row_to_plan_item(self, r: dict[str, Any]) -> SalesPlanItem:
        mp_raw = str(r.get("marketplace") or "all")
        mp_val: MarketplaceOrAll = (
            mp_raw if mp_raw in ("wb", "ozon", "ym", "all") else "all"  # type: ignore[assignment]
        )
        updated_raw = r.get("updated_at")
        updated_dt: datetime | None = updated_raw if isinstance(updated_raw, datetime) else None
        return SalesPlanItem(
            plan_id=str(r.get("plan_id") or ""),
            organization_id=str(r.get("organization_id") or self._org),
            marketplace=mp_val,
            account_id=str(r.get("account_id") or ""),
            plan_month=_to_date(r["plan_month"]).replace(day=1),
            product_id=str(r.get("product_id") or ""),
            offer_id=str(r.get("offer_id") or ""),
            group_sku=str(r.get("group_sku") or ""),
            plan_margin_rub=_f(r.get("plan_margin_rub")),
            plan_avg_check_rub=_f(r.get("plan_avg_check_rub")),
            plan_buyout_pct=_f(r.get("plan_buyout_pct")),
            plan_margin_pct=_f(r.get("plan_margin_pct")),
            plan_drr_pct=_f(r.get("plan_drr_pct")),
            plan_orders_qty=_i(r.get("plan_orders_qty")),
            plan_orders_rub=_f(r.get("plan_orders_rub")),
            plan_revenue_rub=_f(r.get("plan_revenue_rub")),
            plan_ad_spend_rub=_f(r.get("plan_ad_spend_rub")),
            competitor_ref_url=str(r.get("competitor_ref_url") or ""),
            competitor_monthly_qty=_i(r.get("competitor_monthly_qty")),
            competitor_avg_check_rub=_f(r.get("competitor_avg_check_rub")),
            updated_at=updated_dt,
        )

    def list_plans(
        self,
        *,
        plan_month: date | None = None,
        marketplace: str | None = None,
        account_id: str | None = None,
    ) -> list[SalesPlanItem]:
        mp_filter = _norm_mp(marketplace)
        aid_filter = (account_id or "").strip()
        conds = ["organization_id = {oid:String}", "is_deleted = 0"]
        params: dict[str, Any] = {"oid": self._org}
        if plan_month is not None:
            conds.append("plan_month = {pm:Date}")
            params["pm"] = normalize_plan_month(plan_month)
        if mp_filter:
            conds.append("marketplace = {mp:String}")
            params["mp"] = mp_filter
        if aid_filter:
            conds.append("account_id = {aid:String}")
            params["aid"] = aid_filter

        sql = (
            f"SELECT {', '.join(_PLAN_COLS)} FROM dim_sales_plan FINAL "
            f"WHERE {' AND '.join(conds)} "
            "ORDER BY plan_month DESC, marketplace ASC, account_id ASC, product_id ASC"
        )
        rows = self._query_named(sql, params, settings=PARTITION_LOCAL_FINAL)
        return [self._row_to_plan_item(r) for r in rows]

    def _existing_plan_ids(
        self,
        months: list[date],
    ) -> dict[tuple[date, str, str, str], str]:
        if not months:
            return {}
        rows = self._safe_query_named(
            "SELECT plan_month, marketplace, account_id, product_id, plan_id"
            " FROM dim_sales_plan FINAL"
            " WHERE organization_id = {oid:String} AND plan_month IN {months:Array(Date)}",
            {"oid": self._org, "months": months},
            settings=PARTITION_LOCAL_FINAL,
        )
        out: dict[tuple[date, str, str, str], str] = {}
        for r in rows:
            key = (
                _to_date(r["plan_month"]).replace(day=1),
                str(r.get("marketplace") or "all"),
                str(r.get("account_id") or ""),
                str(r.get("product_id") or ""),
            )
            out[key] = str(r.get("plan_id") or "")
        return out

    def upsert_plans(self, items: list[SalesPlanUpsert]) -> list[SalesPlanItem]:
        if not items:
            return []
        checked_accounts: set[tuple[str, str]] = set()
        for item in items:
            pair = (item.marketplace, item.account_id)
            if item.account_id and item.marketplace in _VALID_MPS and pair not in checked_accounts:
                self._ensure_write_access(item.marketplace, item.account_id)
                checked_accounts.add(pair)

        months = sorted({normalize_plan_month(item.plan_month) for item in items})
        existing_ids = self._existing_plan_ids(months)
        now = utc_now()

        insert_rows: list[list[Any]] = []
        saved_items: list[SalesPlanItem] = []

        for item in items:
            pm = normalize_plan_month(item.plan_month)
            key = (pm, item.marketplace, item.account_id, item.product_id)
            plan_id = item.plan_id or existing_ids.get(key) or str(uuid.uuid4())
            decomp = decompose_sales_plan(
                plan_margin_rub=item.plan_margin_rub,
                plan_avg_check_rub=item.plan_avg_check_rub,
                plan_buyout_pct=item.plan_buyout_pct,
                plan_margin_pct=item.plan_margin_pct,
                plan_drr_pct=item.plan_drr_pct,
                plan_orders_qty=item.plan_orders_qty,
            )
            insert_rows.append(
                [
                    plan_id,
                    self._org,
                    item.marketplace,
                    item.account_id,
                    pm,
                    item.product_id,
                    item.offer_id,
                    item.group_sku,
                    float(item.plan_margin_rub),
                    float(item.plan_avg_check_rub),
                    float(item.plan_buyout_pct),
                    float(item.plan_margin_pct),
                    float(item.plan_drr_pct),
                    int(decomp["plan_orders_qty"]),
                    float(decomp["plan_orders_rub"]),
                    float(decomp["plan_revenue_rub"]),
                    float(decomp["plan_ad_spend_rub"]),
                    item.competitor_ref_url,
                    int(item.competitor_monthly_qty),
                    float(item.competitor_avg_check_rub),
                    0,
                    now,
                ]
            )
            saved_items.append(
                SalesPlanItem(
                    plan_id=plan_id,
                    organization_id=self._org,
                    marketplace=item.marketplace,
                    account_id=item.account_id,
                    plan_month=pm,
                    product_id=item.product_id,
                    offer_id=item.offer_id,
                    group_sku=item.group_sku,
                    plan_margin_rub=float(item.plan_margin_rub),
                    plan_avg_check_rub=float(item.plan_avg_check_rub),
                    plan_buyout_pct=float(item.plan_buyout_pct),
                    plan_margin_pct=float(item.plan_margin_pct),
                    plan_drr_pct=float(item.plan_drr_pct),
                    plan_orders_qty=int(decomp["plan_orders_qty"]),
                    plan_orders_rub=float(decomp["plan_orders_rub"]),
                    plan_revenue_rub=float(decomp["plan_revenue_rub"]),
                    plan_ad_spend_rub=float(decomp["plan_ad_spend_rub"]),
                    competitor_ref_url=item.competitor_ref_url,
                    competitor_monthly_qty=int(item.competitor_monthly_qty),
                    competitor_avg_check_rub=float(item.competitor_avg_check_rub),
                    updated_at=now,
                )
            )

        self._ch.insert("dim_sales_plan", insert_rows, column_names=_PLAN_COLS)
        return saved_items

    def delete_plan(self, plan_id: str) -> bool:
        rows = self._query_named(
            f"SELECT {', '.join(_PLAN_COLS)} FROM dim_sales_plan FINAL "
            "WHERE organization_id = {oid:String} AND plan_id = {pid:String} AND is_deleted = 0 "
            "LIMIT 1",
            {"oid": self._org, "pid": plan_id},
            settings=PARTITION_LOCAL_FINAL,
        )
        if not rows:
            return False
        existing = self._row_to_plan_item(rows[0])
        self._ensure_write_access(existing.marketplace, existing.account_id)
        from common.dates_msk import next_updated_at

        now = next_updated_at(existing.updated_at)
        self._ch.insert(
            "dim_sales_plan",
            [
                [
                    existing.plan_id,
                    self._org,
                    existing.marketplace,
                    existing.account_id,
                    existing.plan_month,
                    existing.product_id,
                    existing.offer_id,
                    existing.group_sku,
                    existing.plan_margin_rub,
                    existing.plan_avg_check_rub,
                    existing.plan_buyout_pct,
                    existing.plan_margin_pct,
                    existing.plan_drr_pct,
                    existing.plan_orders_qty,
                    existing.plan_orders_rub,
                    existing.plan_revenue_rub,
                    existing.plan_ad_spend_rub,
                    existing.competitor_ref_url,
                    existing.competitor_monthly_qty,
                    existing.competitor_avg_check_rub,
                    1,
                    now,
                ]
            ],
            column_names=_PLAN_COLS,
        )
        return True

    def copy_previous_plans(self, req: CopyPreviousPlanRequest) -> dict[str, Any]:
        if req.marketplace and req.marketplace in _VALID_MPS and req.account_id:
            self._ensure_write_access(req.marketplace, req.account_id)

        target_month = normalize_plan_month(req.target_month)
        prev_month = (target_month - timedelta(days=1)).replace(day=1)

        prev_plans = self.list_plans(
            plan_month=prev_month,
            marketplace=req.marketplace,
            account_id=req.account_id,
        )
        if not prev_plans:
            return {
                "copied": 0,
                "skipped": 0,
                "source_month": prev_month.isoformat(),
                "target_month": target_month.isoformat(),
                "items": [],
            }

        existing_target = {
            (p.marketplace, p.account_id, p.product_id): p
            for p in self.list_plans(
                plan_month=target_month,
                marketplace=req.marketplace,
                account_id=req.account_id,
            )
        }

        to_upsert: list[SalesPlanUpsert] = []
        skipped = 0
        for prev in prev_plans:
            key = (prev.marketplace, prev.account_id, prev.product_id)
            if not req.overwrite and key in existing_target:
                skipped += 1
                continue
            existing_id = existing_target[key].plan_id if key in existing_target else None
            to_upsert.append(
                SalesPlanUpsert(
                    plan_id=existing_id,
                    marketplace=prev.marketplace,
                    account_id=prev.account_id,
                    plan_month=target_month,
                    product_id=prev.product_id,
                    offer_id=prev.offer_id,
                    group_sku=prev.group_sku,
                    plan_margin_rub=prev.plan_margin_rub,
                    plan_avg_check_rub=prev.plan_avg_check_rub,
                    plan_buyout_pct=prev.plan_buyout_pct,
                    plan_margin_pct=prev.plan_margin_pct,
                    plan_drr_pct=prev.plan_drr_pct,
                    plan_orders_qty=prev.plan_orders_qty,
                    competitor_ref_url=prev.competitor_ref_url,
                    competitor_monthly_qty=prev.competitor_monthly_qty,
                    competitor_avg_check_rub=prev.competitor_avg_check_rub,
                )
            )

        saved = self.upsert_plans(to_upsert) if to_upsert else []
        return {
            "copied": len(saved),
            "skipped": skipped,
            "source_month": prev_month.isoformat(),
            "target_month": target_month.isoformat(),
            "items": [p.model_dump(mode="json") for p in saved],
        }

    def autofill_plans(self, req: AutofillPlanRequest) -> dict[str, Any]:
        if req.marketplace and req.marketplace in _VALID_MPS and req.account_id:
            self._ensure_write_access(req.marketplace, req.account_id)

        target_month = normalize_plan_month(req.target_month)
        days_in_target = calendar.monthrange(target_month.year, target_month.month)[1]

        ref_end = req.as_of_date or (datetime.now(_MSK).date() - timedelta(days=1))
        ref_start = ref_end - timedelta(days=req.lookback_days - 1)

        accounts = self._resolve_accounts(req.marketplace, req.account_id)
        if not accounts:
            return {
                "created": 0,
                "skipped": 0,
                "target_month": target_month.isoformat(),
                "lookback_days": req.lookback_days,
                "items": [],
            }

        dataset = self._load_dataset(
            date_from=ref_start,
            date_to=ref_end,
            accounts=accounts,
            stock_as_of=ref_end,
            include_stocks=False,
            include_funnel=False,
            include_notes=False,
            include_plans=False,
        )

        # Aggregate trailing lookback_days actuals per (mp, aid, product_id)
        sku_totals: dict[tuple[str, str, str], dict[str, float]] = defaultdict(
            lambda: {
                "orders_qty": 0.0,
                "orders_rub": 0.0,
                "buyouts_qty": 0.0,
                "revenue_rub": 0.0,
                "profit_rub": 0.0,
                "ad_spend_rub": 0.0,
                "extra_cost_rub": 0.0,
            }
        )
        for (day_str, mp, aid, pid), orders_d in dataset["orders_sku"].items():
            if ref_start.isoformat() <= day_str <= ref_end.isoformat():
                bucket = sku_totals[(mp, aid, pid)]
                bucket["orders_qty"] += orders_d["orders_qty"]
                bucket["orders_rub"] += orders_d["orders_rub"]

        for (day_str, mp, aid, pid), sales_d in dataset["sales_sku"].items():
            if ref_start.isoformat() <= day_str <= ref_end.isoformat():
                bucket = sku_totals[(mp, aid, pid)]
                bucket["buyouts_qty"] += sales_d["buyouts_qty"]
                bucket["revenue_rub"] += sales_d["revenue_rub"]

        for (day_str, mp, aid, pid), prof_d in dataset["profit_sku"].items():
            if ref_start.isoformat() <= day_str <= ref_end.isoformat():
                bucket = sku_totals[(mp, aid, pid)]
                bucket["profit_rub"] += prof_d["profit_rub"]

        for (day_str, mp, aid, pid), ad_d in dataset["ads_sku"].items():
            if ref_start.isoformat() <= day_str <= ref_end.isoformat():
                bucket = sku_totals[(mp, aid, pid)]
                bucket["ad_spend_rub"] += ad_d["cost_rub"]

        for (day_str, mp, aid, pid), adj_d in dataset["adj_sku"].items():
            if ref_start.isoformat() <= day_str <= ref_end.isoformat():
                bucket = sku_totals[(mp, aid, pid)]
                bucket["ad_spend_rub"] += adj_d["external_ad_rub"]
                bucket["extra_cost_rub"] += adj_d["self_buyout_extra_cost_rub"]

        existing_target = {
            (p.marketplace, p.account_id, p.product_id): p
            for p in self.list_plans(
                plan_month=target_month,
                marketplace=req.marketplace,
                account_id=req.account_id,
            )
        }

        catalog = dataset["catalog"]
        to_upsert: list[SalesPlanUpsert] = []
        skipped = 0

        for (mp, aid, pid), tot in sorted(sku_totals.items()):
            if tot["orders_qty"] <= 0.0 and tot["buyouts_qty"] <= 0.0 and tot["revenue_rub"] <= 0.0:
                continue
            key = (mp, aid, pid)
            if not req.overwrite and key in existing_target:
                skipped += 1
                continue

            avg_check = (
                round(tot["orders_rub"] / tot["orders_qty"], 2)
                if tot["orders_qty"] > 0.0
                else (
                    round(tot["revenue_rub"] / tot["buyouts_qty"], 2)
                    if tot["buyouts_qty"] > 0.0
                    else 0.0
                )
            )
            buyout_pct = (
                round(min(100.0, max(0.0, (tot["buyouts_qty"] / tot["orders_qty"]) * 100.0)), 2)
                if tot["orders_qty"] > 0.0
                else (100.0 if tot["buyouts_qty"] > 0.0 else 0.0)
            )
            net_margin = max(
                0.0,
                tot["profit_rub"] - tot["ad_spend_rub"] - tot["extra_cost_rub"],
            )
            scale = days_in_target / float(req.lookback_days)
            plan_margin_rub = round(net_margin * scale, 2)
            plan_margin_pct = (
                round(min(100.0, max(0.0, (net_margin / tot["revenue_rub"]) * 100.0)), 2)
                if tot["revenue_rub"] > 0.0 and net_margin > 0.0
                else 0.0
            )
            plan_drr_pct = (
                round(max(0.0, (tot["ad_spend_rub"] / tot["revenue_rub"]) * 100.0), 2)
                if tot["revenue_rub"] > 0.0
                else 0.0
            )
            offer_id = str(catalog.get((mp, aid, pid), {}).get("offer_id") or "")
            mp_literal: MarketplaceOrAll = (
                mp if mp in ("wb", "ozon", "ym") else "all"  # type: ignore[assignment]
            )
            existing_id = existing_target[key].plan_id if key in existing_target else None
            to_upsert.append(
                SalesPlanUpsert(
                    plan_id=existing_id,
                    marketplace=mp_literal,
                    account_id=aid,
                    plan_month=target_month,
                    product_id=pid,
                    offer_id=offer_id,
                    plan_margin_rub=plan_margin_rub,
                    plan_avg_check_rub=avg_check,
                    plan_buyout_pct=buyout_pct,
                    plan_margin_pct=plan_margin_pct,
                    plan_drr_pct=plan_drr_pct,
                )
            )

        saved = self.upsert_plans(to_upsert) if to_upsert else []
        return {
            "created": len(saved),
            "skipped": skipped,
            "target_month": target_month.isoformat(),
            "lookback_days": req.lookback_days,
            "items": [p.model_dump(mode="json") for p in saved],
        }

    # -- Shared ClickHouse Dataset Loader -------------------------------------------------

    def _load_dataset(
        self,
        *,
        date_from: date,
        date_to: date,
        accounts: list[tuple[str, str]],
        stock_as_of: date,
        include_stocks: bool = True,
        include_funnel: bool = True,
        include_notes: bool = True,
        include_plans: bool = True,
    ) -> dict[str, Any]:
        wb_accounts = [aid for mp, aid in accounts if mp == "wb"]
        ozon_accounts = [aid for mp, aid in accounts if mp == "ozon"]
        ym_accounts = [aid for mp, aid in accounts if mp == "ym"]

        # 1. Catalog metadata (dim_product + mrt_price_current fallback)
        catalog: dict[tuple[str, str, str], dict[str, str]] = {}
        offer_to_pid: dict[tuple[str, str, str], str] = {}
        for r in self._safe_query_named(
            "SELECT marketplace, account_id, product_id,"
            " anyLast(offer_id) AS offer_id, anyLast(title) AS title"
            " FROM dim_product FINAL"
            " WHERE (marketplace, account_id) IN {accounts:Array(Tuple(String, String))}"
            " GROUP BY marketplace, account_id, product_id",
            {"accounts": accounts},
            settings=PARTITION_LOCAL_FINAL,
        ):
            mp = str(r["marketplace"])
            aid = str(r["account_id"])
            pid = str(r["product_id"])
            oid = str(r.get("offer_id") or "")
            catalog[(mp, aid, pid)] = {
                "offer_id": oid,
                "title": str(r.get("title") or ""),
                "image_url": "",
            }
            if oid:
                offer_to_pid[(mp, aid, oid)] = pid

        for r in self._safe_query_named(
            "SELECT marketplace, account_id, product_id,"
            " any(offer_id) AS offer_id, anyIf(title, title != '') AS title,"
            " anyIf(image_url, image_url != '') AS image_url"
            " FROM mrt_price_current FINAL"
            " WHERE (marketplace, account_id) IN {accounts:Array(Tuple(String, String))}"
            " GROUP BY marketplace, account_id, product_id",
            {"accounts": accounts},
            settings=PARTITION_LOCAL_FINAL,
        ):
            mp = str(r["marketplace"])
            aid = str(r["account_id"])
            pid = str(r["product_id"])
            entry = catalog.setdefault(
                (mp, aid, pid),
                {"offer_id": "", "title": "", "image_url": ""},
            )
            if not entry["offer_id"] and r.get("offer_id"):
                entry["offer_id"] = str(r["offer_id"])
                offer_to_pid.setdefault((mp, aid, entry["offer_id"]), pid)
            if not entry["title"] and r.get("title"):
                entry["title"] = str(r["title"])
            if r.get("image_url"):
                entry["image_url"] = str(r["image_url"])

        # 2. Orders & Cancellations
        orders_sku: dict[tuple[str, str, str, str], dict[str, float]] = defaultdict(
            lambda: {"orders_qty": 0.0, "orders_rub": 0.0, "cancellations_qty": 0.0}
        )
        wb_ym_accounts = [(mp, aid) for mp, aid in accounts if mp in ("wb", "ym")]
        if wb_ym_accounts:
            for r in self._safe_query_named(
                "SELECT day, marketplace, account_id, product_id,"
                " sum(ifNull(qty, 0)) AS orders_qty,"
                " sum(ifNull(qty, 0) * ifNull(price_gross, 0)) AS orders_rub,"
                " sumIf(ifNull(qty, 0), lowerUTF8(status) IN ('cancelled', 'canceled'))"
                " AS cancellations_qty"
                " FROM stg_orders FINAL"
                " WHERE day BETWEEN {dfrom:Date} AND {dto:Date}"
                " AND (marketplace, account_id) IN {accts:Array(Tuple(String, String))}"
                " AND product_id IS NOT NULL AND product_id != ''"
                " GROUP BY day, marketplace, account_id, product_id",
                {"dfrom": date_from, "dto": date_to, "accts": wb_ym_accounts},
                settings=PARTITION_LOCAL_FINAL,
            ):
                k = (
                    _to_iso(r["day"]),
                    str(r["marketplace"]),
                    str(r["account_id"]),
                    str(r["product_id"]),
                )
                b = orders_sku[k]
                b["orders_qty"] += _f(r.get("orders_qty"))
                b["orders_rub"] += _f(r.get("orders_rub"))
                b["cancellations_qty"] += _f(r.get("cancellations_qty"))

        if ozon_accounts:
            oz_orders_sql = (
                "WITH postings AS ("
                "  SELECT account_id, posting_number,"
                "    argMax(created_at, ingested_at) AS created,"
                "    argMax(status, ingested_at) AS status"
                "  FROM raw_ozon_postings FINAL"
                "  WHERE account_id IN {aids:Array(String)}"
                "  GROUP BY account_id, posting_number"
                "), items AS ("
                "  SELECT account_id, posting_number, ozon_product_id,"
                "    argMax(quantity, ingested_at) AS quantity,"
                "    argMax(price, ingested_at) AS price"
                "  FROM raw_ozon_posting_items FINAL"
                "  WHERE account_id IN {aids:Array(String)} AND ozon_product_id != 0"
                "  GROUP BY account_id, posting_number, ozon_product_id"
                ") "
                "SELECT toDate(toDateTime(toString(p.created), 'UTC'), 'Europe/Moscow') AS day,"
                " p.account_id AS account_id,"
                " toString(i.ozon_product_id) AS product_id,"
                " sum(i.quantity) AS orders_qty,"
                " sum(i.quantity * i.price) AS orders_rub,"
                " sumIf(i.quantity, lowerUTF8(p.status) IN ('cancelled', 'canceled'))"
                " AS cancellations_qty"
                " FROM postings AS p"
                " INNER JOIN items AS i"
                "   ON p.account_id = i.account_id AND p.posting_number = i.posting_number"
                " WHERE toDate(toDateTime(toString(p.created), 'UTC'), 'Europe/Moscow')"
                "   BETWEEN {dfrom:Date} AND {dto:Date}"
                " GROUP BY day, account_id, product_id"
            )
            for r in self._safe_query_named(
                oz_orders_sql,
                {"aids": ozon_accounts, "dfrom": date_from, "dto": date_to},
            ):
                k = (_to_iso(r["day"]), "ozon", str(r["account_id"]), str(r["product_id"]))
                b = orders_sku[k]
                b["orders_qty"] += _f(r.get("orders_qty"))
                b["orders_rub"] += _f(r.get("orders_rub"))
                b["cancellations_qty"] += _f(r.get("cancellations_qty"))

        # 3. Sales / Buyouts / Returns / Buyer Revenue
        sales_sku: dict[tuple[str, str, str, str], dict[str, Any]] = {}
        sales_keys: set[tuple[str, str, str]] = set()
        for r in self._safe_query_named(
            "SELECT day, marketplace, account_id, product_id,"
            " sum(qty) AS buyouts_qty,"
            " sum(revenue) AS revenue_rub,"
            " sumIf(buyer_revenue, buyer_revenue IS NOT NULL) AS buyer_sum,"
            " countIf(buyer_revenue IS NULL AND qty > 0) AS missing_buyer,"
            " sum(returns_qty) AS returns_qty"
            " FROM mrt_sales_daily FINAL"
            " WHERE day BETWEEN {dfrom:Date} AND {dto:Date}"
            " AND (marketplace, account_id) IN {accounts:Array(Tuple(String, String))}"
            " GROUP BY day, marketplace, account_id, product_id",
            {"dfrom": date_from, "dto": date_to, "accounts": accounts},
            settings=PARTITION_LOCAL_FINAL,
        ):
            day_str = _to_iso(r["day"])
            mp = str(r["marketplace"])
            aid = str(r["account_id"])
            pid = str(r["product_id"])
            qty_val = _f(r.get("buyouts_qty"))
            rev_val = _f(r.get("revenue_rub"))
            ret_val = _f(r.get("returns_qty"))
            if qty_val != 0.0 or rev_val != 0.0 or ret_val != 0.0:
                sales_keys.add((day_str, mp, aid))
            missing_buyer = int(r.get("missing_buyer") or 0)
            buyer_sum_raw = r.get("buyer_sum")
            buyer_val: float | None = (
                _f(buyer_sum_raw)
                if missing_buyer == 0
                and buyer_sum_raw is not None
                and (qty_val > 0.0 or _f(buyer_sum_raw) > 0.0)
                else None
            )
            sales_sku[(day_str, mp, aid, pid)] = {
                "buyouts_qty": qty_val,
                "revenue_rub": rev_val,
                "buyer_revenue_rub": buyer_val,
                "returns_qty": ret_val,
            }

        # 4. Profit & COGS
        profit_sku: dict[tuple[str, str, str, str], dict[str, float]] = {}
        cogs_acct_day: dict[tuple[str, str, str], float] = defaultdict(float)
        missing_costs_count = 0
        for r in self._safe_query_named(
            "SELECT day, marketplace, account_id, product_id,"
            " sum(profit_rub) AS profit_rub,"
            " sum(total_cost_rub) AS total_cost_rub,"
            " sumIf(quantity, cost_price_rub <= 0) AS missing_qty"
            " FROM mrt_profit_daily FINAL"
            " WHERE day BETWEEN {dfrom:Date} AND {dto:Date}"
            " AND (marketplace, account_id) IN {accounts:Array(Tuple(String, String))}"
            " GROUP BY day, marketplace, account_id, product_id",
            {"dfrom": date_from, "dto": date_to, "accounts": accounts},
            settings=PARTITION_LOCAL_FINAL,
        ):
            day_str = _to_iso(r["day"])
            mp = str(r["marketplace"])
            aid = str(r["account_id"])
            pid = str(r["product_id"])
            cogs_val = _f(r.get("total_cost_rub"))
            profit_val = _f(r.get("profit_rub"))
            profit_sku[(day_str, mp, aid, pid)] = {
                "profit_rub": profit_val,
                "cogs_rub": cogs_val,
            }
            cogs_acct_day[(day_str, mp, aid)] += cogs_val
            if _f(r.get("missing_qty")) > 0.0:
                missing_costs_count += 1

        # 5. Finance (account-day)
        finance_acct_day: dict[tuple[str, str, str], dict[str, float]] = {}
        fin_keys: set[tuple[str, str, str]] = set()
        fin_days: set[str] = set()
        for r in self._safe_query_named(
            "SELECT day, marketplace, account_id,"
            " sum(sales + returns) AS fin_revenue,"
            " sum(net_accrued) AS net_accrued,"
            " sum(if(marketplace = 'ozon', -details['loans_and_factoring'], 0)) AS financing"
            " FROM mrt_finance_daily FINAL"
            " WHERE day BETWEEN {dfrom:Date} AND {dto:Date}"
            " AND (marketplace, account_id) IN {accounts:Array(Tuple(String, String))}"
            " GROUP BY day, marketplace, account_id",
            {"dfrom": date_from, "dto": date_to, "accounts": accounts},
            settings=PARTITION_LOCAL_FINAL,
        ):
            day_str = _to_iso(r["day"])
            mp = str(r["marketplace"])
            aid = str(r["account_id"])
            fin_days.add(day_str)
            fin_keys.add((day_str, mp, aid))
            finance_acct_day[(day_str, mp, aid)] = {
                "fin_revenue": _f(r.get("fin_revenue")),
                "net_accrued": _f(r.get("net_accrued")) + _f(r.get("financing")),
            }

        # 6. Internal Ads (SKU-level where supported + Account-day total)
        ads_sku: dict[tuple[str, str, str, str], dict[str, Any]] = defaultdict(
            lambda: {
                "cost_rub": 0.0,
                "impressions": 0,
                "clicks": 0,
                "carts": None,
                "orders": 0,
            }
        )
        ads_acct_day: dict[tuple[str, str, str], dict[str, Any]] = defaultdict(
            lambda: {
                "cost_rub": 0.0,
                "impressions": 0,
                "clicks": 0,
                "carts": 0,
                "orders": 0,
            }
        )

        wb_ozon_accounts = [(mp, aid) for mp, aid in accounts if mp in ("wb", "ozon")]
        if wb_ozon_accounts:
            mrt_ads_cols = self._table_columns("mrt_ads_daily")
            has_cash = "cost_cash_rub" in mrt_ads_cols and "cost_bonuses" in mrt_ads_cols
            has_carts = "cart_additions" in mrt_ads_cols
            cost_expr = (
                "sum(if(cost_cash_rub = 0 AND cost_bonuses = 0 AND cost > 0, cost, cost_cash_rub))"
                if has_cash
                else "sum(cost)"
            )
            carts_expr = "sum(cart_additions)" if has_carts else "0"
            for r in self._safe_query_named(
                "SELECT day, marketplace, account_id,"
                f" {cost_expr} AS cost_rub,"
                " sum(impressions) AS impressions,"
                " sum(clicks) AS clicks,"
                f" {carts_expr} AS carts,"
                " sum(orders) AS orders"
                " FROM mrt_ads_daily FINAL"
                " WHERE day BETWEEN {dfrom:Date} AND {dto:Date}"
                " AND (marketplace, account_id) IN {accts:Array(Tuple(String, String))}"
                " GROUP BY day, marketplace, account_id",
                {"dfrom": date_from, "dto": date_to, "accts": wb_ozon_accounts},
                settings=PARTITION_LOCAL_FINAL,
            ):
                acct_key = (_to_iso(r["day"]), str(r["marketplace"]), str(r["account_id"]))
                b = ads_acct_day[acct_key]
                b["cost_rub"] += _f(r.get("cost_rub"))
                b["impressions"] += _i(r.get("impressions"))
                b["clicks"] += _i(r.get("clicks"))
                b["carts"] += _i(r.get("carts"))
                b["orders"] += _i(r.get("orders"))

        if ozon_accounts:
            for r in self._safe_query_named(
                "SELECT day, account_id, toString(sku) AS product_id,"
                " sum(cost) AS cost_rub,"
                " sum(impressions) AS impressions,"
                " sum(clicks) AS clicks,"
                " sum(orders) AS orders"
                " FROM raw_ozon_sku_ad_reports FINAL"
                " WHERE day BETWEEN {dfrom:Date} AND {dto:Date}"
                " AND account_id IN {aids:Array(String)}"
                " GROUP BY day, account_id, product_id",
                {"dfrom": date_from, "dto": date_to, "aids": ozon_accounts},
                settings=PARTITION_LOCAL_FINAL,
            ):
                k = (_to_iso(r["day"]), "ozon", str(r["account_id"]), str(r["product_id"]))
                b = ads_sku[k]
                b["cost_rub"] += _f(r.get("cost_rub"))
                b["impressions"] += _i(r.get("impressions"))
                b["clicks"] += _i(r.get("clicks"))
                b["orders"] += _i(r.get("orders"))

        if ym_accounts:
            ym_ads_cols = self._table_columns("raw_ym_ads")
            has_attr = "attribution_type" in ym_ads_cols
            has_cash = "cost_cash_rub" in ym_ads_cols and "cost_bonuses" in ym_ads_cols
            has_carts = "cart_additions" in ym_ads_cols
            attr_filter = (
                " AND (a.attribution_type = 'CLICKS' OR a.attribution_type = '')"
                if has_attr
                else ""
            )
            cost_expr = (
                "sum(if(a.cost_cash_rub = 0 AND a.cost_bonuses = 0 AND a.cost > 0,"
                " a.cost, a.cost_cash_rub))"
                if has_cash
                else "sum(a.cost)"
            )
            carts_expr = "sum(a.cart_additions)" if has_carts else "0"
            for r in self._safe_query_named(
                "SELECT a.day AS day, a.account_id AS account_id,"
                " toString(if(m.mapped_sku > 0, m.mapped_sku, a.product_id)) AS product_id,"
                f" {cost_expr} AS cost_rub,"
                " sum(a.impressions) AS impressions,"
                " sum(a.clicks) AS clicks,"
                f" {carts_expr} AS carts,"
                " sum(a.orders) AS orders"
                " FROM raw_ym_ads AS a FINAL"
                " LEFT JOIN ("
                "   SELECT account_id, offer_id, max(market_sku) AS mapped_sku"
                "   FROM raw_ym_offer_mappings FINAL WHERE market_sku > 0"
                "   GROUP BY account_id, offer_id"
                " ) AS m ON m.account_id = a.account_id AND m.offer_id = a.offer_id"
                " WHERE a.day BETWEEN {dfrom:Date} AND {dto:Date}"
                f" AND a.account_id IN {{aids:Array(String)}}{attr_filter}"
                " GROUP BY day, account_id, product_id",
                {"dfrom": date_from, "dto": date_to, "aids": ym_accounts},
                settings=PARTITION_LOCAL_FINAL,
            ):
                day_str = _to_iso(r["day"])
                aid = str(r["account_id"])
                pid = str(r["product_id"])
                cost_v = _f(r.get("cost_rub"))
                imp_v = _i(r.get("impressions"))
                clk_v = _i(r.get("clicks"))
                crt_v = _i(r.get("carts"))
                ord_v = _i(r.get("orders"))

                b = ads_sku[(day_str, "ym", aid, pid)]
                b["cost_rub"] += cost_v
                b["impressions"] += imp_v
                b["clicks"] += clk_v
                b["carts"] = (b["carts"] or 0) + crt_v
                b["orders"] += ord_v

                ab = ads_acct_day[(day_str, "ym", aid)]
                ab["cost_rub"] += cost_v
                ab["impressions"] += imp_v
                ab["clicks"] += clk_v
                ab["carts"] += crt_v
                ab["orders"] += ord_v

        # 7. Adjustments (External Ads & Self-Buyouts)
        adj_sku: dict[tuple[str, str, str, str], dict[str, float]] = defaultdict(
            lambda: {
                "external_ad_rub": 0.0,
                "self_buyout_qty": 0.0,
                "self_buyout_revenue_rub": 0.0,
                "self_buyout_extra_cost_rub": 0.0,
            }
        )
        for r in self._safe_query_named(
            "SELECT event_date, marketplace, account_id, product_id, offer_id,"
            " kind, qty, unit_buyout_rub, extra_cost_rub, total_amount_rub"
            " FROM dim_sku_adjustment FINAL"
            " WHERE organization_id = {oid:String} AND is_deleted = 0"
            " AND event_date BETWEEN {dfrom:Date} AND {dto:Date}"
            " AND (marketplace, account_id) IN {accounts:Array(Tuple(String, String))}",
            {
                "oid": self._org,
                "dfrom": date_from,
                "dto": date_to,
                "accounts": accounts,
            },
            settings=PARTITION_LOCAL_FINAL,
        ):
            day_str = _to_iso(r["event_date"])
            mp = str(r["marketplace"])
            aid = str(r["account_id"])
            raw_pid = str(r.get("product_id") or "")
            raw_oid = str(r.get("offer_id") or "")
            pid = (
                raw_pid
                if (mp, aid, raw_pid) in catalog or not raw_oid
                else offer_to_pid.get((mp, aid, raw_oid), raw_pid)
            )
            bucket = adj_sku[(day_str, mp, aid, pid)]
            kind = str(r.get("kind") or "")
            if kind == "external_ad":
                bucket["external_ad_rub"] += _f(r.get("total_amount_rub"))
            elif kind == "self_buyout":
                q = _f(r.get("qty"))
                unit_p = _f(r.get("unit_buyout_rub"))
                tot_amt = _f(r.get("total_amount_rub"))
                extra = _f(r.get("extra_cost_rub"))
                buyout_rev = q * unit_p
                if extra == 0.0 and tot_amt > buyout_rev:
                    extra = tot_amt - buyout_rev
                bucket["self_buyout_qty"] += q
                bucket["self_buyout_revenue_rub"] += buyout_rev
                bucket["self_buyout_extra_cost_rub"] += extra

        # 8. Funnel
        funnel_sku: dict[tuple[str, str, str, str], dict[str, int | None]] = {}
        if include_funnel:
            if wb_accounts:
                for r in self._safe_query_named(
                    "SELECT day, account_id, toString(nm_id) AS product_id,"
                    " sum(open_card_count) AS views,"
                    " sum(add_to_wishlist) AS favorites,"
                    " sum(add_to_cart_count) AS carts,"
                    " sum(orders_count) AS orders"
                    " FROM raw_wb_funnel_daily FINAL"
                    " WHERE day BETWEEN {dfrom:Date} AND {dto:Date}"
                    " AND account_id IN {aids:Array(String)}"
                    " GROUP BY day, account_id, product_id",
                    {"dfrom": date_from, "dto": date_to, "aids": wb_accounts},
                    settings=PARTITION_LOCAL_FINAL,
                ):
                    k = (_to_iso(r["day"]), "wb", str(r["account_id"]), str(r["product_id"]))
                    views_v = _i(r.get("views"))
                    funnel_sku[k] = {
                        "impressions": None,
                        "views": views_v,
                        "favorites": _i(r.get("favorites")),
                        "clicks": views_v,
                        "carts": _i(r.get("carts")),
                        "orders": _i(r.get("orders")),
                    }
                for r in self._safe_query_named(
                    "SELECT day, account_id, sku AS product_id,"
                    " sum(impressions) AS impressions,"
                    " sum(clicks) AS clicks,"
                    " sum(carts) AS carts"
                    " FROM raw_ozon_funnel_import FINAL"
                    " WHERE marketplace = 'wb'"
                    " AND day BETWEEN {dfrom:Date} AND {dto:Date}"
                    " AND account_id IN {aids:Array(String)}"
                    " GROUP BY day, account_id, product_id",
                    {"dfrom": date_from, "dto": date_to, "aids": wb_accounts},
                    settings=PARTITION_LOCAL_FINAL,
                ):
                    k = (_to_iso(r["day"]), "wb", str(r["account_id"]), str(r["product_id"]))
                    existing_f = funnel_sku.get(k)
                    if existing_f is None:
                        clk = _i(r.get("clicks"))
                        funnel_sku[k] = {
                            "impressions": _i(r.get("impressions")),
                            "views": clk,
                            "favorites": None,
                            "clicks": clk,
                            "carts": _i(r.get("carts")),
                            "orders": None,
                        }
                    else:
                        existing_f["impressions"] = _i(r.get("impressions"))

            if ozon_accounts:
                for r in self._safe_query_named(
                    "SELECT day, account_id, sku AS product_id,"
                    " sum(impressions) AS impressions,"
                    " sum(clicks) AS clicks,"
                    " sum(carts) AS carts"
                    " FROM raw_ozon_funnel_import FINAL"
                    " WHERE marketplace = 'ozon'"
                    " AND day BETWEEN {dfrom:Date} AND {dto:Date}"
                    " AND account_id IN {aids:Array(String)}"
                    " GROUP BY day, account_id, product_id",
                    {"dfrom": date_from, "dto": date_to, "aids": ozon_accounts},
                    settings=PARTITION_LOCAL_FINAL,
                ):
                    k = (_to_iso(r["day"]), "ozon", str(r["account_id"]), str(r["product_id"]))
                    clk = _i(r.get("clicks"))
                    ord_info = orders_sku.get(k)
                    funnel_sku[k] = {
                        "impressions": _i(r.get("impressions")),
                        "views": clk,
                        "favorites": None,
                        "clicks": clk,
                        "carts": _i(r.get("carts")),
                        "orders": _i(ord_info["orders_qty"]) if ord_info else 0,
                    }

            if ym_accounts:
                for r in self._safe_query_named(
                    "SELECT f.day AS day, f.account_id AS account_id,"
                    " toString(if(m.market_sku > 0, m.market_sku, f.product_id)) AS product_id,"
                    " sum(f.shows) AS impressions,"
                    " sum(f.clicks) AS clicks,"
                    " sum(f.to_cart) AS carts,"
                    " sum(f.orders) AS orders"
                    " FROM raw_ym_funnel AS f FINAL"
                    " LEFT JOIN ("
                    "   SELECT account_id, offer_id, market_sku"
                    "   FROM raw_ym_offer_mappings FINAL WHERE market_sku > 0"
                    " ) AS m ON m.account_id = f.account_id AND m.offer_id = f.offer_id"
                    " WHERE f.day BETWEEN {dfrom:Date} AND {dto:Date}"
                    " AND f.account_id IN {aids:Array(String)}"
                    " GROUP BY day, account_id, product_id",
                    {"dfrom": date_from, "dto": date_to, "aids": ym_accounts},
                    settings=PARTITION_LOCAL_FINAL,
                ):
                    k = (_to_iso(r["day"]), "ym", str(r["account_id"]), str(r["product_id"]))
                    clk = _i(r.get("clicks"))
                    funnel_sku[k] = {
                        "impressions": _i(r.get("impressions")),
                        "views": clk,
                        "favorites": None,
                        "clicks": clk,
                        "carts": _i(r.get("carts")),
                        "orders": _i(r.get("orders")),
                    }

        # 9. Stocks & Trailing 30d Turnover Velocity
        stocks_sku: dict[tuple[str, str, str], dict[str, Any]] = {}
        stocks_day_sku: dict[tuple[str, str, str, str], float] = {}
        if include_stocks:
            # Latest stock <= stock_as_of
            for r in self._safe_query_named(
                "WITH latest AS ("
                "  SELECT marketplace, account_id, max(day) AS max_day"
                "  FROM mrt_stock_daily FINAL"
                "  WHERE day <= {as_of:Date}"
                "  AND (marketplace, account_id) IN {accounts:Array(Tuple(String, String))}"
                "  GROUP BY marketplace, account_id"
                ") "
                "SELECT s.marketplace AS marketplace, s.account_id AS account_id,"
                " s.product_id AS product_id, sum(s.stock_end) AS stock_qty,"
                " any(if(ifNull(oc.cost_price_rub, 0) > 0, oc.cost_price_rub,"
                "   if({oid:String} = 'default' AND ifNull(c.cost_price_rub, 0) > 0,"
                "     c.cost_price_rub, CAST(NULL, 'Nullable(Float64)')))) AS unit_cost"
                " FROM mrt_stock_daily AS s FINAL"
                " INNER JOIN latest AS l"
                "   ON s.marketplace = l.marketplace"
                "   AND s.account_id = l.account_id AND s.day = l.max_day"
                " LEFT JOIN v_offer_cost AS oc"
                "   ON s.marketplace = oc.marketplace AND s.account_id = oc.account_id"
                "   AND s.product_id = oc.product_id"
                " LEFT JOIN dim_product_cost AS c FINAL"
                "   ON s.marketplace = c.marketplace AND s.product_id = toString(c.product_id)"
                " GROUP BY s.marketplace, s.account_id, s.product_id",
                {"as_of": stock_as_of, "accounts": accounts, "oid": self._org},
                settings=PARTITION_LOCAL_FINAL,
            ):
                mp = str(r["marketplace"])
                aid = str(r["account_id"])
                pid = str(r["product_id"])
                sq = _f(r.get("stock_qty"))
                uc = r.get("unit_cost")
                stocks_sku[(mp, aid, pid)] = {
                    "stock_qty": sq,
                    "stock_cost_rub": _r2(sq * _f(uc)) if uc is not None else None,
                    "turnover_days": None,
                }

            # Daily stock snapshots in [date_from, date_to] for pulse matrix
            for r in self._safe_query_named(
                "SELECT day, marketplace, account_id, product_id, sum(stock_end) AS stock_qty"
                " FROM mrt_stock_daily FINAL"
                " WHERE day BETWEEN {dfrom:Date} AND {dto:Date}"
                " AND (marketplace, account_id) IN {accounts:Array(Tuple(String, String))}"
                " GROUP BY day, marketplace, account_id, product_id",
                {"dfrom": date_from, "dto": date_to, "accounts": accounts},
                settings=PARTITION_LOCAL_FINAL,
            ):
                stocks_day_sku[
                    (
                        _to_iso(r["day"]),
                        str(r["marketplace"]),
                        str(r["account_id"]),
                        str(r["product_id"]),
                    )
                ] = _f(r.get("stock_qty"))

            # Trailing 30d sales velocity for turnover
            vel_start = stock_as_of - timedelta(days=29)
            vel_by_sku: dict[tuple[str, str, str], float] = {}
            for r in self._safe_query_named(
                "SELECT marketplace, account_id, product_id, sum(qty) AS qty_30d"
                " FROM mrt_sales_daily FINAL"
                " WHERE day BETWEEN {vstart:Date} AND {vend:Date}"
                " AND (marketplace, account_id) IN {accounts:Array(Tuple(String, String))}"
                " GROUP BY marketplace, account_id, product_id",
                {"vstart": vel_start, "vend": stock_as_of, "accounts": accounts},
                settings=PARTITION_LOCAL_FINAL,
            ):
                vel_key = (str(r["marketplace"]), str(r["account_id"]), str(r["product_id"]))
                vel_by_sku[vel_key] = _f(r.get("qty_30d"))

            for sku_k, st_info in stocks_sku.items():
                q30 = vel_by_sku.get(sku_k, 0.0)
                if q30 > 0.0:
                    st_info["turnover_days"] = round(st_info["stock_qty"] / (q30 / 30.0), 1)
                st_info["avg_daily_sales"] = q30 / 30.0 if q30 > 0.0 else 0.0

        # 10. Notes
        notes: list[dict[str, Any]] = []
        if include_notes:
            mps_present = sorted({mp for mp, _ in accounts})
            aids_present = sorted({aid for _, aid in accounts})
            for r in self._safe_query_named(
                "SELECT note_id, marketplace, account_id, product_id, offer_id,"
                " note_date, note_type, title, hypothesis_text, result_text, status,"
                " ab_hold_enabled, ab_start_date, ab_end_date"
                " FROM dim_product_notes FINAL"
                " WHERE organization_id = {oid:String} AND is_deleted = 0"
                " AND note_date BETWEEN {dfrom:Date} AND {dto:Date}"
                " AND (marketplace = 'all' OR marketplace IN {mps:Array(String)})"
                " AND (account_id = '' OR account_id IN {aids:Array(String)})"
                " ORDER BY note_date ASC, note_id ASC",
                {
                    "oid": self._org,
                    "dfrom": date_from,
                    "dto": date_to,
                    "mps": mps_present or [""],
                    "aids": aids_present or [""],
                },
                settings=PARTITION_LOCAL_FINAL,
            ):
                notes.append(
                    {
                        "note_id": str(r.get("note_id") or ""),
                        "marketplace": str(r.get("marketplace") or "all"),
                        "account_id": str(r.get("account_id") or ""),
                        "product_id": str(r.get("product_id") or ""),
                        "offer_id": str(r.get("offer_id") or ""),
                        "note_date": _to_iso(r["note_date"]),
                        "note_type": str(r.get("note_type") or "hypothesis"),
                        "title": str(r.get("title") or ""),
                        "hypothesis_text": str(r.get("hypothesis_text") or ""),
                        "result_text": str(r.get("result_text") or ""),
                        "status": str(r.get("status") or "active"),
                        "ab_hold_enabled": bool(r.get("ab_hold_enabled")),
                        "ab_start_date": (
                            _to_iso(r["ab_start_date"]) if r.get("ab_start_date") else None
                        ),
                        "ab_end_date": _to_iso(r["ab_end_date"]) if r.get("ab_end_date") else None,
                    }
                )

        # 11. Plans for overlapping months
        plans: list[SalesPlanItem] = []
        if include_plans:
            months: list[date] = []
            cur = date_from.replace(day=1)
            end_m = date_to.replace(day=1)
            while cur <= end_m:
                months.append(cur)
                cur = (cur.replace(day=28) + timedelta(days=4)).replace(day=1)
            if months:
                rows = self._safe_query_named(
                    f"SELECT {', '.join(_PLAN_COLS)} FROM dim_sales_plan FINAL "
                    "WHERE organization_id = {oid:String} AND is_deleted = 0 "
                    "AND plan_month IN {months:Array(Date)}",
                    {"oid": self._org, "months": months},
                    settings=PARTITION_LOCAL_FINAL,
                )
                active_set = set(accounts)
                mps_set = {mp for mp, _ in accounts}
                for r in rows:
                    item = self._row_to_plan_item(r)
                    if (item.marketplace == "all" and not item.account_id) or (
                        item.marketplace in mps_set
                        and (
                            not item.account_id or (item.marketplace, item.account_id) in active_set
                        )
                    ):
                        plans.append(item)

        return {
            "accounts": accounts,
            "catalog": catalog,
            "orders_sku": orders_sku,
            "sales_sku": sales_sku,
            "sales_keys": sales_keys,
            "profit_sku": profit_sku,
            "cogs_acct_day": cogs_acct_day,
            "missing_costs_count": missing_costs_count,
            "finance_acct_day": finance_acct_day,
            "fin_keys": fin_keys,
            "fin_days": fin_days,
            "ads_sku": ads_sku,
            "ads_acct_day": ads_acct_day,
            "adj_sku": adj_sku,
            "funnel_sku": funnel_sku,
            "stocks_sku": stocks_sku,
            "stocks_day_sku": stocks_day_sku,
            "notes": notes,
            "plans": plans,
        }

    # -- Finance / Tax / Coverage Helpers -------------------------------------------------

    def _compute_coverage(
        self,
        *,
        dataset: dict[str, Any],
        accounts: list[tuple[str, str]],
        date_from: date,
        date_to: date,
        is_sku_level: bool = True,
    ) -> dict[str, Any]:
        sales_keys: set[tuple[str, str, str]] = dataset["sales_keys"]
        fin_keys: set[tuple[str, str, str]] = dataset["fin_keys"]
        fin_days: set[str] = dataset["fin_days"]
        finance_acct_day: dict[tuple[str, str, str], dict[str, float]] = dataset["finance_acct_day"]

        in_range_sales_keys = {
            k for k in sales_keys if date_from.isoformat() <= k[0] <= date_to.isoformat()
        }
        in_range_fin_days = {
            d for d in fin_days if date_from.isoformat() <= d <= date_to.isoformat()
        }
        total_sales_rev = sum(
            v["revenue_rub"]
            for (d, _m, _a, _p), v in dataset["sales_sku"].items()
            if date_from.isoformat() <= d <= date_to.isoformat()
        )
        total_fin_rev = sum(
            v["fin_revenue"]
            for (d, _m, _a), v in finance_acct_day.items()
            if date_from.isoformat() <= d <= date_to.isoformat()
        )
        total_fin_net = sum(
            v["net_accrued"]
            for (d, _m, _a), v in finance_acct_day.items()
            if date_from.isoformat() <= d <= date_to.isoformat()
        )

        finance_status = "complete"
        if in_range_sales_keys and (
            not in_range_fin_days
            or (total_fin_rev == 0.0 and total_fin_net == 0.0 and total_sales_rev > 0.0)
        ):
            finance_status = "missing"
        elif any(k not in fin_keys for k in in_range_sales_keys):
            finance_status = "partial"

        active_mps = sorted({mp for mp, _ in accounts})
        # Finance coverage and quota diagnostics follow the missing dates of each
        # account across all marketplaces (wb, ozon, ym) and mixed mode.
        if finance_status != "complete" and any(mp in _VALID_MPS for mp in active_mps):
            from app.services.rnp_finance_status import covered_days, has_pending_quota

            from common.task_runs import query_scoped_task_runs

            uncovered_keys = set(in_range_sales_keys - fin_keys)
            missing_keys = set(uncovered_keys)
            for mp, aid in accounts:
                if mp not in _VALID_MPS:
                    continue
                missing_days = {
                    day for day, market, account in missing_keys if market == mp and account == aid
                }
                if not missing_days:
                    continue
                try:
                    runs = query_scoped_task_runs(
                        self._ch,
                        allowed_accounts=[(mp, aid)],
                        task_prefix=f"tasks.{mp}_collect.{mp}_finance",
                        limit=100,
                        allow_unscoped_legacy=False,
                    )
                except Exception:
                    runs = []
                covered = covered_days(missing_days, runs)
                uncovered_keys.difference_update((day, mp, aid) for day in covered)
                remaining_days = missing_days - covered
                if remaining_days and has_pending_quota(remaining_days, runs):
                    finance_status = "rate_limited"
                elif (
                    finance_status == "missing"
                    and covered
                    and any(str(r.get("status") or "").lower() == "partial" for r in runs)
                ):
                    finance_status = "partial"
            if (
                not uncovered_keys
                and finance_status != "rate_limited"
                and in_range_fin_days
                and (total_fin_rev != 0.0 or total_fin_net != 0.0)
            ):
                finance_status = "complete"
            elif finance_status not in ("complete", "rate_limited"):
                legacy_accounts = sorted(
                    {
                        (market, account)
                        for _day, market, account in uncovered_keys
                        if market in _VALID_MPS and market != "ym"
                    }
                )
                if legacy_accounts:
                    legacy_prefixes = [
                        f"tasks.{mp}_collect.{mp}_finance"
                        for mp in sorted({m for m, _a in legacy_accounts})
                    ]
                    try:
                        legacy_runs = query_scoped_task_runs(
                            self._ch,
                            allowed_accounts=legacy_accounts,
                            limit=100,
                            allow_unscoped_legacy=True,
                        )
                    except Exception:
                        legacy_runs = []
                    for r in legacy_runs:
                        tname = str(r.get("task_name") or "")
                        if not any(tname.startswith(p) for p in legacy_prefixes):
                            continue
                        meta = r.get("meta") or {}
                        # Only fall back for legacy rows that lack date window metadata.
                        if any(
                            meta.get(k)
                            for k in (
                                "requested_from",
                                "from_day",
                                "remaining_from",
                                "completed_from",
                            )
                        ):
                            continue
                        st = str(r.get("status") or "").lower()
                        if st == "rate_limited":
                            finance_status = "rate_limited"
                            break
                        if st == "partial" and finance_status == "missing":
                            finance_status = "partial"

        tax_profiles = self._tax_settings.resolve_many(accounts)
        active_profiles = [p for p in tax_profiles.values() if p.is_active]
        tax_enabled = bool(active_profiles)
        tax_status = "estimated" if tax_enabled else "disabled"
        unique_tax_labels = list(dict.fromkeys(p.summary_label() for p in active_profiles))
        tax_label = (
            "Без налога"
            if not tax_enabled
            else (
                unique_tax_labels[0]
                if len(unique_tax_labels) == 1
                else "Смешанные режимы (" + ", ".join(unique_tax_labels[:3]) + ")"
            )
        )

        source_coverage: dict[str, dict[str, Any]] = {}
        for mp in active_mps:
            mp_orders = any(m == mp for (_d, m, _a, _p) in dataset["orders_sku"])
            mp_sales = any(m == mp for (_d, m, _a, _p) in dataset["sales_sku"])
            mp_fin = any(m == mp for (_d, m, _a) in finance_acct_day)
            mp_funnel = any(m == mp for (_d, m, _a, _p) in dataset["funnel_sku"])
            mp_ads = any(m == mp for (_d, m, _a) in dataset["ads_acct_day"])
            mp_stocks = any(m == mp for (m, _a, _p) in dataset["stocks_sku"])
            source_coverage[mp] = {
                "orders": mp_orders,
                "sales": mp_sales,
                "finance": mp_fin,
                "funnel": mp_funnel,
                "ads": mp_ads,
                "stocks": mp_stocks,
                "sku_ads_attributed": mp in ("ozon", "ym"),
                "favorites_supported": mp == "wb",
            }

        reasons: list[str] = []
        if finance_status == "rate_limited":
            reasons.append(
                "Финансовый отчёт ожидает лимита API площадки; расчёт прибыли обновляется."
            )
        elif finance_status in ("missing", "partial"):
            reasons.append(
                "Финансовый отчёт загружен не за все дни периода; "
                "часть итогов расчётная или недоступна."
            )
        if dataset["missing_costs_count"] > 0:
            reasons.append("Не для всех проданных позиций задана себестоимость.")
        if (
            is_sku_level
            and "wb" in active_mps
            and any(
                m == "wb" and v["cost_rub"] > 0
                for (_d, m, _a), v in dataset["ads_acct_day"].items()
            )
        ):
            reasons.append(
                "Расходы на внутреннюю рекламу WB отражаются на уровне кабинета и в итогах дня."
            )
        if len(active_mps) > 1:
            reasons.append(
                "В сводном режиме показатели, уникальные для одной площадки "
                "(например, «Избранное»), агрегируются только по применимым площадкам."
            )

        return {
            "is_estimated": bool(reasons),
            "data_status_reason": " ".join(reasons) if reasons else None,
            "finance_status": finance_status,
            "source_coverage": source_coverage,
            "tax_status": tax_status,
            "tax_label": tax_label,
        }

    def _plan_totals_for_month(
        self,
        plans: list[SalesPlanItem],
        plan_month: date,
        accounts: list[tuple[str, str]],
    ) -> dict[str, float]:
        pm = normalize_plan_month(plan_month)
        month_plans = [p for p in plans if p.plan_month == pm]
        if not month_plans:
            return {
                "plan_orders_qty": 0.0,
                "plan_orders_rub": 0.0,
                "plan_revenue_rub": 0.0,
                "plan_margin_rub": 0.0,
                "plan_ad_spend_rub": 0.0,
            }

        sku_plans = [p for p in month_plans if p.product_id]
        acct_plans = [p for p in month_plans if not p.product_id and p.marketplace != "all"]
        org_plans = [
            p
            for p in month_plans
            if not p.product_id and p.marketplace == "all" and not p.account_id
        ]

        # Sum SKU plans; for accounts without SKU plans use account-level plans;
        # if neither exist, fall back to org-level plans when matching multi-account scope.
        covered_accounts = {(p.marketplace, p.account_id) for p in sku_plans if p.account_id}
        covered_mps = {p.marketplace for p in sku_plans}
        chosen: list[SalesPlanItem] = list(sku_plans)
        for p in acct_plans:
            if p.account_id:
                if (p.marketplace, p.account_id) not in covered_accounts:
                    chosen.append(p)
                    covered_accounts.add((p.marketplace, p.account_id))
            elif p.marketplace not in covered_mps:
                chosen.append(p)
                covered_mps.add(p.marketplace)
        if not chosen and org_plans:
            chosen.extend(org_plans)

        return {
            "plan_orders_qty": float(sum(p.plan_orders_qty for p in chosen)),
            "plan_orders_rub": _r2(sum(p.plan_orders_rub for p in chosen)),
            "plan_revenue_rub": _r2(sum(p.plan_revenue_rub for p in chosen)),
            "plan_margin_rub": _r2(sum(p.plan_margin_rub for p in chosen)),
            "plan_ad_spend_rub": _r2(sum(p.plan_ad_spend_rub for p in chosen)),
        }

    def _sku_plan_map(
        self,
        plans: list[SalesPlanItem],
        plan_month: date,
    ) -> dict[tuple[str, str, str], SalesPlanItem]:
        pm = normalize_plan_month(plan_month)
        return {
            (p.marketplace, p.account_id, p.product_id): p
            for p in plans
            if p.plan_month == pm and p.product_id
        }

    def _aggregate_window(
        self,
        *,
        dataset: dict[str, Any],
        accounts: list[tuple[str, str]],
        win_from: date,
        win_to: date,
        sku_filter: tuple[str, str, str] | None = None,
    ) -> dict[str, Any]:
        days_list = [
            (win_from + timedelta(days=i)).isoformat() for i in range((win_to - win_from).days + 1)
        ]
        day_set = set(days_list)

        orders_qty = 0.0
        orders_rub = 0.0
        buyouts_qty = 0.0
        revenue_rub = 0.0
        buyer_rev_sum = 0.0
        has_buyer = False
        self_buyout_rev = 0.0
        self_buyout_extra = 0.0
        internal_ad = 0.0
        external_ad = 0.0

        for (d, mp, aid, pid), v in dataset["orders_sku"].items():
            if d in day_set and (sku_filter is None or (mp, aid, pid) == sku_filter):
                orders_qty += v["orders_qty"]
                orders_rub += v["orders_rub"]

        for (d, mp, aid, pid), v in dataset["sales_sku"].items():
            if d in day_set and (sku_filter is None or (mp, aid, pid) == sku_filter):
                buyouts_qty += v["buyouts_qty"]
                revenue_rub += v["revenue_rub"]
                if v["buyer_revenue_rub"] is not None:
                    buyer_rev_sum += v["buyer_revenue_rub"]
                    has_buyer = True

        for (d, mp, aid, pid), v in dataset["adj_sku"].items():
            if d in day_set and (sku_filter is None or (mp, aid, pid) == sku_filter):
                external_ad += v["external_ad_rub"]
                self_buyout_rev += v["self_buyout_revenue_rub"]
                self_buyout_extra += v["self_buyout_extra_cost_rub"]

        if sku_filter is None:
            for (d, _mp, _aid), v in dataset["ads_acct_day"].items():
                if d in day_set:
                    internal_ad += v["cost_rub"]
        else:
            for (d, mp, aid, pid), v in dataset["ads_sku"].items():
                if d in day_set and (mp, aid, pid) == sku_filter:
                    internal_ad += v["cost_rub"]

        organic_rev = revenue_rub - self_buyout_rev
        total_ad = internal_ad + external_ad
        drr_orders = drr_by_orders_pct(total_ad, orders_rub)
        drr_buyouts = drr_by_buyouts_pct(total_ad, organic_rev)

        # Tax calculation via unified TaxSettingsService
        tax_profiles = self._tax_settings.resolve_many(accounts)
        tax_total = 0.0
        for mp, aid in accounts:
            if sku_filter is not None and (mp, aid) != (sku_filter[0], sku_filter[1]):
                continue
            profile = tax_profiles.get((mp, aid))
            if profile is None or not profile.is_active:
                continue
            if sku_filter is None:
                base = sum(
                    v["buyer_revenue_rub"] or 0.0
                    for (d, m, a, _p), v in dataset["sales_sku"].items()
                    if d in day_set and m == mp and a == aid and v["buyer_revenue_rub"] is not None
                )
                acct_profit_before = sum(
                    v["net_accrued"]
                    for (d, m, a), v in dataset["finance_acct_day"].items()
                    if d in day_set and m == mp and a == aid
                ) - sum(
                    v
                    for (d, m, a), v in dataset["cogs_acct_day"].items()
                    if d in day_set and m == mp and a == aid
                )
            else:
                base = sum(
                    v["buyer_revenue_rub"] or 0.0
                    for (d, m, a, p), v in dataset["sales_sku"].items()
                    if d in day_set
                    and (m, a, p) == sku_filter
                    and v["buyer_revenue_rub"] is not None
                )
                acct_profit_before = sum(
                    _f(v["profit_rub"])
                    for (d, m, a, p), v in dataset["profit_sku"].items()
                    if d in day_set and (m, a, p) == sku_filter
                )
            if base > 0.0 or acct_profit_before > 0.0:
                tax_total += float(
                    calculate_tax(
                        profile,
                        revenue_base=Decimal(str(base)),
                        profit_before_tax=Decimal(str(acct_profit_before)),
                    ).total_tax_rub
                )

        margin_after_tax: float | None
        if sku_filter is None:
            fin_days = dataset["fin_days"]
            fin_keys = dataset["fin_keys"]
            sales_keys = dataset["sales_keys"]
            missing_fin_day = False
            net_accrued_sum = 0.0
            cogs_sum = 0.0
            for d in day_set:
                day_sales_keys = [k for k in sales_keys if k[0] == d]
                day_cogs = sum(v for (dd, _m, _a), v in dataset["cogs_acct_day"].items() if dd == d)
                day_fin = sum(
                    v["net_accrued"]
                    for (dd, _m, _a), v in dataset["finance_acct_day"].items()
                    if dd == d
                )
                day_has_fin = d in fin_days and all(k in fin_keys for k in day_sales_keys)
                if day_has_fin or (day_cogs == 0.0 and not day_sales_keys):
                    net_accrued_sum += day_fin
                    cogs_sum += day_cogs
                else:
                    missing_fin_day = True
                    break
            if missing_fin_day:
                margin_after_tax = None
            else:
                margin_after_tax = _r2(
                    net_accrued_sum - cogs_sum - external_ad - self_buyout_extra - tax_total
                )
        else:
            sku_profit = sum(
                v["profit_rub"]
                for (d, mp, aid, pid), v in dataset["profit_sku"].items()
                if d in day_set and (mp, aid, pid) == sku_filter
            )
            sku_cogs = sum(
                v["cogs_rub"]
                for (d, mp, aid, pid), v in dataset["profit_sku"].items()
                if d in day_set and (mp, aid, pid) == sku_filter
            )
            mp, aid, _pid = sku_filter
            day_has_fin = all(
                (d, mp, aid) in dataset["fin_keys"]
                for d in day_set
                if (d, mp, aid) in dataset["sales_keys"]
            )
            if not day_has_fin and (sku_cogs != 0.0 or buyouts_qty > 0.0):
                margin_after_tax = None
            else:
                margin_after_tax = _r2(
                    sku_profit - internal_ad - external_ad - self_buyout_extra - tax_total
                )

        # Prorated plans across the window days
        plans: list[SalesPlanItem] = dataset["plans"]
        plan_orders_qty = 0.0
        plan_orders_rub = 0.0
        plan_revenue_rub = 0.0
        plan_margin_rub = 0.0
        plan_ad_spend_rub = 0.0

        days_by_month: dict[date, int] = defaultdict(int)
        for d_iso in days_list:
            days_by_month[date.fromisoformat(d_iso).replace(day=1)] += 1

        for pm, cnt in days_by_month.items():
            dim_days = calendar.monthrange(pm.year, pm.month)[1]
            ratio = cnt / float(dim_days)
            if sku_filter is None:
                mt = self._plan_totals_for_month(plans, pm, accounts)
                plan_orders_qty += mt["plan_orders_qty"] * ratio
                plan_orders_rub += mt["plan_orders_rub"] * ratio
                plan_revenue_rub += mt["plan_revenue_rub"] * ratio
                plan_margin_rub += mt["plan_margin_rub"] * ratio
                plan_ad_spend_rub += mt["plan_ad_spend_rub"] * ratio
            else:
                sp = self._sku_plan_map(plans, pm).get(sku_filter)
                if sp is not None:
                    plan_orders_qty += sp.plan_orders_qty * ratio
                    plan_orders_rub += sp.plan_orders_rub * ratio
                    plan_revenue_rub += sp.plan_revenue_rub * ratio
                    plan_margin_rub += sp.plan_margin_rub * ratio
                    plan_ad_spend_rub += sp.plan_ad_spend_rub * ratio

        margin_pct: float | None = None
        if margin_after_tax is not None and revenue_rub > 0.0:
            margin_pct = round((margin_after_tax / revenue_rub) * 100.0, 2)

        return {
            "date_from": win_from.isoformat(),
            "date_to": win_to.isoformat(),
            "days_count": len(days_list),
            "orders_qty": round(orders_qty),
            "orders_rub": _r2(orders_rub),
            "buyouts_qty": round(buyouts_qty),
            "revenue_rub": _r2(revenue_rub),
            "buyer_revenue_rub": _r2(buyer_rev_sum) if has_buyer else None,
            "organic_revenue_rub": _r2(organic_rev),
            "self_buyout_revenue_rub": _r2(self_buyout_rev),
            "internal_ad_rub": _r2(internal_ad),
            "external_ad_rub": _r2(external_ad),
            "total_ad_spend_rub": _r2(total_ad),
            "drr_orders_pct": drr_orders,
            "drr_buyouts_pct": drr_buyouts,
            "margin_after_tax_rub": margin_after_tax,
            "margin_pct": margin_pct,
            "plan_orders_qty": round(plan_orders_qty, 2),
            "plan_orders_rub": _r2(plan_orders_rub),
            "plan_revenue_rub": _r2(plan_revenue_rub),
            "plan_margin_rub": _r2(plan_margin_rub),
            "plan_ad_spend_rub": _r2(plan_ad_spend_rub),
        }

    # -- Monitoring Endpoint --------------------------------------------------------------

    def get_monitoring(
        self,
        *,
        as_of_date: date | None = None,
        marketplace: str | None = None,
        account_id: str | None = None,
    ) -> dict[str, Any]:
        ref_date = as_of_date or (datetime.now(_MSK).date() - timedelta(days=1))
        mp_norm = (marketplace or "all").strip().lower() or "all"
        aid_clean = (account_id or "").strip()

        accounts = self._resolve_accounts(marketplace, aid_clean)
        month_start = ref_date.replace(day=1)
        week_start = ref_date - timedelta(days=6)
        fetch_start = min(month_start, week_start)

        if not accounts:
            empty_pacing = compute_pacing(
                month_plan=0.0,
                fact_mtd=0.0,
                as_of_date=ref_date,
                plan_month=month_start,
            )
            return {
                "as_of_date": ref_date.isoformat(),
                "marketplace": mp_norm,
                "account_id": aid_clean,
                "windows": {
                    "yesterday": {
                        "date_from": ref_date.isoformat(),
                        "date_to": ref_date.isoformat(),
                        "days_count": 1,
                        "orders_qty": 0,
                        "orders_rub": 0.0,
                        "buyouts_qty": 0,
                        "revenue_rub": 0.0,
                        "buyer_revenue_rub": None,
                        "organic_revenue_rub": 0.0,
                        "self_buyout_revenue_rub": 0.0,
                        "internal_ad_rub": 0.0,
                        "external_ad_rub": 0.0,
                        "total_ad_spend_rub": 0.0,
                        "drr_orders_pct": None,
                        "drr_buyouts_pct": None,
                        "margin_after_tax_rub": 0.0,
                        "margin_pct": None,
                        "plan_orders_qty": 0.0,
                        "plan_orders_rub": 0.0,
                        "plan_revenue_rub": 0.0,
                        "plan_margin_rub": 0.0,
                        "plan_ad_spend_rub": 0.0,
                    },
                    "week": {
                        "date_from": week_start.isoformat(),
                        "date_to": ref_date.isoformat(),
                        "days_count": 7,
                        "orders_qty": 0,
                        "orders_rub": 0.0,
                        "buyouts_qty": 0,
                        "revenue_rub": 0.0,
                        "buyer_revenue_rub": None,
                        "organic_revenue_rub": 0.0,
                        "self_buyout_revenue_rub": 0.0,
                        "internal_ad_rub": 0.0,
                        "external_ad_rub": 0.0,
                        "total_ad_spend_rub": 0.0,
                        "drr_orders_pct": None,
                        "drr_buyouts_pct": None,
                        "margin_after_tax_rub": 0.0,
                        "margin_pct": None,
                        "plan_orders_qty": 0.0,
                        "plan_orders_rub": 0.0,
                        "plan_revenue_rub": 0.0,
                        "plan_margin_rub": 0.0,
                        "plan_ad_spend_rub": 0.0,
                    },
                    "month": {
                        "date_from": month_start.isoformat(),
                        "date_to": ref_date.isoformat(),
                        "days_count": (ref_date - month_start).days + 1,
                        "orders_qty": 0,
                        "orders_rub": 0.0,
                        "buyouts_qty": 0,
                        "revenue_rub": 0.0,
                        "buyer_revenue_rub": None,
                        "organic_revenue_rub": 0.0,
                        "self_buyout_revenue_rub": 0.0,
                        "internal_ad_rub": 0.0,
                        "external_ad_rub": 0.0,
                        "total_ad_spend_rub": 0.0,
                        "drr_orders_pct": None,
                        "drr_buyouts_pct": None,
                        "margin_after_tax_rub": 0.0,
                        "margin_pct": None,
                        "plan_orders_qty": 0.0,
                        "plan_orders_rub": 0.0,
                        "plan_revenue_rub": 0.0,
                        "plan_margin_rub": 0.0,
                        "plan_ad_spend_rub": 0.0,
                    },
                },
                "pacing": {**empty_pacing, "by_metric": {}},
                "inventory": {"stock_qty": 0.0, "stock_cost_rub": None, "turnover_days": None},
                "by_sku": [],
                "is_estimated": False,
                "data_status_reason": None,
                "finance_status": "complete",
                "source_coverage": {},
                "tax_status": "disabled",
            }

        dataset = self._load_dataset(
            date_from=fetch_start,
            date_to=ref_date,
            accounts=accounts,
            stock_as_of=ref_date,
            include_stocks=True,
            include_funnel=False,
            include_notes=False,
            include_plans=True,
        )

        win_yesterday = self._aggregate_window(
            dataset=dataset, accounts=accounts, win_from=ref_date, win_to=ref_date
        )
        win_week = self._aggregate_window(
            dataset=dataset, accounts=accounts, win_from=week_start, win_to=ref_date
        )
        win_month = self._aggregate_window(
            dataset=dataset, accounts=accounts, win_from=month_start, win_to=ref_date
        )

        month_plan_totals = self._plan_totals_for_month(dataset["plans"], month_start, accounts)
        rev_pacing = compute_pacing(
            month_plan=month_plan_totals["plan_revenue_rub"],
            fact_mtd=win_month["revenue_rub"],
            as_of_date=ref_date,
            plan_month=month_start,
        )
        orders_pacing = compute_pacing(
            month_plan=month_plan_totals["plan_orders_rub"],
            fact_mtd=win_month["orders_rub"],
            as_of_date=ref_date,
            plan_month=month_start,
        )
        margin_pacing = compute_pacing(
            month_plan=month_plan_totals["plan_margin_rub"],
            fact_mtd=win_month["margin_after_tax_rub"] or 0.0,
            as_of_date=ref_date,
            plan_month=month_start,
        )

        # Inventory summary
        stocks_sku = dataset["stocks_sku"]
        total_stock_qty = sum(v["stock_qty"] for v in stocks_sku.values())
        cost_vals = [
            v["stock_cost_rub"] for v in stocks_sku.values() if v["stock_cost_rub"] is not None
        ]
        total_stock_cost: float | None = (
            _r2(sum(cost_vals))
            if cost_vals and len(cost_vals) == len(stocks_sku)
            else (_r2(sum(cost_vals)) if cost_vals else None)
        )
        total_daily_sales = sum(v.get("avg_daily_sales", 0.0) for v in stocks_sku.values())
        total_turnover: float | None = (
            round(total_stock_qty / total_daily_sales, 1) if total_daily_sales > 0.0 else None
        )

        # By SKU breakdown
        sku_keys: set[tuple[str, str, str]] = set()
        for _d, mp, aid, pid in dataset["orders_sku"]:
            sku_keys.add((mp, aid, pid))
        for _d, mp, aid, pid in dataset["sales_sku"]:
            sku_keys.add((mp, aid, pid))
        for _d, mp, aid, pid in dataset["adj_sku"]:
            sku_keys.add((mp, aid, pid))
        for mp, aid, pid in stocks_sku:
            sku_keys.add((mp, aid, pid))
        sku_plan_map = self._sku_plan_map(dataset["plans"], month_start)
        for k in sku_plan_map:
            sku_keys.add(k)

        catalog = dataset["catalog"]
        # Keep the original iteration order within each SKU for all three windows.
        sku_indexes: dict[str, dict[tuple[str, str, str], dict[Any, Any]]] = {}
        for name in ("orders_sku", "sales_sku", "adj_sku", "ads_sku", "profit_sku"):
            index = sku_indexes[name] = {}
            for key, row in dataset[name].items():
                index.setdefault(key[1:], {})[key] = row

        by_sku: list[dict[str, Any]] = []
        for k in sorted(sku_keys):
            mp, aid, pid = k
            cat = catalog.get(k, {})
            sp = sku_plan_map.get(k)
            st_info = stocks_sku.get(k, {})
            sku_dataset = dataset | {name: idx.get(k, {}) for name, idx in sku_indexes.items()}
            sku_y = self._aggregate_window(
                dataset=sku_dataset,
                accounts=accounts,
                win_from=ref_date,
                win_to=ref_date,
                sku_filter=k,
            )
            sku_w = self._aggregate_window(
                dataset=sku_dataset,
                accounts=accounts,
                win_from=week_start,
                win_to=ref_date,
                sku_filter=k,
            )
            sku_m = self._aggregate_window(
                dataset=sku_dataset,
                accounts=accounts,
                win_from=month_start,
                win_to=ref_date,
                sku_filter=k,
            )
            sku_pacing = compute_pacing(
                month_plan=sp.plan_revenue_rub if sp else 0.0,
                fact_mtd=sku_m["revenue_rub"],
                as_of_date=ref_date,
                plan_month=month_start,
            )
            by_sku.append(
                {
                    "marketplace": mp,
                    "account_id": aid,
                    "product_id": pid,
                    "offer_id": cat.get("offer_id") or (sp.offer_id if sp else ""),
                    "title": cat.get("title") or "",
                    "image_url": cat.get("image_url") or "",
                    "yesterday": sku_y,
                    "week": sku_w,
                    "month": sku_m,
                    "pacing": sku_pacing,
                    "stock_qty": st_info.get("stock_qty", 0.0),
                    "stock_cost_rub": st_info.get("stock_cost_rub"),
                    "turnover_days": st_info.get("turnover_days"),
                    "plan_revenue_rub": sp.plan_revenue_rub if sp else 0.0,
                    "plan_margin_rub": sp.plan_margin_rub if sp else 0.0,
                    "plan_orders_qty": sp.plan_orders_qty if sp else 0,
                    "plan_orders_rub": sp.plan_orders_rub if sp else 0.0,
                    "competitor_ref_url": sp.competitor_ref_url if sp else "",
                    "competitor_monthly_qty": sp.competitor_monthly_qty if sp else 0,
                    "competitor_avg_check_rub": sp.competitor_avg_check_rub if sp else 0.0,
                }
            )

        by_sku.sort(
            key=lambda x: (x["month"]["revenue_rub"], x["month"]["orders_rub"]), reverse=True
        )
        coverage = self._compute_coverage(
            dataset=dataset,
            accounts=accounts,
            date_from=fetch_start,
            date_to=ref_date,
            is_sku_level=False,
        )

        return {
            "as_of_date": ref_date.isoformat(),
            "marketplace": mp_norm,
            "account_id": aid_clean,
            "windows": {
                "yesterday": win_yesterday,
                "week": win_week,
                "month": win_month,
            },
            "pacing": {
                **rev_pacing,
                "by_metric": {
                    "revenue": rev_pacing,
                    "orders_rub": orders_pacing,
                    "margin": margin_pacing,
                },
            },
            "inventory": {
                "stock_qty": _r2(total_stock_qty),
                "stock_cost_rub": total_stock_cost,
                "turnover_days": total_turnover,
            },
            "by_sku": by_sku,
            **coverage,
        }

    # -- Pulse Daily Matrix Endpoint ------------------------------------------------------

    def _empty_pulse_cell(self) -> dict[str, Any]:
        return {
            "orders_qty": 0,
            "orders_rub": 0.0,
            "plan_orders_qty_day": 0.0,
            "plan_orders_rub_day": 0.0,
            "avg_check_rub": None,
            "cancellations_qty": 0,
            "returns_qty": 0,
            "buyouts_qty": 0,
            "revenue_rub": 0.0,
            "buyer_revenue_rub": None,
            "organic_revenue_rub": 0.0,
            "self_buyout_revenue_rub": 0.0,
            "internal_ad_rub": 0.0,
            "external_ad_rub": 0.0,
            "total_ad_spend_rub": 0.0,
            "drr_orders_pct": None,
            "drr_buyouts_pct": None,
            "ad_impressions": None,
            "ad_clicks": None,
            "ad_carts": None,
            "ad_orders": None,
            "funnel_impressions": None,
            "funnel_views": None,
            "funnel_favorites": None,
            "funnel_clicks": None,
            "funnel_carts": None,
            "funnel_orders": None,
            "margin_after_tax_rub": 0.0,
            "stock_qty": None,
            "turnover_days": None,
            "notes": [],
        }

    def _finalize_cell_ratios(self, cell: dict[str, Any]) -> dict[str, Any]:
        orders_qty = cell["orders_qty"]
        orders_rub = cell["orders_rub"]
        buyouts_qty = cell["buyouts_qty"]
        revenue_rub = cell["revenue_rub"]
        organic_rev = revenue_rub - cell["self_buyout_revenue_rub"]
        cell["organic_revenue_rub"] = _r2(organic_rev)
        cell["orders_rub"] = _r2(orders_rub)
        cell["revenue_rub"] = _r2(revenue_rub)
        cell["self_buyout_revenue_rub"] = _r2(cell["self_buyout_revenue_rub"])
        cell["internal_ad_rub"] = _r2(cell["internal_ad_rub"])
        cell["external_ad_rub"] = _r2(cell["external_ad_rub"])
        cell["total_ad_spend_rub"] = _r2(cell["internal_ad_rub"] + cell["external_ad_rub"])
        cell["plan_orders_qty_day"] = round(cell["plan_orders_qty_day"], 2)
        cell["plan_orders_rub_day"] = _r2(cell["plan_orders_rub_day"])

        if orders_qty > 0 and orders_rub > 0.0:
            cell["avg_check_rub"] = _r2(orders_rub / orders_qty)
        elif buyouts_qty > 0 and revenue_rub > 0.0:
            cell["avg_check_rub"] = _r2(revenue_rub / buyouts_qty)
        else:
            cell["avg_check_rub"] = None

        cell["drr_orders_pct"] = drr_by_orders_pct(cell["total_ad_spend_rub"], orders_rub)
        cell["drr_buyouts_pct"] = drr_by_buyouts_pct(cell["total_ad_spend_rub"], organic_rev)
        if cell["buyer_revenue_rub"] is not None:
            cell["buyer_revenue_rub"] = _r2(cell["buyer_revenue_rub"])
        return cell

    def get_pulse(
        self,
        *,
        date_from: date,
        date_to: date,
        marketplace: str | None = None,
        account_id: str | None = None,
        group_by: GroupByMode = "sku",
    ) -> dict[str, Any]:
        mp_norm = (marketplace or "all").strip().lower() or "all"
        aid_clean = (account_id or "").strip()
        days = [
            (date_from + timedelta(days=i)).isoformat()
            for i in range((date_to - date_from).days + 1)
        ]

        accounts = self._resolve_accounts(marketplace, aid_clean)
        if not accounts:
            return {
                "date_from": date_from.isoformat(),
                "date_to": date_to.isoformat(),
                "marketplace": mp_norm,
                "account_id": aid_clean,
                "group_by": group_by,
                "days": days,
                "rows": [],
                "totals_by_day": {d: self._empty_pulse_cell() for d in days},
                "summary": self._empty_pulse_cell(),
                "notes_by_day": {d: [] for d in days},
                "is_estimated": False,
                "data_status_reason": None,
                "finance_status": "complete",
                "source_coverage": {},
                "tax_status": "disabled",
            }

        dataset = self._load_dataset(
            date_from=date_from,
            date_to=date_to,
            accounts=accounts,
            stock_as_of=date_to,
            include_stocks=True,
            include_funnel=True,
            include_notes=True,
            include_plans=True,
        )

        notes_by_day: dict[str, list[dict[str, Any]]] = {d: [] for d in days}
        for n in dataset["notes"]:
            nd = n["note_date"]
            if nd in notes_by_day:
                notes_by_day[nd].append(n)

        tax_profiles = self._tax_settings.resolve_many(accounts)
        catalog = dataset["catalog"]
        stocks_sku = dataset["stocks_sku"]
        stocks_day_sku = dataset["stocks_day_sku"]
        plans: list[SalesPlanItem] = dataset["plans"]

        # Collect entity keys depending on group_by
        if group_by == "account":
            entity_keys: list[tuple[str, str, str]] = [(mp, aid, "") for mp, aid in accounts]
        else:
            sku_set: set[tuple[str, str, str]] = set()
            for _d, mp, aid, pid in dataset["orders_sku"]:
                sku_set.add((mp, aid, pid))
            for _d, mp, aid, pid in dataset["sales_sku"]:
                sku_set.add((mp, aid, pid))
            for _d, mp, aid, pid in dataset["adj_sku"]:
                sku_set.add((mp, aid, pid))
            for _d, mp, aid, pid in dataset["funnel_sku"]:
                sku_set.add((mp, aid, pid))
            for _d, mp, aid, pid in dataset["ads_sku"]:
                sku_set.add((mp, aid, pid))
            for p in plans:
                if p.product_id:
                    sku_set.add((p.marketplace, p.account_id, p.product_id))
            entity_keys = sorted(sku_set)

        # Index per-day SKU or account facts cleanly
        sku_plans_by_month: dict[date, dict[tuple[str, str, str], SalesPlanItem]] = {}
        acct_plans_by_month: dict[date, dict[tuple[str, str], SalesPlanItem]] = {}
        for p in plans:
            if p.product_id:
                sku_plans_by_month.setdefault(p.plan_month, {})[
                    (p.marketplace, p.account_id, p.product_id)
                ] = p
            elif p.marketplace != "all" and p.account_id:
                acct_plans_by_month.setdefault(p.plan_month, {})[(p.marketplace, p.account_id)] = p

        # Build rows
        rows_out: list[dict[str, Any]] = []
        totals_by_day: dict[str, dict[str, Any]] = {d: self._empty_pulse_cell() for d in days}

        for entity_key in entity_keys:
            mp, aid, pid = entity_key
            cat = catalog.get((mp, aid, pid), {}) if pid else {}
            cells: dict[str, dict[str, Any]] = {}
            row_summary = self._empty_pulse_cell()
            summary_buyer_vals: list[float] = []
            summary_margin_vals: list[float] = []
            summary_margin_missing = False

            for day_iso in days:
                d_obj = date.fromisoformat(day_iso)
                pm = d_obj.replace(day=1)
                dim_days = float(calendar.monthrange(pm.year, pm.month)[1])
                cell = self._empty_pulse_cell()

                if group_by == "sku":
                    ord_d = dataset["orders_sku"].get((day_iso, mp, aid, pid))
                    if ord_d:
                        cell["orders_qty"] = _i(ord_d["orders_qty"])
                        cell["orders_rub"] = _f(ord_d["orders_rub"])
                        cell["cancellations_qty"] = _i(ord_d["cancellations_qty"])

                    sal_d = dataset["sales_sku"].get((day_iso, mp, aid, pid))
                    if sal_d:
                        cell["buyouts_qty"] = _i(sal_d["buyouts_qty"])
                        cell["revenue_rub"] = _f(sal_d["revenue_rub"])
                        cell["returns_qty"] = _i(sal_d["returns_qty"])
                        cell["buyer_revenue_rub"] = sal_d["buyer_revenue_rub"]

                    adj_d = dataset["adj_sku"].get((day_iso, mp, aid, pid))
                    extra_buyout_cost = 0.0
                    if adj_d:
                        cell["external_ad_rub"] = _f(adj_d["external_ad_rub"])
                        cell["self_buyout_revenue_rub"] = _f(adj_d["self_buyout_revenue_rub"])
                        extra_buyout_cost = _f(adj_d["self_buyout_extra_cost_rub"])

                    if mp == "wb":
                        cell["internal_ad_rub"] = 0.0
                        cell["ad_impressions"] = None
                        cell["ad_clicks"] = None
                        cell["ad_carts"] = None
                        cell["ad_orders"] = None
                    else:
                        ad_d = dataset["ads_sku"].get((day_iso, mp, aid, pid))
                        if ad_d:
                            cell["internal_ad_rub"] = _f(ad_d["cost_rub"])
                            cell["ad_impressions"] = _i(ad_d["impressions"])
                            cell["ad_clicks"] = _i(ad_d["clicks"])
                            cell["ad_carts"] = ad_d["carts"]
                            cell["ad_orders"] = _i(ad_d["orders"])
                        else:
                            cell["ad_impressions"] = 0
                            cell["ad_clicks"] = 0
                            cell["ad_carts"] = 0 if mp == "ym" else None
                            cell["ad_orders"] = 0

                    fun_d = dataset["funnel_sku"].get((day_iso, mp, aid, pid))
                    if fun_d:
                        cell["funnel_impressions"] = fun_d["impressions"]
                        cell["funnel_views"] = fun_d["views"]
                        cell["funnel_favorites"] = fun_d["favorites"] if mp == "wb" else None
                        cell["funnel_clicks"] = fun_d["clicks"]
                        cell["funnel_carts"] = fun_d["carts"]
                        cell["funnel_orders"] = (
                            fun_d["orders"] if fun_d["orders"] is not None else cell["orders_qty"]
                        )
                    else:
                        cell["funnel_favorites"] = None

                    sp = sku_plans_by_month.get(pm, {}).get((mp, aid, pid))
                    if sp is not None:
                        cell["plan_orders_qty_day"] = sp.plan_orders_qty / dim_days
                        cell["plan_orders_rub_day"] = sp.plan_orders_rub / dim_days

                    # Margin after tax for SKU/day
                    prof_d = dataset["profit_sku"].get((day_iso, mp, aid, pid))
                    sku_profit = _f(prof_d["profit_rub"]) if prof_d else 0.0
                    sku_cogs = _f(prof_d["cogs_rub"]) if prof_d else 0.0
                    sku_tax = 0.0
                    sku_profile = tax_profiles.get((mp, aid))
                    if (
                        sku_profile is not None
                        and sku_profile.is_active
                        and cell["buyer_revenue_rub"]
                    ):
                        sku_profit_before = (
                            sku_profit
                            - cell["internal_ad_rub"]
                            - cell["external_ad_rub"]
                            - extra_buyout_cost
                        )
                        sku_tax = float(
                            calculate_tax(
                                sku_profile,
                                revenue_base=Decimal(str(cell["buyer_revenue_rub"])),
                                profit_before_tax=Decimal(str(sku_profit_before)),
                            ).total_tax_rub
                        )
                    has_fin = (day_iso, mp, aid) in dataset["fin_keys"] or (
                        sku_cogs == 0.0 and cell["buyouts_qty"] == 0
                    )
                    if has_fin:
                        cell["margin_after_tax_rub"] = _r2(
                            sku_profit
                            - cell["internal_ad_rub"]
                            - cell["external_ad_rub"]
                            - extra_buyout_cost
                            - sku_tax
                        )
                    else:
                        cell["margin_after_tax_rub"] = None

                    st_day = stocks_day_sku.get((day_iso, mp, aid, pid))
                    st_info = stocks_sku.get((mp, aid, pid), {})
                    if st_day is not None:
                        cell["stock_qty"] = _r2(st_day)
                    elif day_iso == date_to.isoformat() and "stock_qty" in st_info:
                        cell["stock_qty"] = _r2(st_info["stock_qty"])
                    avg_sales = st_info.get("avg_daily_sales", 0.0)
                    if cell["stock_qty"] is not None and avg_sales > 0.0:
                        cell["turnover_days"] = round(cell["stock_qty"] / avg_sales, 1)

                else:
                    # group_by == "account": aggregate all SKUs for (mp, aid) on day_iso
                    for (d, m, a, _p), ord_d in dataset["orders_sku"].items():
                        if d == day_iso and m == mp and a == aid:
                            cell["orders_qty"] += _i(ord_d["orders_qty"])
                            cell["orders_rub"] += _f(ord_d["orders_rub"])
                            cell["cancellations_qty"] += _i(ord_d["cancellations_qty"])

                    buyer_acc = 0.0
                    has_buyer_acc = False
                    for (d, m, a, _p), sal_d in dataset["sales_sku"].items():
                        if d == day_iso and m == mp and a == aid:
                            cell["buyouts_qty"] += _i(sal_d["buyouts_qty"])
                            cell["revenue_rub"] += _f(sal_d["revenue_rub"])
                            cell["returns_qty"] += _i(sal_d["returns_qty"])
                            if sal_d["buyer_revenue_rub"] is not None:
                                buyer_acc += _f(sal_d["buyer_revenue_rub"])
                                has_buyer_acc = True
                    cell["buyer_revenue_rub"] = buyer_acc if has_buyer_acc else None

                    extra_buyout_cost = 0.0
                    for (d, m, a, _p), adj_d in dataset["adj_sku"].items():
                        if d == day_iso and m == mp and a == aid:
                            cell["external_ad_rub"] += _f(adj_d["external_ad_rub"])
                            cell["self_buyout_revenue_rub"] += _f(adj_d["self_buyout_revenue_rub"])
                            extra_buyout_cost += _f(adj_d["self_buyout_extra_cost_rub"])

                    ad_acc = dataset["ads_acct_day"].get((day_iso, mp, aid))
                    if ad_acc:
                        cell["internal_ad_rub"] = _f(ad_acc["cost_rub"])
                        cell["ad_impressions"] = _i(ad_acc["impressions"])
                        cell["ad_clicks"] = _i(ad_acc["clicks"])
                        cell["ad_carts"] = _i(ad_acc["carts"])
                        cell["ad_orders"] = _i(ad_acc["orders"])

                    f_imp = 0
                    f_has_imp = False
                    f_views = 0
                    f_has_views = False
                    f_fav = 0
                    f_has_fav = False
                    f_clicks = 0
                    f_carts = 0
                    f_orders = 0
                    for (d, m, a, _p), fun_d in dataset["funnel_sku"].items():
                        if d == day_iso and m == mp and a == aid:
                            if fun_d["impressions"] is not None:
                                f_imp += fun_d["impressions"]
                                f_has_imp = True
                            if fun_d["views"] is not None:
                                f_views += fun_d["views"]
                                f_has_views = True
                            if mp == "wb" and fun_d["favorites"] is not None:
                                f_fav += fun_d["favorites"]
                                f_has_fav = True
                            f_clicks += fun_d["clicks"] or 0
                            f_carts += fun_d["carts"] or 0
                            f_orders += fun_d["orders"] or 0
                    if f_has_imp or f_has_views or f_clicks or f_carts:
                        cell["funnel_impressions"] = f_imp if f_has_imp else None
                        cell["funnel_views"] = f_views if f_has_views else f_clicks
                        cell["funnel_favorites"] = f_fav if (mp == "wb" and f_has_fav) else None
                        cell["funnel_clicks"] = f_clicks
                        cell["funnel_carts"] = f_carts
                        cell["funnel_orders"] = f_orders if f_orders > 0 else cell["orders_qty"]

                    # Account plan: sum SKU plans for (mp, aid) else account-level plan
                    acct_sku_plans = [
                        p
                        for (pm2, a2, _pid2), p in sku_plans_by_month.get(pm, {}).items()
                        if pm2 == mp and a2 == aid
                    ]
                    if acct_sku_plans:
                        cell["plan_orders_qty_day"] = (
                            sum(p.plan_orders_qty for p in acct_sku_plans) / dim_days
                        )
                        cell["plan_orders_rub_day"] = (
                            sum(p.plan_orders_rub for p in acct_sku_plans) / dim_days
                        )
                    else:
                        ap = acct_plans_by_month.get(pm, {}).get((mp, aid))
                        if ap:
                            cell["plan_orders_qty_day"] = ap.plan_orders_qty / dim_days
                            cell["plan_orders_rub_day"] = ap.plan_orders_rub / dim_days

                    fin_acc = dataset["finance_acct_day"].get((day_iso, mp, aid))
                    cogs_acc = dataset["cogs_acct_day"].get((day_iso, mp, aid), 0.0)
                    has_fin = (day_iso, mp, aid) in dataset["fin_keys"] or (
                        cogs_acc == 0.0 and (day_iso, mp, aid) not in dataset["sales_keys"]
                    )
                    acc_tax = 0.0
                    acc_profile = tax_profiles.get((mp, aid))
                    if (
                        acc_profile is not None
                        and acc_profile.is_active
                        and cell["buyer_revenue_rub"]
                    ):
                        net_acc_pre = fin_acc["net_accrued"] if fin_acc else 0.0
                        acc_profit_before = (
                            net_acc_pre - cogs_acc - cell["external_ad_rub"] - extra_buyout_cost
                        )
                        acc_tax = float(
                            calculate_tax(
                                acc_profile,
                                revenue_base=Decimal(str(cell["buyer_revenue_rub"])),
                                profit_before_tax=Decimal(str(acc_profit_before)),
                            ).total_tax_rub
                        )
                    if has_fin:
                        net_acc = fin_acc["net_accrued"] if fin_acc else 0.0
                        cell["margin_after_tax_rub"] = _r2(
                            net_acc
                            - cogs_acc
                            - cell["external_ad_rub"]
                            - extra_buyout_cost
                            - acc_tax
                        )
                    else:
                        cell["margin_after_tax_rub"] = None

                    day_st = sum(
                        v
                        for (d, m, a, _p), v in stocks_day_sku.items()
                        if d == day_iso and m == mp and a == aid
                    )
                    if day_st > 0.0 or any(m == mp and a == aid for (m, a, _p) in stocks_sku):
                        cell["stock_qty"] = _r2(
                            day_st
                            if day_st > 0.0
                            else sum(
                                v["stock_qty"]
                                for (m, a, _p), v in stocks_sku.items()
                                if m == mp and a == aid
                            )
                        )
                        acc_vel = sum(
                            v.get("avg_daily_sales", 0.0)
                            for (m, a, _p), v in stocks_sku.items()
                            if m == mp and a == aid
                        )
                        if acc_vel > 0.0 and cell["stock_qty"] is not None:
                            cell["turnover_days"] = round(cell["stock_qty"] / acc_vel, 1)

                # Attach matching notes for this day & entity
                cell["notes"] = [
                    n
                    for n in notes_by_day[day_iso]
                    if n["marketplace"] in ("all", mp)
                    and n["account_id"] in ("", aid)
                    and (not pid or n["product_id"] in ("", pid))
                ]

                self._finalize_cell_ratios(cell)
                cells[day_iso] = cell

                # Accumulate into row_summary
                for int_k in ("orders_qty", "cancellations_qty", "returns_qty", "buyouts_qty"):
                    row_summary[int_k] += cell[int_k]
                for flt_k in (
                    "orders_rub",
                    "revenue_rub",
                    "self_buyout_revenue_rub",
                    "internal_ad_rub",
                    "external_ad_rub",
                    "plan_orders_qty_day",
                    "plan_orders_rub_day",
                ):
                    row_summary[flt_k] += cell[flt_k]
                if cell["buyer_revenue_rub"] is not None:
                    summary_buyer_vals.append(cell["buyer_revenue_rub"])
                if cell["margin_after_tax_rub"] is None:
                    summary_margin_missing = True
                else:
                    summary_margin_vals.append(cell["margin_after_tax_rub"])
                for opt_int_k in (
                    "ad_impressions",
                    "ad_clicks",
                    "ad_carts",
                    "ad_orders",
                    "funnel_impressions",
                    "funnel_views",
                    "funnel_favorites",
                    "funnel_clicks",
                    "funnel_carts",
                    "funnel_orders",
                ):
                    if cell[opt_int_k] is not None:
                        row_summary[opt_int_k] = (row_summary[opt_int_k] or 0) + cell[opt_int_k]
                if cell["stock_qty"] is not None:
                    row_summary["stock_qty"] = cell["stock_qty"]
                    row_summary["turnover_days"] = cell["turnover_days"]
                row_summary["notes"].extend(cell["notes"])

            row_summary["buyer_revenue_rub"] = (
                _r2(sum(summary_buyer_vals)) if summary_buyer_vals else None
            )
            row_summary["margin_after_tax_rub"] = (
                None if summary_margin_missing else _r2(sum(summary_margin_vals))
            )
            # Deduplicate notes in row_summary
            seen_nids: set[str] = set()
            dedup_notes: list[dict[str, Any]] = []
            for n in row_summary["notes"]:
                if n["note_id"] not in seen_nids:
                    seen_nids.add(n["note_id"])
                    dedup_notes.append(n)
            row_summary["notes"] = dedup_notes
            self._finalize_cell_ratios(row_summary)

            rows_out.append(
                {
                    "marketplace": mp,
                    "account_id": aid,
                    "product_id": pid,
                    "offer_id": cat.get("offer_id") or "",
                    "title": cat.get("title") or (aid if group_by == "account" else ""),
                    "image_url": cat.get("image_url") or "",
                    "cells": cells,
                    "summary": row_summary,
                }
            )

        # Build exact totals_by_day across accounts (using account-level ads & finance for parity)
        for day_iso in days:
            d_obj = date.fromisoformat(day_iso)
            pm = d_obj.replace(day=1)
            dim_days = float(calendar.monthrange(pm.year, pm.month)[1])
            tot = totals_by_day[day_iso]

            for r in rows_out:
                c = r["cells"][day_iso]
                for k in ("orders_qty", "cancellations_qty", "returns_qty", "buyouts_qty"):
                    tot[k] += c[k]
                for k in (
                    "orders_rub",
                    "revenue_rub",
                    "self_buyout_revenue_rub",
                    "external_ad_rub",
                ):
                    tot[k] += c[k]
                if c["buyer_revenue_rub"] is not None:
                    tot["buyer_revenue_rub"] = (tot["buyer_revenue_rub"] or 0.0) + c[
                        "buyer_revenue_rub"
                    ]
                for k in (
                    "funnel_impressions",
                    "funnel_views",
                    "funnel_favorites",
                    "funnel_clicks",
                    "funnel_carts",
                    "funnel_orders",
                ):
                    if c[k] is not None:
                        tot[k] = (tot[k] or 0) + c[k]
                if c["stock_qty"] is not None:
                    tot["stock_qty"] = (tot["stock_qty"] or 0.0) + c["stock_qty"]

            # Account-level internal ads & ad funnel for totals_by_day (includes WB mrt_ads_daily!)
            has_any_ad_acct = False
            for mp, aid in accounts:
                ad_acc = dataset["ads_acct_day"].get((day_iso, mp, aid))
                if ad_acc:
                    has_any_ad_acct = True
                    tot["internal_ad_rub"] += _f(ad_acc["cost_rub"])
                    tot["ad_impressions"] = (tot["ad_impressions"] or 0) + _i(ad_acc["impressions"])
                    tot["ad_clicks"] = (tot["ad_clicks"] or 0) + _i(ad_acc["clicks"])
                    tot["ad_carts"] = (tot["ad_carts"] or 0) + _i(ad_acc["carts"])
                    tot["ad_orders"] = (tot["ad_orders"] or 0) + _i(ad_acc["orders"])
            if not has_any_ad_acct and group_by == "sku":
                # Fallback to SKU ads if account summary had none
                for r in rows_out:
                    c = r["cells"][day_iso]
                    tot["internal_ad_rub"] += c["internal_ad_rub"]

            # Day plan totals
            mt = self._plan_totals_for_month(plans, pm, accounts)
            tot["plan_orders_qty_day"] = mt["plan_orders_qty"] / dim_days
            tot["plan_orders_rub_day"] = mt["plan_orders_rub"] / dim_days

            # Day finance-based margin after tax
            day_sales_keys = [k for k in dataset["sales_keys"] if k[0] == day_iso]
            day_cogs = sum(
                v for (dd, _m, _a), v in dataset["cogs_acct_day"].items() if dd == day_iso
            )
            day_fin = sum(
                v["net_accrued"]
                for (dd, _m, _a), v in dataset["finance_acct_day"].items()
                if dd == day_iso
            )
            day_extra_buyout = sum(
                v["self_buyout_extra_cost_rub"]
                for (dd, _m, _a, _p), v in dataset["adj_sku"].items()
                if dd == day_iso
            )
            day_tax = 0.0
            for mp, aid in accounts:
                day_profile = tax_profiles.get((mp, aid))
                if day_profile is not None and day_profile.is_active:
                    base = sum(
                        v["buyer_revenue_rub"] or 0.0
                        for (dd, m, a, _p), v in dataset["sales_sku"].items()
                        if dd == day_iso
                        and m == mp
                        and a == aid
                        and v["buyer_revenue_rub"] is not None
                    )
                    if base > 0.0:
                        mp_fin = (dataset["finance_acct_day"].get((day_iso, mp, aid)) or {}).get(
                            "net_accrued", 0.0
                        )
                        mp_cogs = dataset["cogs_acct_day"].get((day_iso, mp, aid), 0.0)
                        day_tax += float(
                            calculate_tax(
                                day_profile,
                                revenue_base=Decimal(str(base)),
                                profit_before_tax=Decimal(str(mp_fin - mp_cogs)),
                            ).total_tax_rub
                        )
            day_has_fin = day_iso in dataset["fin_days"] and all(
                k in dataset["fin_keys"] for k in day_sales_keys
            )
            if day_has_fin or (day_cogs == 0.0 and not day_sales_keys):
                tot["margin_after_tax_rub"] = _r2(
                    day_fin - day_cogs - tot["external_ad_rub"] - day_extra_buyout - day_tax
                )
            else:
                tot["margin_after_tax_rub"] = None

            if tot["stock_qty"] is not None:
                total_vel = sum(v.get("avg_daily_sales", 0.0) for v in stocks_sku.values())
                if total_vel > 0.0:
                    tot["turnover_days"] = round(tot["stock_qty"] / total_vel, 1)

            tot["notes"] = notes_by_day[day_iso]
            self._finalize_cell_ratios(tot)

        # Build overall summary from totals_by_day
        summary = self._empty_pulse_cell()
        tot_buyer_vals: list[float] = []
        tot_margin_vals: list[float] = []
        tot_margin_missing = False
        for day_iso in days:
            t = totals_by_day[day_iso]
            for k in ("orders_qty", "cancellations_qty", "returns_qty", "buyouts_qty"):
                summary[k] += t[k]
            for k in (
                "orders_rub",
                "revenue_rub",
                "self_buyout_revenue_rub",
                "internal_ad_rub",
                "external_ad_rub",
                "plan_orders_qty_day",
                "plan_orders_rub_day",
            ):
                summary[k] += t[k]
            if t["buyer_revenue_rub"] is not None:
                tot_buyer_vals.append(t["buyer_revenue_rub"])
            if t["margin_after_tax_rub"] is None:
                tot_margin_missing = True
            else:
                tot_margin_vals.append(t["margin_after_tax_rub"])
            for k in (
                "ad_impressions",
                "ad_clicks",
                "ad_carts",
                "ad_orders",
                "funnel_impressions",
                "funnel_views",
                "funnel_favorites",
                "funnel_clicks",
                "funnel_carts",
                "funnel_orders",
            ):
                if t[k] is not None:
                    summary[k] = (summary[k] or 0) + t[k]
            if t["stock_qty"] is not None:
                summary["stock_qty"] = t["stock_qty"]
                summary["turnover_days"] = t["turnover_days"]

        summary["buyer_revenue_rub"] = _r2(sum(tot_buyer_vals)) if tot_buyer_vals else None
        summary["margin_after_tax_rub"] = None if tot_margin_missing else _r2(sum(tot_margin_vals))
        summary["notes"] = dataset["notes"]
        self._finalize_cell_ratios(summary)

        rows_out.sort(
            key=lambda x: (x["summary"]["revenue_rub"], x["summary"]["orders_rub"]),
            reverse=True,
        )
        coverage = self._compute_coverage(
            dataset=dataset,
            accounts=accounts,
            date_from=date_from,
            date_to=date_to,
            is_sku_level=(group_by == "sku"),
        )

        return {
            "date_from": date_from.isoformat(),
            "date_to": date_to.isoformat(),
            "marketplace": mp_norm,
            "account_id": aid_clean,
            "group_by": group_by,
            "days": days,
            "rows": rows_out,
            "totals_by_day": totals_by_day,
            "summary": summary,
            "notes_by_day": notes_by_day,
            **coverage,
        }

    # -- Multi-Sheet XLSX Export ----------------------------------------------------------

    def export_xlsx(
        self,
        *,
        date_from: date,
        date_to: date,
        marketplace: str | None = None,
        account_id: str | None = None,
    ) -> bytes:
        monitoring = self.get_monitoring(
            as_of_date=date_to,
            marketplace=marketplace,
            account_id=account_id,
        )
        pulse = self.get_pulse(
            date_from=date_from,
            date_to=date_to,
            marketplace=marketplace,
            account_id=account_id,
            group_by="sku",
        )
        plans = self.list_plans(
            marketplace=marketplace,
            account_id=account_id,
        )

        # Filter plans to overlapping months [date_from..date_to]
        start_m = date_from.replace(day=1)
        end_m = date_to.replace(day=1)
        period_plans = [p for p in plans if start_m <= p.plan_month <= end_m]

        # Sheet 1: "Мониторинг"
        pacing = monitoring["pacing"]
        inv = monitoring["inventory"]
        win_y = monitoring["windows"]["yesterday"]
        win_w = monitoring["windows"]["week"]
        win_m = monitoring["windows"]["month"]
        mon_rows: list[list[Any]] = [
            ["Показатель", "Значение", "Вчера", "Неделя", "Месяц (MTD)"],
            ["Период отчёта", f"{date_from.isoformat()} — {date_to.isoformat()}", "", "", ""],
            ["Площадка", monitoring["marketplace"], "", "", ""],
            ["Кабинет", monitoring["account_id"] or "Все", "", "", ""],
            ["Статус финансов", monitoring["finance_status"], "", "", ""],
            ["Статус налогов", monitoring["tax_status"], "", "", ""],
            ["Налогообложение", monitoring.get("tax_label", "Без налога"), "", "", ""],
            ["План выручки месяца (₽)", pacing["month_plan"], "", "", ""],
            ["Факт выручки MTD (₽)", pacing["fact_mtd"], "", "", ""],
            ["Прошло месяца (%)", round(pacing["elapsed_ratio"] * 100.0, 2), "", "", ""],
            ["Выполнение плана (%)", round(pacing["plan_attainment"] * 100.0, 2), "", "", ""],
            ["Разрыв темпа (%)", round(pacing["pace_gap"] * 100.0, 2), "", "", ""],
            [
                "Требуемый дневной темп (₽/дн)",
                _xlsx_val(pacing["required_daily_pace"]),
                "",
                "",
                "",
            ],
            ["Осталось дней", pacing["remaining_days"], "", "", ""],
            ["Статус темпа", pacing["status"], "", "", ""],
            ["Остаток (шт)", inv["stock_qty"], "", "", ""],
            ["Стоимость остатка (₽)", _xlsx_val(inv["stock_cost_rub"]), "", "", ""],
            ["Оборачиваемость (дн)", _xlsx_val(inv["turnover_days"]), "", "", ""],
            [
                "Заказы (шт)",
                "",
                win_y["orders_qty"],
                win_w["orders_qty"],
                win_m["orders_qty"],
            ],
            [
                "Заказы (₽)",
                "",
                win_y["orders_rub"],
                win_w["orders_rub"],
                win_m["orders_rub"],
            ],
            [
                "Выкупы (шт)",
                "",
                win_y["buyouts_qty"],
                win_w["buyouts_qty"],
                win_m["buyouts_qty"],
            ],
            [
                "Выручка продавца (₽)",
                "",
                win_y["revenue_rub"],
                win_w["revenue_rub"],
                win_m["revenue_rub"],
            ],
            [
                "Органическая выручка (₽)",
                "",
                win_y["organic_revenue_rub"],
                win_w["organic_revenue_rub"],
                win_m["organic_revenue_rub"],
            ],
            [
                "Итого реклама (₽)",
                "",
                win_y["total_ad_spend_rub"],
                win_w["total_ad_spend_rub"],
                win_m["total_ad_spend_rub"],
            ],
            [
                "ДРР по заказам (%)",
                "",
                _xlsx_val(win_y["drr_orders_pct"]),
                _xlsx_val(win_w["drr_orders_pct"]),
                _xlsx_val(win_m["drr_orders_pct"]),
            ],
            [
                "ДРР по выкупам (%)",
                "",
                _xlsx_val(win_y["drr_buyouts_pct"]),
                _xlsx_val(win_w["drr_buyouts_pct"]),
                _xlsx_val(win_m["drr_buyouts_pct"]),
            ],
            [
                "Маржа после налога (₽)",
                "",
                _xlsx_val(win_y["margin_after_tax_rub"]),
                _xlsx_val(win_w["margin_after_tax_rub"]),
                _xlsx_val(win_m["margin_after_tax_rub"]),
            ],
        ]

        # Sheet 2: "План"
        plan_rows: list[list[Any]] = [
            [
                "Месяц",
                "Площадка",
                "Кабинет",
                "Артикул площадки",
                "Артикул продавца",
                "Группа SKU",
                "План маржи (₽)",
                "План ср. чека (₽)",
                "План % выкупа",
                "План маржинальности (%)",
                "План ДРР (%)",
                "План заказов (шт)",
                "План заказов (₽)",
                "План выручки (₽)",
                "План рекламы (₽)",
                "Ссылка на конкурента",
                "Продажи конкурента (шт/мес)",
                "Ср. чек конкурента (₽)",
            ]
        ]
        for p in period_plans:
            plan_rows.append(
                [
                    p.plan_month.isoformat(),
                    p.marketplace,
                    p.account_id or "Все",
                    p.product_id or "Весь кабинет",
                    p.offer_id or "—",
                    p.group_sku or "—",
                    p.plan_margin_rub,
                    p.plan_avg_check_rub,
                    p.plan_buyout_pct,
                    p.plan_margin_pct,
                    p.plan_drr_pct,
                    p.plan_orders_qty,
                    p.plan_orders_rub,
                    p.plan_revenue_rub,
                    p.plan_ad_spend_rub,
                    p.competitor_ref_url or "—",
                    p.competitor_monthly_qty,
                    p.competitor_avg_check_rub,
                ]
            )

        # Sheet 3: "РНП"
        rnp_rows: list[list[Any]] = [
            [
                "Дата",
                "Площадка",
                "Кабинет",
                "Артикул площадки",
                "Артикул продавца",
                "Название",
                "Заказы план (шт)",
                "Заказы факт (шт)",
                "Заказы план (₽)",
                "Заказы факт (₽)",
                "Ср. чек (₽)",
                "Отмены (шт)",
                "Возвраты (шт)",
                "Выкупы (шт)",
                "Выручка продавца (₽)",
                "Выручка покупателя (₽)",
                "Органическая выручка (₽)",
                "Выручка самовыкупов (₽)",
                "Внутренняя реклама (₽)",
                "Внешняя реклама (₽)",
                "Итого реклама (₽)",
                "ДРР по заказам (%)",
                "ДРР по выкупам (%)",
                "Показы рекламы",
                "Клики рекламы",
                "В корзину (реклама)",
                "Заказы (реклама)",
                "Показы воронки",
                "Просмотры карточки",
                "В избранное",
                "Клики воронки",
                "В корзину (воронка)",
                "Заказы (воронка)",
                "Маржа после налога (₽)",
                "Остаток (шт)",
                "Оборачиваемость (дн)",
                "Заметки",
            ]
        ]
        for row_obj in pulse["rows"]:
            mp = row_obj["marketplace"]
            aid = row_obj["account_id"]
            pid = row_obj["product_id"]
            oid = row_obj["offer_id"] or "—"
            title = row_obj["title"] or "—"
            fav_inapplicable = mp in ("ozon", "ym")
            for day_iso in pulse["days"]:
                c = row_obj["cells"][day_iso]
                notes_txt = "; ".join(n["title"] for n in c["notes"]) if c["notes"] else ""
                rnp_rows.append(
                    [
                        day_iso,
                        mp,
                        aid,
                        pid,
                        oid,
                        title,
                        c["plan_orders_qty_day"],
                        c["orders_qty"],
                        c["plan_orders_rub_day"],
                        c["orders_rub"],
                        _xlsx_val(c["avg_check_rub"]),
                        c["cancellations_qty"],
                        c["returns_qty"],
                        c["buyouts_qty"],
                        c["revenue_rub"],
                        _xlsx_val(c["buyer_revenue_rub"]),
                        c["organic_revenue_rub"],
                        c["self_buyout_revenue_rub"],
                        c["internal_ad_rub"],
                        c["external_ad_rub"],
                        c["total_ad_spend_rub"],
                        _xlsx_val(c["drr_orders_pct"]),
                        _xlsx_val(c["drr_buyouts_pct"]),
                        _xlsx_val(c["ad_impressions"], inapplicable=(mp == "wb")),
                        _xlsx_val(c["ad_clicks"], inapplicable=(mp == "wb")),
                        _xlsx_val(c["ad_carts"], inapplicable=(mp in ("wb", "ozon"))),
                        _xlsx_val(c["ad_orders"], inapplicable=(mp == "wb")),
                        _xlsx_val(c["funnel_impressions"]),
                        _xlsx_val(c["funnel_views"]),
                        _xlsx_val(c["funnel_favorites"], inapplicable=fav_inapplicable),
                        _xlsx_val(c["funnel_clicks"]),
                        _xlsx_val(c["funnel_carts"]),
                        _xlsx_val(c["funnel_orders"]),
                        _xlsx_val(c["margin_after_tax_rub"]),
                        _xlsx_val(c["stock_qty"]),
                        _xlsx_val(c["turnover_days"]),
                        notes_txt,
                    ]
                )

        # Sheet 4: "Гипотезы"
        hyp_rows: list[list[Any]] = [
            [
                "Дата",
                "Площадка",
                "Кабинет",
                "Артикул площадки",
                "Артикул продавца",
                "Тип",
                "Заголовок",
                "Гипотеза",
                "Результат",
                "Статус",
                "A/B удержание",
                "Начало A/B",
                "Конец A/B",
            ]
        ]
        all_notes: list[dict[str, Any]] = [
            n for day_iso in pulse["days"] for n in pulse["notes_by_day"].get(day_iso, [])
        ]
        for n in all_notes:
            hyp_rows.append(
                [
                    n["note_date"],
                    n["marketplace"],
                    n["account_id"] or "Все",
                    n["product_id"] or "Все",
                    n["offer_id"] or "—",
                    n["note_type"],
                    n["title"],
                    n["hypothesis_text"],
                    n["result_text"],
                    n["status"],
                    "Да" if n["ab_hold_enabled"] else "Нет",
                    _xlsx_val(n["ab_start_date"]),
                    _xlsx_val(n["ab_end_date"]),
                ]
            )

        sheets: list[tuple[str, list[list[Any]]]] = [
            ("Мониторинг", mon_rows),
            ("План", plan_rows),
            ("РНП", rnp_rows),
            ("Гипотезы", hyp_rows),
        ]

        try:
            from openpyxl import Workbook  # type: ignore[import-untyped]
            from openpyxl.styles import Font  # type: ignore[import-untyped]
        except ImportError:
            return _build_xlsx_stdlib(sheets)

        wb = Workbook()
        bold = Font(bold=True)
        for idx, (sheet_title, rows) in enumerate(sheets):
            ws = wb.active if idx == 0 else wb.create_sheet(sheet_title)
            assert ws is not None
            ws.title = sheet_title
            for row in rows:
                ws.append(row)
            for cell in ws[1]:
                cell.font = bold

        buf = io.BytesIO()
        wb.save(buf)
        return buf.getvalue()
