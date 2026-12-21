import { useCallback, useEffect, useMemo, useState } from "react";
import {
  ArrowsClockwise,
  Bank,
  CalendarBlank,
  ChartBar,
  FileXls,
  ListBullets,
} from "@phosphor-icons/react";
import { getCurrentPrincipal, request, safeCall } from "../utils/api.js";
import { usePageFilters } from "../utils/usePageFilters.js";
import { useI18n } from "../utils/i18n.jsx";
import { moneyFmt } from "../utils/formats.js";
import { Badge, Spinner } from "../components/StatusChip.jsx";
import CashflowMonthlyTab from "../components/finance/CashflowMonthlyTab.jsx";
import CashflowLedgerTab from "../components/finance/CashflowLedgerTab.jsx";
import PaymentCalendarTab from "../components/finance/PaymentCalendarTab.jsx";
import LoansTab from "../components/finance/LoansTab.jsx";
import RestrictedAccessCard from "../components/finance/RestrictedAccessCard.jsx";
import {
  formatMarketplaceLabel,
  isAdminOrOwner,
  triggerProtectedDownload,
  useFinanceStrings,
} from "../components/finance/financeUtils.js";

const TABS = [
  { id: "monthly", icon: ChartBar },
  { id: "ledger", icon: ListBullets },
  { id: "calendar", icon: CalendarBlank },
  { id: "loans", icon: Bank },
];

export default function Cashflow() {
  const { lang } = useI18n();
  const str = useFinanceStrings().cashflow;
  const { dateFrom, dateTo, marketplace, accountId } = usePageFilters();
  const mpParam = marketplace || "all";

  const [principal, setPrincipal] = useState(null);
  const [authChecked, setAuthChecked] = useState(false);
  const [authError, setAuthError] = useState("");

  const [activeTab, setActiveTab] = useState("monthly");
  const [selectedCashAccountId, setSelectedCashAccountId] = useState("");
  const [categoryGroupFilter, setCategoryGroupFilter] = useState("");
  const [sourceFilter, setSourceFilter] = useState("");
  const [horizonDays, setHorizonDays] = useState(30);
  const [includeLoans, setIncludeLoans] = useState(true);

  const [cashAccounts, setCashAccounts] = useState([]);
  const [mpAccounts, setMpAccounts] = useState([]);

  const [monthly, setMonthly] = useState(null);
  const [monthlyLoading, setMonthlyLoading] = useState(false);
  const [monthlyError, setMonthlyError] = useState("");

  const [ledger, setLedger] = useState(null);
  const [ledgerLoading, setLedgerLoading] = useState(false);
  const [ledgerError, setLedgerError] = useState("");

  const [calendar, setCalendar] = useState(null);
  const [planned, setPlanned] = useState([]);
  const [calendarLoading, setCalendarLoading] = useState(false);
  const [calendarError, setCalendarError] = useState("");

  const [loansData, setLoansData] = useState(null);
  const [loansLoading, setLoansLoading] = useState(false);
  const [loansError, setLoansError] = useState("");

  const [syncingPayouts, setSyncingPayouts] = useState(false);
  const [syncResult, setSyncResult] = useState(null);
  const [syncError, setSyncError] = useState("");

  const [exporting, setExporting] = useState(false);
  const [exportError, setExportError] = useState("");
  const [revision, setRevision] = useState(0);

  useEffect(() => {
    let cancelled = false;
    safeCall(getCurrentPrincipal).then((res) => {
      if (cancelled) return;
      if (res.ok) {
        setPrincipal(res.data);
      } else {
        setAuthError(res.error || "Ошибка проверки прав доступа");
      }
      setAuthChecked(true);
    });
    return () => {
      cancelled = true;
    };
  }, []);

  const allowed = useMemo(() => isAdminOrOwner(principal), [principal]);

  const loadBaseLists = useCallback(async () => {
    if (!allowed) return;
    const [cashRes, mpRes] = await Promise.all([
      safeCall(() => request("/api/v1/cashflow/accounts")),
      safeCall(() => request("/api/v1/accounts", { admin: true })),
    ]);
    if (cashRes.ok && Array.isArray(cashRes.data)) setCashAccounts(cashRes.data);
    if (mpRes.ok && Array.isArray(mpRes.data)) setMpAccounts(mpRes.data);
  }, [allowed]);

  const loadMonthly = useCallback(async () => {
    if (!allowed) return;
    setMonthlyLoading(true);
    setMonthlyError("");
    try {
      const data = await request("/api/v1/cashflow/monthly", {
        query: {
          date_from: dateFrom,
          date_to: dateTo,
          cash_account_id: selectedCashAccountId || undefined,
          marketplace: mpParam,
          account_id: accountId || undefined,
        },
      });
      setMonthly(data);
    } catch (err) {
      setMonthlyError(err.message || "Не удалось загрузить ДДС по месяцам");
    } finally {
      setMonthlyLoading(false);
    }
  }, [allowed, dateFrom, dateTo, selectedCashAccountId, mpParam, accountId]);

  const loadLedger = useCallback(async () => {
    if (!allowed) return;
    setLedgerLoading(true);
    setLedgerError("");
    try {
      const data = await request("/api/v1/cashflow/operations", {
        query: {
          date_from: dateFrom,
          date_to: dateTo,
          cash_account_id: selectedCashAccountId || undefined,
          category_group: categoryGroupFilter || undefined,
          source: sourceFilter || undefined,
          marketplace: mpParam,
          account_id: accountId || undefined,
          limit: 500,
        },
      });
      setLedger(data);
    } catch (err) {
      setLedgerError(err.message || "Не удалось загрузить журнал операций");
    } finally {
      setLedgerLoading(false);
    }
  }, [allowed, dateFrom, dateTo, selectedCashAccountId, categoryGroupFilter, sourceFilter, mpParam, accountId]);

  const loadCalendar = useCallback(async () => {
    if (!allowed) return;
    setCalendarLoading(true);
    setCalendarError("");
    try {
      const [cal, planList] = await Promise.all([
        request("/api/v1/cashflow/calendar", {
          query: {
            horizon_days: horizonDays,
            cash_account_id: selectedCashAccountId || undefined,
            marketplace: mpParam,
            include_loans: includeLoans,
          },
        }),
        request("/api/v1/cashflow/planned"),
      ]);
      setCalendar(cal);
      setPlanned(Array.isArray(planList) ? planList : []);
    } catch (err) {
      setCalendarError(err.message || "Не удалось загрузить платёжный календарь");
    } finally {
      setCalendarLoading(false);
    }
  }, [allowed, horizonDays, selectedCashAccountId, mpParam, includeLoans]);

  const loadLoans = useCallback(async () => {
    if (!allowed) return;
    setLoansLoading(true);
    setLoansError("");
    try {
      const data = await request("/api/v1/cashflow/loans");
      setLoansData(data);
    } catch (err) {
      setLoansError(err.message || "Не удалось загрузить займы и инвестиции");
    } finally {
      setLoansLoading(false);
    }
  }, [allowed]);

  useEffect(() => {
    if (!allowed) return;
    loadBaseLists();
  }, [allowed, loadBaseLists, revision]);

  useEffect(() => {
    if (!allowed) return;
    if (activeTab === "monthly") loadMonthly();
    else if (activeTab === "ledger") loadLedger();
    else if (activeTab === "calendar") loadCalendar();
    else if (activeTab === "loans") loadLoans();
  }, [allowed, activeTab, loadMonthly, loadLedger, loadCalendar, loadLoans, revision]);

  const handleSyncPayouts = async () => {
    if (!allowed) return;
    setSyncingPayouts(true);
    setSyncError("");
    try {
      const res = await request("/api/v1/cashflow/sync-payouts", {
        method: "POST",
        body: {
          date_from: dateFrom,
          date_to: dateTo,
          marketplace: mpParam,
          cash_account_id: selectedCashAccountId || null,
        },
      });
      setSyncResult(res);
      setRevision((v) => v + 1);
    } catch (err) {
      setSyncError(err.message || "Не удалось синхронизировать выплаты площадок");
    } finally {
      setSyncingPayouts(false);
    }
  };

  const handleExportXlsx = async () => {
    if (!allowed) return;
    setExporting(true);
    setExportError("");
    try {
      const qs = new URLSearchParams({
        date_from: dateFrom,
        date_to: dateTo,
        marketplace: mpParam,
        horizon_days: String(horizonDays),
      });
      if (accountId) qs.set("account_id", accountId);
      if (selectedCashAccountId) qs.set("cash_account_id", selectedCashAccountId);

      const fallbackSheets = [
        {
          name: str.tabs.monthly,
          columns: [
            { label: lang === "en" ? "Month" : "Месяц", type: "text" },
            { label: str.openingCash, type: "money" },
            { label: str.inflows, type: "money" },
            { label: str.outflows, type: "money" },
            { label: str.netCashflow, type: "money" },
            { label: str.closingCash, type: "money" },
          ],
          rows: (monthly?.months || []).map((m) => [
            m.month,
            m.opening_cash_rub,
            m.total_inflows_rub,
            m.total_outflows_rub,
            m.net_cashflow_rub,
            m.closing_cash_rub,
          ]),
        },
        {
          name: str.tabs.ledger,
          columns: [
            { label: lang === "en" ? "Date" : "Дата", type: "date" },
            { label: lang === "en" ? "Category" : "Статья", type: "text" },
            { label: lang === "en" ? "Counterparty" : "Контрагент", type: "text" },
            { label: lang === "en" ? "Marketplace" : "Площадка", type: "text" },
            { label: lang === "en" ? "Amount" : "Сумма", type: "money" },
          ],
          rows: (ledger?.items || []).map((op) => [
            op.op_date,
            op.category,
            op.counterparty,
            formatMarketplaceLabel(op.marketplace, lang),
            op.amount_rub,
          ]),
        },
        {
          name: str.tabs.calendar,
          columns: [
            { label: lang === "en" ? "Date" : "Дата", type: "date" },
            { label: str.openingCash, type: "money" },
            { label: str.inflows, type: "money" },
            { label: str.outflows, type: "money" },
            { label: str.closingCash, type: "money" },
          ],
          rows: (calendar?.daily_projection || []).map((d) => [
            d.day,
            d.opening_cash_rub,
            d.inflows_rub,
            d.outflows_rub,
            d.closing_cash_rub,
          ]),
        },
        {
          name: str.tabs.loans,
          columns: [
            { label: lang === "en" ? "Lender" : "Кредитор", type: "text" },
            { label: lang === "en" ? "Principal" : "Сумма", type: "money" },
            { label: lang === "en" ? "Remaining" : "Остаток", type: "money" },
            { label: lang === "en" ? "Interest/mo" : "Проценты (P&L)", type: "money" },
            { label: lang === "en" ? "Payment/mo" : "Платёж (ДДС)", type: "money" },
          ],
          rows: (loansData?.items || []).map((l) => [
            l.counterparty,
            l.principal_rub,
            l.remaining_principal_rub,
            l.monthly_interest_pnl_rub,
            l.monthly_cashflow_dds_rub,
          ]),
        },
      ];

      await triggerProtectedDownload(
        `/api/v1/cashflow/export.xlsx?${qs.toString()}`,
        `cashflow_${dateFrom}_${dateTo}.xlsx`,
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

  return (
    <div className="space-y-4">
      <section className="md3-card-elevated p-3.5 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div
            data-tour="tabs"
            className="flex flex-wrap items-center gap-1.5"
            role="tablist"
            aria-label={str.title}
          >
            {TABS.map((tab) => {
              const Icon = tab.icon;
              const active = activeTab === tab.id;
              return (
                <button
                  key={tab.id}
                  type="button"
                  role="tab"
                  aria-selected={active}
                  onClick={() => setActiveTab(tab.id)}
                  className={`inline-flex items-center gap-1.5 rounded-xl px-3.5 py-2 text-xs font-semibold transition-colors active:scale-[0.96] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] ${
                    active
                      ? "bg-[var(--color-primary)] text-white"
                      : "border border-[var(--color-outline-variant)] text-[var(--color-on-surface-variant)] hover:bg-[var(--color-surface-container)] hover:text-[var(--color-on-surface)]"
                  }`}
                >
                  <Icon size={15} weight={active ? "fill" : "regular"} aria-hidden="true" />
                  <span>{str.tabs[tab.id]}</span>
                </button>
              );
            })}
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <select
              aria-label={str.allAccounts}
              value={selectedCashAccountId}
              onChange={(e) => setSelectedCashAccountId(e.target.value)}
              className="rounded-xl border border-[var(--color-outline-variant)] bg-[var(--color-surface)] px-3 py-2 text-xs font-medium text-[var(--color-on-surface)]"
            >
              <option value="">{str.allAccounts}</option>
              {cashAccounts.map((acc) => (
                <option key={acc.cash_account_id} value={acc.cash_account_id}>
                  {acc.name} ({moneyFmt(acc.current_balance_rub)})
                </option>
              ))}
            </select>

            <button
              type="button"
              data-tour="sync-payouts"
              disabled={syncingPayouts}
              onClick={handleSyncPayouts}
              className="inline-flex items-center gap-1.5 rounded-xl border border-[var(--color-outline-variant)] px-3 py-2 text-xs font-semibold text-[var(--color-on-surface)] hover:bg-[var(--color-surface-container)] disabled:opacity-50 active:scale-[0.96] transition-transform"
            >
              <ArrowsClockwise size={15} className={syncingPayouts ? "animate-spin" : ""} aria-hidden="true" />
              <span>{syncingPayouts ? str.syncingPayouts : str.syncPayouts}</span>
            </button>

            <button
              type="button"
              data-tour="excel"
              disabled={exporting}
              onClick={handleExportXlsx}
              className="inline-flex items-center gap-1.5 rounded-xl border border-[var(--color-outline-variant)] px-3 py-2 text-xs font-semibold text-[var(--color-on-surface)] hover:bg-[var(--color-surface-container)] disabled:opacity-50 active:scale-[0.96] transition-transform"
            >
              <FileXls size={15} aria-hidden="true" />
              <span>{exporting ? str.exporting : str.exportXlsx}</span>
            </button>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2 text-xs text-[var(--color-on-surface-variant)]">
          <Badge variant="default">
            {formatMarketplaceLabel(mpParam, lang)}
            {accountId ? ` · ${accountId}` : ""}
          </Badge>
          {calendar?.has_cash_gap && (
            <Badge variant="error">
              {lang === "en" ? "Cash gap alert" : "Кассовый разрыв на горизонте"}
            </Badge>
          )}
        </div>

        {syncResult && (
          <div
            role="status"
            data-tour="sync-payouts-result"
            className="rounded-xl border border-[var(--color-outline-variant)] bg-[var(--color-surface-container-low)] p-3 text-xs space-y-2"
          >
            <div className="flex flex-wrap items-center justify-between gap-2 font-semibold text-[var(--color-on-surface)]">
              <span>
                {lang === "en"
                  ? `Payouts synced: ${syncResult.synced} (duplicates skipped: ${syncResult.skipped_existing})`
                  : `Синхронизировано выплат: ${syncResult.synced} (пропущено дублей: ${syncResult.skipped_existing})`}
              </span>
              <button
                type="button"
                onClick={() => setSyncResult(null)}
                className="text-[var(--color-on-surface-variant)] hover:underline"
              >
                {lang === "en" ? "Hide" : "Скрыть"}
              </button>
            </div>
            <div className="grid grid-cols-1 md:grid-cols-3 gap-2">
              {Object.entries(syncResult.by_marketplace || {}).map(([mp, st]) => (
                <div
                  key={mp}
                  className="rounded-lg border border-[var(--color-outline-variant)] bg-[var(--color-surface)] p-2.5 space-y-1"
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-semibold">{formatMarketplaceLabel(mp, lang)}</span>
                    <Badge variant={st.status === "no_direct_payout_feed" ? "warning" : "success"}>
                      {st.status === "no_direct_payout_feed"
                        ? lang === "en"
                          ? "No direct feed"
                          : "Без прямой ленты выплат"
                        : `+${st.synced}`}
                    </Badge>
                  </div>
                  {st.total_amount_rub > 0 && (
                    <p className="font-mono text-[11px] text-[var(--color-success)]">
                      +{moneyFmt(st.total_amount_rub)}
                    </p>
                  )}
                  {st.note && (
                    <p className="text-[11px] text-[var(--color-on-surface-variant)] leading-snug">
                      {st.note}
                    </p>
                  )}
                </div>
              ))}
            </div>
          </div>
        )}

        {syncError && (
          <div role="alert" className="rounded-xl border border-[var(--color-error)]/30 bg-[var(--color-error-container)] px-3 py-2 text-xs text-[var(--color-error)]">
            {syncError}
          </div>
        )}
        {exportError && (
          <div role="alert" className="rounded-xl border border-[var(--color-error)]/30 bg-[var(--color-error-container)] px-3 py-2 text-xs text-[var(--color-error)]">
            {exportError}
          </div>
        )}
      </section>

      {activeTab === "monthly" && (
        <CashflowMonthlyTab data={monthly} loading={monthlyLoading} error={monthlyError} />
      )}
      {activeTab === "ledger" && (
        <CashflowLedgerTab
          ledger={ledger}
          loading={ledgerLoading}
          error={ledgerError}
          cashAccounts={cashAccounts}
          mpAccounts={mpAccounts}
          selectedCashAccountId={selectedCashAccountId}
          categoryGroupFilter={categoryGroupFilter}
          onCategoryGroupFilterChange={setCategoryGroupFilter}
          sourceFilter={sourceFilter}
          onSourceFilterChange={setSourceFilter}
          dateTo={dateTo}
          marketplace={marketplace}
          accountId={accountId}
          onChanged={() => setRevision((v) => v + 1)}
        />
      )}
      {activeTab === "calendar" && (
        <PaymentCalendarTab
          calendar={calendar}
          planned={planned}
          loading={calendarLoading}
          error={calendarError}
          horizonDays={horizonDays}
          onHorizonChange={setHorizonDays}
          includeLoans={includeLoans}
          onIncludeLoansChange={setIncludeLoans}
          cashAccounts={cashAccounts}
          selectedCashAccountId={selectedCashAccountId}
          marketplace={marketplace}
          onChanged={() => setRevision((v) => v + 1)}
        />
      )}
      {activeTab === "loans" && (
        <LoansTab
          loansData={loansData}
          loading={loansLoading}
          error={loansError}
          cashAccounts={cashAccounts}
          selectedCashAccountId={selectedCashAccountId}
          onChanged={() => setRevision((v) => v + 1)}
        />
      )}
    </div>
  );
}
