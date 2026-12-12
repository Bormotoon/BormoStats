import { useState, useEffect } from "react";
import { useI18n } from "../utils/i18n.jsx";
import { requestAll } from "../utils/api.js";
import { usePageFilters } from "../utils/usePageFilters.js";
import { isoDay, moneyFmt, numberFmt } from "../utils/formats.js";
import { Spinner, EmptyState } from "../components/StatusChip.jsx";
import DataTable from "../components/DataTable.jsx";

export default function SalesMonthly() {
  const { t } = useI18n();
  const { searchParams, query } = usePageFilters();
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const effectiveQuery = searchParams.get("dateFrom")
    ? query
    : { ...query, date_from: isoDay(-364) };

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError("");
    requestAll("/api/v1/sales/monthly", { query: effectiveQuery })
      .then((res) => { if (!cancelled) { setData(res); setLoading(false); } })
      .catch((err) => { if (!cancelled) { setError(err.message); setLoading(false); } });
    return () => { cancelled = true; };
  }, [searchParams]);

  if (loading) return <Spinner />;
  if (error) return <div className="rounded-xl border border-[var(--color-error)]/30 bg-[var(--color-error-container)] p-4 text-sm text-[var(--color-error)]">{error}</div>;

  const rows = data?.items || [];
  if (!rows.length) return <EmptyState message={t("sales.empty")} />;

  const items = rows.map((r) => ({
    month: r.month || "",
    qty: Number(r.qty || 0),
    returns: Number(r.returns_qty || 0),
    net_qty: Number(r.net_qty ?? (Number(r.qty || 0) - Number(r.returns_qty || 0))),
    revenue: Number(r.revenue || 0),
    payout: Number(r.payout || 0),
  }));
  const totalQty = items.reduce((s, x) => s + x.qty, 0);
  const totalReturns = items.reduce((s, x) => s + x.returns, 0);
  const totalNetQty = items.reduce((s, x) => s + x.net_qty, 0);
  const totalRev = items.reduce((s, x) => s + x.revenue, 0);
  const totalPayout = items.reduce((s, x) => s + x.payout, 0);

  return (
    <div className="space-y-4">
      <div data-tour="summary" className="grid grid-cols-2 md:grid-cols-5 gap-3">
        <div className="md3-card-elevated p-4"><div className="text-xs">Выкупы</div><div className="text-lg font-semibold">{numberFmt(totalQty)} шт.</div></div>
        <div className="md3-card-elevated p-4"><div className="text-xs">Возвраты</div><div className="text-lg font-semibold">{numberFmt(totalReturns)} шт.</div></div>
        <div className="md3-card-elevated p-4"><div className="text-xs">Итого (нетто)</div><div className="text-lg font-semibold">{numberFmt(totalNetQty)} шт.</div></div>
        <div className="md3-card-elevated p-4"><div className="text-xs">Выручка</div><div className="text-lg font-semibold">{moneyFmt(totalRev)}</div></div>
        <div className="md3-card-elevated p-4"><div className="text-xs">После комиссии</div><div className="text-lg font-semibold">{moneyFmt(totalPayout)}</div></div>
      </div>
      <section data-tour="monthly" className="md3-card-elevated p-4">
        <DataTable
          rows={items}
          columns={[
            { key: "month", label: "Месяц", type: "text" },
            { key: "qty", label: "Выкупы, шт.", type: "number" },
            { key: "returns", label: "Возвраты, шт.", type: "number" },
            { key: "net_qty", label: "Итого, шт.", type: "number" },
            { key: "revenue", label: "Выручка, ₽", type: "money" },
            { key: "payout", label: "После комиссии, ₽", type: "money" },
          ]}
          exportName="Продажи по месяцам"
        />
      </section>
    </div>
  );
}
