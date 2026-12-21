"""Double ABC (Revenue x Margin), XYZ, ROI/GMROI, and XLSX export service."""

from __future__ import annotations

import io
import zipfile
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from xml.sax.saxutils import escape as xml_escape

from app.db.ch import PARTITION_LOCAL_FINAL
from app.services.tenancy import account_scope_sql
from clickhouse_connect.driver import Client

_ABC_XYZ_COLS = (
    "a.day, a.marketplace, a.account_id, a.product_id, a.revenue_60d, a.share_pct,"
    " a.cumulative_share_pct, a.abc_class, a.daily_mean_qty, a.daily_stddev_qty, a.cv_pct,"
    " a.xyz_class, card.offer_id, card.title, card.image_url,"
    " prof.profit_60d, prof.total_cost_60d, prof.net_qty_60d, prof.profit_rows,"
    " cost_tbl.offer_cost_rub, cost_tbl.is_confirmed_zero,"
    " cost_tbl.v_cost_rub, cost_tbl.legacy_cost_rub,"
    " stk.latest_stock_qty, stk.avg_stock_qty_60d, stk.stock_days_60d,"
    " sku_ads.sku_ad_cost_60d, sku_ads.sku_ad_rows, acc_ads.acc_ad_cost_60d"
)

# Supplier article, title and photo from current card (across WB/Ozon/YM).
_CARDS = (
    "SELECT marketplace, account_id, product_id, any(offer_id) AS offer_id,"
    " anyIf(title, title != '') AS title, anyIf(image_url, image_url != '') AS image_url"
    " FROM mrt_price_current FINAL GROUP BY marketplace, account_id, product_id"
)

_MARKETPLACE_LABELS: dict[str, str] = {
    "wb": "Wildberries",
    "ozon": "Ozon",
    "ym": "Яндекс Маркет",
}

_ZERO = Decimal("0")
_P80 = Decimal("0.80")
_P95 = Decimal("0.95")


def _col_letter(col_idx: int) -> str:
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


def _normalize_marketplace(marketplace: str | None) -> str | None:
    if not marketplace:
        return None
    norm = marketplace.strip().lower()
    if norm in ("", "all"):
        return None
    return norm


def _round2(value: float) -> float:
    return float(Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _round4(value: float) -> float:
    return float(Decimal(str(value)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP))


def _resolve_unit_cost(
    *,
    offer_cost_rub: Any,
    is_confirmed_zero: Any,
    v_cost_rub: Any,
    legacy_cost_rub: Any,
    profit_rows: int,
    total_cost_60d: float,
    net_qty_60d: int,
) -> tuple[float | None, str, bool]:
    """Resolve per-unit cost and distinguish confirmed zero from missing cost."""
    if offer_cost_rub is not None:
        val = float(offer_cost_rub)
        if val > 0.0:
            return val, "confirmed", True
        if int(is_confirmed_zero or 0) == 1:
            return 0.0, "confirmed_zero", True
        return None, "missing", False

    if v_cost_rub is not None:
        val = float(v_cost_rub)
        if val > 0.0:
            return val, "confirmed", True

    if legacy_cost_rub is not None:
        val = float(legacy_cost_rub)
        if val > 0.0:
            return val, "confirmed", True

    if profit_rows > 0 and total_cost_60d > 0.0:
        unit_val = (total_cost_60d / net_qty_60d) if net_qty_60d > 0 else None
        return unit_val, "confirmed", True

    return None, "missing", False


class AbcXyzService:
    def __init__(self, ch: Client, organization_id: str) -> None:
        self._ch = ch
        self._org = organization_id

    def get_analysis(
        self,
        marketplace: str | None = None,
        account_id: str | None = None,
        *,
        abc_revenue_class: str | None = None,
        abc_margin_class: str | None = None,
        combined_class: str | None = None,
        margin_eaters_only: bool = False,
    ) -> list[dict[str, Any]]:
        mp = _normalize_marketplace(marketplace)
        aid = account_id.strip() if account_id else None

        params: dict[str, object] = {"oid": self._org}
        filters: list[str] = []
        if mp:
            filters.append("marketplace = {mp:String}")
            params["mp"] = mp
        if aid:
            filters.append("account_id = {aid:String}")
            params["aid"] = aid
        scope = " AND ".join([account_scope_sql("oid"), *filters])
        scope_a = " AND ".join([account_scope_sql("oid", alias="a"), *(f"a.{f}" for f in filters)])

        ozon_scope = (
            " AND account_id IN ("
            "SELECT account_id FROM dim_account FINAL"
            " WHERE organization_id = {oid:String} AND marketplace = 'ozon'"
            + (" AND account_id = {aid:String}" if aid else "")
            + ")"
        )
        ym_scope = (
            " AND ym.account_id IN ("
            "SELECT account_id FROM dim_account FINAL"
            " WHERE organization_id = {oid:String} AND marketplace = 'ym'"
            + (" AND account_id = {aid:String}" if aid else "")
            + ")"
        )

        sku_ad_branches: list[str] = []
        if mp in (None, "ozon"):
            sku_ad_branches.append(
                "    SELECT 'ozon' AS marketplace, account_id,"
                "      toString(sku) AS product_id, toFloat64(cost) AS ad_cost"
                "    FROM raw_ozon_sku_ad_reports FINAL"
                "    WHERE day >= subtractDays(snap_day, 60) AND day < snap_day"
                f"{ozon_scope}"
            )
        if mp in (None, "ym"):
            sku_ad_branches.append(
                "    SELECT 'ym' AS marketplace, ym.account_id AS account_id,"
                "      toString(if(m.mapped_market_sku > 0, m.mapped_market_sku, ym.product_id))"
                " AS product_id,"
                "      toFloat64(if(ym.cost_cash_rub > 0 OR ym.cost_bonuses > 0,"
                "        ym.cost_cash_rub, ym.cost)) AS ad_cost"
                "    FROM raw_ym_ads AS ym FINAL"
                "    LEFT JOIN ("
                "      SELECT account_id, offer_id, max(market_sku) AS mapped_market_sku"
                "      FROM raw_ym_offer_mappings FINAL WHERE market_sku > 0"
                "      GROUP BY account_id, offer_id"
                "    ) AS m ON m.account_id = ym.account_id AND m.offer_id = ym.offer_id"
                "    WHERE ym.day >= subtractDays(snap_day, 60) AND ym.day < snap_day"
                f"{ym_scope}"
            )
        if sku_ad_branches:
            sku_ads_cte = (
                "sku_ads AS ("
                "  SELECT marketplace, account_id, product_id,"
                "    sum(ad_cost) AS sku_ad_cost_60d, count() AS sku_ad_rows"
                "  FROM (" + " UNION ALL ".join(sku_ad_branches) + "  )"
                "  GROUP BY marketplace, account_id, product_id"
                "), "
            )
        else:
            sku_ads_cte = (
                "sku_ads AS ("
                "  SELECT '' AS marketplace, '' AS account_id, '' AS product_id,"
                "    0.0 AS sku_ad_cost_60d, toUInt64(0) AS sku_ad_rows"
                "  WHERE 1 = 0"
                "), "
            )

        # Single primary query preserving mrt_abc_xyz_analysis + LEFT JOIN mrt_price_current
        # + a.marketplace = {mp:String} so existing unit test contracts remain intact.
        sql = (
            f"WITH (SELECT max(day) FROM mrt_abc_xyz_analysis WHERE {scope}) AS snap_day, "
            "prof AS ("
            "  SELECT marketplace, account_id, product_id,"
            "    sum(profit_rub) AS profit_60d,"
            "    sum(total_cost_rub) AS total_cost_60d,"
            "    toInt64(sum(quantity)) - toInt64(sum(return_qty)) AS net_qty_60d,"
            "    count() AS profit_rows"
            "  FROM mrt_profit_daily FINAL"
            f"  WHERE {scope}"
            "    AND day >= subtractDays(snap_day, 60) AND day < snap_day"
            "  GROUP BY marketplace, account_id, product_id"
            "), "
            "per_day_stk AS ("
            "  SELECT day, marketplace, account_id, product_id, sum(stock_end) AS day_stock"
            "  FROM mrt_stock_daily FINAL"
            f"  WHERE {scope}"
            "    AND day >= subtractDays(snap_day, 60) AND day <= snap_day"
            "  GROUP BY day, marketplace, account_id, product_id"
            "), "
            "stk AS ("
            "  SELECT marketplace, account_id, product_id,"
            "    argMax(day_stock, day) AS latest_stock_qty,"
            "    avgIf(day_stock, day < snap_day) AS avg_stock_qty_60d,"
            "    countIf(day < snap_day) AS stock_days_60d"
            "  FROM per_day_stk"
            "  GROUP BY marketplace, account_id, product_id"
            "), "
            "cost_tbl AS ("
            "  SELECT p.marketplace AS marketplace, p.account_id AS account_id,"
            "    p.product_id AS product_id,"
            "    oc.cost_price_rub AS offer_cost_rub,"
            "    oc.is_confirmed_zero AS is_confirmed_zero,"
            "    vc.cost_price_rub AS v_cost_rub,"
            "    if({oid:String} = 'default', pc.cost_price_rub, CAST(NULL AS Nullable(Float64)))"
            "      AS legacy_cost_rub"
            "  FROM ("
            "    SELECT marketplace, account_id, product_id,"
            "      ifNull(anyIf(offer_id, ifNull(offer_id, '') != ''), '') AS offer_id"
            "    FROM dim_product FINAL"
            f"    WHERE {scope}"
            "    GROUP BY marketplace, account_id, product_id"
            "  ) AS p"
            "  LEFT JOIN ("
            "    SELECT offer_id, cost_price_rub, is_confirmed_zero"
            "    FROM dim_offer_cost FINAL"
            "    WHERE organization_id = {oid:String} AND offer_id != ''"
            "  ) AS oc ON oc.offer_id = p.offer_id"
            "  LEFT JOIN v_offer_cost AS vc"
            "    ON vc.marketplace = p.marketplace AND vc.account_id = p.account_id"
            "    AND vc.product_id = p.product_id"
            "  LEFT JOIN ("
            "    SELECT marketplace, toString(product_id) AS product_id, cost_price_rub"
            "    FROM dim_product_cost FINAL"
            "  ) AS pc ON pc.marketplace = p.marketplace AND pc.product_id = p.product_id"
            "), "
            f"{sku_ads_cte}"
            "acc_ads AS ("
            "  SELECT marketplace, account_id, sum(cost) AS acc_ad_cost_60d"
            "  FROM mrt_ads_daily FINAL"
            f"  WHERE {scope}"
            "    AND day >= subtractDays(snap_day, 60) AND day < snap_day"
            "  GROUP BY marketplace, account_id"
            ") "
            f"SELECT {_ABC_XYZ_COLS} FROM mrt_abc_xyz_analysis AS a FINAL"
            f" LEFT JOIN ({_CARDS}) AS card ON card.marketplace = a.marketplace"
            " AND card.account_id = a.account_id AND card.product_id = a.product_id"
            " LEFT JOIN prof ON prof.marketplace = a.marketplace"
            " AND prof.account_id = a.account_id AND prof.product_id = a.product_id"
            " LEFT JOIN stk ON stk.marketplace = a.marketplace"
            " AND stk.account_id = a.account_id AND stk.product_id = a.product_id"
            " LEFT JOIN cost_tbl ON cost_tbl.marketplace = a.marketplace"
            " AND cost_tbl.account_id = a.account_id AND cost_tbl.product_id = a.product_id"
            " LEFT JOIN sku_ads ON sku_ads.marketplace = a.marketplace"
            " AND sku_ads.account_id = a.account_id AND sku_ads.product_id = a.product_id"
            " LEFT JOIN acc_ads ON acc_ads.marketplace = a.marketplace"
            " AND acc_ads.account_id = a.account_id"
            f" WHERE {scope_a}"
            " AND a.day = snap_day"
            " ORDER BY a.revenue_60d DESC LIMIT 5000"
        )

        rows = self._ch.query(
            sql,
            parameters=params,
            settings={**PARTITION_LOCAL_FINAL, "join_use_nulls": 1},
        )

        items: list[dict[str, Any]] = []
        has_enriched = False

        for r in rows.result_rows:
            is_legacy = len(r) < 29
            if not is_legacy:
                has_enriched = True

            rev_60d = float(r[4])
            daily_mean = float(r[8])
            item: dict[str, Any] = {
                "day": str(r[0]),
                "marketplace": str(r[1]),
                "account_id": str(r[2]),
                "product_id": str(r[3]),
                "revenue_60d": rev_60d,
                "share_pct": float(r[5]),
                "cumulative_share_pct": float(r[6]),
                "abc_class": str(r[7]),
                "abc_revenue_class": str(r[7]),
                "daily_mean_qty": daily_mean,
                "daily_stddev_qty": float(r[9]),
                "cv_pct": float(r[10]),
                "xyz_class": str(r[11]),
                "offer_id": r[12] or None,
                "title": r[13] or None,
                "image_url": r[14] or None,
            }

            if is_legacy:
                item.update(
                    {
                        "margin_60d": None,
                        "margin_share_pct": None,
                        "margin_cum_share_pct": None,
                        "abc_margin_class": "—",
                        "abc_combined": f"{item['abc_revenue_class']}—",
                        "is_loss": False,
                        "is_margin_eater": False,
                        "stock_qty": 0.0,
                        "stock_cost_rub": None,
                        "avg_stock_cost_rub": None,
                        "cogs_60d": None,
                        "net_profit_60d": None,
                        "roi_pct": None,
                        "gmroi": None,
                        "gmroi_annualized": None,
                        "turnover_days": None,
                        "is_estimated": True,
                        "data_status_reason": "Неполные данные себестоимости/остатков",
                        "cost_status": "missing",
                    }
                )
                items.append(item)
                continue

            profit_60d_raw = float(r[15] or 0.0)
            total_cost_60d_raw = float(r[16] or 0.0)
            net_qty_60d = int(r[17] or 0)
            profit_rows = int(r[18] or 0)

            unit_cost, cost_status, cost_known = _resolve_unit_cost(
                offer_cost_rub=r[19],
                is_confirmed_zero=r[20],
                v_cost_rub=r[21],
                legacy_cost_rub=r[22],
                profit_rows=profit_rows,
                total_cost_60d=total_cost_60d_raw,
                net_qty_60d=net_qty_60d,
            )

            latest_stock = float(r[23]) if r[23] is not None else 0.0
            stock_days_60d = int(r[25] or 0)
            avg_stock = (
                float(r[24]) if (r[24] is not None and stock_days_60d >= 2) else latest_stock
            )

            sku_ad_cost_60d = float(r[26] or 0.0)
            sku_ad_rows = int(r[27] or 0)
            acc_ad_cost_60d = float(r[28] or 0.0)

            reasons: list[str] = []
            is_estimated = False

            if not cost_known:
                is_estimated = True
                reasons.append("Отсутствует подтверждённая себестоимость")

            margin_60d: float | None = None
            cogs_60d: float | None = None
            net_profit_60d: float | None = None

            if profit_rows > 0 and cost_known:
                if (
                    total_cost_60d_raw == 0.0
                    and unit_cost is not None
                    and unit_cost > 0.0
                    and net_qty_60d > 0
                ):
                    cogs_val = unit_cost * net_qty_60d
                    margin_val = profit_60d_raw - cogs_val
                else:
                    cogs_val = total_cost_60d_raw
                    margin_val = profit_60d_raw
                cogs_60d = _round2(cogs_val)
                margin_60d = _round2(margin_val)

                if sku_ad_rows > 0:
                    net_profit_60d = _round2(margin_val - sku_ad_cost_60d)
                    if acc_ad_cost_60d > sku_ad_cost_60d + 0.01:
                        is_estimated = True
                        reasons.append("Часть рекламных расходов не детализирована до SKU")
                else:
                    net_profit_60d = _round2(margin_val)
                    if acc_ad_cost_60d > 0.0:
                        is_estimated = True
                        reasons.append("Рекламные расходы кабинета не распределены до SKU")
            elif profit_rows == 0:
                is_estimated = True
                reasons.append("Нет данных витрины прибыли за 60 дней")

            stock_cost_rub = _round2(latest_stock * unit_cost) if unit_cost is not None else None
            avg_stock_cost_rub = _round2(avg_stock * unit_cost) if unit_cost is not None else None

            roi_pct: float | None = None
            if net_profit_60d is not None and cogs_60d is not None and cogs_60d > 0.0:
                roi_pct = _round2((net_profit_60d / cogs_60d) * 100.0)

            gmroi: float | None = None
            gmroi_annualized: float | None = None
            if (
                margin_60d is not None
                and avg_stock_cost_rub is not None
                and avg_stock_cost_rub > 0.0
            ):
                gmroi = _round4(margin_60d / avg_stock_cost_rub)
                gmroi_annualized = _round4((margin_60d / avg_stock_cost_rub) * (365.0 / 60.0))

            turnover_days: float | None = None
            if daily_mean > 0.0 and latest_stock >= 0.0:
                turnover_days = round(latest_stock / daily_mean, 1)

            item.update(
                {
                    "margin_60d": margin_60d,
                    "margin_share_pct": None,
                    "margin_cum_share_pct": None,
                    "abc_margin_class": "—",
                    "abc_combined": "",
                    "is_loss": False,
                    "is_margin_eater": False,
                    "stock_qty": _round2(latest_stock),
                    "stock_cost_rub": stock_cost_rub,
                    "avg_stock_cost_rub": avg_stock_cost_rub,
                    "cogs_60d": cogs_60d,
                    "net_profit_60d": net_profit_60d,
                    "roi_pct": roi_pct,
                    "gmroi": gmroi,
                    "gmroi_annualized": gmroi_annualized,
                    "turnover_days": turnover_days,
                    "is_estimated": is_estimated,
                    "data_status_reason": "; ".join(reasons) if reasons else None,
                    "cost_status": cost_status,
                }
            )
            items.append(item)

        if has_enriched:
            self._apply_double_abc(items)

        # Apply optional filters AFTER Pareto classification so thresholds stay accurate.
        filtered = items
        if abc_revenue_class:
            rev_cls = abc_revenue_class.strip().upper()
            filtered = [r for r in filtered if r["abc_revenue_class"] == rev_cls]
        if abc_margin_class:
            mrg_cls = abc_margin_class.strip().upper()
            filtered = [r for r in filtered if r["abc_margin_class"] == mrg_cls]
        if combined_class:
            comb = combined_class.strip().upper()
            filtered = [r for r in filtered if r["abc_combined"] == comb]
        if margin_eaters_only:
            filtered = [r for r in filtered if r["is_margin_eater"] is True]

        return filtered

    @staticmethod
    def _apply_double_abc(items: list[dict[str, Any]]) -> None:
        # 1. Revenue ABC (prior-to-addition Pareto rule matching article_economics_service)
        pos_rev = sorted(
            (r for r in items if float(r["revenue_60d"]) > 0.0),
            key=lambda r: (-float(r["revenue_60d"]), str(r["product_id"])),
        )
        total_rev = sum((Decimal(str(r["revenue_60d"])) for r in pos_rev), _ZERO)
        running_rev = _ZERO
        for r in pos_rev:
            rev_val = Decimal(str(r["revenue_60d"]))
            share = (rev_val / total_rev) if total_rev > _ZERO else _ZERO
            cls = (
                "A"
                if running_rev < total_rev * _P80
                else "B"
                if running_rev < total_rev * _P95
                else "C"
            )
            running_rev += rev_val
            cum_share = (running_rev / total_rev) if total_rev > _ZERO else _ZERO
            r["abc_revenue_class"] = cls
            r["abc_class"] = cls
            r["share_pct"] = _round4(float(share))
            r["cumulative_share_pct"] = _round4(min(1.0, float(cum_share)))

        for r in items:
            if float(r["revenue_60d"]) <= 0.0:
                r["abc_revenue_class"] = "C"
                r["abc_class"] = "C"
                r["share_pct"] = 0.0
                r["cumulative_share_pct"] = 1.0

        # 2. Margin ABC (prior-to-addition Pareto on positive margins;
        # 'D' for negative; '—' for None)
        pos_margin = sorted(
            (r for r in items if r["margin_60d"] is not None and float(r["margin_60d"]) > 0.0),
            key=lambda r: (-float(r["margin_60d"]), str(r["product_id"])),
        )
        total_margin = sum((Decimal(str(r["margin_60d"])) for r in pos_margin), _ZERO)
        running_margin = _ZERO
        for r in pos_margin:
            m_val = Decimal(str(r["margin_60d"]))
            m_share = (m_val / total_margin) if total_margin > _ZERO else _ZERO
            m_cls = (
                "A"
                if running_margin < total_margin * _P80
                else "B"
                if running_margin < total_margin * _P95
                else "C"
            )
            running_margin += m_val
            m_cum = (running_margin / total_margin) if total_margin > _ZERO else _ZERO
            r["abc_margin_class"] = m_cls
            r["margin_share_pct"] = _round4(float(m_share))
            r["margin_cum_share_pct"] = _round4(min(1.0, float(m_cum)))
            r["is_loss"] = False

        for r in items:
            m_val_opt = r["margin_60d"]
            if m_val_opt is None:
                r["abc_margin_class"] = "—"
                r["margin_share_pct"] = None
                r["margin_cum_share_pct"] = None
                r["is_loss"] = False
            elif float(m_val_opt) < 0.0:
                r["abc_margin_class"] = "D"
                r["margin_share_pct"] = 0.0
                r["margin_cum_share_pct"] = 1.0
                r["is_loss"] = True
            elif float(m_val_opt) == 0.0:
                r["abc_margin_class"] = "C"
                r["margin_share_pct"] = 0.0
                r["margin_cum_share_pct"] = 1.0
                r["is_loss"] = False

            r["abc_combined"] = f"{r['abc_revenue_class']}{r['abc_margin_class']}"
            r["is_margin_eater"] = r["abc_revenue_class"] == "A" and r["abc_margin_class"] in (
                "C",
                "D",
            )

    def export_xlsx(
        self,
        marketplace: str | None = None,
        account_id: str | None = None,
        *,
        abc_revenue_class: str | None = None,
        abc_margin_class: str | None = None,
        combined_class: str | None = None,
        margin_eaters_only: bool = False,
    ) -> bytes:
        rows = self.get_analysis(
            marketplace=marketplace,
            account_id=account_id,
            abc_revenue_class=abc_revenue_class,
            abc_margin_class=abc_margin_class,
            combined_class=combined_class,
            margin_eaters_only=margin_eaters_only,
        )
        headers = [
            "Площадка",
            "Кабинет",
            "Артикул продавца",
            "Артикул площадки",
            "Название",
            "Выручка 60д",
            "ABC Выручка",
            "Маржа 60д",
            "ABC Маржа",
            "ABC (Выручка×Маржа)",  # noqa: RUF001
            "XYZ",
            "Себестоимость продаж 60д",
            "Чистая прибыль 60д",
            "Остаток, шт",
            "Стоимость остатка, ₽",
            "ROI, %",
            "GMROI",
            "GMROI годовой",
            "Оборачиваемость, дн",
            "Статус данных",
        ]
        sheet_rows: list[list[Any]] = [headers]
        for r in rows:
            mp_code = str(r.get("marketplace") or "")
            mp_label = _MARKETPLACE_LABELS.get(mp_code, mp_code.upper() or "—")
            m_cls = str(r.get("abc_margin_class") or "—")
            m_cls_label = "Убыток (D)" if m_cls == "D" else m_cls
            reason = r.get("data_status_reason")
            status_label = (
                f"Оценка ({reason})"
                if r.get("is_estimated") and reason
                else "Оценка"
                if r.get("is_estimated")
                else "Подтверждено"
            )
            sheet_rows.append(
                [
                    mp_label,
                    r.get("account_id") or "—",
                    r.get("offer_id") or "—",
                    r.get("product_id") or "—",
                    r.get("title") or "—",
                    r.get("revenue_60d"),
                    r.get("abc_revenue_class") or "—",
                    r["margin_60d"] if r.get("margin_60d") is not None else "—",
                    m_cls_label,
                    r.get("abc_combined") or "—",
                    r.get("xyz_class") or "—",
                    r["cogs_60d"] if r.get("cogs_60d") is not None else "—",
                    r["net_profit_60d"] if r.get("net_profit_60d") is not None else "—",
                    r.get("stock_qty"),
                    r["stock_cost_rub"] if r.get("stock_cost_rub") is not None else "—",
                    r["roi_pct"] if r.get("roi_pct") is not None else "—",
                    r["gmroi"] if r.get("gmroi") is not None else "—",
                    r["gmroi_annualized"] if r.get("gmroi_annualized") is not None else "—",
                    r["turnover_days"] if r.get("turnover_days") is not None else "—",
                    status_label,
                ]
            )

        sheets: list[tuple[str, list[list[Any]]]] = [("ABC-XYZ", sheet_rows)]
        try:
            from openpyxl import Workbook  # type: ignore[import-untyped]
            from openpyxl.styles import Font  # type: ignore[import-untyped]
        except ImportError:
            return _build_xlsx_stdlib(sheets)

        wb = Workbook()
        bold = Font(bold=True)
        ws = wb.active
        assert ws is not None
        ws.title = "ABC-XYZ"
        for row in sheet_rows:
            ws.append(row)
        for cell in ws[1]:
            cell.font = bold
        out = io.BytesIO()
        wb.save(out)
        return out.getvalue()
