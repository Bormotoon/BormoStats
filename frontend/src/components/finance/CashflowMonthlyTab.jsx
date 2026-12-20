import { useMemo } from "react";
import { CheckCircle, WarningCircle } from "@phosphor-icons/react";
import {
  ResponsiveContainer,
  BarChart,
  Bar,
  XAxis,
  YAxis,
  CartesianGrid,
  Tooltip,
  Legend,
} from "recharts";
import { useI18n } from "../../utils/i18n.jsx";
import { axisNumber, moneyFmt } from "../../utils/formats.js";
import MetricCard from "../MetricCard.jsx";
import DataTable from "../DataTable.jsx";
import { Badge, EmptyState, Spinner } from "../StatusChip.jsx";
import { formatMarketplaceLabel, useFinanceStrings } from "./financeUtils.js";

function MonthlyTooltip({ active, payload, label }) {
  if (!active || !payload?.length) return null;
  return (
    <div className="md3-card-elevated px-3 py-2 text-xs shadow-lg space-y-1 tabular-nums">
      <p className="font-semibold text-[var(--color-on-surface)]">{label}</p>
      {payload.map((entry, idx) => (
        <p key={idx} className="font-mono font-semibold" style={{ color: entry.color }}>
          {entry.name}: {moneyFmt(entry.value)}
        </p>
      ))}
    </div>
  );
}

export default function CashflowMonthlyTab({ data, loading, error }) {
  const { lang } = useI18n();
  const str = useFinanceStrings().cashflow;

  const months = useMemo(() => (Array.isArray(data?.months) ? data.months : []), [data]);
  const totals = data?.totals || null;

  const chartData = useMemo(
    () =>
      months.map((m) => ({
        month: m.month,
        inflows: Number(m.total_inflows_rub || 0),
        outflows: Number(m.total_outflows_rub || 0),
        net: Number(m.net_cashflow_rub || 0),
      })),
    [months],
  );

  const mpTotals = useMemo(() => {
    const agg = { wb: 0, ozon: 0, ym: 0, unallocated: 0 };
    if (totals?.by_marketplace) {
      for (const k of Object.keys(agg)) {
        agg[k] = Number(totals.by_marketplace[k] || 0);
      }
      return agg;
    }
    for (const m of months) {
      const bm = m.by_marketplace || {};
      agg.wb += Number(bm.wb || 0);
      agg.ozon += Number(bm.ozon || 0);
      agg.ym += Number(bm.ym || 0);
      agg.unallocated += Number(bm.unallocated || 0);
    }
    return agg;
  }, [months, totals]);

  if (loading) return <Spinner />;
  if (error) {
    return (
      <div role="alert" className="rounded-xl border border-[var(--color-error)]/30 bg-[var(--color-error-container)] p-4 text-sm text-[var(--color-error)]">
        {error}
      </div>
    );
  }
  if (!months.length && !totals) {
    return <EmptyState message={lang === "en" ? "No monthly cashflow data for the selected period" : "Нет данных ДДС за выбранный период"} />;
  }

  const opening = Number(totals?.opening_cash_rub ?? months[0]?.opening_cash_rub ?? 0);
  const inflows = Number(totals?.total_inflows_rub ?? 0);
  const outflows = Number(totals?.total_outflows_rub ?? 0);
  const net = Number(totals?.net_cashflow_rub ?? 0);
  const closing = Number(totals?.closing_cash_rub ?? months[months.length - 1]?.closing_cash_rub ?? 0);
  const reconciliationOk = totals?.reconciliation_ok !== false && Math.abs(opening + inflows - outflows - closing) < 0.02;

  return (
    <div className="space-y-4">
      <div data-tour="summary" className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-5 gap-3 tabular-nums">
        <MetricCard label={str.openingCash} value={moneyFmt(opening)} />
        <MetricCard label={str.inflows} value={moneyFmt(inflows)} accent="success" />
        <MetricCard label={str.outflows} value={moneyFmt(outflows)} accent="error" />
        <MetricCard
          label={str.netCashflow}
          value={moneyFmt(net)}
          accent={net >= 0 ? "success" : "error"}
        />
        <MetricCard label={str.closingCash} value={moneyFmt(closing)} accent="blue" />
      </div>

      {/* DDS Mathematical Identity + 3 Activities + Marketplace Breakdown */}
      <div data-tour="activities" className="grid grid-cols-1 lg:grid-cols-3 gap-3">
        <section className="md3-card-elevated p-4 space-y-2.5 lg:col-span-2">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 className="text-sm font-semibold text-[var(--color-on-surface)] text-balance">
              {lang === "en" ? "Cashflow by Activity" : "Движение денежных средств по видам деятельности"}
            </h3>
            <Badge variant={reconciliationOk ? "success" : "warning"}>
              {reconciliationOk ? (
                <span className="inline-flex items-center gap-1">
                  <CheckCircle size={14} weight="fill" aria-hidden="true" />
                  {str.reconciliationOk}
                </span>
              ) : (
                <span className="inline-flex items-center gap-1">
                  <WarningCircle size={14} weight="fill" aria-hidden="true" />
                  {str.reconciliationWarn}
                </span>
              )}
            </Badge>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-3 gap-2.5 tabular-nums">
            {[
              {
                key: "operating",
                label: str.operating,
                inflow: totals?.operating_inflows_rub ?? 0,
                outflow: totals?.operating_outflows_rub ?? 0,
                netVal: totals?.operating_net_rub ?? 0,
              },
              {
                key: "investing",
                label: str.investing,
                inflow: totals?.investing_inflows_rub ?? 0,
                outflow: totals?.investing_outflows_rub ?? 0,
                netVal: totals?.investing_net_rub ?? 0,
              },
              {
                key: "financing",
                label: str.financing,
                inflow: totals?.financing_inflows_rub ?? 0,
                outflow: totals?.financing_outflows_rub ?? 0,
                netVal: totals?.financing_net_rub ?? 0,
              },
            ].map((act) => (
              <div
                key={act.key}
                className="rounded-xl border border-[var(--color-outline-variant)] bg-[var(--color-surface-container-low)] p-3 space-y-1.5"
              >
                <p className="text-xs font-semibold text-[var(--color-on-surface)]">{act.label}</p>
                <div className="flex justify-between text-xs">
                  <span className="text-[var(--color-on-surface-variant)]">{str.inflows}</span>
                  <span className="font-mono text-[var(--color-success)]">+{moneyFmt(act.inflow)}</span>
                </div>
                <div className="flex justify-between text-xs">
                  <span className="text-[var(--color-on-surface-variant)]">{str.outflows}</span>
                  <span className="font-mono text-[var(--color-error)]">−{moneyFmt(act.outflow)}</span>
                </div>
                <div className="border-t border-[var(--color-outline-variant)] pt-1 flex justify-between text-xs font-bold">
                  <span>{str.netCashflow}</span>
                  <span className={`font-mono ${Number(act.netVal) >= 0 ? "text-[var(--color-success)]" : "text-[var(--color-error)]"}`}>
                    {moneyFmt(act.netVal)}
                  </span>
                </div>
              </div>
            ))}
          </div>
        </section>

        <section className="md3-card-elevated p-4 space-y-2.5 tabular-nums">
          <h3 className="text-sm font-semibold text-[var(--color-on-surface)] text-balance">
            {lang === "en" ? "Net Cashflow by Marketplace" : "ДДС по площадкам (нетто)"}
          </h3>
          <div className="space-y-2 text-xs">
            {["wb", "ozon", "ym", "unallocated"].map((mp) => (
              <div
                key={mp}
                className="flex items-center justify-between py-1.5 border-b border-[var(--color-outline-variant)] last:border-0"
              >
                <span className="font-medium text-[var(--color-on-surface)]">
                  {formatMarketplaceLabel(mp, lang)}
                </span>
                <span className={`font-mono font-semibold ${mpTotals[mp] >= 0 ? "text-[var(--color-on-surface)]" : "text-[var(--color-error)]"}`}>
                  {moneyFmt(mpTotals[mp])}
                </span>
              </div>
            ))}
          </div>
        </section>
      </div>

      {chartData.length > 0 && (
        <section className="md3-card-elevated p-4">
          <h3 className="text-sm font-semibold text-[var(--color-on-surface)] mb-3 text-balance">
            {lang === "en" ? "Monthly Inflows vs Outflows" : "Поступления и расходы по месяцам"}
          </h3>
          <ResponsiveContainer width="100%" height={240}>
            <BarChart data={chartData} margin={{ top: 4, right: 8, bottom: 4, left: 0 }}>
              <CartesianGrid strokeDasharray="3 3" stroke="var(--color-outline-variant)" strokeOpacity={0.5} />
              <XAxis dataKey="month" tick={{ fontSize: 11, fill: "var(--color-on-surface-variant)" }} axisLine={false} tickLine={false} />
              <YAxis tickFormatter={(v) => axisNumber(v, true)} tick={{ fontSize: 11, fill: "var(--color-on-surface-variant)" }} axisLine={false} tickLine={false} width={88} />
              <Tooltip content={<MonthlyTooltip />} />
              <Legend wrapperStyle={{ fontSize: 12 }} />
              <Bar dataKey="inflows" name={str.inflows} fill="var(--color-success)" radius={[6, 6, 0, 0]} />
              <Bar dataKey="outflows" name={str.outflows} fill="var(--color-error)" radius={[6, 6, 0, 0]} />
            </BarChart>
          </ResponsiveContainer>
        </section>
      )}

      <section className="md3-card-elevated p-4 space-y-3">
        <h3 className="text-sm font-semibold text-[var(--color-on-surface)] text-balance">
          {lang === "en" ? "Monthly DDS Table" : "Отчёт ДДС по месяцам"}
        </h3>
        <DataTable
          rows={months}
          rowKey={(r) => r.month}
          minWidth={1020}
          stateKey="cashflow-monthly"
          columns={[
            { key: "month", label: lang === "en" ? "Month" : "Месяц", type: "text" },
            { key: "opening_cash_rub", label: str.openingCash, type: "money" },
            { key: "operating_net_rub", label: `${str.operating} (нетто)`, type: "money" },
            { key: "investing_net_rub", label: `${str.investing} (нетто)`, type: "money" },
            { key: "financing_net_rub", label: `${str.financing} (нетто)`, type: "money" },
            { key: "total_inflows_rub", label: str.inflows, type: "money" },
            { key: "total_outflows_rub", label: str.outflows, type: "money" },
            { key: "net_cashflow_rub", label: str.netCashflow, type: "money" },
            { key: "closing_cash_rub", label: str.closingCash, type: "money" },
            {
              key: "reconciliation_ok",
              label: lang === "en" ? "Check" : "Сверка",
              type: "text",
              value: (r) => (r.reconciliation_ok ? "OK" : "Diff"),
              render: (r) => (
                <Badge variant={r.reconciliation_ok ? "success" : "warning"}>
                  {r.reconciliation_ok ? "OK" : "Diff"}
                </Badge>
              ),
            },
          ]}
        />
      </section>
    </div>
  );
}
