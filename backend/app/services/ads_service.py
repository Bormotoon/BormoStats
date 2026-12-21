"""Unified advertising & promotion analytics service with full WB/Ozon/YM parity."""

from __future__ import annotations

import contextlib
import io
import json
import zipfile
from collections import defaultdict
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any
from xml.sax.saxutils import escape as xml_escape

import clickhouse_connect
import structlog
from app.db.ch import PARTITION_LOCAL_FINAL
from app.services.query_cache import QueryCache

LOGGER = structlog.get_logger(__name__)

ZERO = Decimal("0")
ONE_HUNDRED = Decimal("100")
ONE_THOUSAND = Decimal("1000")
Q2 = Decimal("0.01")
FORMULA_TOLERANCE = Decimal("0.01")

ROMI_REASON = "Не рассчитывается без подтверждённой маржи атрибутированных продаж"
OFFERS_REAL_COST_REASON = (
    "На уровне SKU отсутствует фактический расход (realCost); расчётный cost не подставляется"
)
WB_OFFERS_NA_REASON = "Детализация рекламных расходов по SKU не предоставляется API WB"
NON_YM_SERVICES_NA_REASON = (
    "Детализация услуг продвижения (united-marketplace-services) не применима для данной площадки"
)
NO_SHOWS_REASON = "Нет показов (знаменатель = 0)"
NO_CLICKS_REASON = "Нет кликов (знаменатель = 0)"
NO_REVENUE_REASON = "Нет данных о рекламной выручке (стоимость заказов = 0)"
NO_REAL_COST_REASON = "Отсутствует фактический расход (realCost)"

SOURCE_META: dict[str, tuple[str, str, list[str]]] = {
    "ym_ads": (
        "ym",
        "Реклама ЯМ (shows-boost)",
        ["tasks.ym_collect.ym_ads_backfill_days", "tasks.ym_collect.ym_ads"],
    ),
    "ym_marketplace_services": (
        "ym",
        "Услуги ЯМ (united-marketplace-services)",
        ["tasks.ym_collect.ym_marketplace_services_collect"],
    ),
    "wb_ads": (
        "wb",
        "Реклама WB Продвижение",
        ["tasks.wb_collect.wb_ads_daily", "tasks.wb_collect.wb_ads"],
    ),
    "ozon_ads": (
        "ozon",
        "Реклама Ozon Performance",
        ["tasks.ozon_collect.ozon_ads_daily", "tasks.ozon_collect.ozon_ads"],
    ),
}

_SERVICE_SHEETS = ("boost_impressions", "boost_sales", "reviews")


def _dec(value: Any) -> Decimal:
    if value is None or isinstance(value, bool):
        return ZERO
    if isinstance(value, Decimal):
        return value
    try:
        s = str(value).strip().replace(",", ".")
        if not s:
            return ZERO
        return Decimal(s)
    except InvalidOperation, ValueError:
        return ZERO


def _dec_opt(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value
    s = str(value).strip().replace(",", ".")
    if not s:
        return None
    try:
        return Decimal(s)
    except InvalidOperation, ValueError:
        return None


def _q2(value: Decimal) -> Decimal:
    return value.quantize(Q2, rounding=ROUND_HALF_UP)


def _to_float(value: Decimal | None) -> float | None:
    if value is None:
        return None
    return float(_q2(value))


def _to_iso_date(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    s = str(value).strip()
    if not s or s.startswith("1970-01-01") or s.startswith("0000-00-00"):
        return None
    return s[:10]


def _parse_date(value: Any) -> date | None:
    iso = _to_iso_date(value)
    if not iso:
        return None
    try:
        return date.fromisoformat(iso)
    except ValueError:
        return None


def _compute_ratio_metrics(
    shows: int,
    clicks: int,
    real_cost: Decimal | None,
    ordered_amount: Decimal,
) -> dict[str, Any]:
    """Compute ratio metrics strictly from summed totals (never average row percentages)."""
    ctr_pct: float | None = None
    ctr_reason: str | None = None
    if shows > 0:
        ctr_pct = float(_q2((Decimal(clicks) / Decimal(shows)) * ONE_HUNDRED))
    else:
        ctr_reason = NO_SHOWS_REASON

    cpc_rub: float | None = None
    cpc_reason: str | None = None
    if real_cost is None:
        cpc_reason = NO_REAL_COST_REASON
    elif clicks > 0:
        cpc_rub = float(_q2(real_cost / Decimal(clicks)))
    else:
        cpc_reason = NO_CLICKS_REASON

    cpm_rub: float | None = None
    cpm_reason: str | None = None
    if real_cost is None:
        cpm_reason = NO_REAL_COST_REASON
    elif shows > 0:
        cpm_rub = float(_q2((real_cost / Decimal(shows)) * ONE_THOUSAND))
    else:
        cpm_reason = NO_SHOWS_REASON

    drr_orders_pct: float | None = None
    drr_reason: str | None = None
    if real_cost is None:
        drr_reason = NO_REAL_COST_REASON
    elif ordered_amount > ZERO:
        drr_orders_pct = float(_q2((real_cost / ordered_amount) * ONE_HUNDRED))
    else:
        drr_reason = NO_REVENUE_REASON

    roas: float | None = None
    roas_reason: str | None = None
    if real_cost is None:
        roas_reason = NO_REAL_COST_REASON
    elif real_cost > ZERO:
        roas = float(_q2(ordered_amount / real_cost))
    else:
        roas_reason = "Нулевой фактический расход (знаменатель = 0)"

    return {
        "ctr_pct": ctr_pct,
        "ctr_reason": ctr_reason,
        "cpc_rub": cpc_rub,
        "cpc_reason": cpc_reason,
        "cpm_rub": cpm_rub,
        "cpm_reason": cpm_reason,
        "drr_orders_pct": drr_orders_pct,
        "drr_reason": drr_reason,
        "roas": roas,
        "roas_reason": roas_reason,
        "romi": None,
        "romi_reason": ROMI_REASON,
    }


def _map_run_status(raw_status: str) -> str:
    norm = (raw_status or "").strip().lower()
    if norm in {"success", "completed", "ok"}:
        return "completed"
    if norm in {"failed", "error"}:
        return "failed"
    if norm in {"partial", "rate_limited", "running", "queued"}:
        return norm
    return "not_run"


def _col_letter(col_idx: int) -> str:
    """Convert 1-based column index to Excel column letters (A, B, ..., Z, AA, ...)."""
    result = ""
    n = col_idx
    while n > 0:
        n, rem = divmod(n - 1, 26)
        result = chr(65 + rem) + result
    return result


def _sanitize_xml_text(text: str) -> str:
    return "".join(
        ch
        for ch in text
        if ch in ("\t", "\n", "\r") or 0x20 <= ord(ch) <= 0xD7FF or 0xE000 <= ord(ch) <= 0xFFFD
    )


def _build_xlsx_stdlib(sheets: list[tuple[str, list[list[Any]]]]) -> bytes:
    """Build a valid multi-sheet OOXML .xlsx archive using only Python stdlib."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        sheet_overrides = "".join(
            f'<Override PartName="/xl/worksheets/sheet{i}.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.'
            'spreadsheetml.worksheet+xml"/>'
            for i in range(1, len(sheets) + 1)
        )
        content_types = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" '
            'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.'
            'spreadsheetml.sheet.main+xml"/>'
            f"{sheet_overrides}"
            "</Types>"
        )
        zf.writestr("[Content_Types].xml", content_types.encode("utf-8"))

        root_rels = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/'
            'officeDocument" Target="xl/workbook.xml"/>'
            "</Relationships>"
        )
        zf.writestr("_rels/.rels", root_rels.encode("utf-8"))

        wb_sheets = "".join(
            f'<sheet name="{xml_escape(_sanitize_xml_text(title[:31]))}" '
            f'sheetId="{i}" r:id="rId{i}"/>'
            for i, (title, _rows) in enumerate(sheets, start=1)
        )
        workbook_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            f"<sheets>{wb_sheets}</sheets>"
            "</workbook>"
        )
        zf.writestr("xl/workbook.xml", workbook_xml.encode("utf-8"))

        wb_rels_items = "".join(
            f'<Relationship Id="rId{i}" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
            f'Target="worksheets/sheet{i}.xml"/>'
            for i in range(1, len(sheets) + 1)
        )
        wb_rels = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f"{wb_rels_items}"
            "</Relationships>"
        )
        zf.writestr("xl/_rels/workbook.xml.rels", wb_rels.encode("utf-8"))

        for i, (_title, rows) in enumerate(sheets, start=1):
            row_parts: list[str] = []
            for r_idx, row in enumerate(rows, start=1):
                cell_parts: list[str] = []
                for c_idx, val in enumerate(row, start=1):
                    ref = f"{_col_letter(c_idx)}{r_idx}"
                    if val is None:
                        continue
                    if isinstance(val, bool):
                        cell_parts.append(f'<c r="{ref}" t="b"><v>{1 if val else 0}</v></c>')
                    elif isinstance(val, (int, float, Decimal)):
                        cell_parts.append(f'<c r="{ref}" t="n"><v>{val}</v></c>')
                    else:
                        txt = xml_escape(_sanitize_xml_text(str(val)))
                        cell_parts.append(
                            f'<c r="{ref}" t="inlineStr"><is><t xml:space="preserve">'
                            f"{txt}</t></is></c>"
                        )
                row_parts.append(f'<row r="{r_idx}">{"".join(cell_parts)}</row>')
            ws_xml = (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                f"<sheetData>{''.join(row_parts)}</sheetData>"
                "</worksheet>"
            )
            zf.writestr(f"xl/worksheets/sheet{i}.xml", ws_xml.encode("utf-8"))
    return buf.getvalue()


class AdsService:
    """Service providing unified advertising overview, reconciliation, and Excel export."""

    def __init__(
        self,
        client: clickhouse_connect.driver.Client,
        cache: QueryCache | None = None,
    ) -> None:
        self._ch = client
        self._cache = cache
        self._column_cache: dict[str, set[str]] = {}

    def _table_columns(self, table_name: str) -> set[str]:
        if table_name in self._column_cache:
            return self._column_cache[table_name]
        try:
            rows = self._ch.query(
                "SELECT name FROM system.columns"
                " WHERE database = currentDatabase() AND table = {tbl:String}",
                parameters={"tbl": table_name},
            ).result_rows
            cols = {str(r[0]) for r in rows}
        except Exception:
            cols = set()
        self._column_cache[table_name] = cols
        return cols

    def _query_named(
        self,
        sql: str,
        parameters: dict[str, Any] | None = None,
        *,
        settings: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        res = self._ch.query(sql, parameters=parameters or {}, settings=settings)
        return [dict(zip(res.column_names, row, strict=True)) for row in res.result_rows]

    def _resolve_accounts(
        self,
        organization_id: str,
        marketplace: str,
        account_id: str,
    ) -> list[tuple[str, str]]:
        mp = (marketplace or "").strip().lower()
        aid = (account_id or "").strip()
        try:
            rows = self._ch.query(
                "SELECT marketplace, account_id FROM dim_account FINAL"
                " WHERE organization_id = {oid:String}"
                " AND ({mp:String} = '' OR marketplace = {mp:String})"
                " AND ({aid:String} = '' OR account_id = {aid:String})"
                " ORDER BY marketplace, account_id",
                parameters={"oid": organization_id, "mp": mp, "aid": aid},
            ).result_rows
            return [(str(r[0]).lower(), str(r[1])) for r in rows]
        except Exception:
            LOGGER.warning("ads_resolve_accounts_failed", organization_id=organization_id)
            return []

    def overview(
        self,
        *,
        organization_id: str,
        date_from: date,
        date_to: date,
        marketplace: str = "",
        account_id: str = "",
        fulfillment_model: str = "",
        attribution_type: str = "CLICKS",
    ) -> dict[str, Any]:
        mp = (marketplace or "").strip().lower()
        aid = (account_id or "").strip()
        fmodel = (fulfillment_model or "").strip().upper()
        attr = (attribution_type or "CLICKS").strip().upper()
        if attr not in {"CLICKS", "SHOWS"}:
            attr = "CLICKS"

        cache_params = {
            "organization_id": organization_id,
            "marketplace": mp,
            "account_id": aid,
            "fulfillment_model": fmodel,
            "date_from": date_from.isoformat(),
            "date_to": date_to.isoformat(),
            "attribution_type": attr,
        }

        def compute() -> list[dict[str, Any]]:
            return [
                self._compute_overview(
                    organization_id=organization_id,
                    date_from=date_from,
                    date_to=date_to,
                    marketplace=mp,
                    account_id=aid,
                    fulfillment_model=fmodel,
                    attribution_type=attr,
                )
            ]

        if self._cache is None:
            return compute()[0]
        rows = self._cache.get_or_compute("ads.overview:v1", cache_params, compute)
        return rows[0]

    def _compute_overview(
        self,
        *,
        organization_id: str,
        date_from: date,
        date_to: date,
        marketplace: str,
        account_id: str,
        fulfillment_model: str,
        attribution_type: str,
    ) -> dict[str, Any]:
        accounts = self._resolve_accounts(organization_id, marketplace, account_id)
        ym_accounts = [a for m, a in accounts if m == "ym"]
        wb_ozon_accounts = [(m, a) for m, a in accounts if m in {"wb", "ozon"}]
        wb_accounts = [a for m, a in accounts if m == "wb"]
        ozon_accounts = [a for m, a in accounts if m == "ozon"]

        is_shop_level = bool(account_id) or bool(fulfillment_model)
        level = "shop" if is_shop_level else "cabinet"

        # 1. Campaigns
        campaigns: list[dict[str, Any]] = []
        ym_shows_boost_daily: dict[tuple[str, str, str], Decimal] = defaultdict(lambda: ZERO)
        if marketplace in ("", "ym") and ym_accounts:
            ym_campaigns, ym_shows_boost_daily = self._load_ym_campaigns(
                ym_accounts, date_from, date_to, attribution_type
            )
            campaigns.extend(ym_campaigns)
        if marketplace in ("", "wb", "ozon") and wb_ozon_accounts:
            campaigns.extend(
                self._load_wb_ozon_campaigns(
                    organization_id, marketplace, account_id, date_from, date_to
                )
            )

        # Campaign totals
        camp_shows = sum(int(c["shows"]) for c in campaigns)
        camp_clicks = sum(int(c["clicks"]) for c in campaigns)
        camp_carts = sum(int(c["cart_additions"]) for c in campaigns)
        camp_orders = sum(int(c["orders"]) for c in campaigns)
        camp_ordered_amount = sum((_dec(c["ordered_amount"]) for c in campaigns), ZERO)
        camp_real_cost = sum((_dec(c["real_cost"]) for c in campaigns), ZERO)
        camp_calc_cost = sum((_dec(c["calculated_cost"]) for c in campaigns), ZERO)
        camp_bonuses = sum((_dec(c["cost_bonuses"]) for c in campaigns), ZERO)
        camp_has_real_cost = any(c.get("real_cost") is not None for c in campaigns)
        camp_real_cost_opt = camp_real_cost if camp_has_real_cost or not campaigns else None
        camp_metrics = _compute_ratio_metrics(
            camp_shows, camp_clicks, camp_real_cost_opt, camp_ordered_amount
        )

        # 2. Offers / SKU
        offers_block = self._load_offers(
            marketplace=marketplace,
            ym_accounts=ym_accounts,
            ozon_accounts=ozon_accounts,
            wb_accounts=wb_accounts,
            date_from=date_from,
            date_to=date_to,
            attribution_type=attribution_type,
        )

        # 3. Services (YM united-marketplace-services)
        services_block, ym_svc_impressions_daily = self._load_services(
            marketplace=marketplace,
            ym_accounts=ym_accounts,
            date_from=date_from,
            date_to=date_to,
            level=level,
            account_id=account_id,
            fulfillment_model=fulfillment_model,
        )

        # 4. Reconciliation (YM shows-boost vs boost_impressions ONLY) + Date discrepancies
        reconciliation = self._build_reconciliation(
            marketplace=marketplace,
            ym_shows_boost_daily=ym_shows_boost_daily,
            ym_svc_impressions_daily=ym_svc_impressions_daily,
            services_block=services_block,
        )
        date_discrepancies = self._build_date_discrepancies(
            marketplace=marketplace,
            ym_accounts=ym_accounts,
            date_from=date_from,
            date_to=date_to,
            services_block=services_block,
        )

        # 5. Sources status
        sources_status = self._load_sources_status(
            marketplace=marketplace,
            accounts=accounts,
            campaigns=campaigns,
            services_block=services_block,
            date_from=date_from,
            date_to=date_to,
        )

        # 6. Summary
        non_ym_real_cost = sum(
            (_dec(c["real_cost"]) for c in campaigns if c.get("marketplace") != "ym"),
            ZERO,
        )
        ym_real_cost = sum(
            (_dec(c["real_cost"]) for c in campaigns if c.get("marketplace") == "ym"),
            ZERO,
        )
        svc_totals_after = ZERO
        svc_joint_promo_discount = ZERO
        svc_promo_bonuses = ZERO
        svc_before_discount_net_bonuses = ZERO
        cabinet_common_rub = ZERO
        shop_attributed_rub = ZERO
        has_ym_services = False
        if services_block.get("applicable"):
            shows_totals = services_block["shows"]["totals"]
            sales_totals = services_block["sales"]["totals"]
            reviews_totals = services_block["reviews"]["totals"]

            shows_after = _dec(shows_totals["cost_after_discounts"])
            sales_after = _dec(sales_totals["cost_after_discounts"])
            reviews_after = _dec(reviews_totals["cost_after_discounts"])
            cabinet_common_rub = _dec(services_block["cabinet_common_expenses"]["amount_rub"])
            shop_attributed_rub = _dec(services_block["shop_attributed_after_discounts_rub"])
            svc_totals_after = shows_after + sales_after + reviews_after

            svc_joint_promo_discount = (
                _dec(shows_totals["joint_promo_discount"])
                + _dec(sales_totals["joint_promo_discount"])
                + _dec(reviews_totals["discount"])
            )
            svc_promo_bonuses = (
                _dec(shows_totals["promo_bonuses"])
                + _dec(sales_totals["promo_bonuses"])
                + _dec(reviews_totals["promo_bonuses"])
            )
            svc_before_discount_net_bonuses = (
                _dec(shows_totals["control_before_discount_net_bonuses"])
                + _dec(sales_totals["control_before_discount_net_bonuses"])
                + reviews_after
                + _dec(reviews_totals["discount"])
            )
            has_ym_services = bool(
                shows_totals["rows_count"] > 0
                or sales_totals["rows_count"] > 0
                or reviews_totals["rows_count"] > 0
            )

        if marketplace in {"wb", "ozon"}:
            payable_cash_cost_rub = _to_float(camp_real_cost)
        elif marketplace == "ym":
            payable_cash_cost_rub = _to_float(svc_totals_after if has_ym_services else ym_real_cost)
        else:
            payable_cash_cost_rub = _to_float(
                non_ym_real_cost + (svc_totals_after if has_ym_services else ym_real_cost)
            )

        summary: dict[str, Any] = {
            "level": level,
            "shows": camp_shows,
            "clicks": camp_clicks,
            "cart_additions": camp_carts,
            "orders": camp_orders,
            "ordered_amount": _to_float(camp_ordered_amount),
            "real_cost": _to_float(camp_real_cost),
            "calculated_cost": _to_float(camp_calc_cost),
            "cost_bonuses": _to_float(camp_bonuses),
            "payable_cash_cost_rub": payable_cash_cost_rub,
            "services_after_discounts_rub": _to_float(svc_totals_after)
            if services_block.get("applicable")
            else None,
            "services_joint_promo_discount_rub": _to_float(svc_joint_promo_discount)
            if services_block.get("applicable")
            else None,
            "services_promo_bonuses_rub": _to_float(svc_promo_bonuses)
            if services_block.get("applicable")
            else None,
            "services_before_discount_net_bonuses_rub": _to_float(svc_before_discount_net_bonuses)
            if services_block.get("applicable")
            else None,
            "shop_attributed_after_discounts_rub": _to_float(shop_attributed_rub)
            if services_block.get("applicable") and level == "shop"
            else None,
            "cabinet_common_expenses_rub": _to_float(cabinet_common_rub)
            if services_block.get("applicable") and level == "shop"
            else None,
            "unallocated_rub": _to_float(cabinet_common_rub)
            if services_block.get("applicable") and level == "shop"
            else None,
            **camp_metrics,
        }

        return {
            "filters": {
                "organization_id": organization_id,
                "date_from": date_from.isoformat(),
                "date_to": date_to.isoformat(),
                "marketplace": marketplace,
                "account_id": account_id,
                "fulfillment_model": fulfillment_model,
                "attribution_type": attribution_type,
                "level": level,
            },
            "summary": summary,
            "campaigns": campaigns,
            "offers": offers_block,
            "services": services_block,
            "reconciliation": reconciliation,
            "date_discrepancies": date_discrepancies,
            "sources_status": sources_status,
        }

    def _load_ym_campaigns(
        self,
        ym_accounts: list[str],
        date_from: date,
        date_to: date,
        attribution_type: str,
    ) -> tuple[list[dict[str, Any]], dict[tuple[str, str, str], Decimal]]:
        cols = self._table_columns("raw_ym_ads")
        has_attr = "attribution_type" in cols
        has_biz = "business_id" in cols
        has_shop = "shop_id" in cols
        has_attr_lvl = "attribution_level" in cols
        has_calc = "calculated_cost" in cols
        has_carts = "cart_additions" in cols
        has_cash = "cost_cash_rub" in cols
        has_bonus = "cost_bonuses" in cols
        has_promo = "promo_type" in cols

        attr_filter = ""
        if has_attr:
            if attribution_type == "CLICKS":
                attr_filter = " AND (attribution_type = {attr:String} OR attribution_type = '')"
            else:
                attr_filter = " AND attribution_type = {attr:String}"

        select_parts = [
            "account_id",
            "day",
            "campaign_id",
            "business_id" if has_biz else "'' AS business_id",
            "shop_id" if has_shop else "'' AS shop_id",
            "attribution_level" if has_attr_lvl else "'business' AS attribution_level",
            "attribution_type" if has_attr else f"'{attribution_type}' AS attribution_type",
            "promo_type" if has_promo else "'shows-boost' AS promo_type",
            "sum(impressions) AS shows",
            "sum(clicks) AS clicks",
            "sum(cart_additions) AS cart_additions" if has_carts else "0 AS cart_additions",
            "sum(orders) AS orders",
            "sum(revenue) AS ordered_amount",
            (
                "sum(if(cost_cash_rub = 0 AND cost_bonuses = 0 AND cost > 0, cost, cost_cash_rub))"
                " AS real_cost"
                if has_cash and has_bonus
                else "sum(cost) AS real_cost"
            ),
            "sum(calculated_cost) AS calculated_cost" if has_calc else "0 AS calculated_cost",
            "sum(cost_bonuses) AS cost_bonuses" if has_bonus else "0 AS cost_bonuses",
        ]
        sql = (
            f"SELECT {', '.join(select_parts)} "
            "FROM raw_ym_ads FINAL "
            "WHERE account_id IN {accounts:Array(String)} "
            "AND day BETWEEN {date_from:Date} AND {date_to:Date}"
            f"{attr_filter} "
            "GROUP BY account_id, day, campaign_id, business_id, shop_id, "
            "attribution_level, attribution_type, promo_type "
            "ORDER BY day, campaign_id"
        )
        items: list[dict[str, Any]] = []
        shows_boost_daily: dict[tuple[str, str, str], Decimal] = defaultdict(lambda: ZERO)
        try:
            rows = self._query_named(
                sql,
                {
                    "accounts": ym_accounts,
                    "date_from": date_from,
                    "date_to": date_to,
                    "attr": attribution_type,
                },
                settings=PARTITION_LOCAL_FINAL,
            )
        except Exception:
            LOGGER.warning("ads_load_ym_campaigns_failed", accounts=ym_accounts)
            return items, shows_boost_daily

        for r in rows:
            day_str = _to_iso_date(r.get("day")) or ""
            shows = int(r.get("shows") or 0)
            clicks = int(r.get("clicks") or 0)
            carts = int(r.get("cart_additions") or 0)
            orders = int(r.get("orders") or 0)
            ordered_amount = _dec(r.get("ordered_amount"))
            real_cost = _dec(r.get("real_cost"))
            calc_cost = _dec(r.get("calculated_cost"))
            bonuses = _dec(r.get("cost_bonuses"))
            promo_type = str(r.get("promo_type") or "shows-boost")
            biz_id = str(r.get("business_id") or "")
            cid = str(r.get("campaign_id") or "")
            if promo_type in {"boost", "shows-boost", "shows_boost"}:
                shows_boost_daily[(biz_id, cid, day_str)] += real_cost

            metrics = _compute_ratio_metrics(shows, clicks, real_cost, ordered_amount)
            items.append(
                {
                    "marketplace": "ym",
                    "account_id": str(r.get("account_id") or ""),
                    "business_id": biz_id,
                    "shop_id": str(r.get("shop_id") or ""),
                    "day": day_str,
                    "campaign_id": cid,
                    "attribution_level": str(r.get("attribution_level") or "business"),
                    "attribution_type": str(r.get("attribution_type") or attribution_type),
                    "promo_type": promo_type,
                    "shows": shows,
                    "clicks": clicks,
                    "cart_additions": carts,
                    "orders": orders,
                    "ordered_amount": _to_float(ordered_amount),
                    "real_cost": _to_float(real_cost),
                    "calculated_cost": _to_float(calc_cost),
                    "cost_bonuses": _to_float(bonuses),
                    **metrics,
                }
            )
        return items, shows_boost_daily

    def _load_wb_ozon_campaigns(
        self,
        organization_id: str,
        marketplace: str,
        account_id: str,
        date_from: date,
        date_to: date,
    ) -> list[dict[str, Any]]:
        cols = self._table_columns("mrt_ads_daily")
        has_biz = "business_id" in cols
        has_shop = "shop_id" in cols
        has_attr_lvl = "attribution_level" in cols
        has_attr_type = "attribution_type" in cols
        has_calc = "calculated_cost" in cols
        has_carts = "cart_additions" in cols
        has_cash = "cost_cash_rub" in cols
        has_bonus = "cost_bonuses" in cols
        has_promo = "promo_type" in cols

        mp_list = [marketplace] if marketplace in {"wb", "ozon"} else ["wb", "ozon"]
        select_parts = [
            "a.marketplace AS marketplace",
            "a.account_id AS account_id",
            "a.day AS day",
            "a.campaign_id AS campaign_id",
            "a.business_id AS business_id" if has_biz else "'' AS business_id",
            "a.shop_id AS shop_id" if has_shop else "'' AS shop_id",
            "a.attribution_level AS attribution_level"
            if has_attr_lvl
            else "'shop' AS attribution_level",
            "a.attribution_type AS attribution_type" if has_attr_type else "'' AS attribution_type",
            "a.promo_type AS promo_type" if has_promo else "'' AS promo_type",
            "sum(a.impressions) AS shows",
            "sum(a.clicks) AS clicks",
            "sum(a.cart_additions) AS cart_additions" if has_carts else "0 AS cart_additions",
            "sum(a.orders) AS orders",
            "sum(a.revenue) AS ordered_amount",
            (
                "sum(if(a.cost_cash_rub = 0 AND a.cost_bonuses = 0 AND a.cost > 0, "
                "a.cost, a.cost_cash_rub)) AS real_cost"
                if has_cash and has_bonus
                else "sum(a.cost) AS real_cost"
            ),
            "sum(a.calculated_cost) AS calculated_cost" if has_calc else "0 AS calculated_cost",
            "sum(a.cost_bonuses) AS cost_bonuses" if has_bonus else "0 AS cost_bonuses",
        ]
        sql = (
            f"SELECT {', '.join(select_parts)} "
            "FROM mrt_ads_daily AS a FINAL "
            "WHERE a.day BETWEEN {date_from:Date} AND {date_to:Date} "
            "AND a.marketplace IN {mps:Array(String)} "
            "AND ({aid:String} = '' OR a.account_id = {aid:String}) "
            "AND (a.marketplace, a.account_id) IN ("
            "  SELECT marketplace, account_id FROM dim_account FINAL"
            "  WHERE organization_id = {oid:String}"
            ") "
            "GROUP BY marketplace, account_id, day, campaign_id, business_id, shop_id, "
            "attribution_level, attribution_type, promo_type "
            "ORDER BY day, marketplace, campaign_id"
        )
        items: list[dict[str, Any]] = []
        try:
            rows = self._query_named(
                sql,
                {
                    "oid": organization_id,
                    "mps": mp_list,
                    "aid": account_id,
                    "date_from": date_from,
                    "date_to": date_to,
                },
                settings=PARTITION_LOCAL_FINAL,
            )
        except Exception:
            LOGGER.warning("ads_load_wb_ozon_campaigns_failed", organization_id=organization_id)
            return items

        for r in rows:
            shows = int(r.get("shows") or 0)
            clicks = int(r.get("clicks") or 0)
            carts = int(r.get("cart_additions") or 0)
            orders = int(r.get("orders") or 0)
            ordered_amount = _dec(r.get("ordered_amount"))
            real_cost = _dec(r.get("real_cost"))
            calc_cost = _dec(r.get("calculated_cost"))
            bonuses = _dec(r.get("cost_bonuses"))
            metrics = _compute_ratio_metrics(shows, clicks, real_cost, ordered_amount)
            items.append(
                {
                    "marketplace": str(r.get("marketplace") or ""),
                    "account_id": str(r.get("account_id") or ""),
                    "business_id": str(r.get("business_id") or ""),
                    "shop_id": str(r.get("shop_id") or ""),
                    "day": _to_iso_date(r.get("day")) or "",
                    "campaign_id": str(r.get("campaign_id") or ""),
                    "attribution_level": str(r.get("attribution_level") or "shop"),
                    "attribution_type": str(r.get("attribution_type") or ""),
                    "promo_type": str(r.get("promo_type") or ""),
                    "shows": shows,
                    "clicks": clicks,
                    "cart_additions": carts,
                    "orders": orders,
                    "ordered_amount": _to_float(ordered_amount),
                    "real_cost": _to_float(real_cost),
                    "calculated_cost": _to_float(calc_cost),
                    "cost_bonuses": _to_float(bonuses),
                    **metrics,
                }
            )
        return items

    def _load_offers(
        self,
        *,
        marketplace: str,
        ym_accounts: list[str],
        ozon_accounts: list[str],
        wb_accounts: list[str],
        date_from: date,
        date_to: date,
        attribution_type: str,
    ) -> dict[str, Any]:
        if marketplace == "wb":
            return {
                "applicable": False,
                "reason": WB_OFFERS_NA_REASON,
                "note": None,
                "items": [],
            }

        items: list[dict[str, Any]] = []
        notes: list[str] = []

        if marketplace in ("", "ym") and ym_accounts:
            ym_items, ym_note = self._load_ym_offers(
                ym_accounts, date_from, date_to, attribution_type
            )
            items.extend(ym_items)
            if ym_note:
                notes.append(ym_note)

        if marketplace in ("", "ozon") and ozon_accounts:
            ozon_items = self._load_ozon_offers(ozon_accounts, date_from, date_to)
            items.extend(ozon_items)

        if marketplace == "" and wb_accounts and not items:
            notes.append(WB_OFFERS_NA_REASON)

        return {
            "applicable": True,
            "reason": None,
            "note": " ".join(notes) if notes else None,
            "items": items,
        }

    def _load_ym_offers(
        self,
        ym_accounts: list[str],
        date_from: date,
        date_to: date,
        attribution_type: str,
    ) -> tuple[list[dict[str, Any]], str | None]:
        cols = self._table_columns("raw_ym_ads_offers")
        if not cols:
            return [], "Таблица raw_ym_ads_offers отсутствует или ещё не инициализирована."

        sql = (
            "SELECT account_id, business_id, offer_id, sales_campaign_ids, "
            "shows, clicks, cart_additions, ordered_count, ordered_amount, calculated_cost "
            "FROM raw_ym_ads_offers FINAL "
            "WHERE account_id IN {accounts:Array(String)} "
            "AND date_from = {date_from:Date} AND date_to = {date_to:Date} "
            "AND attribution_type = {attr:String} "
            "ORDER BY ordered_amount DESC, offer_id"
        )
        try:
            rows = self._query_named(
                sql,
                {
                    "accounts": ym_accounts,
                    "date_from": date_from,
                    "date_to": date_to,
                    "attr": attribution_type,
                },
                settings=PARTITION_LOCAL_FINAL,
            )
        except Exception:
            LOGGER.warning("ads_load_ym_offers_failed", accounts=ym_accounts)
            return [], "Не удалось загрузить детализацию товаров ЯМ."

        if not rows:
            return (
                [],
                "Нет снимка товаров ЯМ за точный интервал дат "
                f"({date_from.isoformat()} — {date_to.isoformat()}, {attribution_type}).",
            )

        items: list[dict[str, Any]] = []
        for r in rows:
            shows = int(r.get("shows") or 0)
            clicks = int(r.get("clicks") or 0)
            ordered_amount = _dec(r.get("ordered_amount"))
            calc_cost = _dec(r.get("calculated_cost"))
            ctr_pct = (
                float(_q2((Decimal(clicks) / Decimal(shows)) * ONE_HUNDRED)) if shows > 0 else None
            )
            items.append(
                {
                    "marketplace": "ym",
                    "account_id": str(r.get("account_id") or ""),
                    "business_id": str(r.get("business_id") or ""),
                    "offer_id": str(r.get("offer_id") or ""),
                    "sku": "",
                    "title": "",
                    "campaign_id": str(r.get("sales_campaign_ids") or ""),
                    "shows": shows,
                    "clicks": clicks,
                    "cart_additions": int(r.get("cart_additions") or 0),
                    "orders": int(r.get("ordered_count") or 0),
                    "ordered_amount": _to_float(ordered_amount),
                    "calculated_cost": _to_float(calc_cost),
                    "real_cost": None,
                    "ctr_pct": ctr_pct,
                    "cpc_rub": None,
                    "cpm_rub": None,
                    "drr_orders_pct": None,
                    "roas": None,
                    "romi": None,
                    "metrics_reason": OFFERS_REAL_COST_REASON,
                }
            )
        return items, None

    def _load_ozon_offers(
        self,
        ozon_accounts: list[str],
        date_from: date,
        date_to: date,
    ) -> list[dict[str, Any]]:
        cols = self._table_columns("raw_ozon_sku_ad_reports")
        if not cols:
            return []

        sql = (
            "SELECT account_id, campaign_id, toString(sku) AS sku, offer_id, "
            "any(title) AS title, sum(impressions) AS shows, sum(clicks) AS clicks, "
            "sum(cost) AS real_cost, sum(orders) AS orders, sum(revenue) AS ordered_amount "
            "FROM raw_ozon_sku_ad_reports FINAL "
            "WHERE account_id IN {accounts:Array(String)} "
            "AND day BETWEEN {date_from:Date} AND {date_to:Date} "
            "GROUP BY account_id, campaign_id, sku, offer_id "
            "ORDER BY real_cost DESC, offer_id"
        )
        try:
            rows = self._query_named(
                sql,
                {
                    "accounts": ozon_accounts,
                    "date_from": date_from,
                    "date_to": date_to,
                },
                settings=PARTITION_LOCAL_FINAL,
            )
        except Exception:
            LOGGER.warning("ads_load_ozon_offers_failed", accounts=ozon_accounts)
            return []

        items: list[dict[str, Any]] = []
        for r in rows:
            shows = int(r.get("shows") or 0)
            clicks = int(r.get("clicks") or 0)
            real_cost = _dec(r.get("real_cost"))
            ordered_amount = _dec(r.get("ordered_amount"))
            metrics = _compute_ratio_metrics(shows, clicks, real_cost, ordered_amount)
            items.append(
                {
                    "marketplace": "ozon",
                    "account_id": str(r.get("account_id") or ""),
                    "business_id": "",
                    "offer_id": str(r.get("offer_id") or ""),
                    "sku": str(r.get("sku") or ""),
                    "title": str(r.get("title") or ""),
                    "campaign_id": str(r.get("campaign_id") or ""),
                    "shows": shows,
                    "clicks": clicks,
                    "cart_additions": 0,
                    "orders": int(r.get("orders") or 0),
                    "ordered_amount": _to_float(ordered_amount),
                    "calculated_cost": None,
                    "real_cost": _to_float(real_cost),
                    "metrics_reason": None,
                    **metrics,
                }
            )
        return items

    def _empty_services_block(self, *, applicable: bool, reason: str | None) -> dict[str, Any]:
        return {
            "applicable": applicable,
            "reason": reason,
            "shows": {
                "rows": [],
                "totals": {
                    "rows_count": 0,
                    "shows": 0,
                    "prepayment": 0.0,
                    "payment_amount": 0.0,
                    "promo_bonuses": 0.0,
                    "joint_promo_discount": 0.0,
                    "cost_after_discounts": 0.0,
                    "control_before_discount_net_bonuses": 0.0,
                    "formula_delta": 0.0,
                    "formula_verified": True,
                    "unconfirmed_advances": 0.0,
                },
            },
            "sales": {
                "rows": [],
                "totals": {
                    "rows_count": 0,
                    "prepayment": 0.0,
                    "postpayment": 0.0,
                    "promo_bonuses": 0.0,
                    "joint_promo_discount": 0.0,
                    "cost_after_discounts": 0.0,
                    "control_before_discount_net_bonuses": 0.0,
                    "formula_delta": 0.0,
                    "formula_verified": True,
                    "unconfirmed_advances": 0.0,
                },
            },
            "reviews": {
                "rows": [],
                "by_service_type": [],
                "totals": {
                    "rows_count": 0,
                    "discount": 0.0,
                    "promo_bonuses": 0.0,
                    "cost_after_discounts": 0.0,
                    "excluded_from_shows_drr": True,
                },
            },
            "shop_attributed_after_discounts_rub": 0.0,
            "cabinet_common_expenses": {"amount_rub": 0.0, "rows": []},
        }

    def _load_services(
        self,
        *,
        marketplace: str,
        ym_accounts: list[str],
        date_from: date,
        date_to: date,
        level: str,
        account_id: str,
        fulfillment_model: str,
    ) -> tuple[dict[str, Any], dict[tuple[str, str, str], dict[str, Decimal]]]:
        empty_daily: dict[tuple[str, str, str], dict[str, Decimal]] = {}
        if marketplace in {"wb", "ozon"}:
            return self._empty_services_block(
                applicable=False, reason=NON_YM_SERVICES_NA_REASON
            ), empty_daily
        if not ym_accounts:
            return self._empty_services_block(applicable=True, reason=None), empty_daily

        cols = self._table_columns("raw_ym_marketplace_services")
        if not cols:
            return self._empty_services_block(applicable=True, reason=None), empty_daily

        def col_or(name: str, fallback: str) -> str:
            return name if name in cols else f"{fallback} AS {name}"

        select_parts = [
            "account_id",
            "service_row_id",
            "service_sheet",
            "service_category",
            "event_date",
            "order_id",
            "offer_id",
            "campaign_id",
            "cost_after_netting",
            "netted_bonuses",
            "promo_bonuses",
            "loyalty_discount",
            "cost_before_netting",
            col_or("business_id", "''"),
            col_or("shop_id", "''"),
            col_or("ad_campaign_id", "''"),
            col_or("attribution_level", "'business'"),
            col_or("fulfillment_model", "''"),
            col_or("service_name", "''"),
            col_or("shows", "0"),
            col_or("budget", "0"),
            col_or("prepayment", "0"),
            col_or("postpayment", "0"),
            col_or("payment_amount", "0"),
            col_or("act_date", "CAST(NULL, 'Nullable(Date)')"),
            col_or("source_row_num", "0"),
            col_or("currency", "'RUB'"),
        ]
        sql = (
            f"SELECT {', '.join(select_parts)} "
            "FROM raw_ym_marketplace_services FINAL "
            "WHERE account_id IN {accounts:Array(String)} "
            "AND service_sheet IN ('boost_impressions', 'boost_sales', 'reviews') "
            "AND event_date BETWEEN {date_from:Date} AND {date_to:Date} "
            "ORDER BY service_sheet, event_date, service_row_id"
        )
        try:
            rows = self._query_named(
                sql,
                {
                    "accounts": ym_accounts,
                    "date_from": date_from,
                    "date_to": date_to,
                },
                settings=PARTITION_LOCAL_FINAL,
            )
        except Exception:
            LOGGER.warning("ads_load_services_failed", accounts=ym_accounts)
            return self._empty_services_block(applicable=True, reason=None), empty_daily

        shows_rows: list[dict[str, Any]] = []
        sales_rows: list[dict[str, Any]] = []
        reviews_rows: list[dict[str, Any]] = []
        cabinet_common_rows: list[dict[str, Any]] = []
        cabinet_common_sum = ZERO
        shop_attributed_sum = ZERO

        # Totals accumulators
        sh_shows = 0
        sh_prepay = ZERO
        sh_pay = ZERO
        sh_promo = ZERO
        sh_joint = ZERO
        sh_after = ZERO
        sh_unconf = ZERO

        sa_prepay = ZERO
        sa_postpay = ZERO
        sa_promo = ZERO
        sa_joint = ZERO
        sa_after = ZERO
        sa_unconf = ZERO

        rv_discount = ZERO
        rv_promo = ZERO
        rv_after = ZERO
        rv_by_type: dict[str, dict[str, Any]] = {}

        svc_impressions_daily: dict[tuple[str, str, str], dict[str, Decimal]] = defaultdict(
            lambda: {
                "before_discount_net_bonuses": ZERO,
                "after_discounts": ZERO,
                "joint_promo_discount": ZERO,
            }
        )

        for r in rows:
            sheet = str(r.get("service_sheet") or "")
            attr_lvl = str(r.get("attribution_level") or "business").strip().lower()
            shop_id = str(r.get("shop_id") or "").strip()
            row_fmodel = str(r.get("fulfillment_model") or "").strip().upper()
            after_disc = _dec(r.get("cost_after_netting"))
            netted_disc = _dec(r.get("netted_bonuses"))
            loyalty_disc = _dec(r.get("loyalty_discount"))
            joint_disc = netted_disc if netted_disc != ZERO else loyalty_disc
            promo_bonus = _dec(r.get("promo_bonuses"))
            prepay = _dec(r.get("prepayment"))
            postpay = _dec(r.get("postpayment"))
            pay_amt = _dec(r.get("payment_amount"))
            shows_cnt = int(r.get("shows") or 0)
            biz_id = str(r.get("business_id") or "")
            ad_cid = str(r.get("ad_campaign_id") or r.get("campaign_id") or "")
            ev_date = _to_iso_date(r.get("event_date")) or ""
            svc_name = str(r.get("service_name") or r.get("service_category") or "")
            oid_raw = r.get("order_id")
            order_id = str(oid_raw) if oid_raw not in (None, "", 0) else ""

            row_obj: dict[str, Any] = {
                "account_id": str(r.get("account_id") or ""),
                "service_row_id": str(r.get("service_row_id") or ""),
                "service_sheet": sheet,
                "service_category": str(r.get("service_category") or ""),
                "service_name": svc_name,
                "event_date": ev_date,
                "act_date": _to_iso_date(r.get("act_date")),
                "order_id": order_id,
                "offer_id": str(r.get("offer_id") or ""),
                "campaign_id": str(r.get("campaign_id") or ""),
                "ad_campaign_id": ad_cid,
                "business_id": biz_id,
                "shop_id": shop_id,
                "attribution_level": attr_lvl,
                "fulfillment_model": row_fmodel,
                "shows": shows_cnt,
                "budget": _to_float(_dec(r.get("budget"))),
                "prepayment": _to_float(prepay),
                "postpayment": _to_float(postpay),
                "payment_amount": _to_float(pay_amt),
                "promo_bonuses": _to_float(promo_bonus),
                "joint_promo_discount": _to_float(joint_disc),
                "cost_after_discounts": _to_float(after_disc),
                "netted_bonuses": _to_float(_dec(r.get("netted_bonuses"))),
                "cost_before_netting": _to_float(_dec(r.get("cost_before_netting"))),
                "currency": str(r.get("currency") or "RUB"),
                "source_row_num": int(r.get("source_row_num") or 0),
                "order_delivery_date": None,
            }

            if level == "shop":
                is_cabinet_common = attr_lvl == "business" or not shop_id
                if is_cabinet_common:
                    cabinet_common_rows.append(row_obj)
                    cabinet_common_sum += after_disc
                    continue
                if fulfillment_model and row_fmodel and row_fmodel != fulfillment_model:
                    continue
                shop_attributed_sum += after_disc

            if sheet == "boost_impressions":
                shows_rows.append(row_obj)
                sh_shows += shows_cnt
                sh_prepay += prepay
                sh_pay += pay_amt
                sh_promo += promo_bonus
                sh_joint += joint_disc
                sh_after += after_disc
                if prepay > ZERO:
                    sh_unconf += prepay
                bucket = svc_impressions_daily[(biz_id, ad_cid, ev_date)]
                bucket["before_discount_net_bonuses"] += after_disc + joint_disc
                bucket["after_discounts"] += after_disc
                bucket["joint_promo_discount"] += joint_disc
            elif sheet == "boost_sales":
                sales_rows.append(row_obj)
                sa_prepay += prepay
                sa_postpay += postpay
                sa_promo += promo_bonus
                sa_joint += joint_disc
                sa_after += after_disc
                if prepay > ZERO:
                    sa_unconf += prepay
            elif sheet == "reviews":
                reviews_rows.append(row_obj)
                rv_discount += joint_disc
                rv_promo += promo_bonus
                rv_after += after_disc
                key = svc_name or "Отзывы (прочее)"
                grp = rv_by_type.setdefault(
                    key,
                    {
                        "service_name": key,
                        "rows_count": 0,
                        "discount": ZERO,
                        "promo_bonuses": ZERO,
                        "cost_after_discounts": ZERO,
                    },
                )
                grp["rows_count"] += 1
                grp["discount"] += joint_disc
                grp["promo_bonuses"] += promo_bonus
                grp["cost_after_discounts"] += after_disc

        sh_control = sh_after + sh_joint
        sh_delta = sh_control - (sh_pay - sh_promo)
        sh_verified = sh_prepay == ZERO and abs(sh_delta) <= FORMULA_TOLERANCE

        sa_control = sa_after + sa_joint
        sa_delta = sa_control - (sa_postpay - sa_promo)
        sa_verified = sa_prepay == ZERO and abs(sa_delta) <= FORMULA_TOLERANCE

        by_service_type = [
            {
                "service_name": grp["service_name"],
                "rows_count": grp["rows_count"],
                "discount": _to_float(grp["discount"]),
                "promo_bonuses": _to_float(grp["promo_bonuses"]),
                "cost_after_discounts": _to_float(grp["cost_after_discounts"]),
            }
            for grp in sorted(
                rv_by_type.values(), key=lambda x: x["cost_after_discounts"], reverse=True
            )
        ]

        block: dict[str, Any] = {
            "applicable": True,
            "reason": None,
            "shows": {
                "rows": shows_rows,
                "totals": {
                    "rows_count": len(shows_rows),
                    "shows": sh_shows,
                    "prepayment": _to_float(sh_prepay),
                    "payment_amount": _to_float(sh_pay),
                    "promo_bonuses": _to_float(sh_promo),
                    "joint_promo_discount": _to_float(sh_joint),
                    "cost_after_discounts": _to_float(sh_after),
                    "control_before_discount_net_bonuses": _to_float(sh_control),
                    "formula_delta": _to_float(sh_delta),
                    "formula_verified": sh_verified,
                    "unconfirmed_advances": _to_float(sh_unconf),
                },
            },
            "sales": {
                "rows": sales_rows,
                "totals": {
                    "rows_count": len(sales_rows),
                    "prepayment": _to_float(sa_prepay),
                    "postpayment": _to_float(sa_postpay),
                    "promo_bonuses": _to_float(sa_promo),
                    "joint_promo_discount": _to_float(sa_joint),
                    "cost_after_discounts": _to_float(sa_after),
                    "control_before_discount_net_bonuses": _to_float(sa_control),
                    "formula_delta": _to_float(sa_delta),
                    "formula_verified": sa_verified,
                    "unconfirmed_advances": _to_float(sa_unconf),
                },
            },
            "reviews": {
                "rows": reviews_rows,
                "by_service_type": by_service_type,
                "totals": {
                    "rows_count": len(reviews_rows),
                    "discount": _to_float(rv_discount),
                    "promo_bonuses": _to_float(rv_promo),
                    "cost_after_discounts": _to_float(rv_after),
                    "excluded_from_shows_drr": True,
                },
            },
            "shop_attributed_after_discounts_rub": _to_float(shop_attributed_sum)
            if level == "shop"
            else _to_float(sh_after + sa_after + rv_after),
            "cabinet_common_expenses": {
                "amount_rub": _to_float(cabinet_common_sum),
                "rows": cabinet_common_rows,
            },
        }
        return block, svc_impressions_daily

    def _build_reconciliation(
        self,
        *,
        marketplace: str,
        ym_shows_boost_daily: dict[tuple[str, str, str], Decimal],
        ym_svc_impressions_daily: dict[tuple[str, str, str], dict[str, Decimal]],
        services_block: dict[str, Any],
    ) -> dict[str, Any]:
        if marketplace in {"wb", "ozon"} or not services_block.get("applicable"):
            return {
                "applicable": False,
                "reason": NON_YM_SERVICES_NA_REASON,
                "shows_boost_real_cost": 0.0,
                "services_before_discount_net_bonuses": 0.0,
                "services_after_discounts": 0.0,
                "joint_promo_discount": 0.0,
                "base_diff_rub": 0.0,
                "matched_rows": [],
                "unmatched_rows": [],
            }

        all_keys = sorted(set(ym_shows_boost_daily.keys()) | set(ym_svc_impressions_daily.keys()))
        total_real = ZERO
        total_before = ZERO
        total_after = ZERO
        total_joint = ZERO
        matched: list[dict[str, Any]] = []
        unmatched: list[dict[str, Any]] = []

        for key in all_keys:
            biz_id, cid, day_str = key
            real_val = ym_shows_boost_daily.get(key, ZERO)
            svc_val = ym_svc_impressions_daily.get(key)
            before_val = svc_val["before_discount_net_bonuses"] if svc_val else ZERO
            after_val = svc_val["after_discounts"] if svc_val else ZERO
            joint_val = svc_val["joint_promo_discount"] if svc_val else ZERO
            diff = real_val - before_val

            total_real += real_val
            total_before += before_val
            total_after += after_val
            total_joint += joint_val

            entry = {
                "business_id": biz_id,
                "ad_campaign_id": cid,
                "day": day_str,
                "shows_boost_real_cost": _to_float(real_val),
                "services_before_discount_net_bonuses": _to_float(before_val),
                "services_after_discounts": _to_float(after_val),
                "joint_promo_discount": _to_float(joint_val),
                "base_diff_rub": _to_float(diff),
            }
            if key in ym_shows_boost_daily and key in ym_svc_impressions_daily:
                if abs(diff) <= FORMULA_TOLERANCE:
                    matched.append(entry)
                else:
                    unmatched.append({**entry, "reason": "Расхождение суммы до скидок"})
            elif key in ym_shows_boost_daily:
                unmatched.append({**entry, "reason": "Есть в shows-boost, нет в boost_impressions"})
            else:
                unmatched.append({**entry, "reason": "Есть в boost_impressions, нет в shows-boost"})

        return {
            "applicable": True,
            "reason": None,
            "shows_boost_real_cost": _to_float(total_real),
            "services_before_discount_net_bonuses": _to_float(total_before),
            "services_after_discounts": _to_float(total_after),
            "joint_promo_discount": _to_float(total_joint),
            "base_diff_rub": _to_float(total_real - total_before),
            "matched_rows": matched,
            "unmatched_rows": unmatched,
        }

    def _build_date_discrepancies(
        self,
        *,
        marketplace: str,
        ym_accounts: list[str],
        date_from: date,
        date_to: date,
        services_block: dict[str, Any],
    ) -> dict[str, Any]:
        if marketplace in {"wb", "ozon"} or not ym_accounts or not services_block.get("applicable"):
            return {
                "rows": [],
                "total_discrepancy_rub": 0.0,
                "note": None,
            }

        target_rows: list[dict[str, Any]] = [
            *services_block["reviews"]["rows"],
            *services_block["sales"]["rows"],
        ]
        order_ids = sorted(
            {
                int(r["order_id"])
                for r in target_rows
                if r.get("order_id") and str(r["order_id"]).isdigit()
            }
        )
        if not order_ids:
            return {"rows": [], "total_discrepancy_rub": 0.0, "note": None}

        delivery_map: dict[tuple[str, str], str] = {}
        try:
            orders_cols = self._table_columns("raw_ym_orders")
            if orders_cols:
                rows = self._query_named(
                    "SELECT account_id, toString(order_id) AS oid, "
                    "max(updated_at) AS upd, any(payload) AS payload "
                    "FROM raw_ym_orders FINAL "
                    "WHERE account_id IN {accounts:Array(String)} "
                    "AND order_id IN {oids:Array(UInt64)} "
                    "AND status = 'DELIVERED' "
                    "GROUP BY account_id, oid",
                    {"accounts": ym_accounts, "oids": order_ids},
                    settings=PARTITION_LOCAL_FINAL,
                )
                for r in rows:
                    dd: str | None = None
                    raw_payload = r.get("payload")
                    if raw_payload:
                        with contextlib.suppress(Exception):
                            parsed = json.loads(str(raw_payload))
                            if isinstance(parsed, dict):
                                dd = _to_iso_date(
                                    parsed.get("statusUpdateDate") or parsed.get("delivered_at")
                                )
                    if not dd:
                        dd = _to_iso_date(r.get("upd"))
                    if dd:
                        delivery_map[(str(r.get("account_id") or ""), str(r.get("oid") or ""))] = dd
        except Exception:
            LOGGER.warning("ads_load_order_delivery_dates_failed", accounts=ym_accounts)

        # Fallback to stg_sales for missing order delivery dates
        missing_oids = [
            oid
            for oid in order_ids
            if not any((acc, str(oid)) in delivery_map for acc in ym_accounts)
        ]
        if missing_oids:
            try:
                sales_cols = self._table_columns("stg_sales")
                if sales_cols and "order_id" in sales_cols:
                    rows = self._query_named(
                        "SELECT account_id, toString(order_id) AS oid, max(day) AS deliv_day "
                        "FROM stg_sales FINAL "
                        "WHERE marketplace = 'ym' "
                        "AND account_id IN {accounts:Array(String)} "
                        "AND toString(order_id) IN {oids:Array(String)} "
                        "GROUP BY account_id, oid",
                        {
                            "accounts": ym_accounts,
                            "oids": [str(o) for o in missing_oids],
                        },
                        settings=PARTITION_LOCAL_FINAL,
                    )
                    for r in rows:
                        dd = _to_iso_date(r.get("deliv_day"))
                        if dd:
                            key = (str(r.get("account_id") or ""), str(r.get("oid") or ""))
                            delivery_map.setdefault(key, dd)
            except Exception:
                LOGGER.warning("ads_load_stg_sales_delivery_dates_failed", accounts=ym_accounts)

        discrepancies: list[dict[str, Any]] = []
        total_disc = ZERO
        for row_obj in target_rows:
            oid = str(row_obj.get("order_id") or "")
            acc = str(row_obj.get("account_id") or "")
            dd = delivery_map.get((acc, oid))
            if not dd:
                continue
            row_obj["order_delivery_date"] = dd
            d_obj = _parse_date(dd)
            if d_obj is not None and (d_obj < date_from or d_obj > date_to):
                amt = _dec(row_obj.get("cost_after_discounts"))
                total_disc += amt
                discrepancies.append(
                    {
                        "service_sheet": row_obj["service_sheet"],
                        "service_name": row_obj["service_name"],
                        "account_id": acc,
                        "order_id": oid,
                        "offer_id": row_obj.get("offer_id") or "",
                        "event_date": row_obj.get("event_date"),
                        "order_delivery_date": dd,
                        "cost_after_discounts": _to_float(amt),
                        "reason": "Дата услуги в периоде, а дата доставки заказа вне периода",
                    }
                )

        note = (
            "Часть услуг (отзывы / буст продаж) отнесена к периоду по дате начисления услуги, "
            "но дата доставки связанного заказа выходит за границы выбранного периода."
            if discrepancies
            else None
        )
        return {
            "rows": discrepancies,
            "total_discrepancy_rub": _to_float(total_disc),
            "note": note,
        }

    def _load_sources_status(
        self,
        *,
        marketplace: str,
        accounts: list[tuple[str, str]],
        campaigns: list[dict[str, Any]],
        services_block: dict[str, Any],
        date_from: date,
        date_to: date,
    ) -> list[dict[str, Any]]:
        relevant_mps = (
            {marketplace} if marketplace in {"wb", "ozon", "ym"} else {"wb", "ozon", "ym"}
        )
        relevant_sources = [
            (src, meta) for src, meta in SOURCE_META.items() if meta[0] in relevant_mps
        ]
        account_ids = {a for _, a in accounts}

        latest_runs: dict[str, dict[str, Any]] = {}
        last_success: dict[str, str] = {}
        last_error: dict[str, dict[str, Any]] = {}
        try:
            task_names = [t for _, (_, _, ts) in relevant_sources for t in ts]
            rows = self._query_named(
                "SELECT task_name, status, started_at, finished_at, rows_ingested, message "
                "FROM sys_task_runs "
                "WHERE task_name IN {tasks:Array(String)} "
                "ORDER BY finished_at DESC LIMIT 200",
                {"tasks": task_names},
            )
            for r in rows:
                tname = str(r.get("task_name") or "")
                st = _map_run_status(str(r.get("status") or ""))
                fin_at = str(r.get("finished_at") or "") or None
                if tname not in latest_runs:
                    latest_runs[tname] = {
                        "status": st,
                        "finished_at": fin_at,
                        "rows_ingested": int(r.get("rows_ingested") or 0),
                        "message": str(r.get("message") or "")[:300],
                    }
                if st == "completed" and tname not in last_success and fin_at:
                    last_success[tname] = fin_at
                if st == "failed" and tname not in last_error:
                    last_error[tname] = {
                        "finished_at": fin_at,
                        "message": str(r.get("message") or "")[:300],
                    }
        except Exception:
            LOGGER.warning("ads_load_task_runs_failed")

        watermarks: dict[str, str] = {}
        try:
            src_names = [src for src, _ in relevant_sources]
            rows = self._query_named(
                "SELECT source, account_id, max(watermark_ts) AS wm "
                "FROM sys_watermarks FINAL "
                "WHERE source IN {srcs:Array(String)} "
                "GROUP BY source, account_id",
                {"srcs": src_names},
            )
            for r in rows:
                src = str(r.get("source") or "")
                aid = str(r.get("account_id") or "")
                if account_ids and aid and aid not in account_ids:
                    continue
                wm = str(r.get("wm") or "")
                if wm and (src not in watermarks or wm > watermarks[src]):
                    watermarks[src] = wm
        except Exception:
            LOGGER.warning("ads_load_watermarks_failed")

        camp_count_by_mp: dict[str, int] = defaultdict(int)
        for c in campaigns:
            camp_count_by_mp[str(c.get("marketplace") or "")] += 1

        svc_rows_count = 0
        if services_block.get("applicable"):
            svc_rows_count = (
                int(services_block["shows"]["totals"]["rows_count"])
                + int(services_block["sales"]["totals"]["rows_count"])
                + int(services_block["reviews"]["totals"]["rows_count"])
            )

        statuses: list[dict[str, Any]] = []
        for src, (mp_code, label, task_list) in relevant_sources:
            run = next((latest_runs[t] for t in task_list if t in latest_runs), None)
            ok_at = next((last_success[t] for t in task_list if t in last_success), None)
            err = next((last_error[t] for t in task_list if t in last_error), None)
            wm_val: str | None = watermarks.get(src)

            has_rows = (
                svc_rows_count > 0
                if src == "ym_marketplace_services"
                else camp_count_by_mp.get(mp_code, 0) > 0
            )
            run_st = run["status"] if run else "not_run"

            # Never hide latest error behind an earlier period's success.
            if run_st == "failed":
                ru_status = "Ошибка"
            elif run_st in {"partial", "rate_limited"}:
                ru_status = "Частично"
            elif has_rows:
                ru_status = "Загружено"
            elif run_st == "completed" or ok_at or wm_val:
                ru_status = "Нет активности"
            else:
                ru_status = "Нет активности"

            statuses.append(
                {
                    "source": src,
                    "marketplace": mp_code,
                    "label": label,
                    "status": ru_status,
                    "period_from": date_from.isoformat(),
                    "period_to": date_to.isoformat(),
                    "last_success_at": ok_at,
                    "last_run_status": run_st,
                    "last_error_at": err["finished_at"] if err else None,
                    "last_error_message": (
                        run["message"]
                        if run and run_st == "failed"
                        else (err["message"] if err else None)
                    ),
                    "watermark_ts": wm_val,
                }
            )
        return statuses

    def export_xlsx(
        self,
        *,
        organization_id: str,
        date_from: date,
        date_to: date,
        marketplace: str = "",
        account_id: str = "",
        fulfillment_model: str = "",
        attribution_type: str = "CLICKS",
    ) -> bytes:
        data = self.overview(
            organization_id=organization_id,
            date_from=date_from,
            date_to=date_to,
            marketplace=marketplace,
            account_id=account_id,
            fulfillment_model=fulfillment_model,
            attribution_type=attribution_type,
        )
        flt = data["filters"]
        sm = data["summary"]
        summary_rows: list[list[Any]] = [
            ["Показатель", "Значение"],
            ["Период", f"{flt['date_from']} — {flt['date_to']}"],
            ["Площадка", flt["marketplace"] or "Все"],
            ["Кабинет", flt["account_id"] or "Все"],
            ["Модель работы", flt["fulfillment_model"] or "Все"],
            ["Атрибуция", flt["attribution_type"]],
            ["Уровень", flt["level"]],
            ["Показы", sm["shows"]],
            ["Клики", sm["clicks"]],
            ["В корзину", sm["cart_additions"]],
            ["Заказы (шт.)", sm["orders"]],
            ["Заказы (₽)", sm["ordered_amount"]],
            ["Фактический расход (realCost, ₽)", sm["real_cost"]],
            ["Расчётный расход (cost, ₽)", sm["calculated_cost"]],
            ["Бонусы (₽)", sm["cost_bonuses"]],
            [
                "Услуги после скидок (₽)",
                sm["services_after_discounts_rub"]
                if sm["services_after_discounts_rub"] is not None
                else "—",
            ],
            ["CTR (%)", sm["ctr_pct"] if sm["ctr_pct"] is not None else "—"],
            ["CPC (₽)", sm["cpc_rub"] if sm["cpc_rub"] is not None else "—"],
            ["CPM (₽)", sm["cpm_rub"] if sm["cpm_rub"] is not None else "—"],
            [
                "ДРР от заказов (%)",
                sm["drr_orders_pct"] if sm["drr_orders_pct"] is not None else "—",
            ],
            ["ROAS", sm["roas"] if sm["roas"] is not None else "—"],
            ["ROMI", sm["romi_reason"]],
        ]

        camp_rows: list[list[Any]] = [
            [
                "Дата",
                "Площадка",
                "Кабинет",
                "ID кампании",
                "Тип продвижения",
                "Уровень",
                "Атрибуция",
                "Показы",
                "Клики",
                "В корзину",
                "Заказы",
                "Выручка заказов (₽)",
                "Фактический расход (₽)",
                "Расчётный расход (₽)",
                "CTR (%)",
                "CPC (₽)",
                "CPM (₽)",
                "ДРР (%)",
                "ROAS",
            ]
        ]
        for c in data["campaigns"]:
            camp_rows.append(
                [
                    c["day"],
                    c["marketplace"],
                    c["account_id"],
                    c["campaign_id"],
                    c["promo_type"],
                    c["attribution_level"],
                    c["attribution_type"],
                    c["shows"],
                    c["clicks"],
                    c["cart_additions"],
                    c["orders"],
                    c["ordered_amount"],
                    c["real_cost"],
                    c["calculated_cost"],
                    c["ctr_pct"],
                    c["cpc_rub"],
                    c["cpm_rub"],
                    c["drr_orders_pct"],
                    c["roas"],
                ]
            )

        off_rows: list[list[Any]] = [
            [
                "Площадка",
                "Кабинет",
                "Offer ID",
                "SKU",
                "Название",
                "Кампании",
                "Показы",
                "Клики",
                "В корзину",
                "Заказы",
                "Выручка заказов (₽)",
                "Фактический расход (₽)",
                "Расчётный расход (₽)",
                "CTR (%)",
                "CPC (₽)",
                "ДРР (%)",
                "Примечание",
            ]
        ]
        for o in data["offers"]["items"]:
            off_rows.append(
                [
                    o["marketplace"],
                    o["account_id"],
                    o["offer_id"],
                    o["sku"],
                    o["title"],
                    o["campaign_id"],
                    o["shows"],
                    o["clicks"],
                    o["cart_additions"],
                    o["orders"],
                    o["ordered_amount"],
                    o["real_cost"],
                    o["calculated_cost"],
                    o["ctr_pct"],
                    o["cpc_rub"],
                    o["drr_orders_pct"],
                    o.get("metrics_reason") or "",
                ]
            )

        svc_rows: list[list[Any]] = [
            [
                "Лист",
                "Услуга",
                "Дата события",
                "Дата доставки заказа",
                "ID заказа",
                "Offer ID",
                "ID кампании",
                "Уровень",
                "Модель",
                "Показы",
                "Предоплата (₽)",
                "Постоплата (₽)",
                "К оплате (₽)",
                "Бонусы промо (₽)",
                "Совместная скидка (₽)",
                "После скидок (₽)",
            ]
        ]
        if data["services"]["applicable"]:
            for section in ("shows", "sales", "reviews"):
                for r in data["services"][section]["rows"]:
                    svc_rows.append(
                        [
                            r["service_sheet"],
                            r["service_name"],
                            r["event_date"],
                            r.get("order_delivery_date") or "",
                            r["order_id"],
                            r["offer_id"],
                            r["ad_campaign_id"],
                            r["attribution_level"],
                            r["fulfillment_model"],
                            r["shows"],
                            r["prepayment"],
                            r["postpayment"],
                            r["payment_amount"],
                            r["promo_bonuses"],
                            r["joint_promo_discount"],
                            r["cost_after_discounts"],
                        ]
                    )

        unalloc_rows: list[list[Any]] = [
            [
                "Лист",
                "Услуга",
                "Дата события",
                "ID кампании",
                "Уровень",
                "После скидок (₽)",
                "Комментарий",
            ]
        ]
        for r in data["services"]["cabinet_common_expenses"]["rows"]:
            unalloc_rows.append(
                [
                    r["service_sheet"],
                    r["service_name"],
                    r["event_date"],
                    r["ad_campaign_id"],
                    r["attribution_level"],
                    r["cost_after_discounts"],
                    "Общий расход кабинета (не распределяется на магазин/модель)",
                ]
            )

        disc_rows: list[list[Any]] = [
            [
                "Тип",
                "Дата / Период",
                "Объект",
                "ID заказа / кампании",
                "Сумма shows-boost (₽)",
                "Сумма услуг до скидок (₽)",
                "Разница (₽)",
                "Причина",
            ]
        ]
        for r in data["reconciliation"]["unmatched_rows"]:
            disc_rows.append(
                [
                    "Сверка shows-boost vs услуги",
                    r["day"],
                    r["business_id"],
                    r["ad_campaign_id"],
                    r["shows_boost_real_cost"],
                    r["services_before_discount_net_bonuses"],
                    r["base_diff_rub"],
                    r["reason"],
                ]
            )
        for r in data["date_discrepancies"]["rows"]:
            disc_rows.append(
                [
                    "Расхождение дат",
                    f"{r['event_date']} (доставка: {r['order_delivery_date']})",
                    r["service_name"],
                    r["order_id"],
                    None,
                    r["cost_after_discounts"],
                    r["cost_after_discounts"],
                    r["reason"],
                ]
            )

        sheets: list[tuple[str, list[list[Any]]]] = [
            ("Сводка", summary_rows),
            ("Кампании", camp_rows),
            ("Товары", off_rows),
            ("Услуги", svc_rows),
            ("Без привязки", unalloc_rows),
            ("Расхождения", disc_rows),
        ]

        try:
            from openpyxl import Workbook  # type: ignore[import-untyped]
            from openpyxl.styles import Font  # type: ignore[import-untyped]
        except ImportError:
            return _build_xlsx_stdlib(sheets)

        wb = Workbook()
        bold = Font(bold=True)
        for idx, (title, rows) in enumerate(sheets):
            ws = wb.active if idx == 0 else wb.create_sheet(title)
            assert ws is not None
            ws.title = title
            for row in rows:
                ws.append(row)
            for cell in ws[1]:
                cell.font = bold

        buf = io.BytesIO()
        wb.save(buf)
        return buf.getvalue()
