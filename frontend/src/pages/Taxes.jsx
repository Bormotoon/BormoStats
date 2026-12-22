import { useState, useEffect } from "react";
import { useI18n } from "../utils/i18n.jsx";
import { requestAll, request, safeCall } from "../utils/api.js";
import { usePageFilters } from "../utils/usePageFilters.js";
import { sum, moneyFmt } from "../utils/formats.js";
import { calculateUsnIncomeTax } from "../utils/taxCalc.js";
import { Spinner, EmptyState } from "../components/StatusChip.jsx";
import DataTable from "../components/DataTable.jsx";

export default function Taxes() {
  const { t } = useI18n();
  const { searchParams, query, period, dateFrom, dateTo, marketplace, accountId } = usePageFilters();
  const [data, setData] = useState(null);
  const [pnlData, setPnlData] = useState([]);
  const [dailyTaxSummary, setDailyTaxSummary] = useState(null);
  const [hasEmployees, setHasEmployees] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const isCustomSubMonth = Boolean(dateFrom && dateTo && (
    dateFrom.slice(8, 10) !== "01" ||
    dateTo.slice(0, 7) !== dateFrom.slice(0, 7)
  ));

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError("");
    Promise.all([
      requestAll("/api/v1/finance/daily", { query }),
      isCustomSubMonth
        ? safeCall(() => request("/api/v1/pnl/daily", { query, admin: true }))
        : safeCall(() => request("/api/v1/pnl", { query, admin: true })),
    ])
      .then(([res, pnlRes]) => {
        if (!cancelled) {
          setData(res);
          if (isCustomSubMonth) {
            const items = pnlRes?.ok && Array.isArray(pnlRes.data?.items) ? pnlRes.data.items : [];
            const taxSum = items.reduce((s, r) => s + Number(r.tax || 0), 0);
            const buyerSum = items.reduce((s, r) => s + Number(r.buyer || 0), 0);
            const hasTax = items.some((r) => r.tax_status && r.tax_status !== "disabled");
            setDailyTaxSummary(hasTax ? { taxSum, buyerSum, items } : null);
            setPnlData([]);
          } else {
            setDailyTaxSummary(null);
            const pnlRows = pnlRes?.ok && Array.isArray(pnlRes.data) ? pnlRes.data : [];
            setPnlData(
              pnlRows.filter(
                (r) =>
                  r.month?.slice(0, 7) >= dateFrom.slice(0, 7) &&
                  r.month?.slice(0, 7) <= dateTo.slice(0, 7) &&
                  (!r.marketplace ||
                    ((!marketplace || r.marketplace === marketplace) &&
                      (!accountId || r.account_id === accountId)))
              )
            );
          }
          setLoading(false);
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setError(err.message);
          setLoading(false);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [searchParams, dateFrom, dateTo, marketplace, accountId, isCustomSubMonth]);

  if (loading) return <Spinner />;
  if (error)
    return (
      <div className="rounded-xl border border-[var(--color-error)]/30 bg-[var(--color-error-container)] p-4 text-sm text-[var(--color-error)]">
        {error}
      </div>
    );

  const rows = data?.items || [];
  const taxEnabled = pnlData.some((r) => r.tax_enabled);
  const taxRows = pnlData.filter((r) => r.tax_enabled && r.marketplace);

  if (!rows.length && !taxRows.length) return <EmptyState message={t("taxes.empty")} />;

  const grossSales = rows.reduce((acc, r) => acc + Number(r.sales || 0) + Number(r.returns || 0), 0);
  const income = grossSales > 0 ? grossSales : (sum(rows, "revenue") || 0);
  const netAccrued = sum(rows, "net_accrued") || 0;
  const calc = calculateUsnIncomeTax({
    income,
    rate: 0.06,
    fixedContributions: 0,
    hasEmployees,
  });
  const usn = calc.usnCalculated;
  const over300k = calc.over300k;
  const fixed = calc.fixedContributions;
  const total = dailyTaxSummary ? dailyTaxSummary.taxSum : calc.totalPayable;

  if (taxEnabled && taxRows.length > 0) {
    const isEstimated = taxRows.some((r) => r.tax_status !== "confirmed");
    const totalTaxBase = taxRows.reduce((s, r) => s + (r.tax_base_rub || 0), 0);
    const totalTaxRub = taxRows.reduce((s, r) => s + (r.tax_rub || 0), 0);
    const defaultTaxRate = taxRows[0]?.tax_rate_pct ?? 7;

    const monthlyTable = taxRows.map((r) => ({
      month: r.month,
      marketplace: r.marketplace ? r.marketplace.toUpperCase() : "Все",
      account_id: r.account_id || "Все",
      tax_base_rub: r.tax_base_rub,
      tax_rate_pct: `${r.tax_rate_pct}%`,
      tax_rub: r.tax_rub,
      tax_status: r.tax_status === "confirmed" ? "Подтверждён" : "Оценка (открытый период)",
    }));

    return (
      <div className="space-y-4">
        <div data-tour="summary" className="grid grid-cols-2 md:grid-cols-4 gap-3">
          <div className="md3-card-elevated p-4">
            <div className="text-xs text-[var(--color-on-surface-variant)] uppercase tracking-wider">
              Налогооблагаемая база
            </div>
            <div className="text-xl font-bold font-mono mt-1 text-[var(--color-on-surface)]">
              {moneyFmt(totalTaxBase)}
            </div>
            <div className="text-xs text-[var(--color-on-surface-variant)] mt-0.5">
              {isEstimated ? "Предварительно по отчётам" : "По закрытым отчётам реализации"}
            </div>
          </div>

          <div className="md3-card-elevated p-4">
            <div className="text-xs text-[var(--color-on-surface-variant)] uppercase tracking-wider">
              Ставка налога
            </div>
            <div className="text-xl font-bold font-mono mt-1 text-[var(--color-on-surface)]">
              {defaultTaxRate}%
            </div>
            <div className="text-xs text-[var(--color-on-surface-variant)] mt-0.5">
              Реализация маркетплейсов
            </div>
          </div>

          <div className="md3-card-elevated p-4">
            <div className="text-xs text-[var(--color-on-surface-variant)] uppercase tracking-wider">
              Расчётный налог
            </div>
            <div className="text-xl font-bold font-mono mt-1 text-[var(--color-primary)]">
              {isEstimated ? "≈ " : ""}
              {moneyFmt(totalTaxRub)}
            </div>
            <div className="text-xs text-[var(--color-on-surface-variant)] mt-0.5">
              За выбранный период {period}
            </div>
          </div>

          <div className="md3-card-elevated p-4">
            <div data-tour="status" className="text-xs text-[var(--color-on-surface-variant)] uppercase tracking-wider">
              Статус расчёта
            </div>
            <div
              className={`text-base font-bold mt-1.5 ${
                isEstimated ? "text-amber-700" : "text-emerald-700"
              }`}
            >
              {isEstimated ? "Оценка по открытым дням" : "Подтверждён отчётами"}
            </div>
            <div className="text-xs text-[var(--color-on-surface-variant)] mt-0.5">
              {isEstimated ? "Уточняется после закрытия" : "Данные сверены с актами"}
            </div>
          </div>
        </div>

        <section className="md3-card-elevated p-4">
          <h3 data-tour="tax" className="text-sm font-semibold text-[var(--color-on-surface)] mb-3">
            Налоги по маркетплейсам и периодам (P&L Overlay)
          </h3>
          <DataTable
            rows={monthlyTable}
            columns={[
              { key: "month", label: "Месяц" },
              { key: "marketplace", label: "Площадка" },
              { key: "account_id", label: "Кабинет" },
              { key: "tax_base_rub", label: "База налога", type: "money" },
              { key: "tax_rate_pct", label: "Ставка" },
              { key: "tax_rub", label: "Сумма налога", type: "money" },
              { key: "tax_status", label: "Статус" },
            ]}
            exportName={`Налоги ${period}`}
          />
        </section>
      </div>
    );
  }

  const summary = [{ period, income, net_accrued: netAccrued, usn, over300k, fixed, total }];

  return (
    <div className="space-y-4">
      <div data-tour="summary" className="grid grid-cols-2 md:grid-cols-5 gap-3">
        <div className="md3-card-elevated p-4">
          <div className="text-xs text-[var(--color-on-surface-variant)]">Налогооблагаемая база</div>
          <div className="text-lg font-semibold">{moneyFmt(income)}</div>
          <div className="text-xs text-[var(--color-on-surface-variant)] mt-0.5">Реализация за вычетом возвратов</div>
        </div>
        <div className="md3-card-elevated p-4">
          <div className="text-xs text-[var(--color-on-surface-variant)]">Начислено к выплате после комиссий</div>
          <div className="text-lg font-semibold">{moneyFmt(netAccrued)}</div>
          <div className="text-xs text-[var(--color-on-surface-variant)] mt-0.5">Справочно для сравнения с базой УСН</div>
        </div>
        <div className="md3-card-elevated p-4">
          <div className="text-xs text-[var(--color-on-surface-variant)]">УСН 6%</div>
          <div className="text-lg font-semibold">{moneyFmt(usn)}</div>
        </div>
        <div className="md3-card-elevated p-4">
          <div className="text-xs text-[var(--color-on-surface-variant)]">{t("taxes.over300kAnnual")}</div>
          <div className="text-lg font-semibold">{moneyFmt(over300k)}</div>
          <div className="text-xs text-[var(--color-on-surface-variant)] mt-0.5">
            {t("taxes.deductedContributions")}: {moneyFmt(calc.deductedContributions)}
          </div>
        </div>
        <div className="md3-card-elevated p-4">
          <div className="text-xs text-[var(--color-on-surface-variant)]">Итого налоги</div>
          <div className="text-lg font-semibold">{moneyFmt(total)}</div>
          <label className="mt-1 flex items-center gap-1.5 text-xs text-[var(--color-on-surface-variant)] cursor-pointer">
            <input
              type="checkbox"
              checked={hasEmployees}
              onChange={(e) => setHasEmployees(e.target.checked)}
            />
            {t("taxes.hasEmployees")}
          </label>
        </div>
      </div>
      <section className="md3-card-elevated p-4">
        <h3 data-tour="tax" className="text-sm font-semibold text-[var(--color-on-surface)] mb-3">Сводная таблица</h3>
        <DataTable
          rows={summary}
          preferredColumns={["period", "income", "net_accrued", "usn", "over300k", "fixed", "total"]}
          exportName={`Налоги ${period}`}
        />
      </section>
    </div>
  );
}
