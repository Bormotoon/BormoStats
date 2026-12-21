import { useState } from "react";
import { Calendar, Info, Plus, Trash, X } from "@phosphor-icons/react";
import { request } from "../../utils/api.js";
import { useI18n } from "../../utils/i18n.jsx";
import { isoDay, moneyFmt, numberFmt, ruDate } from "../../utils/formats.js";
import MetricCard from "../MetricCard.jsx";
import DataTable from "../DataTable.jsx";
import { Badge, EmptyState, Spinner } from "../StatusChip.jsx";
import { useFinanceStrings } from "./financeUtils.js";

const inputCls =
  "w-full rounded-lg border border-[var(--color-outline-variant)] bg-[var(--color-surface)] px-2.5 py-1.5 text-xs text-[var(--color-on-surface)] focus:outline-none focus:border-[var(--color-primary)]";

export default function LoansTab({
  loansData,
  loading,
  error,
  cashAccounts = [],
  selectedCashAccountId,
  onChanged,
}) {
  const { lang } = useI18n();
  const str = useFinanceStrings().cashflow;

  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [actionError, setActionError] = useState("");
  const [scheduleData, setScheduleData] = useState(null);
  const [scheduleLoading, setScheduleLoading] = useState(false);

  const [form, setForm] = useState({
    kind: "loan",
    counterparty: "",
    cash_account_id: selectedCashAccountId || cashAccounts[0]?.cash_account_id || "main",
    principal_rub: "",
    received_date: isoDay(0),
    term_months: "12",
    annual_rate_pct: "18",
    repayment_type: "annuity",
    record_receipt_in_dds: true,
    comment: "",
  });

  const items = loansData?.items || [];
  const summary = loansData?.summary || {
    active_count: 0,
    total_principal_rub: 0,
    remaining_debt_rub: 0,
    monthly_interest_pnl_rub: 0,
    monthly_cashflow_dds_rub: 0,
  };

  const handleCreateLoan = async (e) => {
    e.preventDefault();
    setBusy(true);
    setNotice("");
    setActionError("");
    try {
      const principal = Number(form.principal_rub || 0);
      const term = Number(form.term_months || 0);
      const rate = Number(form.annual_rate_pct || 0);
      if (!Number.isFinite(principal) || principal <= 0) {
        throw new Error(lang === "en" ? "Principal must be positive" : "Укажите сумму привлечения больше 0");
      }
      await request("/api/v1/cashflow/loans", {
        method: "POST",
        body: {
          kind: form.kind,
          counterparty: form.counterparty.trim(),
          cash_account_id: form.cash_account_id || "main",
          principal_rub: principal,
          received_date: form.received_date,
          term_months: Math.max(1, Math.round(term)),
          annual_rate_pct: Math.max(0, rate),
          repayment_type: form.repayment_type,
          status: "active",
          comment: form.comment.trim(),
          record_receipt_in_dds: form.record_receipt_in_dds,
        },
      });
      setForm((prev) => ({ ...prev, counterparty: "", principal_rub: "", comment: "" }));
      setNotice(lang === "en" ? "Financing instrument created" : "Инструмент финансирования добавлен");
      onChanged?.();
    } catch (err) {
      setActionError(err.message || "Ошибка создания займа/инвестиции");
    } finally {
      setBusy(false);
    }
  };

  const handleToggleStatus = async (loan) => {
    setBusy(true);
    setActionError("");
    try {
      const nextStatus = loan.status === "active" ? "closed" : "active";
      await request(`/api/v1/cashflow/loans/${loan.instrument_id}`, {
        method: "PATCH",
        body: { status: nextStatus },
      });
      onChanged?.();
    } catch (err) {
      setActionError(err.message || "Ошибка изменения статуса");
    } finally {
      setBusy(false);
    }
  };

  const handleDeleteLoan = async (instrumentId) => {
    setBusy(true);
    setNotice("");
    setActionError("");
    try {
      await request(`/api/v1/cashflow/loans/${instrumentId}`, { method: "DELETE" });
      if (scheduleData?.instrument?.instrument_id === instrumentId) {
        setScheduleData(null);
      }
      setNotice(lang === "en" ? "Financing instrument deleted" : "Инструмент удалён");
      onChanged?.();
    } catch (err) {
      setActionError(err.message || "Ошибка удаления инструмента");
    } finally {
      setBusy(false);
    }
  };

  const handleOpenSchedule = async (instrumentId) => {
    setScheduleLoading(true);
    setActionError("");
    try {
      const data = await request(`/api/v1/cashflow/loans/${instrumentId}/schedule`);
      setScheduleData(data);
    } catch (err) {
      setActionError(err.message || "Не удалось загрузить график платежей");
    } finally {
      setScheduleLoading(false);
    }
  };

  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-5 gap-3 tabular-nums">
        <MetricCard
          label={lang === "en" ? "Active Instruments" : "Активных займов"}
          value={numberFmt(summary.active_count)}
        />
        <MetricCard
          label={lang === "en" ? "Total Principal" : "Сумма привлечения"}
          value={moneyFmt(summary.total_principal_rub)}
        />
        <MetricCard
          label={lang === "en" ? "Remaining Debt" : "Остаток долга"}
          value={moneyFmt(summary.remaining_debt_rub)}
          accent="warning"
        />
        <MetricCard
          label={lang === "en" ? "Monthly Interest (P&L)" : "Проценты в месяц (P&L)"}
          value={moneyFmt(summary.monthly_interest_pnl_rub)}
          subvalue={lang === "en" ? "Below EBITDA" : "Уменьшает чистую прибыль"}
          accent="error"
        />
        <MetricCard
          label={lang === "en" ? "Monthly Payment (DDS)" : "Платёж в месяц (ДДС)"}
          value={moneyFmt(summary.monthly_cashflow_dds_rub)}
          subvalue={lang === "en" ? "Principal + Interest" : "Тело долга + проценты"}
          accent="blue"
        />
      </div>

      {/* Accounting split banner */}
      <section className="rounded-2xl border border-[var(--color-primary)]/25 bg-[var(--color-primary-container)]/35 px-4 py-3 flex items-start gap-3 text-xs text-[var(--color-on-surface)]">
        <Info size={18} weight="duotone" className="text-[var(--color-primary)] shrink-0 mt-0.5" aria-hidden="true" />
        <p className="leading-relaxed text-pretty">
          {lang === "en"
            ? "Accounting split: Interest expense flows to P&L (below EBITDA, reducing Profit Before Tax and Net Profit). Principal + Interest flow to DDS (Financing outflow) and reduce Loan Liabilities on the Balance Sheet."
            : "Принцип учёта: проценты по займам относятся на расходы в P&L (ниже EBITDA, уменьшают прибыль до налога и чистую прибыль). Выплата тела долга + проценты отражается в ДДС (финансовая деятельность), а погашение тела уменьшает обязательства в Балансе."}
        </p>
      </section>

      {/* Create Loan / Investment Form */}
      <section className="md3-card-elevated p-4 space-y-3">
        <h3 className="text-sm font-semibold text-[var(--color-on-surface)] text-balance">
          {lang === "en" ? "Add Loan, Credit Line, or Investment" : "Добавить заём, кредитную линию или инвестицию"}
        </h3>

        {notice && (
          <div role="status" className="rounded-xl border border-[var(--color-success)]/30 bg-[var(--color-success-container)]/50 px-3 py-2 text-xs text-[var(--color-success)]">
            {notice}
          </div>
        )}
        {(actionError || error) && (
          <div role="alert" className="rounded-xl border border-[var(--color-error)]/30 bg-[var(--color-error-container)] px-3 py-2 text-xs text-[var(--color-error)]">
            {actionError || error}
          </div>
        )}

        <form
          onSubmit={handleCreateLoan}
          className="rounded-xl border border-[var(--color-outline-variant)] bg-[var(--color-surface-container-low)] p-3.5 space-y-3"
        >
          <div className="grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-6 gap-2.5">
            <label className="space-y-1 text-xs">
              <span className="font-semibold text-[var(--color-on-surface-variant)]">
                {lang === "en" ? "Type" : "Тип инструмента"}
              </span>
              <select
                value={form.kind}
                onChange={(e) => setForm((f) => ({ ...f, kind: e.target.value }))}
                className={inputCls}
              >
                {Object.entries(str.instrumentKinds).map(([k, label]) => (
                  <option key={k} value={k}>
                    {label}
                  </option>
                ))}
              </select>
            </label>

            <label className="space-y-1 text-xs sm:col-span-2">
              <span className="font-semibold text-[var(--color-on-surface-variant)]">
                {lang === "en" ? "Lender / Investor" : "Кредитор / Инвестор"}
              </span>
              <input
                type="text"
                required
                placeholder={lang === "en" ? "Bank / Partner" : "Сбербанк / Инвестор"}
                value={form.counterparty}
                onChange={(e) => setForm((f) => ({ ...f, counterparty: e.target.value }))}
                className={inputCls}
              />
            </label>

            <label className="space-y-1 text-xs">
              <span className="font-semibold text-[var(--color-on-surface-variant)]">
                {lang === "en" ? "Principal, ₽" : "Сумма, ₽"}
              </span>
              <input
                type="number"
                min="1"
                step="0.01"
                required
                value={form.principal_rub}
                onChange={(e) => setForm((f) => ({ ...f, principal_rub: e.target.value }))}
                className={inputCls}
              />
            </label>

            <label className="space-y-1 text-xs">
              <span className="font-semibold text-[var(--color-on-surface-variant)]">
                {lang === "en" ? "Received Date" : "Дата получения"}
              </span>
              <input
                type="date"
                required
                value={form.received_date}
                onChange={(e) => setForm((f) => ({ ...f, received_date: e.target.value }))}
                className={inputCls}
              />
            </label>

            <label className="space-y-1 text-xs">
              <span className="font-semibold text-[var(--color-on-surface-variant)]">
                {lang === "en" ? "Term (months)" : "Срок, мес."}
              </span>
              <input
                type="number"
                min="1"
                max="600"
                required
                value={form.term_months}
                onChange={(e) => setForm((f) => ({ ...f, term_months: e.target.value }))}
                className={inputCls}
              />
            </label>

            <label className="space-y-1 text-xs">
              <span className="font-semibold text-[var(--color-on-surface-variant)]">
                {lang === "en" ? "Annual Rate, %" : "Ставка, % годовых"}
              </span>
              <input
                type="number"
                min="0"
                max="1000"
                step="0.01"
                required
                value={form.annual_rate_pct}
                onChange={(e) => setForm((f) => ({ ...f, annual_rate_pct: e.target.value }))}
                className={inputCls}
              />
            </label>

            <label className="space-y-1 text-xs sm:col-span-2">
              <span className="font-semibold text-[var(--color-on-surface-variant)]">
                {lang === "en" ? "Repayment Schedule" : "Тип графика погашения"}
              </span>
              <select
                value={form.repayment_type}
                onChange={(e) => setForm((f) => ({ ...f, repayment_type: e.target.value }))}
                className={inputCls}
              >
                {Object.entries(str.repaymentTypes).map(([k, label]) => (
                  <option key={k} value={k}>
                    {label}
                  </option>
                ))}
              </select>
            </label>

            <label className="space-y-1 text-xs">
              <span className="font-semibold text-[var(--color-on-surface-variant)]">
                {lang === "en" ? "Cash Account" : "Счёт зачисления"}
              </span>
              <select
                value={form.cash_account_id}
                onChange={(e) => setForm((f) => ({ ...f, cash_account_id: e.target.value }))}
                className={inputCls}
              >
                {cashAccounts.length > 0 ? (
                  cashAccounts.map((acc) => (
                    <option key={acc.cash_account_id} value={acc.cash_account_id}>
                      {acc.name}
                    </option>
                  ))
                ) : (
                  <option value="main">Основной счёт</option>
                )}
              </select>
            </label>

            <label className="space-y-1 text-xs sm:col-span-2">
              <span className="font-semibold text-[var(--color-on-surface-variant)]">
                {lang === "en" ? "Comment" : "Комментарий"}
              </span>
              <input
                type="text"
                value={form.comment}
                onChange={(e) => setForm((f) => ({ ...f, comment: e.target.value }))}
                className={inputCls}
              />
            </label>
          </div>

          <div className="flex flex-wrap items-center justify-between gap-3">
            <label className="inline-flex items-center gap-2 text-xs text-[var(--color-on-surface)] cursor-pointer">
              <input
                type="checkbox"
                checked={form.record_receipt_in_dds}
                onChange={(e) => setForm((f) => ({ ...f, record_receipt_in_dds: e.target.checked }))}
                className="rounded border-[var(--color-outline)] text-[var(--color-primary)]"
              />
              <span>
                {lang === "en"
                  ? "Record principal receipt as DDS financing inflow"
                  : "Отразить поступление суммы в журнале ДДС (финансовая деятельность)"}
              </span>
            </label>

            <button
              type="submit"
              disabled={busy}
              className="inline-flex items-center gap-1.5 rounded-xl bg-[var(--color-primary)] px-4 py-2 text-xs font-semibold text-white hover:opacity-90 disabled:opacity-50 active:scale-[0.96] transition-transform"
            >
              <Plus size={14} aria-hidden="true" />
              <span>{lang === "en" ? "Add Instrument" : "Добавить заём"}</span>
            </button>
          </div>
        </form>
      </section>

      {loading ? (
        <Spinner />
      ) : !items.length ? (
        <EmptyState message={lang === "en" ? "No loans or investments recorded yet" : "Займы и инвестиции ещё не добавлены"} />
      ) : (
        <DataTable
          rows={items}
          rowKey={(r) => r.instrument_id}
          minWidth={1020}
          exportName="Займы_и_инвестиции"
          columns={[
            {
              key: "kind",
              label: lang === "en" ? "Type" : "Тип",
              type: "text",
              value: (r) => str.instrumentKinds[r.kind] || r.kind,
            },
            { key: "counterparty", label: lang === "en" ? "Counterparty" : "Кредитор / Инвестор", type: "text" },
            {
              key: "received_date",
              label: lang === "en" ? "Received" : "Выдан",
              type: "date",
              render: (r) => <span className="font-mono text-xs">{ruDate(r.received_date)}</span>,
            },
            {
              key: "repayment_type",
              label: lang === "en" ? "Repayment" : "График",
              type: "text",
              value: (r) => str.repaymentTypes[r.repayment_type] || r.repayment_type,
              render: (r) => <Badge variant="info">{str.repaymentTypes[r.repayment_type] || r.repayment_type}</Badge>,
            },
            {
              key: "term_months",
              label: lang === "en" ? "Term / Rate" : "Срок / Ставка",
              type: "text",
              value: (r) => `${r.term_months}m / ${r.annual_rate_pct}%`,
              render: (r) => (
                <span className="font-mono text-xs whitespace-nowrap">
                  {r.term_months} мес · {numberFmt(r.annual_rate_pct, 2)}%
                </span>
              ),
            },
            { key: "principal_rub", label: lang === "en" ? "Principal" : "Сумма", type: "money" },
            { key: "remaining_principal_rub", label: lang === "en" ? "Remaining" : "Остаток долга", type: "money" },
            { key: "monthly_interest_pnl_rub", label: lang === "en" ? "Interest/mo (P&L)" : "Проценты (P&L)", type: "money" },
            { key: "monthly_cashflow_dds_rub", label: lang === "en" ? "Payment/mo (DDS)" : "Платёж (ДДС)", type: "money" },
            {
              key: "status",
              label: lang === "en" ? "Status" : "Статус",
              type: "text",
              render: (r) => (
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => handleToggleStatus(r)}
                  className="active:scale-[0.96] transition-transform"
                  title={lang === "en" ? "Toggle active/closed" : "Переключить статус"}
                >
                  <Badge variant={r.status === "active" ? "success" : "default"}>
                    {r.status === "active" ? (lang === "en" ? "Active" : "Активен") : (lang === "en" ? "Closed" : "Закрыт")}
                  </Badge>
                </button>
              ),
            },
            {
              key: "actions",
              label: "",
              exportable: false,
              render: (r) => (
                <div className="inline-flex items-center gap-1">
                  <button
                    type="button"
                    disabled={scheduleLoading}
                    onClick={() => handleOpenSchedule(r.instrument_id)}
                    className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-[var(--color-outline-variant)] text-xs font-semibold hover:bg-[var(--color-surface-container)] active:scale-[0.96] transition-transform whitespace-nowrap"
                  >
                    <Calendar size={13} aria-hidden="true" />
                    <span>{lang === "en" ? "Schedule" : "График"}</span>
                  </button>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => handleDeleteLoan(r.instrument_id)}
                    aria-label={`${lang === "en" ? "Delete" : "Удалить"} ${r.counterparty}`}
                    className="p-2 rounded-lg text-[var(--color-error)] hover:bg-[var(--color-error-container)]/50 active:scale-[0.96] transition-transform"
                  >
                    <Trash size={14} aria-hidden="true" />
                  </button>
                </div>
              ),
            },
          ]}
        />
      )}

      {/* Amortization Schedule Panel */}
      {scheduleData && (
        <section
          aria-label={lang === "en" ? "Repayment schedule" : "График платежей"}
          className="md3-card-elevated p-4 space-y-3 border-[var(--color-primary)]/40"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h4 className="text-sm font-bold text-[var(--color-on-surface)]">
                {lang === "en" ? "Repayment Schedule" : "График платежей"}: {scheduleData.instrument.counterparty}
              </h4>
              <p className="text-xs text-[var(--color-on-surface-variant)] tabular-nums">
                {str.repaymentTypes[scheduleData.instrument.repayment_type]} ·{" "}
                {moneyFmt(scheduleData.instrument.principal_rub)} ·{" "}
                {scheduleData.instrument.term_months} мес · {numberFmt(scheduleData.instrument.annual_rate_pct, 2)}%
              </p>
            </div>
            <button
              type="button"
              onClick={() => setScheduleData(null)}
              aria-label={lang === "en" ? "Close schedule" : "Закрыть график"}
              className="p-2 rounded-lg hover:bg-[var(--color-surface-container)] text-[var(--color-on-surface-variant)] active:scale-[0.96] transition-transform"
            >
              <X size={16} aria-hidden="true" />
            </button>
          </div>

          <DataTable
            rows={scheduleData.schedule || []}
            rowKey={(r) => r.period_index}
            maxHeight="38vh"
            minWidth={760}
            filterable={false}
            columns={[
              { key: "period_index", label: "№", type: "number" },
              {
                key: "due_date",
                label: lang === "en" ? "Due Date" : "Дата платежа",
                type: "date",
                render: (r) => <span className="font-mono text-xs">{ruDate(r.due_date)}</span>,
              },
              { key: "opening_principal_rub", label: lang === "en" ? "Opening Debt" : "Остаток на начало", type: "money" },
              { key: "principal_payment_rub", label: lang === "en" ? "Principal (DDS/Bal)" : "Тело долга (ДДС)", type: "money" },
              { key: "interest_payment_rub", label: lang === "en" ? "Interest (P&L/DDS)" : "Проценты (P&L + ДДС)", type: "money" },
              { key: "total_payment_rub", label: lang === "en" ? "Total Payment" : "Итого платёж", type: "money" },
              { key: "closing_principal_rub", label: lang === "en" ? "Closing Debt" : "Остаток на конец", type: "money" },
            ]}
          />
        </section>
      )}
    </div>
  );
}
