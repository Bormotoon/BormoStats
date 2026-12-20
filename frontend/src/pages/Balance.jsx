import { useCallback, useEffect, useMemo, useState } from "react";
import { Camera, FileXls, Scales } from "@phosphor-icons/react";
import { getCurrentPrincipal, request, safeCall } from "../utils/api.js";
import { usePageFilters } from "../utils/usePageFilters.js";
import { useI18n } from "../utils/i18n.jsx";
import { isoDay, moneyFmt, nullableMoneyFmt, numberFmt, ruDate } from "../utils/formats.js";
import MetricCard from "../components/MetricCard.jsx";
import DataTable from "../components/DataTable.jsx";
import { Badge, EmptyState, Spinner } from "../components/StatusChip.jsx";
import BalanceReconciliationCard from "../components/finance/BalanceReconciliationCard.jsx";
import RestrictedAccessCard from "../components/finance/RestrictedAccessCard.jsx";
import {
  formatMarketplaceLabel,
  isAdminOrOwner,
  triggerProtectedDownload,
  useFinanceStrings,
} from "../components/finance/financeUtils.js";

const inputCls =
  "rounded-lg border border-[var(--color-outline-variant)] bg-[var(--color-surface)] px-2.5 py-1.5 text-xs text-[var(--color-on-surface)] focus:outline-none focus:border-[var(--color-primary)]";

function BalanceRow({ label, value, sub, indent = false, bold = false }) {
  return (
    <div
      className={`flex items-start justify-between gap-3 py-2 border-b border-[var(--color-outline-variant)] last:border-0 tabular-nums ${
        indent ? "pl-4 text-xs" : "text-sm"
      } ${bold ? "font-bold text-[var(--color-on-surface)]" : ""}`}
    >
      <div className="min-w-0">
        <span className={indent ? "text-[var(--color-on-surface-variant)]" : ""}>{label}</span>
        {sub && <p className="text-[11px] text-[var(--color-on-surface-variant)] mt-0.5">{sub}</p>}
      </div>
      <span className="font-mono whitespace-nowrap">{moneyFmt(value)}</span>
    </div>
  );
}

export default function Balance() {
  const { lang } = useI18n();
  const str = useFinanceStrings().balance;
  const { dateTo, marketplace, accountId } = usePageFilters();
  const mpParam = marketplace || "all";

  const [principal, setPrincipal] = useState(null);
  const [authChecked, setAuthChecked] = useState(false);
  const [authError, setAuthError] = useState("");

  const [asOf, setAsOf] = useState(() => dateTo || isoDay(0));
  const [ebitdaMultiplier, setEbitdaMultiplier] = useState("");
  const [headcount, setHeadcount] = useState("");

  const [balance, setBalance] = useState(null);
  const [history, setHistory] = useState([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [snapBusy, setSnapBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [exporting, setExporting] = useState(false);
  const [exportError, setExportError] = useState("");

  useEffect(() => {
    let cancelled = false;
    safeCall(getCurrentPrincipal).then((res) => {
      if (cancelled) return;
      if (res.ok) setPrincipal(res.data);
      else setAuthError(res.error || "Ошибка проверки прав доступа");
      setAuthChecked(true);
    });
    return () => {
      cancelled = true;
    };
  }, []);

  const allowed = useMemo(() => isAdminOrOwner(principal), [principal]);

  const loadBalance = useCallback(async () => {
    if (!allowed) return;
    setLoading(true);
    setError("");
    try {
      const query = {
        as_of: asOf || undefined,
        marketplace: mpParam,
        account_id: accountId || undefined,
      };
      if (ebitdaMultiplier !== "" && Number.isFinite(Number(ebitdaMultiplier))) {
        query.ebitda_multiplier = Number(ebitdaMultiplier);
      }
      if (headcount !== "" && Number.isFinite(Number(headcount))) {
        query.headcount = Math.max(0, Math.round(Number(headcount)));
      }
      const [balRes, histRes] = await Promise.all([
        request("/api/v1/balance", { query }),
        safeCall(() => request("/api/v1/balance/history", { query: { limit: 24, offset: 0 } })),
      ]);
      setBalance(balRes);
      if (histRes.ok && Array.isArray(histRes.data?.items)) {
        setHistory(histRes.data.items);
      }
    } catch (err) {
      setError(err.message || "Не удалось загрузить управленческий баланс");
    } finally {
      setLoading(false);
    }
  }, [allowed, asOf, mpParam, accountId, ebitdaMultiplier, headcount]);

  useEffect(() => {
    if (allowed) loadBalance();
  }, [allowed, loadBalance]);

  const handleSaveSnapshot = async () => {
    if (!allowed) return;
    setSnapBusy(true);
    setNotice("");
    setError("");
    try {
      const body = { as_of: asOf || undefined };
      if (ebitdaMultiplier !== "" && Number.isFinite(Number(ebitdaMultiplier))) {
        body.ebitda_multiplier = Number(ebitdaMultiplier);
      }
      if (headcount !== "" && Number.isFinite(Number(headcount))) {
        body.headcount = Math.max(0, Math.round(Number(headcount)));
      }
      await request("/api/v1/balance/snapshot", { method: "POST", body });
      setNotice(lang === "en" ? "Monthly balance snapshot saved" : "Снимок баланса сохранён в историю");
      await loadBalance();
    } catch (err) {
      setError(err.message || "Ошибка сохранения снимка баланса");
    } finally {
      setSnapBusy(false);
    }
  };

  const handleExportXlsx = async () => {
    if (!allowed) return;
    setExporting(true);
    setExportError("");
    try {
      const qs = new URLSearchParams({ as_of: asOf || isoDay(0), marketplace: mpParam });
      if (accountId) qs.set("account_id", accountId);
      if (ebitdaMultiplier !== "") qs.set("ebitda_multiplier", ebitdaMultiplier);
      if (headcount !== "") qs.set("headcount", headcount);

      const assets = balance?.assets;
      const liab = balance?.liabilities;
      const eq = balance?.equity;
      const rec = balance?.reconciliation;

      const fallbackSheets = balance
        ? [
            {
              name: "Баланс",
              columns: [
                { label: "Раздел", type: "text" },
                { label: "Статья", type: "text" },
                { label: "Сумма, ₽", type: "money" },
              ],
              rows: [
                ["Активы", str.cash, assets?.cash_rub ?? 0],
                ["Активы", `${str.receivable} — WB`, assets?.receivable?.wb_rub ?? 0],
                ["Активы", `${str.receivable} — Ozon`, assets?.receivable?.ozon_rub ?? 0],
                ["Активы", `${str.receivable} — Яндекс Маркет`, assets?.receivable?.ym_rub ?? 0],
                ["Активы", `${str.inventory} — ${str.mpWarehouse}`, assets?.inventory?.mp_warehouse_rub ?? 0],
                ["Активы", `${str.inventory} — ${str.ownWarehouse}`, assets?.inventory?.own_warehouse_rub ?? 0],
                ["Активы", `${str.inventory} — ${str.inTransit}`, assets?.inventory?.in_transit_rub ?? 0],
                ["Активы", str.totalAssets, assets?.total_assets_rub ?? 0],
                ["Пассивы", str.loansPrincipal, liab?.loans_principal_rub ?? 0],
                ["Пассивы", str.taxPayable, liab?.tax_payable_rub ?? 0],
                ["Пассивы", str.vatPayable, liab?.vat_payable_rub ?? 0],
                ["Пассивы", str.totalLiabilities, liab?.total_liabilities_rub ?? 0],
                ["Капитал", str.equity, eq?.equity_rub ?? 0],
              ],
            },
            {
              name: "Дебиторка МП",
              columns: [
                { label: "Площадка", type: "text" },
                { label: "Кабинет", type: "text" },
                { label: "Дебиторка, ₽", type: "money" },
                { label: "К выводу", type: "text" },
              ],
              rows: (assets?.receivable?.accounts || []).map((a) => [
                formatMarketplaceLabel(a.marketplace, lang),
                a.account_title || a.account_id,
                a.receivable_rub,
                a.for_withdraw_display,
              ]),
            },
            {
              name: "Сверка",
              columns: [
                { label: "Проверка", type: "text" },
                { label: "Статус", type: "text" },
                { label: "Разница, ₽", type: "money" },
              ],
              rows: (rec?.checks || []).map((c) => [c.title, c.status, c.diff_rub]),
            },
          ]
        : null;

      await triggerProtectedDownload(
        `/api/v1/balance/export.xlsx?${qs.toString()}`,
        `balance_sheet_${asOf || isoDay(0)}.xlsx`,
        fallbackSheets,
      );
    } catch (err) {
      setExportError(err.message || "Не удалось выгрузить XLSX");
    } finally {
      setExporting(false);
    }
  };

  if (!authChecked) return <Spinner />;
  if (authError) {
    return (
      <div role="alert" className="rounded-xl border border-[var(--color-error)]/30 bg-[var(--color-error-container)] p-4 text-sm text-[var(--color-error)]">
        {authError}
      </div>
    );
  }
  if (!allowed) {
    return <RestrictedAccessCard sectionTitle={str.title} role={principal?.role} />;
  }

  const assets = balance?.assets;
  const liab = balance?.liabilities;
  const eq = balance?.equity;
  const kpis = balance?.kpis;
  const arAccounts = assets?.receivable?.accounts || [];
  const mpInventory = assets?.inventory?.by_marketplace || [];

  return (
    <div className="space-y-4">
      {/* Top Control Bar */}
      <section className="md3-card-elevated p-3.5 space-y-3">
        <div className="flex flex-wrap items-end justify-between gap-3">
          <div className="flex flex-wrap items-end gap-3">
            <label className="flex flex-col gap-1">
              <span className="text-[11px] font-semibold text-[var(--color-on-surface-variant)]">
                {str.asOf}
              </span>
              <input
                type="date"
                value={asOf}
                onChange={(e) => e.target.value && setAsOf(e.target.value)}
                className={inputCls}
              />
            </label>

            <label className="flex flex-col gap-1">
              <span className="text-[11px] font-semibold text-[var(--color-on-surface-variant)]">
                {str.ebitdaMult}
              </span>
              <input
                type="number"
                min="0"
                max="100"
                step="0.1"
                placeholder={kpis ? String(kpis.ebitda_multiplier) : "2.0"}
                value={ebitdaMultiplier}
                onChange={(e) => setEbitdaMultiplier(e.target.value)}
                className={`${inputCls} w-28`}
              />
            </label>

            <label className="flex flex-col gap-1">
              <span className="text-[11px] font-semibold text-[var(--color-on-surface-variant)]">
                {str.headcount}
              </span>
              <input
                type="number"
                min="0"
                max="100000"
                step="1"
                placeholder={kpis ? String(kpis.headcount) : "1"}
                value={headcount}
                onChange={(e) => setHeadcount(e.target.value)}
                className={`${inputCls} w-24`}
              />
            </label>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              data-tour="save-snapshot"
              disabled={snapBusy || loading}
              onClick={handleSaveSnapshot}
              className="inline-flex items-center gap-1.5 rounded-xl bg-[var(--color-primary)] px-3.5 py-2 text-xs font-semibold text-white hover:opacity-90 disabled:opacity-50 active:scale-[0.96] transition-transform"
            >
              <Camera size={15} aria-hidden="true" />
              <span>{snapBusy ? str.savingSnapshot : str.saveSnapshot}</span>
            </button>

            <button
              type="button"
              data-tour="excel"
              disabled={exporting || loading}
              onClick={handleExportXlsx}
              className="inline-flex items-center gap-1.5 rounded-xl border border-[var(--color-outline-variant)] px-3 py-2 text-xs font-semibold text-[var(--color-on-surface)] hover:bg-[var(--color-surface-container)] disabled:opacity-50 active:scale-[0.96] transition-transform"
            >
              <FileXls size={15} aria-hidden="true" />
              <span>{exporting ? "..." : str.exportXlsx}</span>
            </button>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2 text-xs text-[var(--color-on-surface-variant)]">
          <Badge variant="default">
            {formatMarketplaceLabel(mpParam, lang)}
            {accountId ? ` · ${accountId}` : ""}
          </Badge>
          {balance?.scope_note && (
            <span className="text-xs text-[var(--color-on-surface-variant)]">{balance.scope_note}</span>
          )}
        </div>

        {notice && (
          <div role="status" className="rounded-xl border border-[var(--color-success)]/30 bg-[var(--color-success-container)]/50 px-3 py-2 text-xs text-[var(--color-success)]">
            {notice}
          </div>
        )}
        {(error || exportError) && (
          <div role="alert" className="rounded-xl border border-[var(--color-error)]/30 bg-[var(--color-error-container)] px-3 py-2 text-xs text-[var(--color-error)]">
            {error || exportError}
          </div>
        )}
      </section>

      {loading ? (
        <Spinner />
      ) : !balance ? (
        <EmptyState message={lang === "en" ? "Balance sheet data unavailable" : "Нет данных для построения баланса"} />
      ) : (
        <>
          {/* Top Capital KPIs */}
          <div data-tour="summary" className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-5 gap-3 tabular-nums">
            <MetricCard
              label={str.equity}
              value={moneyFmt(eq?.equity_rub)}
              accent={Number(eq?.equity_rub || 0) >= 0 ? "success" : "error"}
              subvalue={`${lang === "en" ? "As of" : "На"} ${ruDate(balance.as_of)}`}
            />
            <MetricCard
              label={str.equityMom}
              value={
                eq?.equity_mom_growth_pct !== null && eq?.equity_mom_growth_pct !== undefined
                  ? `${eq.equity_mom_growth_pct >= 0 ? "+" : ""}${numberFmt(eq.equity_mom_growth_pct, 2)}%`
                  : "—"
              }
              subvalue={
                eq?.equity_mom_growth_rub !== null && eq?.equity_mom_growth_rub !== undefined
                  ? `${eq.equity_mom_growth_rub >= 0 ? "+" : ""}${moneyFmt(eq.equity_mom_growth_rub)}`
                  : lang === "en"
                    ? "Save previous month snapshot"
                    : "Нужен снимок прошлого месяца"
              }
              accent={
                eq?.equity_mom_growth_rub == null
                  ? undefined
                  : eq.equity_mom_growth_rub >= 0
                    ? "success"
                    : "error"
              }
            />
            <MetricCard
              label={str.valuation}
              value={moneyFmt(kpis?.valuation_rub)}
              subvalue={`EBITDA 12м (${moneyFmt(kpis?.ebitda_12m_rub)}) × ${numberFmt(kpis?.ebitda_multiplier, 1)}x`}
              accent="blue"
            />
            <MetricCard
              label={str.creditLoad}
              value={
                kpis?.credit_load_pct !== null && kpis?.credit_load_pct !== undefined
                  ? `${numberFmt(kpis.credit_load_pct, 2)}%`
                  : "—"
              }
              subvalue={`${lang === "en" ? "Debt / Assets" : "Долг / Активы"}`}
              accent={Number(kpis?.credit_load_pct || 0) > 50 ? "warning" : undefined}
            />
            <MetricCard
              label={str.teamKpi}
              value={nullableMoneyFmt(kpis?.net_profit_monthly_per_employee_rub ?? kpis?.net_profit_12m_per_employee_rub)}
              subvalue={`${lang === "en" ? "Payroll/emp" : "ФОТ/сотр."}: ${nullableMoneyFmt(kpis?.payroll_per_employee_rub)} · ${numberFmt(kpis?.headcount || 0)} чел.`}
            />
          </div>

          {/* Assets vs Liabilities + Equity */}
          <div data-tour="assets-liabilities" className="grid grid-cols-1 lg:grid-cols-2 gap-4">
            {/* Left: Assets */}
            <section className="md3-card-elevated p-4 space-y-2">
              <div className="flex items-center justify-between gap-2 pb-2 border-b border-[var(--color-outline-variant)]">
                <h2 className="text-base font-bold text-[var(--color-on-surface)] flex items-center gap-2">
                  <Scales size={18} className="text-[var(--color-primary)]" aria-hidden="true" />
                  <span>{str.assets}</span>
                </h2>
                <span className="font-mono font-bold text-base tabular-nums">
                  {moneyFmt(assets?.total_assets_rub)}
                </span>
              </div>

              <BalanceRow
                label={str.cash}
                value={assets?.cash_rub}
                sub={str.orgLevel}
                bold
              />

              <BalanceRow label={str.receivable} value={assets?.receivable?.total_rub} bold />
              <BalanceRow label="WB" value={assets?.receivable?.wb_rub} sub={assets?.receivable?.wb_for_withdraw_rub != null ? `${lang === "en" ? "To withdraw" : "К выводу"}: ${moneyFmt(assets.receivable.wb_for_withdraw_rub)}` : undefined} indent />
              <BalanceRow label="Ozon" value={assets?.receivable?.ozon_rub} indent />
              <BalanceRow label={lang === "en" ? "Yandex Market" : "Яндекс Маркет"} value={assets?.receivable?.ym_rub} indent />

              <BalanceRow label={str.inventory} value={assets?.inventory?.total_rub} bold />
              <BalanceRow label={str.mpWarehouse} value={assets?.inventory?.mp_warehouse_rub} indent />
              <BalanceRow label={str.ownWarehouse} value={assets?.inventory?.own_warehouse_rub} sub={str.orgLevel} indent />
              <BalanceRow label={str.inTransit} value={assets?.inventory?.in_transit_rub} sub={str.orgLevel} indent />

              <div className="pt-2 border-t-2 border-[var(--color-outline)] flex items-center justify-between text-sm font-bold tabular-nums">
                <span>{str.totalAssets}</span>
                <span className="font-mono text-base">{moneyFmt(assets?.total_assets_rub)}</span>
              </div>
            </section>

            {/* Right: Liabilities & Equity */}
            <section className="md3-card-elevated p-4 space-y-2 flex flex-col justify-between">
              <div className="space-y-2">
                <div className="flex items-center justify-between gap-2 pb-2 border-b border-[var(--color-outline-variant)]">
                  <h2 className="text-base font-bold text-[var(--color-on-surface)]">{str.liabilitiesAndEquity}</h2>
                  <span className="font-mono font-bold text-base tabular-nums">
                    {moneyFmt(Number(liab?.total_liabilities_rub || 0) + Number(eq?.equity_rub || 0))}
                  </span>
                </div>

                <BalanceRow
                  label={str.loansPrincipal}
                  value={liab?.loans_principal_rub}
                  sub={str.orgLevel}
                  bold
                />
                <BalanceRow
                  label={str.taxPayable}
                  value={liab?.tax_payable_rub}
                  sub={`${lang === "en" ? "Accrued" : "Начислено"} ${moneyFmt(liab?.tax_accrued_rub)} − ${lang === "en" ? "Paid" : "Уплачено"} ${moneyFmt(liab?.tax_paid_rub)}`}
                />
                <BalanceRow
                  label={str.vatPayable}
                  value={liab?.vat_payable_rub}
                  sub={`${lang === "en" ? "Accrued" : "Начислено"} ${moneyFmt(liab?.vat_accrued_rub)} − ${lang === "en" ? "Paid" : "Уплачено"} ${moneyFmt(liab?.vat_paid_rub)}`}
                />
                <BalanceRow label={str.accountsPayable} value={liab?.accounts_payable_rub} />

                <BalanceRow label={str.totalLiabilities} value={liab?.total_liabilities_rub} bold />

                <div className="rounded-xl border border-[var(--color-primary)]/30 bg-[var(--color-primary-container)]/30 px-3 py-2.5 mt-2 flex items-center justify-between tabular-nums">
                  <div>
                    <p className="text-sm font-bold text-[var(--color-on-surface)]">{str.equity}</p>
                    <p className="text-[11px] text-[var(--color-on-surface-variant)]">
                      {lang === "en" ? "Assets − Liabilities" : "Активы − Обязательства"}
                    </p>
                  </div>
                  <span className="font-mono text-lg font-bold text-[var(--color-primary)]">
                    {moneyFmt(eq?.equity_rub)}
                  </span>
                </div>
              </div>

              <div className="pt-2 border-t-2 border-[var(--color-outline)] flex items-center justify-between text-sm font-bold tabular-nums">
                <span>{str.liabilitiesAndEquity}</span>
                <span className="font-mono text-base">
                  {moneyFmt(Number(liab?.total_liabilities_rub || 0) + Number(eq?.equity_rub || 0))}
                </span>
              </div>
            </section>
          </div>

          {/* Per-Account AR & Per-Marketplace Inventory Breakdown */}
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
            <section className="md3-card-elevated p-4 space-y-3">
              <h3 className="text-sm font-semibold text-[var(--color-on-surface)] text-balance">
                {lang === "en" ? "Receivables by Marketplace Account" : "Дебиторка площадок по кабинетам"}
              </h3>
              {arAccounts.length > 0 ? (
                <DataTable
                  rows={arAccounts}
                  rowKey={(r) => `${r.marketplace}-${r.account_id}`}
                  filterable={false}
                  maxHeight="34vh"
                  minWidth={520}
                  columns={[
                    {
                      key: "marketplace",
                      label: lang === "en" ? "Marketplace" : "Площадка",
                      type: "text",
                      value: (r) => formatMarketplaceLabel(r.marketplace, lang),
                    },
                    {
                      key: "account_title",
                      label: lang === "en" ? "Account" : "Кабинет",
                      type: "text",
                      value: (r) => r.account_title || r.account_id,
                    },
                    { key: "receivable_rub", label: lang === "en" ? "Receivable" : "Дебиторка", type: "money" },
                    {
                      key: "for_withdraw_display",
                      label: lang === "en" ? "To Withdraw" : "К выводу",
                      type: "text",
                      render: (r) => <span className="font-mono text-xs">{r.for_withdraw_display || str.notApplicable}</span>,
                    },
                  ]}
                />
              ) : (
                <EmptyState message={lang === "en" ? "No marketplace receivables" : "Нет данных по дебиторке площадок"} />
              )}
            </section>

            <section className="md3-card-elevated p-4 space-y-3">
              <h3 className="text-sm font-semibold text-[var(--color-on-surface)] text-balance">
                {lang === "en" ? "MP Warehouse Stock Valuation" : "Товар на складах МП в себестоимости"}
              </h3>
              {mpInventory.length > 0 ? (
                <DataTable
                  rows={mpInventory}
                  rowKey={(r) => `${r.marketplace}-${r.account_id}`}
                  filterable={false}
                  maxHeight="34vh"
                  minWidth={460}
                  columns={[
                    {
                      key: "marketplace",
                      label: lang === "en" ? "Marketplace" : "Площадка",
                      type: "text",
                      value: (r) => formatMarketplaceLabel(r.marketplace, lang),
                    },
                    { key: "account_id", label: lang === "en" ? "Account" : "Кабинет", type: "text" },
                    { key: "mp_warehouse_rub", label: lang === "en" ? "Stock Cost" : "Себестоимость", type: "money" },
                    { key: "source", label: lang === "en" ? "Source" : "Источник", type: "text" },
                  ]}
                />
              ) : (
                <EmptyState message={lang === "en" ? "No marketplace warehouse inventory" : "Нет оцененных остатков на складах МП"} />
              )}
            </section>
          </div>

          {/* P&L <-> DDS <-> Balance Reconciliation */}
          <BalanceReconciliationCard reconciliation={balance.reconciliation} />

          {/* Balance Snapshot History */}
          <section className="md3-card-elevated p-4 space-y-3">
            <h3 className="text-sm font-semibold text-[var(--color-on-surface)] text-balance">
              {str.historyTitle}
            </h3>
            {history.length > 0 ? (
              <DataTable
                rows={history}
                rowKey={(r) => r.snapshot_month}
                filterable={false}
                maxHeight="34vh"
                minWidth={860}
                columns={[
                  {
                    key: "snapshot_month",
                    label: lang === "en" ? "Month" : "Месяц",
                    type: "date",
                    render: (r) => <span className="font-mono text-xs">{ruDate(r.snapshot_month)}</span>,
                  },
                  { key: "cash_rub", label: str.cash, type: "money" },
                  { key: "receivable_total_rub", label: str.receivable, type: "money" },
                  { key: "inventory_total_rub", label: str.inventory, type: "money" },
                  { key: "total_assets_rub", label: str.totalAssets, type: "money" },
                  { key: "total_liabilities_rub", label: str.totalLiabilities, type: "money" },
                  { key: "equity_rub", label: str.equity, type: "money" },
                  { key: "valuation_rub", label: str.valuation, type: "money" },
                ]}
              />
            ) : (
              <EmptyState message={lang === "en" ? "No snapshots saved yet" : "Сохранённых снимков баланса пока нет"} />
            )}
          </section>
        </>
      )}
    </div>
  );
}
