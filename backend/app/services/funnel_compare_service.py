"""Funnel period-over-period comparison ("До / После") across WB, Ozon, YM, and all."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any

import structlog
from app.services.tenancy import filter_active_accounts
from clickhouse_connect.driver import Client
from fastapi import HTTPException, status

LOGGER = structlog.get_logger(__name__)

MAX_COMPARE_PERIOD_DAYS = 366

_BASE_STEP_META: tuple[tuple[str, str, str], ...] = (
    ("impressions", "Показы", "count"),
    ("views", "Просмотры карточки", "count"),
    ("clicks", "Клики / переходы", "count"),
    ("favorites", "В избранное", "count"),
    ("carts", "В корзину", "count"),
    ("orders", "Заказы, шт", "count"),
    ("orders_rub", "Заказы, ₽", "rub"),
    ("buyouts", "Выкупы, шт", "count"),
    ("revenue", "Выручка выкупов, ₽", "rub"),
)

_DERIVED_STEP_META: tuple[tuple[str, str, str], ...] = (
    ("cr_click_to_cart", "CR клик → корзина", "percent"),
    ("cr_cart_to_order", "CR корзина → заказ", "percent"),
    ("cr_view_to_order", "CR просмотр → заказ", "percent"),
    ("buyout_pct", "Процент выкупа", "percent"),
)


@dataclass
class _ProductFilter:
    active: bool = False
    wb_nm_ids: set[int] = field(default_factory=set)
    wb_product_ids: set[str] = field(default_factory=set)
    wb_offer_ids: set[str] = field(default_factory=set)
    ozon_skus: set[str] = field(default_factory=set)
    ozon_product_ids: set[int] = field(default_factory=set)
    ozon_offer_ids: set[str] = field(default_factory=set)
    ym_product_ids: set[int] = field(default_factory=set)
    ym_offer_ids: set[str] = field(default_factory=set)
    ym_stg_product_ids: set[str] = field(default_factory=set)

    @property
    def all_product_ids(self) -> set[str]:
        return (
            self.wb_product_ids
            | {str(x) for x in self.wb_nm_ids}
            | self.ozon_skus
            | {str(x) for x in self.ozon_product_ids}
            | self.ym_stg_product_ids
            | {str(x) for x in self.ym_product_ids}
        )

    @property
    def all_offer_ids(self) -> set[str]:
        return self.wb_offer_ids | self.ozon_offer_ids | self.ym_offer_ids


@dataclass
class _MpPeriodMetrics:
    impressions: float | None = None
    views: float | None = None
    clicks: float | None = None
    favorites: float | None = None
    carts: float | None = None
    orders: float | None = None
    orders_rub: float | None = None
    buyouts: float | None = None
    revenue: float | None = None
    funnel_rows: int = 0
    imp_rows: int = 0
    order_rows: int = 0
    sales_rows: int = 0


def _pct_ratio(numerator: float | None, denominator: float | None) -> float | None:
    if numerator is None or denominator is None or denominator <= 0.0:
        return None
    return round((numerator / denominator) * 100.0, 2)


def _compute_deltas(
    value_a: float | None, value_b: float | None
) -> tuple[float | None, float | None]:
    if value_a is None or value_b is None:
        return None, None
    delta_abs = round(value_b - value_a, 2)
    if value_a == 0.0:
        return delta_abs, None
    delta_pct = round(((value_b - value_a) / abs(value_a)) * 100.0, 2)
    return delta_abs, delta_pct


def _round_opt(value: float | None) -> float | None:
    if value is None:
        return None
    return round(value, 2)


class FunnelCompareService:
    """Service comparing two funnel windows ("До / После") with attached product notes."""

    def __init__(self, ch: Client, organization_id: str) -> None:
        self._ch = ch
        self._org = organization_id

    def compare(
        self,
        *,
        period_a_from: date,
        period_a_to: date,
        period_b_from: date,
        period_b_to: date,
        marketplace: str | None = None,
        account_id: str | None = None,
        product_id: str | None = None,
        offer_id: str | None = None,
    ) -> dict[str, Any]:
        if period_a_from > period_a_to:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="period_a_from must be on or before period_a_to",
            )
        if period_b_from > period_b_to:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="period_b_from must be on or before period_b_to",
            )
        if (period_a_to - period_a_from).days > MAX_COMPARE_PERIOD_DAYS:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"period_a window must not exceed {MAX_COMPARE_PERIOD_DAYS} days",
            )
        if (period_b_to - period_b_from).days > MAX_COMPARE_PERIOD_DAYS:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"period_b window must not exceed {MAX_COMPARE_PERIOD_DAYS} days",
            )

        norm_mp = (marketplace or "all").strip().lower() or "all"
        norm_aid = (account_id or "").strip()
        norm_pid = (product_id or "").strip()
        norm_offer = (offer_id or "").strip()

        accounts = self._resolve_accounts(norm_mp, norm_aid)
        accounts_by_mp: dict[str, list[str]] = {"wb": [], "ozon": [], "ym": []}
        for mp_code, acc in accounts:
            if mp_code in accounts_by_mp:
                accounts_by_mp[mp_code].append(acc)

        if norm_mp in ("wb", "ozon", "ym"):
            active_mps = [norm_mp] if accounts_by_mp[norm_mp] else []
        else:
            active_mps = [m for m in ("wb", "ozon", "ym") if accounts_by_mp[m]]

        pf = self._resolve_product_filter(
            accounts=accounts,
            product_id=norm_pid,
            offer_id=norm_offer,
        )

        mp_a: dict[str, _MpPeriodMetrics] = {}
        mp_b: dict[str, _MpPeriodMetrics] = {}
        for mp_code in active_mps:
            mp_accounts = accounts_by_mp[mp_code]
            mp_a[mp_code] = self._query_mp_period(
                mp_code, mp_accounts, period_a_from, period_a_to, pf
            )
            mp_b[mp_code] = self._query_mp_period(
                mp_code, mp_accounts, period_b_from, period_b_to, pf
            )

        # Normalize cross-period applicability per marketplace:
        # e.g., if Ozon/YM funnel import rows are absent in BOTH periods, mark views/clicks/carts
        # /impressions as inapplicable (None) instead of misleading zeros; if present in at least
        # one period, keep 0.0 for the empty side so delta_abs/delta_pct remain informative.
        for mp_code in active_mps:
            ma, mb = mp_a[mp_code], mp_b[mp_code]
            if mp_code == "wb":
                if ma.imp_rows == 0 and mb.imp_rows == 0:
                    ma.impressions = None
                    mb.impressions = None
                else:
                    ma.impressions = ma.impressions or 0.0
                    mb.impressions = mb.impressions or 0.0
                ma.favorites = ma.favorites if ma.funnel_rows > 0 or mb.funnel_rows > 0 else None
                mb.favorites = mb.favorites if ma.funnel_rows > 0 or mb.funnel_rows > 0 else None
            elif mp_code == "ozon":
                ma.favorites = None
                mb.favorites = None
                if ma.funnel_rows == 0 and mb.funnel_rows == 0:
                    ma.impressions = None
                    mb.impressions = None
                    ma.views = None
                    mb.views = None
                    ma.clicks = None
                    mb.clicks = None
                    ma.carts = None
                    mb.carts = None
                else:
                    ma.impressions = ma.impressions or 0.0
                    mb.impressions = mb.impressions or 0.0
                    ma.views = ma.views or 0.0
                    mb.views = mb.views or 0.0
                    ma.clicks = ma.clicks or 0.0
                    mb.clicks = mb.clicks or 0.0
                    ma.carts = ma.carts or 0.0
                    mb.carts = mb.carts or 0.0
            elif mp_code == "ym":
                ma.favorites = None
                mb.favorites = None
                if ma.funnel_rows == 0 and mb.funnel_rows == 0:
                    ma.impressions = None
                    mb.impressions = None
                    ma.views = None
                    mb.views = None
                    ma.clicks = None
                    mb.clicks = None
                    ma.carts = None
                    mb.carts = None
                    ma.orders = 0.0
                    mb.orders = 0.0
                    ma.orders_rub = 0.0
                    mb.orders_rub = 0.0
                else:
                    ma.impressions = ma.impressions or 0.0
                    mb.impressions = mb.impressions or 0.0
                    ma.views = ma.views or 0.0
                    mb.views = mb.views or 0.0
                    ma.clicks = ma.clicks or 0.0
                    mb.clicks = mb.clicks or 0.0
                    ma.carts = ma.carts or 0.0
                    mb.carts = mb.carts or 0.0
                    ma.orders = ma.orders or 0.0
                    mb.orders = mb.orders or 0.0
                    ma.orders_rub = ma.orders_rub or 0.0
                    mb.orders_rub = mb.orders_rub or 0.0

        agg_a, agg_b, step_applicable, partial_steps = self._aggregate_steps(
            active_mps=active_mps, mp_a=mp_a, mp_b=mp_b
        )

        steps: list[dict[str, Any]] = []
        for key, label, unit in _BASE_STEP_META:
            va = _round_opt(agg_a[key]) if step_applicable[key] else None
            vb = _round_opt(agg_b[key]) if step_applicable[key] else None
            d_abs, d_pct = _compute_deltas(va, vb)
            steps.append(
                {
                    "step": key,
                    "label": label,
                    "unit": unit,
                    "value_a": va,
                    "value_b": vb,
                    "delta_abs": d_abs,
                    "delta_pct": d_pct,
                    "is_applicable": step_applicable[key],
                }
            )

        derived_a = {
            "cr_click_to_cart": _pct_ratio(agg_a["carts"], agg_a["clicks"]),
            "cr_cart_to_order": _pct_ratio(agg_a["orders"], agg_a["carts"]),
            "cr_view_to_order": _pct_ratio(agg_a["orders"], agg_a["views"]),
            "buyout_pct": _pct_ratio(agg_a["buyouts"], agg_a["orders"]),
        }
        derived_b = {
            "cr_click_to_cart": _pct_ratio(agg_b["carts"], agg_b["clicks"]),
            "cr_cart_to_order": _pct_ratio(agg_b["orders"], agg_b["carts"]),
            "cr_view_to_order": _pct_ratio(agg_b["orders"], agg_b["views"]),
            "buyout_pct": _pct_ratio(agg_b["buyouts"], agg_b["orders"]),
        }
        for key, label, unit in _DERIVED_STEP_META:
            va = derived_a[key]
            vb = derived_b[key]
            d_abs, d_pct = _compute_deltas(va, vb)
            is_app = va is not None or vb is not None
            steps.append(
                {
                    "step": key,
                    "label": label,
                    "unit": unit,
                    "value_a": va,
                    "value_b": vb,
                    "delta_abs": d_abs,
                    "delta_pct": d_pct,
                    "is_applicable": is_app,
                }
            )

        source_coverage = self._build_source_coverage(active_mps, mp_a, mp_b)
        is_estimated, data_status_reason, finance_status = self._build_status(
            norm_mp=norm_mp,
            active_mps=active_mps,
            mp_a=mp_a,
            mp_b=mp_b,
            partial_steps=partial_steps,
        )

        notes = self._load_notes(
            min_day=min(period_a_from, period_b_from),
            max_day=max(period_a_to, period_b_to),
            marketplace=norm_mp,
            account_id=norm_aid,
            pf=pf,
        )

        return {
            "marketplace": norm_mp,
            "account_id": norm_aid,
            "product_id": norm_pid or None,
            "offer_id": norm_offer or None,
            "period_a": {"from": period_a_from.isoformat(), "to": period_a_to.isoformat()},
            "period_b": {"from": period_b_from.isoformat(), "to": period_b_to.isoformat()},
            "steps": steps,
            "notes": notes,
            "is_estimated": is_estimated,
            "data_status_reason": data_status_reason,
            "finance_status": finance_status,
            "source_coverage": source_coverage,
            "tax_status": "disabled",
        }

    def _resolve_accounts(self, marketplace: str, account_id: str) -> list[tuple[str, str]]:
        params: dict[str, Any] = {
            "oid": self._org,
            "mp": "" if marketplace == "all" else marketplace,
            "aid": account_id,
        }
        try:
            rows = self._ch.query(
                "SELECT marketplace, account_id FROM dim_account FINAL"
                " WHERE organization_id = {oid:String}"
                " AND ({mp:String} = '' OR marketplace = {mp:String})"
                " AND ({aid:String} = '' OR account_id = {aid:String})"
                " ORDER BY marketplace, account_id",
                parameters=params,
            ).result_rows
        except Exception:
            LOGGER.warning("funnel_compare_resolve_accounts_failed", organization_id=self._org)
            return []
        raw = [(str(r[0]).lower(), str(r[1])) for r in rows]
        active = filter_active_accounts(self._ch, raw, self._org)
        return active if active else raw

    def _resolve_product_filter(
        self,
        *,
        accounts: list[tuple[str, str]],
        product_id: str,
        offer_id: str,
    ) -> _ProductFilter:
        pf = _ProductFilter(active=bool(product_id or offer_id))
        if not pf.active:
            return pf

        if product_id:
            pf.wb_product_ids.add(product_id)
            pf.ozon_skus.add(product_id)
            pf.ym_stg_product_ids.add(product_id)
            if product_id.isdigit():
                num = int(product_id)
                pf.wb_nm_ids.add(num)
                pf.ozon_product_ids.add(num)
                pf.ym_product_ids.add(num)

        if offer_id:
            pf.wb_offer_ids.add(offer_id)
            pf.ozon_offer_ids.add(offer_id)
            pf.ym_offer_ids.add(offer_id)

        if not accounts:
            return pf

        params: dict[str, Any] = {
            "accounts": accounts,
            "pid": product_id,
            "off_id": offer_id,
        }
        try:
            dp_rows = self._ch.query(
                "SELECT marketplace, product_id, nm_id, ozon_product_id, sku, offer_id"
                " FROM dim_product FINAL"
                " WHERE (marketplace, account_id) IN {accounts:Array(Tuple(String, String))}"
                " AND ("
                "   ({pid:String} != '' AND ("
                "     product_id = {pid:String}"
                "     OR toString(ifNull(nm_id, 0)) = {pid:String}"
                "     OR toString(ifNull(ozon_product_id, 0)) = {pid:String}"
                "     OR ifNull(sku, '') = {pid:String}"
                "   ))"
                "   OR ({off_id:String} != '' AND ifNull(offer_id, '') = {off_id:String})"
                " )",
                parameters=params,
            ).result_rows
            for mp_raw, prod_raw, nm_raw, oz_prod_raw, sku_raw, off_raw in dp_rows:
                mp_c = str(mp_raw).lower()
                prod_s = str(prod_raw or "")
                off_s = str(off_raw or "")
                if mp_c == "wb":
                    if prod_s:
                        pf.wb_product_ids.add(prod_s)
                        if prod_s.isdigit():
                            pf.wb_nm_ids.add(int(prod_s))
                    if nm_raw is not None and int(nm_raw) > 0:
                        pf.wb_nm_ids.add(int(nm_raw))
                    if off_s:
                        pf.wb_offer_ids.add(off_s)
                elif mp_c == "ozon":
                    if prod_s:
                        pf.ozon_skus.add(prod_s)
                    if sku_raw:
                        pf.ozon_skus.add(str(sku_raw))
                    if oz_prod_raw is not None and int(oz_prod_raw) > 0:
                        pf.ozon_product_ids.add(int(oz_prod_raw))
                    if off_s:
                        pf.ozon_offer_ids.add(off_s)
                elif mp_c == "ym":
                    if prod_s:
                        pf.ym_stg_product_ids.add(prod_s)
                        if prod_s.isdigit():
                            pf.ym_product_ids.add(int(prod_s))
                    if off_s:
                        pf.ym_offer_ids.add(off_s)
        except Exception:
            LOGGER.debug("funnel_compare_dim_product_lookup_skipped", organization_id=self._org)

        ym_accounts = [aid for mp_c, aid in accounts if mp_c == "ym"]
        if ym_accounts:
            try:
                ym_rows = self._ch.query(
                    "SELECT offer_id, market_sku FROM raw_ym_offer_mappings FINAL"
                    " WHERE account_id IN {ym_accounts:Array(String)}"
                    " AND ("
                    "   ({pid:String} != '' AND toString(market_sku) = {pid:String})"
                    "   OR ({off_id:String} != '' AND offer_id = {off_id:String})"
                    " )",
                    parameters={"ym_accounts": ym_accounts, "pid": product_id, "off_id": offer_id},
                ).result_rows
                for off_raw, msku_raw in ym_rows:
                    if off_raw:
                        pf.ym_offer_ids.add(str(off_raw))
                    if msku_raw is not None and int(msku_raw) > 0:
                        msku_i = int(msku_raw)
                        pf.ym_product_ids.add(msku_i)
                        pf.ym_stg_product_ids.add(str(msku_i))
            except Exception:
                LOGGER.debug("funnel_compare_ym_mapping_lookup_skipped", organization_id=self._org)

        return pf

    def _query_mp_period(
        self,
        mp: str,
        accounts: list[str],
        dfrom: date,
        dto: date,
        pf: _ProductFilter,
    ) -> _MpPeriodMetrics:
        if not accounts:
            return _MpPeriodMetrics()
        if mp == "wb":
            return self._query_wb_period(accounts, dfrom, dto, pf)
        if mp == "ozon":
            return self._query_ozon_period(accounts, dfrom, dto, pf)
        if mp == "ym":
            return self._query_ym_period(accounts, dfrom, dto, pf)
        return _MpPeriodMetrics()

    def _query_wb_period(
        self,
        accounts: list[str],
        dfrom: date,
        dto: date,
        pf: _ProductFilter,
    ) -> _MpPeriodMetrics:
        out = _MpPeriodMetrics()
        params: dict[str, Any] = {
            "accounts": accounts,
            "dfrom": dfrom,
            "dto": dto,
        }
        wb_filter = ""
        if pf.active:
            if not pf.wb_nm_ids:
                return out
            wb_filter = " AND nm_id IN {wb_nm_ids:Array(UInt64)}"
            params["wb_nm_ids"] = sorted(pf.wb_nm_ids)

        wb_sql = (
            "SELECT"
            " sum(open_card_count) AS open_cards,"
            " sum(add_to_wishlist) AS wishlist,"
            " sum(add_to_cart_count) AS carts,"
            " sum(orders_count) AS orders,"
            " sum(orders_sum_rub) AS orders_rub,"
            " sum(buyouts_count) AS buyouts,"
            " sum(buyouts_sum_rub) AS revenue,"
            " count() AS row_cnt"
            " FROM raw_wb_funnel_daily FINAL"
            " WHERE account_id IN {accounts:Array(String)}"
            f" AND day BETWEEN {{dfrom:Date}} AND {{dto:Date}}{wb_filter}"
        )
        rows = self._ch.query(wb_sql, parameters=params).result_rows
        if rows:
            r = rows[0]
            open_cards = float(r[0] or 0.0)
            out.views = open_cards
            out.clicks = open_cards
            out.favorites = float(r[1] or 0.0)
            out.carts = float(r[2] or 0.0)
            out.orders = float(r[3] or 0.0)
            out.orders_rub = float(r[4] or 0.0)
            out.buyouts = float(r[5] or 0.0)
            out.revenue = float(r[6] or 0.0)
            out.funnel_rows = int(r[7] or 0)
            out.order_rows = out.funnel_rows
            out.sales_rows = out.funnel_rows

        # Optional WB impressions imported via raw_ozon_funnel_import (marketplace = 'wb')
        imp_params: dict[str, Any] = {"accounts": accounts, "dfrom": dfrom, "dto": dto}
        imp_filter = ""
        if pf.active:
            imp_skus = sorted(pf.wb_product_ids | {str(x) for x in pf.wb_nm_ids})
            imp_filter = " AND sku IN {wb_imp_skus:Array(String)}"
            imp_params["wb_imp_skus"] = imp_skus
        try:
            imp_rows = self._ch.query(
                "SELECT sum(impressions) AS impressions, count() AS row_cnt"
                " FROM raw_ozon_funnel_import FINAL"
                " WHERE marketplace = 'wb'"
                " AND account_id IN {accounts:Array(String)}"
                f" AND day BETWEEN {{dfrom:Date}} AND {{dto:Date}}{imp_filter}",
                parameters=imp_params,
            ).result_rows
            if imp_rows and int(imp_rows[0][1] or 0) > 0:
                out.impressions = float(imp_rows[0][0] or 0.0)
                out.imp_rows = int(imp_rows[0][1] or 0)
        except Exception:
            LOGGER.debug("funnel_compare_wb_impressions_skipped", organization_id=self._org)

        return out

    def _query_ozon_period(
        self,
        accounts: list[str],
        dfrom: date,
        dto: date,
        pf: _ProductFilter,
    ) -> _MpPeriodMetrics:
        out = _MpPeriodMetrics(favorites=None)
        params: dict[str, Any] = {
            "accounts": accounts,
            "dfrom": dfrom,
            "dto": dto,
        }

        imp_filter = ""
        posting_filter = ""
        sales_filter = ""
        if pf.active:
            if not (pf.ozon_skus or pf.ozon_offer_ids or pf.ozon_product_ids):
                return out
            params["ozon_skus"] = sorted(pf.ozon_skus)
            params["ozon_offers"] = sorted(pf.ozon_offer_ids)
            params["ozon_pids"] = sorted(pf.ozon_product_ids)
            imp_filter = (
                " AND (sku IN {ozon_skus:Array(String)} OR offer_id IN {ozon_offers:Array(String)})"
            )
            posting_filter = (
                " WHERE (i.ozon_product_id IN {ozon_pids:Array(UInt64)}"
                " OR ifNull(i.offer_id, '') IN {ozon_offers:Array(String)})"
            )
            sales_filter = " AND product_id IN {ozon_skus:Array(String)}"

        imp_sql = (
            "SELECT sum(impressions) AS impressions, sum(clicks) AS clicks,"
            " sum(carts) AS carts, count() AS row_cnt"
            " FROM raw_ozon_funnel_import FINAL"
            " WHERE marketplace = 'ozon'"
            " AND account_id IN {accounts:Array(String)}"
            f" AND day BETWEEN {{dfrom:Date}} AND {{dto:Date}}{imp_filter}"
        )
        imp_rows = self._ch.query(imp_sql, parameters=params).result_rows
        if imp_rows and int(imp_rows[0][3] or 0) > 0:
            out.impressions = float(imp_rows[0][0] or 0.0)
            out.clicks = float(imp_rows[0][1] or 0.0)
            out.views = out.clicks
            out.carts = float(imp_rows[0][2] or 0.0)
            out.funnel_rows = int(imp_rows[0][3] or 0)

        postings_sql = (
            "WITH postings AS ("
            "  SELECT account_id, posting_number,"
            "    toDate(toDateTime(toString(argMax(created_at, ingested_at)), 'UTC'),"
            "      'Europe/Moscow') AS day"
            "  FROM raw_ozon_postings FINAL"
            "  WHERE account_id IN {accounts:Array(String)}"
            "  GROUP BY account_id, posting_number"
            "  HAVING day BETWEEN {dfrom:Date} AND {dto:Date}"
            "), items AS ("
            "  SELECT account_id, posting_number, ozon_product_id,"
            "    argMax(offer_id, ingested_at) AS offer_id,"
            "    argMax(quantity, ingested_at) AS quantity,"
            "    argMax(price, ingested_at) AS price"
            "  FROM raw_ozon_posting_items FINAL"
            "  WHERE account_id IN {accounts:Array(String)} AND ozon_product_id != 0"
            "  GROUP BY account_id, posting_number, ozon_product_id"
            ")"
            " SELECT"
            "  sum(toFloat64(i.quantity)) AS orders,"
            "  sum(toFloat64(i.quantity) * toFloat64(i.price)) AS orders_rub,"
            "  count() AS row_cnt"
            " FROM postings AS p"
            " INNER JOIN items AS i"
            "  ON p.account_id = i.account_id AND p.posting_number = i.posting_number"
            f"{posting_filter}"
        )
        ord_rows = self._ch.query(postings_sql, parameters=params).result_rows
        if ord_rows:
            out.orders = float(ord_rows[0][0] or 0.0)
            out.orders_rub = float(ord_rows[0][1] or 0.0)
            out.order_rows = int(ord_rows[0][2] or 0)

        sales_sql = (
            "SELECT"
            " sumIf(toFloat64(qty), is_return = 0 AND qty > 0) AS buyouts,"
            " sumIf(toFloat64(price_gross * qty), is_return = 0 AND qty > 0) AS revenue,"
            " count() AS row_cnt"
            " FROM stg_sales FINAL"
            " WHERE marketplace = 'ozon'"
            " AND account_id IN {accounts:Array(String)}"
            f" AND day BETWEEN {{dfrom:Date}} AND {{dto:Date}}{sales_filter}"
        )
        sls_rows = self._ch.query(sales_sql, parameters=params).result_rows
        if sls_rows:
            out.buyouts = float(sls_rows[0][0] or 0.0)
            out.revenue = float(sls_rows[0][1] or 0.0)
            out.sales_rows = int(sls_rows[0][2] or 0)

        return out

    def _query_ym_period(
        self,
        accounts: list[str],
        dfrom: date,
        dto: date,
        pf: _ProductFilter,
    ) -> _MpPeriodMetrics:
        out = _MpPeriodMetrics(favorites=None)
        params: dict[str, Any] = {
            "accounts": accounts,
            "dfrom": dfrom,
            "dto": dto,
        }
        ym_funnel_filter = ""
        ym_sales_filter = ""
        if pf.active:
            if not (pf.ym_product_ids or pf.ym_offer_ids or pf.ym_stg_product_ids):
                return out
            params["ym_pids"] = sorted(pf.ym_product_ids)
            params["ym_offers"] = sorted(pf.ym_offer_ids)
            params["ym_stg_pids"] = sorted(pf.ym_stg_product_ids)
            ym_funnel_filter = (
                " AND (product_id IN {ym_pids:Array(UInt64)}"
                " OR offer_id IN {ym_offers:Array(String)})"
            )
            ym_sales_filter = " AND product_id IN {ym_stg_pids:Array(String)}"

        # raw_ym_funnel.revenue reflects ordered revenue; realized buyout revenue comes from
        # stg_sales to keep orders_rub vs revenue semantics identical across WB, Ozon, and YM.
        ym_funnel_sql = (
            "SELECT sum(shows) AS impressions, sum(clicks) AS clicks,"
            " sum(to_cart) AS carts, sum(orders) AS orders,"
            " sum(revenue) AS orders_rub, count() AS row_cnt"
            " FROM raw_ym_funnel FINAL"
            " WHERE account_id IN {accounts:Array(String)}"
            f" AND day BETWEEN {{dfrom:Date}} AND {{dto:Date}}{ym_funnel_filter}"
        )
        f_rows = self._ch.query(ym_funnel_sql, parameters=params).result_rows
        if f_rows and int(f_rows[0][5] or 0) > 0:
            out.impressions = float(f_rows[0][0] or 0.0)
            out.clicks = float(f_rows[0][1] or 0.0)
            out.views = out.clicks
            out.carts = float(f_rows[0][2] or 0.0)
            out.orders = float(f_rows[0][3] or 0.0)
            out.orders_rub = float(f_rows[0][4] or 0.0)
            out.funnel_rows = int(f_rows[0][5] or 0)
            out.order_rows = out.funnel_rows

        sales_sql = (
            "SELECT"
            " sumIf(toFloat64(qty), is_return = 0 AND qty > 0) AS buyouts,"
            " sumIf(toFloat64(price_gross * qty), is_return = 0 AND qty > 0) AS revenue,"
            " count() AS row_cnt"
            " FROM stg_sales FINAL"
            " WHERE marketplace = 'ym'"
            " AND account_id IN {accounts:Array(String)}"
            f" AND day BETWEEN {{dfrom:Date}} AND {{dto:Date}}{ym_sales_filter}"
        )
        s_rows = self._ch.query(sales_sql, parameters=params).result_rows
        if s_rows:
            out.buyouts = float(s_rows[0][0] or 0.0)
            out.revenue = float(s_rows[0][1] or 0.0)
            out.sales_rows = int(s_rows[0][2] or 0)

        return out

    @staticmethod
    def _aggregate_steps(
        *,
        active_mps: list[str],
        mp_a: dict[str, _MpPeriodMetrics],
        mp_b: dict[str, _MpPeriodMetrics],
    ) -> tuple[dict[str, float | None], dict[str, float | None], dict[str, bool], list[str]]:
        agg_a: dict[str, float | None] = {}
        agg_b: dict[str, float | None] = {}
        applicable: dict[str, bool] = {}
        partial_steps: list[str] = []

        for key, label, _unit in _BASE_STEP_META:
            vals_a = [getattr(mp_a[m], key) for m in active_mps]
            vals_b = [getattr(mp_b[m], key) for m in active_mps]
            has_a = [v for v in vals_a if v is not None]
            has_b = [v for v in vals_b if v is not None]
            any_app = bool(has_a or has_b)
            applicable[key] = any_app
            if any_app:
                agg_a[key] = sum(has_a) if has_a else 0.0
                agg_b[key] = sum(has_b) if has_b else 0.0
                if len(active_mps) > 1 and (
                    len(has_a) < len(active_mps) or len(has_b) < len(active_mps)
                ):
                    partial_steps.append(label)
            else:
                agg_a[key] = None
                agg_b[key] = None

        return agg_a, agg_b, applicable, partial_steps

    @staticmethod
    def _build_source_coverage(
        active_mps: list[str],
        mp_a: dict[str, _MpPeriodMetrics],
        mp_b: dict[str, _MpPeriodMetrics],
    ) -> dict[str, Any]:
        coverage: dict[str, Any] = {}
        for mp_code in active_mps:
            ma, mb = mp_a[mp_code], mp_b[mp_code]
            if mp_code == "wb":
                coverage["wb"] = {
                    "funnel": "loaded" if (ma.funnel_rows + mb.funnel_rows) > 0 else "missing",
                    "impressions": "loaded" if (ma.imp_rows + mb.imp_rows) > 0 else "not_available",
                    "favorites": "loaded" if (ma.funnel_rows + mb.funnel_rows) > 0 else "missing",
                    "sales": "loaded" if (ma.sales_rows + mb.sales_rows) > 0 else "missing",
                }
            elif mp_code == "ozon":
                coverage["ozon"] = {
                    "funnel": "loaded" if (ma.funnel_rows + mb.funnel_rows) > 0 else "missing",
                    "orders": "loaded" if (ma.order_rows + mb.order_rows) > 0 else "missing",
                    "favorites": "not_applicable",
                    "sales": "loaded" if (ma.sales_rows + mb.sales_rows) > 0 else "missing",
                }
            elif mp_code == "ym":
                coverage["ym"] = {
                    "funnel": "loaded" if (ma.funnel_rows + mb.funnel_rows) > 0 else "missing",
                    "orders": "loaded" if (ma.order_rows + mb.order_rows) > 0 else "missing",
                    "favorites": "not_applicable",
                    "sales": "loaded" if (ma.sales_rows + mb.sales_rows) > 0 else "missing",
                }
        return coverage

    @staticmethod
    def _build_status(
        *,
        norm_mp: str,
        active_mps: list[str],
        mp_a: dict[str, _MpPeriodMetrics],
        mp_b: dict[str, _MpPeriodMetrics],
        partial_steps: list[str],
    ) -> tuple[bool, str | None, str]:
        if not active_mps:
            return True, "Нет подключённых кабинетов для выбранного фильтра", "missing"

        reasons: list[str] = []
        is_estimated = False
        has_missing = False

        if partial_steps and norm_mp == "all":
            is_estimated = True
            reasons.append(
                f"Метрики ({', '.join(partial_steps)}) доступны не на всех площадках; "
                "агрегация выполнена по доступным источникам"
            )

        for mp_code in active_mps:
            ma, mb = mp_a[mp_code], mp_b[mp_code]
            if mp_code == "ozon" and (ma.funnel_rows + mb.funnel_rows) == 0:
                is_estimated = True
                has_missing = True
                reasons.append("Нет импортированной воронки показов/кликов/корзин для Ozon")
            if mp_code == "ym" and (ma.funnel_rows + mb.funnel_rows) == 0:
                is_estimated = True
                has_missing = True
                reasons.append("Нет данных воронки Яндекс Маркета за выбранные периоды")
            if mp_code == "wb" and (ma.funnel_rows + mb.funnel_rows) == 0:
                has_missing = True
                reasons.append("Нет данных воронки WB за выбранные периоды")

        if has_missing and all(
            (mp_a[m].funnel_rows + mp_b[m].funnel_rows + mp_a[m].sales_rows + mp_b[m].sales_rows)
            == 0
            for m in active_mps
        ):
            finance_status = "missing"
        elif has_missing or is_estimated:
            finance_status = "partial" if has_missing else "complete"
        else:
            finance_status = "complete"

        reason_str = "; ".join(dict.fromkeys(reasons)) if reasons else None
        return is_estimated, reason_str, finance_status

    def _load_notes(
        self,
        *,
        min_day: date,
        max_day: date,
        marketplace: str,
        account_id: str,
        pf: _ProductFilter,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {
            "oid": self._org,
            "min_d": min_day,
            "max_d": max_day,
            "mp": marketplace,
            "aid": account_id,
        }
        sql = (
            "SELECT note_id, note_date, note_type, title, status,"
            " marketplace, account_id, product_id, offer_id"
            " FROM dim_product_notes FINAL"
            " WHERE organization_id = {oid:String}"
            " AND is_deleted = 0"
            " AND note_date BETWEEN {min_d:Date} AND {max_d:Date}"
            " AND ({mp:String} = 'all' OR marketplace IN ('all', {mp:String}))"
            " AND ({aid:String} = '' OR account_id IN ('', {aid:String}))"
            " ORDER BY note_date ASC, note_id ASC"
        )
        try:
            rows = self._ch.query(sql, parameters=params).result_rows
        except Exception:
            LOGGER.debug("funnel_compare_notes_query_skipped", organization_id=self._org)
            return []

        matched_pids = pf.all_product_ids
        matched_offers = pf.all_offer_ids
        notes: list[dict[str, Any]] = []
        for r in rows:
            n_pid = str(r[7] or "")
            n_off = str(r[8] or "")
            if pf.active and (n_pid or n_off):
                pid_ok = bool(n_pid and n_pid in matched_pids)
                off_ok = bool(n_off and n_off in matched_offers)
                if not (pid_ok or off_ok):
                    continue
            notes.append(
                {
                    "note_id": str(r[0]),
                    "note_date": str(r[1]),
                    "note_type": str(r[2]),
                    "title": str(r[3]),
                    "status": str(r[4]),
                    "marketplace": str(r[5]),
                    "account_id": str(r[6] or ""),
                    "product_id": n_pid,
                    "offer_id": n_off,
                }
            )
        return notes
