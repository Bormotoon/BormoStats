import { useState, useEffect } from "react";
import { useSearchParams } from "react-router-dom";
import { getCurrentPrincipal, request, safeCall } from "../utils/api.js";
import { useI18n } from "../utils/i18n.jsx";
import { moneyFmt, percentFmt } from "../utils/formats.js";
import { Spinner } from "../components/StatusChip.jsx";
import { usePageFilters } from "../utils/usePageFilters.js";
import ExpenseForm from "../components/ExpenseForm.jsx";
import FulfillmentModelFilter from "../components/FulfillmentModelFilter.jsx";

function PnlCard({ label, value, accent, sub }) {
  return (
    <div className="md3-card-elevated p-4">
      <p className="text-xs font-semibold text-[var(--color-on-surface-variant)] uppercase tracking-wider">{label}</p>
      <p className={`text-xl font-bold font-mono mt-1 ${accent ? `text-[var(--color-${accent})]` : "text-[var(--color-on-surface)]"}`}>{value}</p>
      {sub && <p className="text-xs text-[var(--color-on-surface-variant)] mt-0.5">{sub}</p>}
    </div>
  );
}

export default function PnL() {
  const { t } = useI18n();
  const [searchParams] = useSearchParams();
  const fulfillmentModel = searchParams.get("fulfillmentModel") || "";
  const { query, dateFrom, dateTo, marketplace, accountId } = usePageFilters();
  const [daily, setDaily] = useState([]);
  const [dailyMeta, setDailyMeta] = useState(null);
  const [pnl, setPnl] = useState([]);
  const [expenses, setExpenses] = useState([]);
  const [loading, setLoading] = useState(true);
  const [canCreate, setCanCreate] = useState(false);
  const [loadError, setLoadError] = useState("");
  const [syncNotice, setSyncNotice] = useState("");

  const fetchData = (isCancelled) => {
    setLoading(true);
    const scopedQuery = fulfillmentModel ? { ...query, fulfillment_model: fulfillmentModel } : query;
    Promise.all([
      safeCall(() => request("/api/v1/pnl", { query: scopedQuery, admin: true })),
      safeCall(() => request("/api/v1/pnl/expenses", { admin: true })),
      safeCall(getCurrentPrincipal),
      safeCall(() => request("/api/v1/pnl/daily", { query: scopedQuery, admin: true })),
    ]).then(([pRes, eRes, meRes, dRes]) => {
      if (isCancelled && isCancelled()) return;
      setDaily(dRes.ok ? dRes.data.items : []);
      setDailyMeta(dRes.ok ? dRes.data : null);
      setPnl(
        pRes.ok
          ? pRes.data.filter(
              (r) =>
                r.month.slice(0, 7) >= dateFrom.slice(0, 7) &&
                r.month.slice(0, 7) <= dateTo.slice(0, 7) &&
                (!r.marketplace ||
                  ((!marketplace || r.marketplace === marketplace) &&
                    (!accountId || r.account_id === accountId)))
            )
          : []
      );
      setExpenses(eRes.ok ? eRes.data : []);
      setCanCreate(
        meRes.ok &&
          (meRes.data.auth_method === "admin_key" ||
            ["owner", "admin"].includes(meRes.data.role))
      );
      setLoadError(
        [
          !dRes.ok && `Дневной P&L: ${dRes.error}`,
          !pRes.ok && `P&L: ${pRes.error}`,
          !eRes.ok && `Расходы: ${eRes.error}`,
          !meRes.ok && `Не удалось проверить права: ${meRes.error}`,
        ]
          .filter(Boolean)
          .join(". ")
      );
      setLoading(false);
    });
  };

  useEffect(() => {
    let cancelled = false;
    fetchData(() => cancelled);
    return () => {
      cancelled = true;
    };
  }, [dateFrom, dateTo, marketplace, accountId, fulfillmentModel]);

  if (loading) return <div className="space-y-4"><FulfillmentModelFilter /><Spinner /></div>;

  const financeStatus = dailyMeta?.finance_status || "complete";
  const financeComplete = financeStatus === "complete";
  const salesRevFallback = dailyMeta?.sales_revenue ?? 0;
  const totalRevenue = financeComplete
    ? daily.reduce((s, r) => s + r.revenue, 0)
    : salesRevFallback || daily.reduce((s, r) => s + r.revenue, 0);
  const totalNetAccrued = daily.reduce((s, r) => s + r.net_accrued, 0);
  const totalCogs = daily.reduce((s, r) => s + r.cogs, 0);
  const totalGross = daily.reduce(
    (s, r) => s + (r.gross_profit_rub != null ? r.gross_profit_rub : (r.net_accrued - r.cogs + (r.ads_in_accrued_rub || 0))),
    0,
  );
  const totalOperating = daily.reduce(
    (s, r) => s + (r.operating_profit_rub != null ? r.operating_profit_rub : (r.before_tax ?? (r.net_accrued - r.cogs))),
    0,
  );
  const totalNet = daily.reduce((s, r) => s + (r.profit || 0), 0);
  const totalAdCost = daily.reduce((s, r) => s + r.ads, 0);
  const totalAdditional = daily.reduce((s, r) => s + r.external, 0);
  const marketplaceDeductions = financeComplete
    ? Math.max(0, totalRevenue - totalNetAccrued)
    : null;
  const bridge = dailyMeta?.reconciliation_bridge;
  const triggerFinanceSync = async () => {
    setSyncNotice("Запуск дозагрузки финансовых данных...");
    const res = await safeCall(() =>
      request("/api/v1/sync/run", {
        method: "POST",
        body: { marketplace: marketplace || "all", datasets: ["finance"], date_from: dateFrom, date_to: dateTo },
      })
    );
    setSyncNotice(res.ok ? "Задача дозагрузки финансового отчёта поставлена в очередь." : `Ошибка запуска: ${res.error}`);
  };
  const taxEnabled = pnl.some((r) => r.tax_enabled);
  const incompleteTax = pnl.some((r) => r.tax_enabled && r.tax_status !== "confirmed");
  const taxLabels = [...new Set(pnl.filter((r) => r.tax_enabled).map((r) => r.tax_label || `${r.tax_rate_pct}%`))];
  const taxRate = pnl.find((r) => r.tax_enabled)?.tax_rate_pct;
  const totalTax = daily.reduce((s, r) => s + (r.tax), 0);
  const total = (key) => pnl.reduce((s, r) => s + (r[key] || 0), 0);
  const netRevenue = totalRevenue;
  // gross margin of the whole period: an average of monthly percentages would weigh a
  // month with little revenue as much as the best month
  const avgMargin = netRevenue ? (totalGross / netRevenue) * 100 : 0;
  const noCosts = pnl.length > 0 && totalCogs === 0 && totalRevenue > 0;

  return (
    <div className="space-y-4">
      <FulfillmentModelFilter />
      {fulfillmentModel && (
        <div className="rounded-xl border border-[var(--color-outline-variant)] bg-[var(--color-surface-container-low)] px-3 py-2 text-xs text-[var(--color-on-surface-variant)]">
          {t("fulfillment.excludedPnlNotice")}
          {Math.abs(dailyMeta?.excluded_unattributed_rub || 0) > 0.01 ? (
            <>: <span className="font-mono font-semibold">{moneyFmt(dailyMeta.excluded_unattributed_rub)}</span></>
          ) : null}
        </div>
      )}
      {(marketplace || fulfillmentModel) && Math.abs(dailyMeta?.excluded_loan_interest_rub || 0) > 0.01 && (
        <div className="rounded-xl border border-[var(--color-outline-variant)] bg-[var(--color-surface-container-low)] px-3 py-2 text-xs text-[var(--color-on-surface-variant)]">
          {t("fulfillment.excludedLoanInterestNotice")}: <span className="font-mono font-semibold">{moneyFmt(dailyMeta.excluded_loan_interest_rub)}</span>
        </div>
      )}
      {loadError && <p role="alert" className="rounded-xl p-3 text-sm text-[var(--color-error)]">{loadError}</p>}
      {!financeComplete && (
        <div className="rounded-xl border border-amber-300 bg-amber-50 p-4 text-sm text-amber-900 space-y-2">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p className="font-semibold">
              Статус финансовых данных: {financeStatus === "rate_limited" ? (marketplace === "ym" ? "Ожидание лимита API (HTTP 420)" : marketplace ? "Ожидание лимита API (HTTP 429)" : "Ожидание лимита API") : financeStatus === "partial" ? "Загружены частично" : "Не загружены за период"}
            </p>
            <button data-tour="syncFinance"
              type="button"
              onClick={triggerFinanceSync}
              className="rounded-lg border border-amber-400 bg-white px-3 py-1.5 text-xs font-medium hover:bg-amber-100"
            >
              Дозагрузить финансовые данные
            </button>
          </div>
          <p>{dailyMeta?.finance_error_message || "Финансовый отчёт за выбранный период отсутствует или загружен частично. Нулевые начисления не считаются подтверждённым убытком."}</p>
          {dailyMeta?.last_finance_report_at && (
            <p className="text-xs">Последний успешный финансовый отчёт: {dailyMeta.last_finance_report_at}</p>
          )}
          {syncNotice && <p className="text-xs font-medium">{syncNotice}</p>}
        </div>
      )}
      {canCreate ? <ExpenseForm onSaved={() => fetchData()} /> : <p className="text-sm text-[var(--color-on-surface-variant)]">Внешние расходы может добавлять администратор организации.</p>}
      <div data-tour="summary" className="grid grid-cols-2 md:grid-cols-4 gap-3">
        <PnlCard label="Выручка по продажам" value={moneyFmt(totalRevenue)} accent="success" sub={financeComplete ? "По финансовому отчёту" : "По выкупам (stg_sales)"} />
        <PnlCard label="Маржинальная прибыль" value={financeComplete ? moneyFmt(totalGross) : "Неполные данные"} accent={financeComplete ? "success" : "warning"} sub={financeComplete ? `${percentFmt(avgMargin / 100)} от выручки за вычетом возвратов` : "Ожидается финансовый отчёт"} />
        <PnlCard label="Операционная прибыль" value={financeComplete ? moneyFmt(totalOperating) : "Неполные данные"} accent={!financeComplete ? "warning" : totalOperating >= 0 ? "success" : "error"} />
        <PnlCard label="Чистая прибыль" value={financeComplete ? `${incompleteTax ? "≈ " : ""}${moneyFmt(totalNet)}` : "Неполные данные"} accent={!financeComplete ? "warning" : totalNet >= 0 ? "success" : "error"}
          sub={loadError ? "Ошибка загрузки" : !financeComplete ? "Расчёт отложен до загрузки финансового отчёта" : `За ${dateFrom} — ${dateTo}. ` + (incompleteTax ? "Предварительно: часть налога рассчитана по ценам покупателя за вычетом возвратов" : taxEnabled ? "После налога по отчётам о реализации" : "До налога")} />
      </div>
      {bridge && (
        <div className="md3-card-elevated p-4 text-sm space-y-2">
          <h3 data-tour="bridge" className="font-semibold">Мост сверки (Продажи → Возвраты → Комиссия и удержания → Начислено к выплате)</h3>
          <div className="grid grid-cols-2 md:grid-cols-4 gap-3 font-mono text-xs">
            <div><span className="block text-[var(--color-on-surface-variant)]">Продажи (брутто)</span><span>{moneyFmt(bridge.sales_gross_rub)}</span></div>
            <div><span className="block text-[var(--color-on-surface-variant)]">Возвраты</span><span>−{moneyFmt(bridge.returns_rub)}</span></div>
            <div><span className="block text-[var(--color-on-surface-variant)]">Комиссия и удержания</span><span>−{moneyFmt(bridge.commission_and_fees_rub)}</span></div>
            <div><span className="block text-[var(--color-on-surface-variant)]">Начислено к выплате</span><span>{bridge.net_accrued_rub != null ? moneyFmt(bridge.net_accrued_rub) : "Ожидает фин. отчёт"}</span></div>
          </div>
          <p className="text-xs text-[var(--color-on-surface-variant)]">
            Методика расчёта: заказы и выкупы агрегируются в часовом поясе Europe/Moscow; выручка по продажам отражается по дате события, финансовые начисления — по дате транзакции отчёта.
          </p>
        </div>
      )}

      {noCosts && (
        <div className="rounded-xl border border-[var(--color-warning,orange)]/40 p-3 text-sm">
          Себестоимость товаров не заведена, поэтому прибыль посчитана без неё: это то, что остаётся
          после всех удержаний маркетплейсов и рекламы. Задайте себестоимость (раздел{" "}
          <a href="#/pricing?tab=costs" className="underline font-medium">Цены → Себестоимость</a>),
          и она вычтется автоматически.
        </div>
      )}

      {taxEnabled && (
        <div className="md3-card-elevated p-4 text-sm">
          Налогообложение: <strong>{taxLabels.length ? taxLabels.join(", ") : `${taxRate}%`}</strong>.
          {" "}Расчёт ведётся по отчётам реализации маркетплейсов и настройкам кабинетов (
          <a href="#/taxes" className="underline font-medium">изменить в разделе «Налоги»</a>).
          {incompleteTax && <p className="mt-1">Пока нет полного отчёта, налог предварительно считается по ценам покупателя за вычетом возвратов.
            После загрузки отчёта расчёт автоматически уточняется.</p>}
        </div>
      )}

      <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
        <div className="md3-card-elevated p-4">
          <h3 id="pnl-monthly" data-tour="monthly" className="text-sm font-semibold mb-3">P&L по месяцам · полные месяцы</h3>
          <div role="region" aria-labelledby="pnl-monthly" tabIndex={0} className="space-y-1 max-h-[400px] overflow-y-auto scrollbar-gap-[6px]">
            {pnl.map((row, i) => (
              <div key={i} className="flex flex-col gap-1 py-2 border-b border-[var(--color-outline-variant)] last:border-0 text-sm">
                <div>
                  <p className="font-medium">{row.month}</p>
                  <p className="text-xs text-[var(--color-on-surface-variant)]">{row.marketplace ? `${row.marketplace} · ${row.account_id}` : "косвенные расходы"}</p>
                </div>
                <div className="text-right">
                  {row.tax_enabled && <>
                    <p className="text-xs">До налога: {moneyFmt(row.profit_before_tax_rub)}</p>
                    <p className="text-xs">{row.tax_status === "estimated" ? "Предварительная база" : "База налога"}: {row.tax_base_rub == null ? "нет отчёта" : moneyFmt(row.tax_base_rub)}</p>
                    <p className="text-xs">{row.tax_label || `Налог ${row.tax_rate_pct}%`}: {row.tax_rub == null ? "нет отчёта" : moneyFmt(row.tax_rub)}</p>
                    {row.vat_enabled && (row.vat_rub || 0) > 0 && <p className="text-xs text-[var(--color-on-surface-variant)]">в т.ч. НДС {row.vat_rate_pct}%: {moneyFmt(row.vat_rub)}</p>}
                    {row.tax_status === "estimated" && <p className="text-xs">Предварительно, до полного отчёта</p>}
                    {row.tax_error_reason && <p className="text-xs text-amber-700">{row.tax_error_reason}</p>}
                  </>}
                  <p className="font-mono font-semibold">
                    {row.finance_status && row.finance_status !== "complete"
                      ? "Неполные финансовые данные"
                      : row.net_profit_rub == null
                      ? "После налога: —"
                      : moneyFmt(row.net_profit_rub)}
                  </p>
                </div>
              </div>
            ))}
          </div>
        </div>

        <div className="md3-card-elevated p-4">
          <h3 data-tour="structure" className="text-sm font-semibold mb-3">Структура расходов за период</h3>
          <div className="space-y-3">
            <div className="flex justify-between text-sm">
              <span className="text-[var(--color-on-surface-variant)]">Реклама</span>
              <span className="font-mono font-semibold">{dailyMeta?.ads_status === "missing" && totalAdCost === 0 ? "Нет данных" : moneyFmt(totalAdCost)}</span>
            </div>
            <div className="flex justify-between text-sm">
              <span className="text-[var(--color-on-surface-variant)]">Удержания маркетплейсов</span>
              <span className="font-mono font-semibold">{financeComplete ? moneyFmt(marketplaceDeductions) : "Неполные финансовые данные"}</span>
            </div>
            <div className="flex justify-between text-sm font-semibold">
              <span>Начислено маркетплейсами</span>
              <span className="font-mono">{financeComplete ? moneyFmt(totalNetAccrued) : "Неполные финансовые данные"}</span>
            </div>
            <div className="flex justify-between text-sm">
              <span className="text-[var(--color-on-surface-variant)]">Себестоимость</span>
              <span className="font-mono font-semibold">{moneyFmt(totalCogs)}</span>
            </div>
            <div className="border-t border-[var(--color-outline-variant)] pt-2 flex justify-between text-sm font-semibold">
              <span>Косвенные расходы</span>
              <span className="font-mono">{moneyFmt(totalAdditional)}</span>
            </div>
            {taxEnabled && <div className="border-t border-[var(--color-outline-variant)] pt-2 flex justify-between text-sm font-semibold">
              <span>Налог {taxRate}%{incompleteTax ? " · предварительно" : " · закрытые отчёты"}</span>
              <span className="font-mono">{moneyFmt(totalTax)}</span>
            </div>}
          </div>
        </div>

        <div className="md3-card-elevated p-4">
          <h3 id="pnl-expenses" data-tour="expenses" className="text-sm font-semibold mb-3">Внешние (косвенные) расходы</h3>
          {expenses.length === 0 && (
            <p className="text-sm text-[var(--color-on-surface-variant)]">Нет данных</p>
          )}
          <div role="region" aria-labelledby="pnl-expenses" tabIndex={0} className="space-y-1 max-h-[400px] overflow-y-auto scrollbar-gap-[6px]">
            {expenses.map((exp) => (
              <div key={exp.expense_id} className="flex justify-between items-center py-1.5 border-b border-[var(--color-outline-variant)] last:border-0 text-sm">
                <div>
                  <p className="font-medium">{exp.category}</p>
                  <p className="text-xs text-[var(--color-on-surface-variant)]">{exp.expense_date ? new Date(`${exp.expense_date}T00:00:00`).toLocaleDateString("ru-RU") : `${exp.month} (за месяц)`}</p>
                  {exp.description && <p className="text-xs text-[var(--color-on-surface-variant)] break-words">{exp.description}</p>}
                </div>
                <p className="font-mono">{moneyFmt(exp.amount_rub)}</p>
              </div>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}
