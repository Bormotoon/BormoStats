import { useMemo, useState } from "react";
import { NotePencil, Plus } from "@phosphor-icons/react";
import { marketplaceName, nullableMoneyFmt, nullableNumberFmt, ruDate } from "../../utils/formats.js";
import { Badge, EmptyState, Spinner } from "../StatusChip.jsx";

const METRIC_GROUPS = [
  { id: "all", label: "Все разделы" },
  { id: "orders", label: "Заказы и продажи" },
  { id: "ads", label: "Реклама и ДРР" },
  { id: "funnel", label: "Воронка" },
  { id: "margin", label: "Маржа и остатки" },
];

const METRIC_DEFS = [
  { key: "plan_orders_qty_day", label: "Заказы план, шт", group: "orders", type: "number", digits: 1 },
  { key: "orders_qty", label: "Заказы факт, шт", group: "orders", type: "number", digits: 0 },
  { key: "plan_orders_rub_day", label: "Заказы план, ₽", group: "orders", type: "money" },
  { key: "orders_rub", label: "Заказы факт, ₽", group: "orders", type: "money" },
  { key: "avg_check_rub", label: "Средний чек, ₽", group: "orders", type: "money" },
  { key: "cancellations_qty", label: "Отмены, шт", group: "orders", type: "number", digits: 0 },
  { key: "returns_qty", label: "Возвраты, шт", group: "orders", type: "number", digits: 0 },
  { key: "buyouts_qty", label: "Выкупы, шт", group: "orders", type: "number", digits: 0 },
  { key: "revenue_rub", label: "Выручка продавца, ₽", group: "orders", type: "money" },
  { key: "buyer_revenue_rub", label: "Выручка покупателя, ₽", group: "orders", type: "money" },
  { key: "organic_revenue_rub", label: "Органическая выручка, ₽", group: "orders", type: "money" },
  { key: "self_buyout_revenue_rub", label: "Выручка самовыкупов, ₽", group: "orders", type: "money" },
  { key: "internal_ad_rub", label: "Внутренняя реклама, ₽", group: "ads", type: "money" },
  { key: "external_ad_rub", label: "Внешняя реклама, ₽", group: "ads", type: "money" },
  { key: "total_ad_spend_rub", label: "Итого реклама, ₽", group: "ads", type: "money" },
  { key: "drr_orders_pct", label: "ДРР по заказам, %", group: "ads", type: "pct" },
  { key: "drr_buyouts_pct", label: "ДРР по выкупам, %", group: "ads", type: "pct" },
  { key: "ad_impressions", label: "Показы (реклама)", group: "ads", type: "number", digits: 0 },
  { key: "ad_clicks", label: "Клики (реклама)", group: "ads", type: "number", digits: 0 },
  { key: "ad_carts", label: "Корзины (реклама)", group: "ads", type: "number", digits: 0 },
  { key: "ad_orders", label: "Заказы (реклама)", group: "ads", type: "number", digits: 0 },
  { key: "funnel_impressions", label: "Показы (воронка)", group: "funnel", type: "number", digits: 0 },
  { key: "funnel_views", label: "Просмотры карточки", group: "funnel", type: "number", digits: 0 },
  { key: "funnel_favorites", label: "В избранное", group: "funnel", type: "number", digits: 0, wbOnly: true },
  { key: "funnel_clicks", label: "Клики (воронка)", group: "funnel", type: "number", digits: 0 },
  { key: "funnel_carts", label: "В корзину (воронка)", group: "funnel", type: "number", digits: 0 },
  { key: "funnel_orders", label: "Заказы (воронка)", group: "funnel", type: "number", digits: 0 },
  { key: "margin_after_tax_rub", label: "Маржа после налога, ₽", group: "margin", type: "money" },
  { key: "stock_qty", label: "Остаток на складах МП, шт", group: "margin", type: "number", digits: 0 },
  { key: "turnover_days", label: "Оборачиваемость, дн", group: "margin", type: "number", digits: 1 },
];

function formatCellVal(def, val, mp) {
  if (val === null || val === undefined) {
    if (def.wbOnly && (mp === "ozon" || mp === "ym")) {
      return <span title="Не применимо для выбранной площадки" className="text-[var(--color-on-surface-variant)]">—</span>;
    }
    return <span className="text-[var(--color-on-surface-variant)]">—</span>;
  }
  if (def.type === "money") return nullableMoneyFmt(val);
  if (def.type === "pct") return `${nullableNumberFmt(val, 2)}%`;
  return nullableNumberFmt(val, def.digits ?? 0);
}

export default function RnpMatrix({
  pulse,
  loading,
  error,
  groupBy,
  onGroupByChange,
  onOpenNotesForDay,
}) {
  const [metricGroup, setMetricGroup] = useState("all");
  const [selectedEntityKey, setSelectedEntityKey] = useState("__total__");
  const [search, setSearch] = useState("");
  const [reverseDays, setReverseDays] = useState(true);

  const visibleMetrics = useMemo(() => {
    if (metricGroup === "all") return METRIC_DEFS;
    return METRIC_DEFS.filter((m) => m.group === metricGroup);
  }, [metricGroup]);

  const rows = Array.isArray(pulse?.rows) ? pulse.rows : [];
  const days = useMemo(() => {
    const raw = Array.isArray(pulse?.days) ? pulse.days : [];
    return reverseDays ? [...raw].reverse() : raw;
  }, [pulse, reverseDays]);

  const filteredEntities = useMemo(() => {
    const q = search.trim().toLowerCase();
    if (!q) return rows;
    return rows.filter((r) =>
      [r.offer_id, r.product_id, r.title, r.account_id, r.marketplace].some((v) =>
        String(v || "").toLowerCase().includes(q),
      ),
    );
  }, [rows, search]);

  const selectedEntity = useMemo(() => {
    if (selectedEntityKey === "__total__") return null;
    return rows.find((r) => `${r.marketplace}:${r.account_id}:${r.product_id}` === selectedEntityKey) || null;
  }, [rows, selectedEntityKey]);

  const activeCells = selectedEntity ? selectedEntity.cells : (pulse?.totals_by_day || {});
  const activeSummary = selectedEntity ? selectedEntity.summary : (pulse?.summary || {});
  const activeMp = selectedEntity ? selectedEntity.marketplace : (pulse?.marketplace || "all");
  const notesByDay = pulse?.notes_by_day || {};

  if (loading) return <Spinner />;
  if (error) {
    return (
      <div role="alert" className="rounded-xl border border-[var(--color-error)]/30 bg-[var(--color-error-container)] p-4 text-sm text-[var(--color-error)]">
        {error}
      </div>
    );
  }
  if (!pulse) return <EmptyState message="Нет данных ежедневной матрицы РНП за выбранный период" />;

  return (
    <div className="space-y-4">
      {/* Matrix controls */}
      <section className="md3-card-elevated p-4 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-2">
            <div
              className="inline-flex rounded-xl border border-[var(--color-outline-variant)] bg-[var(--color-surface-container-low)] p-0.5 text-xs"
              role="group"
              aria-label="Группировка матрицы"
            >
              <button
                type="button"
                onClick={() => {
                  setSelectedEntityKey("__total__");
                  onGroupByChange("sku");
                }}
                aria-pressed={groupBy === "sku"}
                className={`px-3 py-1.5 rounded-lg font-semibold transition-colors active:scale-[0.96] ${
                  groupBy === "sku"
                    ? "bg-[var(--color-primary)] text-white"
                    : "text-[var(--color-on-surface-variant)] hover:text-[var(--color-on-surface)]"
                }`}
              >
                По SKU
              </button>
              <button
                type="button"
                onClick={() => {
                  setSelectedEntityKey("__total__");
                  onGroupByChange("account");
                }}
                aria-pressed={groupBy === "account"}
                className={`px-3 py-1.5 rounded-lg font-semibold transition-colors active:scale-[0.96] ${
                  groupBy === "account"
                    ? "bg-[var(--color-primary)] text-white"
                    : "text-[var(--color-on-surface-variant)] hover:text-[var(--color-on-surface)]"
                }`}
              >
                По кабинетам
              </button>
            </div>

            <div className="flex flex-wrap gap-1">
              {METRIC_GROUPS.map((g) => (
                <button
                  key={g.id}
                  type="button"
                  onClick={() => setMetricGroup(g.id)}
                  aria-pressed={metricGroup === g.id}
                  className={`px-2.5 py-1.5 rounded-full text-xs font-semibold border transition-colors active:scale-[0.96] ${
                    metricGroup === g.id
                      ? "bg-[var(--color-primary)] border-[var(--color-primary)] text-white"
                      : "border-[var(--color-outline-variant)] text-[var(--color-on-surface-variant)] hover:bg-[var(--color-surface-container)]"
                  }`}
                >
                  {g.label}
                </button>
              ))}
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <input
              type="text"
              placeholder="Фильтр SKU / кабинета"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              className="rounded-lg border border-[var(--color-outline-variant)] bg-[var(--color-surface)] px-2.5 py-1.5 text-xs text-[var(--color-on-surface)]"
            />
            <button
              type="button"
              onClick={() => setReverseDays((v) => !v)}
              className="px-2.5 py-1.5 rounded-lg border border-[var(--color-outline-variant)] text-xs font-medium hover:bg-[var(--color-surface-container)] active:scale-[0.96] transition-transform"
            >
              {reverseDays ? "Сначала свежие дни" : "Хронологически"}
            </button>
          </div>
        </div>

        {/* Entity selector pills */}
        <div className="flex flex-wrap items-center gap-1.5 pt-1 border-t border-[var(--color-outline-variant)]/60">
          <button
            type="button"
            onClick={() => setSelectedEntityKey("__total__")}
            className={`px-3 py-1 rounded-full text-xs font-semibold border transition-colors ${
              selectedEntityKey === "__total__"
                ? "bg-[var(--color-primary-container)] border-[var(--color-primary)]/40 text-[var(--color-on-primary-container)]"
                : "border-[var(--color-outline-variant)] text-[var(--color-on-surface-variant)] hover:bg-[var(--color-surface-container)]"
            }`}
          >
            Итого по выборке ({rows.length})
          </button>
          {filteredEntities.slice(0, 24).map((r) => {
            const k = `${r.marketplace}:${r.account_id}:${r.product_id}`;
            const label =
              groupBy === "account"
                ? `${marketplaceName(r.marketplace)} · ${r.title || r.account_id}`
                : `${r.offer_id || r.product_id} (${marketplaceName(r.marketplace)})`;
            return (
              <button
                key={k}
                type="button"
                onClick={() => setSelectedEntityKey(k)}
                className={`px-2.5 py-1 rounded-full text-xs font-medium border transition-colors truncate max-w-[220px] ${
                  selectedEntityKey === k
                    ? "bg-[var(--color-primary-container)] border-[var(--color-primary)]/40 text-[var(--color-on-primary-container)] font-semibold"
                    : "border-[var(--color-outline-variant)] text-[var(--color-on-surface-variant)] hover:bg-[var(--color-surface-container)]"
                }`}
                title={r.title || label}
              >
                {label}
              </button>
            );
          })}
        </div>
      </section>

      {/* Matrix table */}
      {days.length === 0 ? (
        <EmptyState message="Нет дней для отображения" />
      ) : (
        <section className="md3-card-elevated overflow-auto max-h-[72vh]">
          <table className="w-full text-xs tabular-nums border-collapse">
            <thead className="sticky top-0 z-20 bg-[var(--color-surface-container-low)]">
              <tr className="border-b border-[var(--color-outline-variant)]">
                <th className="sticky left-0 z-30 bg-[var(--color-surface-container-low)] p-2.5 text-left font-bold text-[var(--color-on-surface)] min-w-[220px] border-r border-[var(--color-outline-variant)]">
                  Показатель
                </th>
                <th className="sticky left-[220px] z-30 bg-[var(--color-surface-container-low)] p-2.5 text-right font-bold text-[var(--color-primary)] min-w-[120px] border-r border-[var(--color-outline-variant)]">
                  Итого
                </th>
                {days.map((d) => {
                  const dayNotes = selectedEntity
                    ? (selectedEntity.cells?.[d]?.notes || [])
                    : (notesByDay[d] || []);
                  return (
                    <th key={d} className="p-2 text-right font-semibold text-[var(--color-on-surface-variant)] min-w-[104px] whitespace-nowrap">
                      <div className="flex items-center justify-end gap-1">
                        <span>{ruDate(d).slice(0, 5)}</span>
                        <button
                          type="button"
                          onClick={() => onOpenNotesForDay?.(d, selectedEntity?.product_id || "")}
                          title={dayNotes.length ? `Заметки (${dayNotes.length})` : "Добавить заметку на дату"}
                          className={`inline-flex items-center gap-0.5 rounded px-1 py-0.5 text-[10px] transition-colors ${
                            dayNotes.length
                              ? "bg-[var(--color-warning-container)] text-[var(--color-warning)] font-bold"
                              : "text-[var(--color-on-surface-variant)]/60 hover:bg-[var(--color-surface-container)]"
                          }`}
                        >
                          {dayNotes.length ? (
                            <>
                              <NotePencil size={11} aria-hidden="true" />
                              {dayNotes.length}
                            </>
                          ) : (
                            <Plus size={11} aria-hidden="true" />
                          )}
                        </button>
                      </div>
                    </th>
                  );
                })}
              </tr>
            </thead>
            <tbody>
              {visibleMetrics.map((def) => (
                <tr key={def.key} className="border-b border-[var(--color-outline-variant)]/60 hover:bg-[var(--color-surface-container-low)]/40">
                  <td className="sticky left-0 z-10 bg-[var(--color-surface)] p-2.5 font-medium text-[var(--color-on-surface)] border-r border-[var(--color-outline-variant)] whitespace-nowrap">
                    {def.label}
                  </td>
                  <td className="sticky left-[220px] z-10 bg-[var(--color-surface)] p-2.5 text-right font-mono font-bold text-[var(--color-on-surface)] border-r border-[var(--color-outline-variant)] whitespace-nowrap">
                    {formatCellVal(def, activeSummary?.[def.key], activeMp)}
                  </td>
                  {days.map((d) => {
                    const cell = activeCells?.[d];
                    return (
                      <td key={d} className="p-2.5 text-right font-mono whitespace-nowrap">
                        {formatCellVal(def, cell?.[def.key], activeMp)}
                      </td>
                    );
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}
    </div>
  );
}
