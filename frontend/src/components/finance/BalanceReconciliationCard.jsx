import { CheckCircle, WarningCircle } from "@phosphor-icons/react";
import { useI18n } from "../../utils/i18n.jsx";
import { moneyFmt, ruDate } from "../../utils/formats.js";
import { Badge } from "../StatusChip.jsx";
import { useFinanceStrings } from "./financeUtils.js";

export default function BalanceReconciliationCard({ reconciliation }) {
  const { lang } = useI18n();
  const str = useFinanceStrings().balance;

  if (!reconciliation) return null;

  const checks = Array.isArray(reconciliation.checks) ? reconciliation.checks : [];

  return (
    <section
      data-tour="balance-reconciliation"
      className="md3-card-elevated p-4 space-y-4"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 className="text-sm font-semibold text-[var(--color-on-surface)] text-balance">
            {str.reconciliationTitle}
          </h3>
          <p className="text-xs text-[var(--color-on-surface-variant)] tabular-nums">
            {lang === "en" ? "Period" : "Период сверки"}: {ruDate(reconciliation.period_from)} —{" "}
            {ruDate(reconciliation.period_to)}
          </p>
        </div>
        <Badge variant={Math.abs(Number(reconciliation.balance_equation_diff_rub || 0)) < 0.02 ? "success" : "warning"}>
          {lang === "en" ? "Equation Diff" : "Расхождение баланса"}:{" "}
          <span className="font-mono ml-1">{moneyFmt(reconciliation.balance_equation_diff_rub)}</span>
        </Badge>
      </div>

      <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-2.5 text-xs tabular-nums">
        <div className="rounded-xl border border-[var(--color-outline-variant)] bg-[var(--color-surface-container-low)] p-3">
          <span className="block text-[11px] text-[var(--color-on-surface-variant)]">
            {lang === "en" ? "P&L Net Profit" : "Чистая прибыль P&L"}
          </span>
          <span className="font-mono font-bold text-sm mt-1 block">
            {moneyFmt(reconciliation.pnl_net_profit_period_rub)}
          </span>
        </div>

        <div className="rounded-xl border border-[var(--color-outline-variant)] bg-[var(--color-surface-container-low)] p-3">
          <span className="block text-[11px] text-[var(--color-on-surface-variant)]">
            {lang === "en" ? "Operating DDS (Net)" : "Операц. ДДС (нетто)"}
          </span>
          <span className="font-mono font-bold text-sm mt-1 block">
            {moneyFmt(reconciliation.dds_operating_net_rub)}
          </span>
        </div>

        <div className="rounded-xl border border-[var(--color-outline-variant)] bg-[var(--color-surface-container-low)] p-3">
          <span className="block text-[11px] text-[var(--color-on-surface-variant)]">
            {lang === "en" ? "Δ Receivables" : "Δ Дебиторки МП"}
          </span>
          <span className="font-mono font-bold text-sm mt-1 block">
            {moneyFmt(reconciliation.ar_delta_rub)}
          </span>
        </div>

        <div className="rounded-xl border border-[var(--color-outline-variant)] bg-[var(--color-surface-container-low)] p-3">
          <span className="block text-[11px] text-[var(--color-on-surface-variant)]">
            {lang === "en" ? "Δ Inventory" : "Δ Товарных остатков"}
          </span>
          <span className="font-mono font-bold text-sm mt-1 block">
            {moneyFmt(reconciliation.inventory_delta_rub)}
          </span>
        </div>

        <div className="rounded-xl border border-[var(--color-outline-variant)] bg-[var(--color-surface-container-low)] p-3">
          <span className="block text-[11px] text-[var(--color-on-surface-variant)]">
            {lang === "en" ? "Δ Taxes Payable" : "Δ Налогов к уплате"}
          </span>
          <span className="font-mono font-bold text-sm mt-1 block">
            {moneyFmt(reconciliation.tax_payable_delta_rub)}
          </span>
        </div>

        <div className="rounded-xl border border-[var(--color-outline-variant)] bg-[var(--color-surface-container-low)] p-3">
          <span className="block text-[11px] text-[var(--color-on-surface-variant)]">
            {lang === "en" ? "Δ Working Capital" : "Δ Оборотного капитала"}
          </span>
          <span className="font-mono font-bold text-sm mt-1 block">
            {moneyFmt(reconciliation.working_capital_delta_rub)}
          </span>
        </div>
      </div>

      {checks.length > 0 && (
        <div className="grid grid-cols-1 md:grid-cols-3 gap-2.5">
          {checks.map((chk) => {
            const ok = chk.status === "ok";
            return (
              <div
                key={chk.name}
                className={`rounded-xl border p-3 text-xs space-y-1.5 ${
                  ok
                    ? "border-[var(--color-success)]/30 bg-[var(--color-success-container)]/30"
                    : "border-[var(--color-warning)]/40 bg-[var(--color-warning-container)]/35"
                }`}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="font-semibold text-[var(--color-on-surface)]">{chk.title}</span>
                  <Badge variant={ok ? "success" : "warning"}>
                    {ok ? (
                      <span className="inline-flex items-center gap-1">
                        <CheckCircle size={12} weight="fill" aria-hidden="true" />
                        OK
                      </span>
                    ) : (
                      <span className="inline-flex items-center gap-1">
                        <WarningCircle size={12} weight="fill" aria-hidden="true" />
                        {lang === "en" ? "Check" : "Внимание"}
                      </span>
                    )}
                  </Badge>
                </div>
                <div className="flex justify-between text-[11px] text-[var(--color-on-surface-variant)] tabular-nums">
                  <span>{lang === "en" ? "Expected / Actual" : "Ожид. / Факт"}</span>
                  <span className="font-mono">
                    {moneyFmt(chk.expected_rub)} / {moneyFmt(chk.actual_rub)}
                  </span>
                </div>
                <div className="flex justify-between text-[11px] font-semibold tabular-nums">
                  <span>{lang === "en" ? "Difference" : "Разница"}</span>
                  <span className="font-mono">{moneyFmt(chk.diff_rub)}</span>
                </div>
                {chk.detail && (
                  <p className="text-[11px] text-[var(--color-on-surface-variant)] leading-snug">
                    {chk.detail}
                  </p>
                )}
              </div>
            );
          })}
        </div>
      )}
    </section>
  );
}
