import { useMemo, useState } from "react";
import { TrendUp, TrendDown, Minus, WarningCircle, CheckCircle, Clock } from "@phosphor-icons/react";
import { nullableMoneyFmt, nullableNumberFmt, marketplaceName, ruDate } from "../../utils/formats.js";
import MetricCard from "../MetricCard.jsx";
import DataTable from "../DataTable.jsx";
import BuyerCardLink from "../BuyerCardLink.jsx";
import { Badge, EmptyState, Spinner } from "../StatusChip.jsx";

const PACING_STATUS_META = {
  ahead: { label: "С опережением", variant: "success", icon: TrendUp },
  on_track: { label: "В темпе", variant: "info", icon: CheckCircle },
  behind_mild: { label: "Небольшое отставание", variant: "warning", icon: Clock },
  behind_critical: { label: "Критическое отставание", variant: "error", icon: WarningCircle },
  no_plan: { label: "План не задан", variant: "default", icon: Minus },
};

const METRIC_OPTIONS = [
  { id: "revenue", label: "Выручка" },
  { id: "orders_rub", label: "Заказы, ₽" },
  { id: "margin", label: "Маржа" },
];

function pctPoints(v, digits = 1) {
  if (v === null || v === undefined || !Number.isFinite(Number(v))) return "—";
  return `${nullableNumberFmt(Number(v), digits)}%`;
}

function ratioPct(ratioVal, digits = 1) {
  if (ratioVal === null || ratioVal === undefined || !Number.isFinite(Number(ratioVal))) return "—";
  return `${nullableNumberFmt(Number(ratioVal) * 100, digits)}%`;
}

function signedPctGap(gap) {
  if (gap === null || gap === undefined || !Number.isFinite(Number(gap))) return "—";
  const pct = Number(gap) * 100;
  const sign = pct > 0 ? "+" : "";
  return `${sign}${nullableNumberFmt(pct, 1)} п.п.`;
}

function WindowCard({ title, win }) {
  if (!win) return null;
  const periodCaption =
    win.date_from === win.date_to
      ? ruDate(win.date_to)
      : `${ruDate(win.date_from)} – ${ruDate(win.date_to)}`;

  return (
    <article className="md3-card-elevated p-4 space-y-3 tabular-nums">
      <div className="flex items-center justify-between gap-2 border-b border-[var(--color-outline-variant)]/70 pb-2">
        <h3 className="text-sm font-bold text-[var(--color-on-surface)] text-balance">{title}</h3>
        <span className="text-xs font-mono text-[var(--color-on-surface-variant)]">{periodCaption}</span>
      </div>

      <div className="grid grid-cols-2 gap-x-4 gap-y-2.5 text-xs">
        <div>
          <div className="text-[var(--color-on-surface-variant)]">Заказы</div>
          <div className="text-sm font-bold text-[var(--color-on-surface)]">
            {nullableNumberFmt(win.orders_qty, 0)} шт · {nullableMoneyFmt(win.orders_rub)}
          </div>
          {win.plan_orders_rub > 0 && (
            <div className="text-[11px] text-[var(--color-on-surface-variant)]">
              План: {nullableMoneyFmt(win.plan_orders_rub)}
            </div>
          )}
        </div>

        <div>
          <div className="text-[var(--color-on-surface-variant)]">Выкупы (выручка)</div>
          <div className="text-sm font-bold text-[var(--color-on-surface)]">
            {nullableNumberFmt(win.buyouts_qty, 0)} шт · {nullableMoneyFmt(win.revenue_rub)}
          </div>
          {win.plan_revenue_rub > 0 && (
            <div className="text-[11px] text-[var(--color-on-surface-variant)]">
              План: {nullableMoneyFmt(win.plan_revenue_rub)}
            </div>
          )}
        </div>

        <div>
          <div className="text-[var(--color-on-surface-variant)]">Органика / Самовыкупы</div>
          <div className="font-semibold text-[var(--color-on-surface)]">
            {nullableMoneyFmt(win.organic_revenue_rub)}
            {Number(win.self_buyout_revenue_rub || 0) > 0 && (
              <span className="text-[var(--color-warning)]"> / {nullableMoneyFmt(win.self_buyout_revenue_rub)}</span>
            )}
          </div>
        </div>

        <div>
          <div className="text-[var(--color-on-surface-variant)]">Реклама (внутр. + внеш.)</div>
          <div className="font-semibold text-[var(--color-on-surface)]">
            {nullableMoneyFmt(win.total_ad_spend_rub)}
          </div>
          <div className="text-[11px] text-[var(--color-on-surface-variant)]">
            ДРР зак.: {pctPoints(win.drr_orders_pct)} · ДРР вык.: {pctPoints(win.drr_buyouts_pct)}
          </div>
        </div>

        <div className="col-span-2 pt-1 border-t border-[var(--color-outline-variant)]/50 flex items-center justify-between">
          <span className="text-[var(--color-on-surface-variant)]">Маржа после налога</span>
          <span
            className={`text-sm font-bold ${
              win.margin_after_tax_rub === null
                ? "text-[var(--color-on-surface-variant)]"
                : Number(win.margin_after_tax_rub) >= 0
                  ? "text-[var(--color-success)]"
                  : "text-[var(--color-error)]"
            }`}
          >
            {nullableMoneyFmt(win.margin_after_tax_rub)}
            {win.margin_pct !== null && win.margin_pct !== undefined ? ` (${pctPoints(win.margin_pct)})` : ""}
          </span>
        </div>
      </div>
    </article>
  );
}

export default function PacingBanner({ monitoring, loading, error, onGoToPlan }) {
  const [pacingMetric, setPacingMetric] = useState("revenue");

  const activePacing = useMemo(() => {
    const byMetric = monitoring?.pacing?.by_metric;
    if (byMetric && byMetric[pacingMetric]) return byMetric[pacingMetric];
    return monitoring?.pacing || null;
  }, [monitoring, pacingMetric]);

  if (loading) return <Spinner />;
  if (error) {
    return (
      <div role="alert" className="rounded-xl border border-[var(--color-error)]/30 bg-[var(--color-error-container)] p-4 text-sm text-[var(--color-error)]">
        {error}
      </div>
    );
  }
  if (!monitoring) return <EmptyState message="Нет данных мониторинга РНП за выбранную дату" />;

  const statusKey = activePacing?.status || "no_plan";
  const statusMeta = PACING_STATUS_META[statusKey] || PACING_STATUS_META.no_plan;
  const StatusIcon = statusMeta.icon;

  const elapsedPct = Math.max(0, Math.min(100, Number(activePacing?.elapsed_ratio || 0) * 100));
  const attainPct = Math.max(0, Math.min(100, Number(activePacing?.plan_attainment || 0) * 100));

  const skuRows = Array.isArray(monitoring.by_sku) ? monitoring.by_sku : [];
  const inventory = monitoring.inventory || {};

  return (
    <div className="space-y-4">
      {/* Pacing hero card */}
      <section data-tour="pacing" className="md3-card-elevated p-5 space-y-4 tabular-nums">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-2.5">
            <h2 className="text-base font-bold text-[var(--color-on-surface)] text-balance">
              Темп выполнения плана (Pacing) · на {ruDate(monitoring.as_of_date)}
            </h2>
            <Badge variant={statusMeta.variant}>
              <StatusIcon size={13} className="mr-1" aria-hidden="true" />
              {statusMeta.label}
            </Badge>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <div
              className="inline-flex rounded-xl border border-[var(--color-outline-variant)] bg-[var(--color-surface-container-low)] p-0.5 text-xs"
              role="group"
              aria-label="Метрика темпа"
            >
              {METRIC_OPTIONS.map((opt) => (
                <button
                  key={opt.id}
                  type="button"
                  onClick={() => setPacingMetric(opt.id)}
                  aria-pressed={pacingMetric === opt.id}
                  className={`px-3 py-1.5 rounded-lg font-semibold transition-colors active:scale-[0.96] ${
                    pacingMetric === opt.id
                      ? "bg-[var(--color-primary)] text-white"
                      : "text-[var(--color-on-surface-variant)] hover:text-[var(--color-on-surface)]"
                  }`}
                >
                  {opt.label}
                </button>
              ))}
            </div>

            {statusKey === "no_plan" && onGoToPlan && (
              <button
                type="button"
                onClick={onGoToPlan}
                className="px-3 py-1.5 rounded-lg bg-[var(--color-primary)] text-white text-xs font-semibold hover:opacity-90 active:scale-[0.96] transition-transform"
              >
                Задать план
              </button>
            )}
          </div>
        </div>

        <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-3">
          <MetricCard
            label="План месяца"
            value={nullableMoneyFmt(activePacing?.month_plan)}
            subvalue={`${activePacing?.days_in_month ?? "—"} дн. в месяце`}
          />
          <MetricCard
            label="Факт MTD"
            value={nullableMoneyFmt(activePacing?.fact_mtd)}
            subvalue={`Выполнено ${ratioPct(activePacing?.plan_attainment)}`}
            accent={statusKey === "ahead" ? "success" : statusKey === "behind_critical" ? "error" : undefined}
          />
          <MetricCard
            label="Прошло месяца"
            value={ratioPct(activePacing?.elapsed_ratio)}
            subvalue={`Осталось дней: ${activePacing?.remaining_days ?? "—"}`}
          />
          <MetricCard
            label="Отклонение темпа"
            value={signedPctGap(activePacing?.pace_gap)}
            subvalue={statusMeta.label}
            accent={
              statusKey === "ahead"
                ? "success"
                : statusKey === "behind_mild"
                  ? "warning"
                  : statusKey === "behind_critical"
                    ? "error"
                    : undefined
            }
          />
          <MetricCard
            label="Нужный темп / день"
            value={nullableMoneyFmt(activePacing?.required_daily_pace)}
            subvalue={
              activePacing?.required_daily_pace === null
                ? "Нет оставшихся дней"
                : "Для закрытия плана"
            }
          />
          <MetricCard
            label="Остаток и оборачиваемость"
            value={`${nullableNumberFmt(inventory.stock_qty, 0)} шт`}
            subvalue={`Стоимость: ${nullableMoneyFmt(inventory.stock_cost_rub)} · ${
              inventory.turnover_days !== null && inventory.turnover_days !== undefined
                ? `${nullableNumberFmt(inventory.turnover_days, 1)} дн.`
                : "—"
            }`}
          />
        </div>

        {/* Visual pacing bar */}
        <div className="space-y-1.5">
          <div className="flex items-center justify-between text-xs text-[var(--color-on-surface-variant)]">
            <span>Прогресс плана: {ratioPct(activePacing?.plan_attainment)}</span>
            <span>Ориентир времени месяца: {ratioPct(activePacing?.elapsed_ratio)}</span>
          </div>
          <div className="relative h-3 w-full rounded-full bg-[var(--color-surface-container)] overflow-hidden">
            <div
              className={`h-full rounded-full transition-[width] duration-300 ${
                statusKey === "ahead" || statusKey === "on_track"
                  ? "bg-[var(--color-success)]"
                  : statusKey === "behind_mild"
                    ? "bg-[var(--color-warning)]"
                    : statusKey === "behind_critical"
                      ? "bg-[var(--color-error)]"
                      : "bg-[var(--color-primary)]"
              }`}
              style={{ width: `${attainPct}%` }}
            />
            <div
              className="absolute top-0 bottom-0 w-0.5 bg-[var(--color-on-surface)]"
              style={{ left: `${elapsedPct}%` }}
              title={`Прошло месяца: ${ratioPct(activePacing?.elapsed_ratio)}`}
            />
          </div>
        </div>
      </section>

      {/* 3 windows: Yesterday / 7 days / Month MTD */}
      <section data-tour="windows" className="grid grid-cols-1 lg:grid-cols-3 gap-4">
        <WindowCard title="Вчера (опорный день)" win={monitoring.windows?.yesterday} />
        <WindowCard title="Последние 7 дней" win={monitoring.windows?.week} />
        <WindowCard title="С начала месяца (MTD)" win={monitoring.windows?.month} />
      </section>

      {/* SKU monitoring table */}
      <section data-tour="sku-monitoring" className="md3-card-elevated p-4 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="text-sm font-bold text-[var(--color-on-surface)]">
            Мониторинг по SKU ({skuRows.length})
          </h3>
          <span className="text-xs text-[var(--color-on-surface-variant)]">
            Выручка, темп выполнения плана, остаток на складах МП и ориентир на конкурента
          </span>
        </div>

        <DataTable
          rows={skuRows}
          exportName={`РНП Мониторинг ${monitoring.as_of_date}`}
          stateKey="rnp-monitoring-sku"
          rowKey={(r) => `${r.marketplace}:${r.account_id}:${r.product_id}`}
          minWidth={1120}
          columns={[
            { key: "image_url", type: "image" },
            {
              key: "offer_id",
              label: "Артикул продавца",
              type: "text",
              render: (r) => (
                <div className="min-w-0">
                  <BuyerCardLink marketplace={r.marketplace} productId={r.product_id}>
                    {r.offer_id || r.product_id}
                  </BuyerCardLink>
                  {r.title && (
                    <div className="text-xs text-[var(--color-on-surface-variant)] truncate max-w-[220px]">
                      {r.title}
                    </div>
                  )}
                </div>
              ),
            },
            {
              key: "product_id",
              label: "Артикул площадки",
              type: "text",
              render: (r) => <span className="font-mono text-xs">{r.product_id}</span>,
            },
            {
              key: "marketplace",
              label: "Площадка",
              type: "text",
              value: (r) => marketplaceName(r.marketplace),
            },
            {
              key: "yesterday_rev",
              label: "Вчера, ₽",
              type: "money",
              value: (r) => r.yesterday?.revenue_rub ?? 0,
              render: (r) => <span className="font-mono">{nullableMoneyFmt(r.yesterday?.revenue_rub)}</span>,
            },
            {
              key: "week_rev",
              label: "7 дней, ₽",
              type: "money",
              value: (r) => r.week?.revenue_rub ?? 0,
              render: (r) => <span className="font-mono">{nullableMoneyFmt(r.week?.revenue_rub)}</span>,
            },
            {
              key: "month_rev",
              label: "MTD, ₽",
              type: "money",
              value: (r) => r.month?.revenue_rub ?? 0,
              render: (r) => <span className="font-mono">{nullableMoneyFmt(r.month?.revenue_rub)}</span>,
            },
            {
              key: "plan_revenue_rub",
              label: "План мес., ₽",
              type: "money",
              value: (r) => r.plan_revenue_rub ?? 0,
              render: (r) => <span className="font-mono">{r.plan_revenue_rub > 0 ? nullableMoneyFmt(r.plan_revenue_rub) : "—"}</span>,
            },
            {
              key: "pacing_status",
              label: "Темп",
              type: "text",
              value: (r) => (PACING_STATUS_META[r.pacing?.status] || PACING_STATUS_META.no_plan).label,
              render: (r) => {
                const pm = PACING_STATUS_META[r.pacing?.status] || PACING_STATUS_META.no_plan;
                return <Badge variant={pm.variant}>{pm.label}</Badge>;
              },
            },
            {
              key: "stock_qty",
              label: "Остаток, шт",
              type: "number",
              value: (r) => r.stock_qty ?? 0,
              render: (r) => <span className="font-mono">{nullableNumberFmt(r.stock_qty, 0)}</span>,
            },
            {
              key: "turnover_days",
              label: "Оборач., дн",
              type: "number",
              value: (r) => r.turnover_days,
              render: (r) => <span className="font-mono">{nullableNumberFmt(r.turnover_days, 1)}</span>,
            },
            {
              key: "competitor",
              label: "Конкурент (шт / чек)",
              type: "text",
              value: (r) => r.competitor_monthly_qty || 0,
              render: (r) => {
                if (!r.competitor_ref_url && !r.competitor_monthly_qty && !r.competitor_avg_check_rub) {
                  return <span className="text-[var(--color-on-surface-variant)]">—</span>;
                }
                return (
                  <div className="text-xs font-mono">
                    {r.competitor_monthly_qty ? `${nullableNumberFmt(r.competitor_monthly_qty, 0)} шт` : "—"}
                    {" / "}
                    {r.competitor_avg_check_rub ? nullableMoneyFmt(r.competitor_avg_check_rub) : "—"}
                  </div>
                );
              },
            },
          ]}
        />
      </section>
    </div>
  );
}
