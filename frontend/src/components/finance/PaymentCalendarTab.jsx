import { useMemo, useState } from "react";
import { CalendarCheck, Plus, Trash, Warning } from "@phosphor-icons/react";
import { request } from "../../utils/api.js";
import { useI18n } from "../../utils/i18n.jsx";
import { isoDay, moneyFmt, ruDate } from "../../utils/formats.js";
import MetricCard from "../MetricCard.jsx";
import { AreaChartCard } from "../Chart.jsx";
import DataTable from "../DataTable.jsx";
import { Badge, EmptyState, Spinner } from "../StatusChip.jsx";
import { formatMarketplaceLabel, useFinanceStrings } from "./financeUtils.js";

const inputCls =
  "w-full rounded-lg border border-[var(--color-outline-variant)] bg-[var(--color-surface)] px-2.5 py-1.5 text-xs text-[var(--color-on-surface)] focus:outline-none focus:border-[var(--color-primary)]";

const RECURRENCE_LABELS = {
  once: { ru: "Разовый", en: "Once" },
  weekly: { ru: "Еженедельно", en: "Weekly" },
  monthly: { ru: "Ежемесячно", en: "Monthly" },
};

const PLANNED_STATUS_META = {
  planned: { ru: "Запланирован", en: "Planned", variant: "info" },
  paid: { ru: "Оплачен", en: "Paid", variant: "success" },
  skipped: { ru: "Пропущен", en: "Skipped", variant: "default" },
};

export default function PaymentCalendarTab({
  calendar,
  planned = [],
  loading,
  error,
  horizonDays,
  onHorizonChange,
  includeLoans,
  onIncludeLoansChange,
  cashAccounts = [],
  selectedCashAccountId,
  marketplace,
  onChanged,
}) {
  const { lang } = useI18n();
  const str = useFinanceStrings().cashflow;

  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [actionError, setActionError] = useState("");
  const [form, setForm] = useState({
    planned_date: isoDay(5),
    direction: "outflow",
    amount_abs: "",
    category_group: "operating",
    category: "supplier",
    counterparty: "",
    marketplace: marketplace && marketplace !== "all" ? marketplace : "",
    cash_account_id: selectedCashAccountId || "",
    recurrence: "once",
    recurrence_end_date: "",
    comment: "",
  });

  const dailyProjection = useMemo(() => calendar?.daily_projection || [], [calendar]);
  const cashGaps = useMemo(() => calendar?.cash_gaps || [], [calendar]);

  const chartSeries = useMemo(
    () =>
      dailyProjection.map((row) => ({
        label: row.day,
        value: Number(row.closing_cash_rub || 0),
      })),
    [dailyProjection],
  );

  const handleCreatePlanned = async (e) => {
    e.preventDefault();
    setBusy(true);
    setNotice("");
    setActionError("");
    try {
      const absVal = Math.abs(Number(form.amount_abs || 0));
      if (!Number.isFinite(absVal) || absVal <= 0) {
        throw new Error(lang === "en" ? "Enter a positive amount" : "Укажите положительную сумму платежа");
      }
      const signed = form.direction === "outflow" ? -absVal : absVal;
      await request("/api/v1/cashflow/planned", {
        method: "POST",
        body: {
          cash_account_id: form.cash_account_id || "",
          planned_date: form.planned_date,
          amount_rub: signed,
          category_group: form.category_group,
          category: form.category.trim() || "other",
          counterparty: form.counterparty.trim(),
          marketplace: form.marketplace || "",
          account_id: "",
          recurrence: form.recurrence,
          recurrence_end_date: form.recurrence !== "once" && form.recurrence_end_date ? form.recurrence_end_date : null,
          status: "planned",
          comment: form.comment.trim(),
        },
      });
      setForm((prev) => ({ ...prev, amount_abs: "", counterparty: "", comment: "" }));
      setNotice(lang === "en" ? "Planned payment added" : "Плановый платёж добавлен в календарь");
      onChanged?.();
    } catch (err) {
      setActionError(err.message || "Ошибка добавления планового платежа");
    } finally {
      setBusy(false);
    }
  };

  const handleStatusChange = async (plannedId, nextStatus) => {
    setBusy(true);
    setNotice("");
    setActionError("");
    try {
      await request(`/api/v1/cashflow/planned/${plannedId}`, {
        method: "PATCH",
        body: { status: nextStatus },
      });
      onChanged?.();
    } catch (err) {
      setActionError(err.message || "Ошибка обновления статуса");
    } finally {
      setBusy(false);
    }
  };

  const handleDeletePlanned = async (plannedId) => {
    setBusy(true);
    setNotice("");
    setActionError("");
    try {
      await request(`/api/v1/cashflow/planned/${plannedId}`, { method: "DELETE" });
      setNotice(lang === "en" ? "Planned item deleted" : "Плановая запись удалена");
      onChanged?.();
    } catch (err) {
      setActionError(err.message || "Ошибка удаления плановой записи");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-4">
      {/* Horizon controls & Loan toggle */}
      <section className="md3-card-elevated p-4 flex flex-wrap items-center justify-between gap-3">
        <div data-tour="calendar-horizon" className="flex flex-wrap items-center gap-2" role="group" aria-label={lang === "en" ? "Forecast horizon" : "Горизонт прогноза"}>
          {[30, 60, 90].map((days) => (
            <button
              key={days}
              type="button"
              onClick={() => onHorizonChange(days)}
              aria-pressed={horizonDays === days}
              className={`px-3.5 py-1.5 rounded-full text-xs font-semibold border transition-colors active:scale-[0.96] ${
                horizonDays === days
                  ? "bg-[var(--color-primary)] border-[var(--color-primary)] text-white"
                  : "border-[var(--color-outline-variant)] text-[var(--color-on-surface-variant)] hover:bg-[var(--color-surface-container)]"
              }`}
            >
              {days} {lang === "en" ? "days" : "дней"}
            </button>
          ))}
        </div>

        <label className="inline-flex items-center gap-2 text-xs font-medium text-[var(--color-on-surface)] cursor-pointer">
          <input
            type="checkbox"
            checked={includeLoans}
            onChange={(e) => onIncludeLoansChange(e.target.checked)}
            className="rounded border-[var(--color-outline)] text-[var(--color-primary)]"
          />
          <span>{lang === "en" ? "Include loan schedule payments" : "Учитывать график платежей по займам"}</span>
        </label>
      </section>

      {loading ? (
        <Spinner />
      ) : error ? (
        <div role="alert" className="rounded-xl border border-[var(--color-error)]/30 bg-[var(--color-error-container)] p-4 text-sm text-[var(--color-error)]">
          {error}
        </div>
      ) : calendar ? (
        <>
          {/* Cash-gap alert banner */}
          {calendar.has_cash_gap ? (
            <section
              role="alert"
              data-tour="cash-gap-alert"
              className="rounded-2xl border border-[var(--color-error)]/40 bg-[var(--color-error-container)] p-4 space-y-2.5"
            >
              <div className="flex items-start gap-3">
                <Warning size={22} weight="fill" className="text-[var(--color-error)] shrink-0 mt-0.5" aria-hidden="true" />
                <div className="space-y-1 min-w-0">
                  <h3 className="text-sm font-bold text-[var(--color-error)] text-balance">
                    {str.cashGapAlert}
                  </h3>
                  <p className="text-xs text-[var(--color-on-surface)] tabular-nums">
                    {lang === "en"
                      ? `Minimum projected cash: ${moneyFmt(calendar.min_projected_cash_rub)} on ${ruDate(calendar.min_projected_date)}.`
                      : `Минимальный прогнозный остаток: ${moneyFmt(calendar.min_projected_cash_rub)} (${ruDate(calendar.min_projected_date)}).`}
                  </p>
                </div>
              </div>
              {cashGaps.length > 0 && (
                <div className="grid grid-cols-1 md:grid-cols-2 gap-2 pt-1 tabular-nums">
                  {cashGaps.map((gap, idx) => (
                    <div
                      key={`${gap.start_date}-${idx}`}
                      className="rounded-xl border border-[var(--color-error)]/25 bg-[var(--color-surface)] p-3 text-xs space-y-1"
                    >
                      <div className="flex items-center justify-between gap-2 font-semibold">
                        <span>
                          {ruDate(gap.start_date)} — {ruDate(gap.end_date)}
                        </span>
                        <span className="font-mono text-[var(--color-error)]">
                          {lang === "en" ? "Shortfall:" : "Дефицит:"} {moneyFmt(gap.shortfall_rub)}
                        </span>
                      </div>
                      <p className="text-[11px] text-[var(--color-on-surface-variant)]">
                        {lang === "en" ? "Worst date" : "Пик разрыва"}: {ruDate(gap.worst_date)} (
                        <span className="font-mono">{moneyFmt(gap.min_balance_rub)}</span>)
                      </p>
                      {gap.drivers?.length > 0 && (
                        <p className="text-[11px] text-[var(--color-on-surface-variant)]">
                          {lang === "en" ? "Drivers" : "Причины"}: {gap.drivers.join(", ")}
                        </p>
                      )}
                    </div>
                  ))}
                </div>
              )}
            </section>
          ) : (
            <section
              role="status"
              className="rounded-2xl border border-[var(--color-success)]/30 bg-[var(--color-success-container)]/50 px-4 py-3 flex items-center gap-2.5 text-xs font-semibold text-[var(--color-success)]"
            >
              <CalendarCheck size={18} weight="fill" aria-hidden="true" />
              <span>{str.noCashGap}</span>
            </section>
          )}

          {/* Top KPIs */}
          <div className="grid grid-cols-2 md:grid-cols-4 gap-3 tabular-nums">
            <MetricCard
              label={lang === "en" ? "Starting Cash" : "Текущий остаток"}
              value={moneyFmt(calendar.starting_cash_rub)}
              subvalue={`${lang === "en" ? "As of" : "На"} ${ruDate(calendar.as_of_date)}`}
            />
            <MetricCard
              label={lang === "en" ? "Min Projected Balance" : "Мин. прогнозный остаток"}
              value={moneyFmt(calendar.min_projected_cash_rub)}
              subvalue={ruDate(calendar.min_projected_date)}
              accent={Number(calendar.min_projected_cash_rub) < 0 ? "error" : "success"}
            />
            <MetricCard
              label={lang === "en" ? "Cash-Gap Windows" : "Периодов разрыва"}
              value={String(cashGaps.length)}
              accent={cashGaps.length > 0 ? "error" : "success"}
            />
            <MetricCard
              label={lang === "en" ? "Planned Items" : "Плановых правил"}
              value={String(planned.filter((p) => p.status === "planned").length)}
              subvalue={`${lang === "en" ? "Horizon" : "Горизонт"}: ${horizonDays}д`}
            />
          </div>

          {/* Cash Projection Chart */}
          <AreaChartCard
            title={lang === "en" ? `Projected Cash Balance (${horizonDays}d)` : `Прогноз остатка денежных средств (${horizonDays} дней)`}
            data={chartSeries}
            dataKey="value"
            name={lang === "en" ? "Projected Balance" : "Прогноз остатка"}
            color={calendar.has_cash_gap ? "var(--color-error)" : "var(--color-primary)"}
            currency
          />
        </>
      ) : null}

      {/* Create Planned Payment Form */}
      <section className="md3-card-elevated p-4 space-y-3">
        <h3 className="text-sm font-semibold text-[var(--color-on-surface)] text-balance">
          {lang === "en" ? "Planned Payments & Recurring Rules" : "Плановые платежи и регулярные правила"}
        </h3>

        {notice && (
          <div role="status" className="rounded-xl border border-[var(--color-success)]/30 bg-[var(--color-success-container)]/50 px-3 py-2 text-xs text-[var(--color-success)]">
            {notice}
          </div>
        )}
        {actionError && (
          <div role="alert" className="rounded-xl border border-[var(--color-error)]/30 bg-[var(--color-error-container)] px-3 py-2 text-xs text-[var(--color-error)]">
            {actionError}
          </div>
        )}

        <form
          onSubmit={handleCreatePlanned}
          className="rounded-xl border border-[var(--color-outline-variant)] bg-[var(--color-surface-container-low)] p-3.5 space-y-3"
        >
          <div className="grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-6 gap-2.5">
            <label className="space-y-1 text-xs">
              <span className="font-semibold text-[var(--color-on-surface-variant)]">
                {lang === "en" ? "Planned Date" : "Дата платежа"}
              </span>
              <input
                type="date"
                required
                value={form.planned_date}
                onChange={(e) => setForm((f) => ({ ...f, planned_date: e.target.value }))}
                className={inputCls}
              />
            </label>

            <label className="space-y-1 text-xs">
              <span className="font-semibold text-[var(--color-on-surface-variant)]">
                {lang === "en" ? "Direction" : "Тип"}
              </span>
              <select
                value={form.direction}
                onChange={(e) => setForm((f) => ({ ...f, direction: e.target.value }))}
                className={inputCls}
              >
                <option value="outflow">{str.outflow}</option>
                <option value="inflow">{str.inflow}</option>
              </select>
            </label>

            <label className="space-y-1 text-xs">
              <span className="font-semibold text-[var(--color-on-surface-variant)]">
                {lang === "en" ? "Amount, ₽" : "Сумма, ₽"}
              </span>
              <input
                type="number"
                min="0.01"
                step="0.01"
                required
                value={form.amount_abs}
                onChange={(e) => setForm((f) => ({ ...f, amount_abs: e.target.value }))}
                className={inputCls}
              />
            </label>

            <label className="space-y-1 text-xs">
              <span className="font-semibold text-[var(--color-on-surface-variant)]">
                {lang === "en" ? "Category" : "Статья"}
              </span>
              <input
                type="text"
                required
                value={form.category}
                onChange={(e) => setForm((f) => ({ ...f, category: e.target.value }))}
                className={inputCls}
              />
            </label>

            <label className="space-y-1 text-xs">
              <span className="font-semibold text-[var(--color-on-surface-variant)]">
                {lang === "en" ? "Counterparty" : "Контрагент"}
              </span>
              <input
                type="text"
                value={form.counterparty}
                onChange={(e) => setForm((f) => ({ ...f, counterparty: e.target.value }))}
                className={inputCls}
              />
            </label>

            <label className="space-y-1 text-xs">
              <span className="font-semibold text-[var(--color-on-surface-variant)]">
                {lang === "en" ? "Recurrence" : "Повторение"}
              </span>
              <select
                value={form.recurrence}
                onChange={(e) => setForm((f) => ({ ...f, recurrence: e.target.value }))}
                className={inputCls}
              >
                {Object.entries(RECURRENCE_LABELS).map(([k, v]) => (
                  <option key={k} value={k}>
                    {v[lang === "en" ? "en" : "ru"]}
                  </option>
                ))}
              </select>
            </label>

            <label className="space-y-1 text-xs">
              <span className="font-semibold text-[var(--color-on-surface-variant)]">
                {lang === "en" ? "Marketplace" : "Площадка"}
              </span>
              <select
                value={form.marketplace}
                onChange={(e) => setForm((f) => ({ ...f, marketplace: e.target.value }))}
                className={inputCls}
              >
                <option value="">{lang === "en" ? "Organization level" : "Организация"}</option>
                <option value="wb">Wildberries</option>
                <option value="ozon">Ozon</option>
                <option value="ym">Яндекс Маркет</option>
              </select>
            </label>

            <label className="space-y-1 text-xs">
              <span className="font-semibold text-[var(--color-on-surface-variant)]">
                {lang === "en" ? "Cash Account" : "Счёт"}
              </span>
              <select
                value={form.cash_account_id}
                onChange={(e) => setForm((f) => ({ ...f, cash_account_id: e.target.value }))}
                className={inputCls}
              >
                <option value="">{str.allAccounts}</option>
                {cashAccounts.map((acc) => (
                  <option key={acc.cash_account_id} value={acc.cash_account_id}>
                    {acc.name}
                  </option>
                ))}
              </select>
            </label>

            {form.recurrence !== "once" && (
              <label className="space-y-1 text-xs">
                <span className="font-semibold text-[var(--color-on-surface-variant)]">
                  {lang === "en" ? "Repeat until" : "Повторять до"}
                </span>
                <input
                  type="date"
                  value={form.recurrence_end_date}
                  onChange={(e) => setForm((f) => ({ ...f, recurrence_end_date: e.target.value }))}
                  className={inputCls}
                />
              </label>
            )}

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

          <div className="flex justify-end">
            <button
              type="submit"
              disabled={busy}
              className="inline-flex items-center gap-1.5 rounded-xl bg-[var(--color-primary)] px-4 py-2 text-xs font-semibold text-white hover:opacity-90 disabled:opacity-50 active:scale-[0.96] transition-transform"
            >
              <Plus size={14} aria-hidden="true" />
              <span>{lang === "en" ? "Add planned payment" : "Добавить в календарь"}</span>
            </button>
          </div>
        </form>

        {planned.length > 0 ? (
          <DataTable
            rows={planned}
            rowKey={(r) => r.planned_id}
            maxHeight="36vh"
            minWidth={860}
            columns={[
              {
                key: "planned_date",
                label: lang === "en" ? "Date" : "Дата",
                type: "date",
                render: (r) => <span className="font-mono text-xs">{ruDate(r.planned_date)}</span>,
              },
              { key: "category", label: lang === "en" ? "Category" : "Статья", type: "text" },
              { key: "counterparty", label: lang === "en" ? "Counterparty" : "Контрагент", type: "text" },
              {
                key: "marketplace",
                label: lang === "en" ? "Marketplace" : "Площадка",
                type: "text",
                value: (r) => formatMarketplaceLabel(r.marketplace, lang),
              },
              {
                key: "recurrence",
                label: lang === "en" ? "Recurrence" : "Повтор",
                type: "text",
                value: (r) => RECURRENCE_LABELS[r.recurrence]?.[lang === "en" ? "en" : "ru"] || r.recurrence,
              },
              {
                key: "amount_rub",
                label: lang === "en" ? "Amount" : "Сумма",
                type: "money",
                render: (r) => {
                  const v = Number(r.amount_rub || 0);
                  return (
                    <span className={`font-mono font-semibold ${v >= 0 ? "text-[var(--color-success)]" : "text-[var(--color-error)]"}`}>
                      {v >= 0 ? "+" : ""}
                      {moneyFmt(v)}
                    </span>
                  );
                },
              },
              {
                key: "status",
                label: lang === "en" ? "Status" : "Статус",
                type: "text",
                render: (r) => {
                  const meta = PLANNED_STATUS_META[r.status] || { ru: r.status, en: r.status, variant: "default" };
                  return (
                    <select
                      aria-label={`${lang === "en" ? "Status for" : "Статус для"} ${r.planned_id}`}
                      value={r.status}
                      disabled={busy}
                      onChange={(e) => handleStatusChange(r.planned_id, e.target.value)}
                      className="rounded-md border border-[var(--color-outline-variant)] bg-[var(--color-surface)] px-2 py-1 text-xs font-medium"
                    >
                      <option value="planned">{PLANNED_STATUS_META.planned[lang === "en" ? "en" : "ru"]}</option>
                      <option value="paid">{PLANNED_STATUS_META.paid[lang === "en" ? "en" : "ru"]}</option>
                      <option value="skipped">{PLANNED_STATUS_META.skipped[lang === "en" ? "en" : "ru"]}</option>
                    </select>
                  );
                },
              },
              {
                key: "actions",
                label: "",
                exportable: false,
                render: (r) => (
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => handleDeletePlanned(r.planned_id)}
                    aria-label={`${lang === "en" ? "Delete" : "Удалить"} ${r.planned_id}`}
                    className="p-2 rounded-lg text-[var(--color-error)] hover:bg-[var(--color-error-container)]/50 active:scale-[0.96] transition-transform"
                  >
                    <Trash size={14} aria-hidden="true" />
                  </button>
                ),
              },
            ]}
          />
        ) : (
          <EmptyState message={lang === "en" ? "No planned payments configured yet" : "Плановые платежи ещё не добавлены"} />
        )}
      </section>

      {/* Daily projection table */}
      {dailyProjection.length > 0 && (
        <section className="md3-card-elevated p-4 space-y-3">
          <h3 className="text-sm font-semibold text-[var(--color-on-surface)] text-balance">
            {lang === "en" ? "Daily Cash Projection" : "Ежедневная проекция платёжного календаря"}
          </h3>
          <DataTable
            rows={dailyProjection}
            rowKey={(r) => r.day}
            maxHeight="42vh"
            minWidth={900}
            rowClassName={(r) => (r.is_cash_gap ? "bg-[var(--color-error-container)]/50" : "")}
            columns={[
              {
                key: "day",
                label: lang === "en" ? "Date" : "Дата",
                type: "date",
                render: (r) => <span className="font-mono text-xs">{ruDate(r.day)}</span>,
              },
              { key: "opening_cash_rub", label: str.openingCash, type: "money" },
              { key: "inflows_rub", label: str.inflows, type: "money" },
              { key: "outflows_rub", label: str.outflows, type: "money" },
              { key: "closing_cash_rub", label: str.closingCash, type: "money" },
              {
                key: "events",
                label: lang === "en" ? "Scheduled Events" : "События дня",
                type: "text",
                value: (r) => (r.events || []).map((ev) => `${ev.title} (${ev.amount_rub})`).join("; "),
                render: (r) =>
                  r.events?.length ? (
                    <div className="flex flex-wrap gap-1">
                      {r.events.map((ev, idx) => (
                        <Badge key={`${ev.source_id}-${idx}`} variant={ev.amount_rub >= 0 ? "success" : "warning"}>
                          {ev.title}: {moneyFmt(ev.amount_rub)}
                        </Badge>
                      ))}
                    </div>
                  ) : (
                    <span className="text-[var(--color-on-surface-variant)]">—</span>
                  ),
              },
            ]}
          />
        </section>
      )}
    </div>
  );
}
