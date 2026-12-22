import { useState, useEffect } from "react";
import { useI18n } from "../utils/i18n.jsx";
import { requestAll } from "../utils/api.js";
import { usePageFilters } from "../utils/usePageFilters.js";
import { sum, groupSeriesMulti, moneyFmt, numberFmt, periodLabel } from "../utils/formats.js";
import MetricCard from "../components/MetricCard.jsx";
import DataTable from "../components/DataTable.jsx";
import { AreaChartCard } from "../components/Chart.jsx";
import { Spinner, EmptyState } from "../components/StatusChip.jsx";
import FulfillmentModelFilter, { FulfillmentModelBadge } from "../components/FulfillmentModelFilter.jsx";

export const SALES_COLUMNS = ["day", "image_url", "offer_id", "title", "marketplace", "fulfillment_model", "product_id", "qty", "revenue", "returns_qty", "payout"];

export default function Sales() {
  const { t } = useI18n();
  const { searchParams, query, period, dateFrom, dateTo } = usePageFilters();
  const fulfillmentModel = searchParams.get("fulfillmentModel") || "";
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError("");
    const nextQuery = fulfillmentModel ? { ...query, fulfillment_model: fulfillmentModel } : query;
    requestAll("/api/v1/sales/daily", { query: nextQuery })
      .then((res) => { if (!cancelled) { setData(res); setLoading(false); } })
      .catch((err) => { if (!cancelled) { setError(err.message); setLoading(false); } });
    return () => { cancelled = true; };
  }, [searchParams, fulfillmentModel]);

  const filterBar = <FulfillmentModelFilter />;

  if (loading) return <div className="space-y-4">{filterBar}<Spinner /></div>;
  if (error) return <div className="space-y-4">{filterBar}<div className="rounded-xl border border-[var(--color-error)]/30 bg-[var(--color-error-container)] p-4 text-sm text-[var(--color-error)]">{error}</div></div>;

  const rows = data?.items || [];
  if (!rows.length) return <div className="space-y-4">{filterBar}<EmptyState message={t("sales.empty")} /></div>;
  const payoutAllNull = rows.every((r) => r.payout == null);
  const payoutAnyNull = rows.some(
    (r) => r.payout == null || r.has_unconfirmed_payout === 1 || r.has_unconfirmed_payout === true
  );
  const payoutDisplay = payoutAllNull
    ? "—"
    : payoutAnyNull
      ? `≈ ${moneyFmt(sum(rows, "payout"))}`
      : moneyFmt(sum(rows, "payout"));

  return (
    <div className="space-y-4">
      {filterBar}
      {rows.some((row) => row.marketplace === "ym") && <p className="text-sm text-[var(--color-on-surface-variant)]">{t("sales.ymPayoutNotice")}</p>}
      <div data-tour="summary" className="grid grid-cols-2 md:grid-cols-5 gap-3">
        <MetricCard label={t("sales.revenue")} value={moneyFmt(sum(rows, "revenue"))} subvalue={`${t("sales.revenueHint")}, ${period}`} accent="success" />
        <MetricCard label={t("sales.netRevenue")} value={moneyFmt(sum(rows, "revenue") - sum(rows, "returns_rub"))} subvalue={`${t("sales.netRevenueHint")}, ${period}`} accent="success" />
        <MetricCard label={t("sales.qty")} value={`${numberFmt(sum(rows, "qty"))} шт`} subvalue={`${t("sales.qtyHint")} ${period}`} />
        <MetricCard label={t("sales.returns")} value={`${numberFmt(sum(rows, "returns_qty"))} шт`} subvalue={`${t("sales.returnsHint")} ${period}`} accent="warning" />
        <MetricCard label={t("sales.payout")} value={payoutDisplay} subvalue={payoutAnyNull ? `Неполные данные об удержаниях; ${period}` : `${t("sales.payoutHint")}; ${period}`} />
      </div>

      <AreaChartCard
        title={`${t("sales.revenueByDay")} ${period}`}
        data={groupSeriesMulti(rows, "day", ["revenue", "payout"])}
        series={[
          { dataKey: "revenue", name: t("sales.revenue"), color: "var(--color-primary)" },
          { dataKey: "payout", name: t("sales.payoutByDay"), color: "var(--color-success)" },
        ]}
        currency
      />

      <section className="md3-card-elevated p-4">
        <h3 data-tour="daily" className="text-sm font-semibold text-[var(--color-on-surface)] mb-3">{t("sales.salesDaily")} {period}</h3>
        <DataTable
          rows={rows}
          columns={(() => {
            const byMp = {};
            for (const r of rows) {
              if (!r.marketplace || !r.account_id) continue;
              (byMp[r.marketplace] ??= new Set()).add(r.account_id);
            }
            const multi = Object.values(byMp).some((s) => s.size > 1);
            const colKeys = multi
              ? ["day", "image_url", "offer_id", "title", "marketplace", "account_id", "fulfillment_model", "product_id", "qty", "revenue", "returns_qty", "payout"]
              : SALES_COLUMNS;
            return colKeys.map((key) =>
              key === "fulfillment_model"
                ? {
                    key: "fulfillment_model",
                    label: t("columns.fulfillment_model"),
                    render: (row) => <FulfillmentModelBadge model={row.fulfillment_model} />,
                  }
                : key
            );
          })()}
          exportName={`Продажи ${periodLabel(dateFrom, dateTo)}`}
        />
      </section>
    </div>
  );
}
