import { useState } from "react";
import { Sliders, CaretDown, FloppyDisk, Funnel } from "@phosphor-icons/react";
import { useI18n } from "../../utils/i18n.jsx";

export const STRATEGIES = [
  "fixed_cpm",
  "target_drr",
  "target_cpo",
  "target_position",
  "position_range",
  "beat_competitor",
];

const POSITIONAL_STRATEGIES = new Set(["target_position", "position_range", "beat_competitor"]);

export const DEFAULT_AUTO_MINUS_CONFIG = {
  enabled: false,
  min_views: 500,
  min_clicks: 15,
  max_spend_no_orders_rub: 300.0,
  max_cpo_multiplier: 2.0,
  min_ctr_pct: 0.3,
  whitelist_phrases: [],
  above_target_cooldown_minutes: 60,
  max_gap_enable_per_tick: 1,
  auto_shelf_exhausted_pause: false,
  pause_on_empty_keywords: false,
};

const inputCls =
  "w-full rounded-lg border border-[var(--color-outline-variant)] bg-[var(--color-surface)] px-2.5 py-1.5 text-sm font-mono tabular-nums text-[var(--color-on-surface)] focus:outline-none focus:border-[var(--color-primary)] disabled:opacity-60";

const selectCls =
  "w-full rounded-lg border border-[var(--color-outline-variant)] bg-[var(--color-surface)] px-2.5 py-1.5 text-sm text-[var(--color-on-surface)] focus:outline-none focus:border-[var(--color-primary)] disabled:opacity-60";

export function buildProDraft(campaign, rule) {
  const mp = campaign.marketplace;
  const defaultBidMode = mp === "ym" ? "boost_pct" : mp === "ozon" ? (campaign.current_cpc != null ? "cpc" : "cpm") : "cpm";
  const autoMinus = {
    ...DEFAULT_AUTO_MINUS_CONFIG,
    ...(rule?.auto_minus_config && typeof rule.auto_minus_config === "object" ? rule.auto_minus_config : {}),
  };
  return {
    strategy: rule?.strategy || "fixed_cpm",
    bid_mode: rule?.bid_mode || defaultBidMode,
    placement: mp === "ym" ? "combined" : (rule?.placement || "combined"),
    product_id: rule?.product_id || "",
    target_cpm: rule?.target_cpm ?? (mp === "ym" ? 0.5 : 0),
    max_cpm: rule?.max_cpm ?? 0,
    min_bid: rule?.min_bid ?? 0,
    max_bid: rule?.max_bid ?? 0,
    standby_bid: rule?.standby_bid ?? 0,
    step_bid: rule?.step_bid ?? (mp === "ym" ? 0.5 : mp === "ozon" ? 1 : 5),
    max_step_pct: rule?.max_step_pct ?? 20,
    target_drr_pct: rule?.target_drr_pct ?? 0,
    max_drr_pct: rule?.max_drr_pct ?? 0,
    target_cpo_rub: rule?.target_cpo_rub ?? 0,
    max_cpo_rub: rule?.max_cpo_rub ?? 0,
    target_position: mp === "ym" ? 0 : (rule?.target_position ?? 0),
    target_pos_min: mp === "ym" ? 0 : (rule?.target_pos_min ?? 0),
    target_pos_max: mp === "ym" ? 0 : (rule?.target_pos_max ?? 0),
    competitor_product_id: mp === "ym" ? "" : (rule?.competitor_product_id || ""),
    organic_top_guard_pos: rule?.organic_top_guard_pos ?? 0,
    min_stock_days_guard: rule?.min_stock_days_guard ?? 0,
    use_rnp_plan_pacing: Boolean(rule?.use_rnp_plan_pacing),
    ab_hold_note_id: rule?.ab_hold_note_id || "",
    schedule: rule?.schedule && typeof rule.schedule === "object" ? rule.schedule : {},
    auto_minus_config: {
      ...autoMinus,
      whitelist_phrases: Array.isArray(autoMinus.whitelist_phrases) ? autoMinus.whitelist_phrases : [],
    },
  };
}

export default function StrategySelector({
  marketplace,
  draft,
  onChange,
  onSave,
  saving = false,
  disabled = false,
  hasRule = false,
}) {
  const { lang, t } = useI18n();
  const ru = lang === "ru";
  const [autoMinusOpen, setAutoMinusOpen] = useState(Boolean(draft?.auto_minus_config?.enabled));

  const isYm = marketplace === "ym";
  const isOzon = marketplace === "ozon";
  const isWb = marketplace === "wb";
  const unitLabel = isYm ? "%" : "₽";
  const bidMax = isYm ? 99.99 : 100000;
  const bidStep = isYm ? 0.01 : 1;

  const update = (patch) => {
    onChange?.({ ...draft, ...patch });
  };

  const updateAutoMinus = (patch) => {
    update({
      auto_minus_config: {
        ...DEFAULT_AUTO_MINUS_CONFIG,
        ...draft.auto_minus_config,
        ...patch,
      },
    });
  };

  const numOrZero = (v) => {
    const n = Number(v);
    return Number.isFinite(n) ? Math.max(0, n) : 0;
  };

  const whitelistText = (draft.auto_minus_config?.whitelist_phrases || []).join(", ");

  return (
    <div
      data-testid="strategy-selector"
      className="rounded-xl border border-[var(--color-outline-variant)] bg-[var(--color-surface-container-low)] p-3.5 space-y-3.5"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2 text-xs font-bold text-[var(--color-on-surface)]">
          <Sliders size={15} className="text-[var(--color-primary)]" aria-hidden="true" />
          <span>{ru ? "Настройки стратегии Профи" : "Pro Strategy Settings"}</span>
        </div>

        <button
          type="button"
          disabled={disabled || saving}
          onClick={() => onSave?.(draft)}
          className="inline-flex items-center gap-1.5 rounded-xl bg-[var(--color-primary)] px-3.5 py-2 text-xs font-semibold text-white hover:opacity-90 disabled:opacity-50 active:scale-[0.96] transition-transform"
        >
          <FloppyDisk size={14} aria-hidden="true" />
          <span>{saving ? (ru ? "Сохранение…" : "Saving…") : (hasRule ? t("bidder.labels.savePro") : (ru ? "Создать правило Профи" : "Create Pro Rule"))}</span>
        </button>
      </div>

      {/* Strategy, Bid Mode, Placement */}
      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3">
        <label className="space-y-1 text-xs">
          <span className="font-semibold text-[var(--color-on-surface-variant)]">{t("bidder.labels.strategy")}</span>
          <select
            aria-label={t("bidder.labels.strategy")}
            disabled={disabled}
            value={draft.strategy}
            onChange={(e) => update({ strategy: e.target.value })}
            className={selectCls}
          >
            {STRATEGIES.map((st) => {
              const forbiddenOnYm = isYm && POSITIONAL_STRATEGIES.has(st);
              if (forbiddenOnYm) return null;
              return (
                <option key={st} value={st}>
                  {t(`bidder.strategies.${st}`)}
                </option>
              );
            })}
          </select>
        </label>

        <label className="space-y-1 text-xs">
          <span className="font-semibold text-[var(--color-on-surface-variant)]">{t("bidder.labels.bidMode")}</span>
          {isOzon ? (
            <select
              aria-label={t("bidder.labels.bidMode")}
              disabled={disabled}
              value={draft.bid_mode || "cpc"}
              onChange={(e) => update({ bid_mode: e.target.value })}
              className={selectCls}
            >
              <option value="cpc">{t("bidder.bidModes.cpc")}</option>
              <option value="cpm">{t("bidder.bidModes.cpm")}</option>
            </select>
          ) : (
            <input
              type="text"
              readOnly
              aria-label={t("bidder.labels.bidMode")}
              value={isYm ? t("bidder.bidModes.boost_pct") : t("bidder.bidModes.cpm")}
              className={`${selectCls} bg-[var(--color-surface-container)] cursor-default`}
            />
          )}
        </label>

        {!isYm ? (
          <label className="space-y-1 text-xs">
            <span className="font-semibold text-[var(--color-on-surface-variant)]">{t("bidder.labels.placement")}</span>
            <select
              aria-label={t("bidder.labels.placement")}
              disabled={disabled}
              value={draft.placement || "combined"}
              onChange={(e) => update({ placement: e.target.value })}
              className={selectCls}
            >
              <option value="combined">{ru ? "Поиск + рекомендации (combined)" : "Combined"}</option>
              <option value="search">{ru ? "Поиск (search)" : "Search"}</option>
              <option value="recommendations">{ru ? "Рекомендации (recommendations)" : "Recommendations"}</option>
            </select>
          </label>
        ) : (
          <div className="space-y-1 text-xs">
            <span className="font-semibold text-[var(--color-on-surface-variant)]">{t("bidder.labels.placement")}</span>
            <div className="rounded-lg border border-[var(--color-outline-variant)] bg-[var(--color-surface-container)] px-2.5 py-1.5 text-xs text-[var(--color-on-surface-variant)]">
              {ru
                ? "Позиционные стратегии и размещение не применимы для Яндекс Маркета (единый буст продаж в %)."
                : "Positional strategies and placement are not applicable to Yandex Market (boost % only)."}
            </div>
          </div>
        )}
      </div>

      {/* Strategy-specific parameters */}
      {draft.strategy === "fixed_cpm" && (
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
          <label className="space-y-1 text-xs">
            <span className="font-semibold text-[var(--color-on-surface-variant)]">
              {isYm ? (ru ? "Целевой буст (%)" : "Target Boost (%)") : (ru ? "Целевая ставка (₽)" : "Target Bid (₽)")}
            </span>
            <input
              type="number"
              min={isYm ? "0.5" : "0"}
              max={bidMax}
              step={bidStep}
              disabled={disabled}
              value={draft.target_cpm}
              onChange={(e) => update({ target_cpm: numOrZero(e.target.value) })}
              className={inputCls}
            />
          </label>
          <label className="space-y-1 text-xs">
            <span className="font-semibold text-[var(--color-on-surface-variant)]">
              {isYm ? (ru ? "Макс. буст (%)" : "Max Boost (%)") : (ru ? "Потолок ставки (₽)" : "Max Cap (₽)")}
            </span>
            <input
              type="number"
              min="0"
              max={bidMax}
              step={bidStep}
              disabled={disabled}
              value={draft.max_cpm}
              onChange={(e) => update({ max_cpm: numOrZero(e.target.value) })}
              className={inputCls}
            />
          </label>
        </div>
      )}

      {!isYm && draft.strategy === "target_position" && (
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
          <label className="space-y-1 text-xs">
            <span className="font-semibold text-[var(--color-on-surface-variant)]">
              {ru ? "Целевая позиция в выдаче" : "Target SERP position"}
            </span>
            <input
              type="number"
              min="0"
              max="100"
              step="1"
              disabled={disabled}
              value={draft.target_position}
              onChange={(e) => update({ target_position: Math.min(100, Math.round(numOrZero(e.target.value))) })}
              className={inputCls}
            />
          </label>
        </div>
      )}

      {draft.strategy === "target_drr" && (
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
          <label className="space-y-1 text-xs">
            <span className="font-semibold text-[var(--color-on-surface-variant)]">{t("bidder.labels.targetDrr")}</span>
            <input
              type="number"
              min="0"
              max="100"
              step="0.1"
              disabled={disabled}
              value={draft.target_drr_pct}
              onChange={(e) => update({ target_drr_pct: numOrZero(e.target.value) })}
              className={inputCls}
            />
          </label>
          <label className="space-y-1 text-xs">
            <span className="font-semibold text-[var(--color-on-surface-variant)]">{t("bidder.labels.maxDrr")}</span>
            <input
              type="number"
              min="0"
              max="100"
              step="0.1"
              disabled={disabled}
              value={draft.max_drr_pct}
              onChange={(e) => update({ max_drr_pct: numOrZero(e.target.value) })}
              className={inputCls}
            />
          </label>
        </div>
      )}

      {draft.strategy === "target_cpo" && (
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
          <label className="space-y-1 text-xs">
            <span className="font-semibold text-[var(--color-on-surface-variant)]">{t("bidder.labels.targetCpo")}</span>
            <input
              type="number"
              min="0"
              step="1"
              disabled={disabled}
              value={draft.target_cpo_rub}
              onChange={(e) => update({ target_cpo_rub: numOrZero(e.target.value) })}
              className={inputCls}
            />
          </label>
          <label className="space-y-1 text-xs">
            <span className="font-semibold text-[var(--color-on-surface-variant)]">{t("bidder.labels.maxCpo")}</span>
            <input
              type="number"
              min="0"
              step="1"
              disabled={disabled}
              value={draft.max_cpo_rub}
              onChange={(e) => update({ max_cpo_rub: numOrZero(e.target.value) })}
              className={inputCls}
            />
          </label>
        </div>
      )}

      {!isYm && draft.strategy === "position_range" && (
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
          <label className="space-y-1 text-xs">
            <span className="font-semibold text-[var(--color-on-surface-variant)]">{t("bidder.labels.posMin")}</span>
            <input
              type="number"
              min="1"
              max="500"
              step="1"
              disabled={disabled}
              value={draft.target_pos_min}
              onChange={(e) => update({ target_pos_min: Math.round(numOrZero(e.target.value)) })}
              className={inputCls}
            />
          </label>
          <label className="space-y-1 text-xs">
            <span className="font-semibold text-[var(--color-on-surface-variant)]">{t("bidder.labels.posMax")}</span>
            <input
              type="number"
              min="1"
              max="500"
              step="1"
              disabled={disabled}
              value={draft.target_pos_max}
              onChange={(e) => update({ target_pos_max: Math.round(numOrZero(e.target.value)) })}
              className={inputCls}
            />
          </label>
        </div>
      )}

      {!isYm && draft.strategy === "beat_competitor" && (
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
          <label className="space-y-1 text-xs">
            <span className="font-semibold text-[var(--color-on-surface-variant)]">{t("bidder.labels.competitorId")}</span>
            <input
              type="text"
              disabled={disabled}
              placeholder={ru ? "Цифровой ID товара конкурента" : "Numeric competitor product ID"}
              value={draft.competitor_product_id}
              onChange={(e) => update({ competitor_product_id: e.target.value.trim() })}
              className={inputCls}
            />
          </label>
        </div>
      )}

      {/* Bid bounds & step */}
      <div className="grid grid-cols-2 sm:grid-cols-5 gap-2.5">
        <label className="space-y-1 text-xs">
          <span className="font-semibold text-[var(--color-on-surface-variant)]">
            {t("bidder.labels.minBid")} ({unitLabel})
          </span>
          <input
            type="number"
            min="0"
            max={bidMax}
            step={bidStep}
            disabled={disabled}
            value={draft.min_bid}
            onChange={(e) => update({ min_bid: numOrZero(e.target.value) })}
            className={inputCls}
          />
        </label>
        <label className="space-y-1 text-xs">
          <span className="font-semibold text-[var(--color-on-surface-variant)]">
            {t("bidder.labels.maxBid")} ({unitLabel})
          </span>
          <input
            type="number"
            min="0"
            max={bidMax}
            step={bidStep}
            disabled={disabled}
            value={draft.max_bid}
            onChange={(e) => update({ max_bid: numOrZero(e.target.value) })}
            className={inputCls}
          />
        </label>
        <label className="space-y-1 text-xs">
          <span className="font-semibold text-[var(--color-on-surface-variant)]">
            {t("bidder.labels.standbyBid")} ({unitLabel})
          </span>
          <input
            type="number"
            min="0"
            max={bidMax}
            step={bidStep}
            disabled={disabled}
            value={draft.standby_bid}
            onChange={(e) => update({ standby_bid: numOrZero(e.target.value) })}
            className={inputCls}
          />
        </label>
        <label className="space-y-1 text-xs">
          <span className="font-semibold text-[var(--color-on-surface-variant)]">
            {t("bidder.labels.stepBid")} ({unitLabel})
          </span>
          <input
            type="number"
            min="0"
            max={bidMax}
            step={bidStep}
            disabled={disabled}
            value={draft.step_bid}
            onChange={(e) => update({ step_bid: numOrZero(e.target.value) })}
            className={inputCls}
          />
        </label>
        <label className="space-y-1 text-xs">
          <span className="font-semibold text-[var(--color-on-surface-variant)]">{t("bidder.labels.maxStepPct")}</span>
          <input
            type="number"
            min="1"
            max="100"
            step="1"
            disabled={disabled}
            value={draft.max_step_pct}
            onChange={(e) => update({ max_step_pct: numOrZero(e.target.value) })}
            className={inputCls}
          />
        </label>
      </div>

      {/* Guards & RNP Pacing */}
      <div className="grid grid-cols-1 sm:grid-cols-3 gap-3 items-end">
        <label className="space-y-1 text-xs">
          <span className="font-semibold text-[var(--color-on-surface-variant)]">{t("bidder.labels.organicGuard")}</span>
          <input
            type="number"
            min="0"
            max="100"
            step="1"
            disabled={disabled}
            value={draft.organic_top_guard_pos}
            onChange={(e) => update({ organic_top_guard_pos: Math.round(numOrZero(e.target.value)) })}
            className={inputCls}
          />
        </label>
        <label className="space-y-1 text-xs">
          <span className="font-semibold text-[var(--color-on-surface-variant)]">{t("bidder.labels.stockGuard")}</span>
          <input
            type="number"
            min="0"
            max="365"
            step="1"
            disabled={disabled}
            value={draft.min_stock_days_guard}
            onChange={(e) => update({ min_stock_days_guard: numOrZero(e.target.value) })}
            className={inputCls}
          />
        </label>
        <label className="inline-flex items-center gap-2 text-xs font-medium text-[var(--color-on-surface)] py-2 cursor-pointer">
          <input
            type="checkbox"
            disabled={disabled}
            checked={Boolean(draft.use_rnp_plan_pacing)}
            onChange={(e) => update({ use_rnp_plan_pacing: e.target.checked })}
          />
          <span>{t("bidder.labels.rnpPacing")}</span>
        </label>
      </div>

      {/* Auto-minus config */}
      <div className="rounded-lg border border-[var(--color-outline-variant)] bg-[var(--color-surface)]">
        <button
          type="button"
          onClick={() => setAutoMinusOpen((v) => !v)}
          className="w-full flex items-center justify-between px-3 py-2 text-xs font-semibold text-[var(--color-on-surface)] hover:bg-[var(--color-surface-container-low)] rounded-lg"
        >
          <span className="inline-flex items-center gap-2">
            <Funnel size={14} className="text-[var(--color-primary)]" aria-hidden="true" />
            <span>
              {ru ? "Авто-минусация и кластерные пороги" : "Auto-negative phrases & cluster thresholds"}
            </span>
            {!isWb && (
              <span className="text-[11px] font-normal text-[var(--color-on-surface-variant)]">
                ({t("bidder.labels.notApplicable")} {ru ? "для данной площадки" : "for this marketplace"})
              </span>
            )}
          </span>
          <CaretDown size={14} className={`transition-transform ${autoMinusOpen ? "rotate-180" : ""}`} />
        </button>

        {autoMinusOpen && (
          <div className="p-3 pt-1 border-t border-[var(--color-outline-variant)] space-y-3">
            {!isWb && (
              <p className="text-xs text-[var(--color-on-surface-variant)]">
                {ru
                  ? "Исключение поисковых кластеров поддерживается только на площадках с управлением фразами. Для текущей площадки этот блок сохранён как резервный."
                  : "Search cluster exclusion is only active on marketplaces supporting phrase exclusions."}
              </p>
            )}
            <label className="inline-flex items-center gap-2 text-xs font-semibold text-[var(--color-on-surface)] cursor-pointer">
              <input
                type="checkbox"
                disabled={disabled || !isWb}
                checked={Boolean(draft.auto_minus_config?.enabled)}
                onChange={(e) => updateAutoMinus({ enabled: e.target.checked })}
              />
              <span>{ru ? "Включить авто-минусацию поисковых фраз" : "Enable auto-negative phrases"}</span>
            </label>

            <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-4 gap-2.5">
              <label className="space-y-1 text-xs">
                <span className="text-[var(--color-on-surface-variant)]">{ru ? "Мин. показов" : "Min views"}</span>
                <input
                  type="number"
                  min="0"
                  disabled={disabled}
                  value={draft.auto_minus_config?.min_views ?? 500}
                  onChange={(e) => updateAutoMinus({ min_views: Math.round(numOrZero(e.target.value)) })}
                  className={inputCls}
                />
              </label>
              <label className="space-y-1 text-xs">
                <span className="text-[var(--color-on-surface-variant)]">{ru ? "Мин. кликов" : "Min clicks"}</span>
                <input
                  type="number"
                  min="0"
                  disabled={disabled}
                  value={draft.auto_minus_config?.min_clicks ?? 15}
                  onChange={(e) => updateAutoMinus({ min_clicks: Math.round(numOrZero(e.target.value)) })}
                  className={inputCls}
                />
              </label>
              <label className="space-y-1 text-xs">
                <span className="text-[var(--color-on-surface-variant)]">{ru ? "Макс. расход без заказов, ₽" : "Max spend w/o orders"}</span>
                <input
                  type="number"
                  min="0"
                  step="10"
                  disabled={disabled}
                  value={draft.auto_minus_config?.max_spend_no_orders_rub ?? 300}
                  onChange={(e) => updateAutoMinus({ max_spend_no_orders_rub: numOrZero(e.target.value) })}
                  className={inputCls}
                />
              </label>
              <label className="space-y-1 text-xs">
                <span className="text-[var(--color-on-surface-variant)]">{ru ? "Макс. множитель CPO" : "Max CPO multiplier"}</span>
                <input
                  type="number"
                  min="0"
                  step="0.1"
                  disabled={disabled}
                  value={draft.auto_minus_config?.max_cpo_multiplier ?? 2.0}
                  onChange={(e) => updateAutoMinus({ max_cpo_multiplier: numOrZero(e.target.value) })}
                  className={inputCls}
                />
              </label>
              <label className="space-y-1 text-xs">
                <span className="text-[var(--color-on-surface-variant)]">{ru ? "Мин. CTR, %" : "Min CTR, %"}</span>
                <input
                  type="number"
                  min="0"
                  max="100"
                  step="0.05"
                  disabled={disabled}
                  value={draft.auto_minus_config?.min_ctr_pct ?? 0.3}
                  onChange={(e) => updateAutoMinus({ min_ctr_pct: numOrZero(e.target.value) })}
                  className={inputCls}
                />
              </label>
              <label className="space-y-1 text-xs">
                <span className="text-[var(--color-on-surface-variant)]">{ru ? "Cooldown выше цели, мин" : "Above target cooldown (min)"}</span>
                <input
                  type="number"
                  min="0"
                  disabled={disabled}
                  value={draft.auto_minus_config?.above_target_cooldown_minutes ?? 60}
                  onChange={(e) => updateAutoMinus({ above_target_cooldown_minutes: Math.round(numOrZero(e.target.value)) })}
                  className={inputCls}
                />
              </label>
              <label className="space-y-1 text-xs">
                <span className="text-[var(--color-on-surface-variant)]">{ru ? "GAP за тик (макс.)" : "Max GAP enable/tick"}</span>
                <input
                  type="number"
                  min="0"
                  max="20"
                  disabled={disabled}
                  value={draft.auto_minus_config?.max_gap_enable_per_tick ?? 1}
                  onChange={(e) => updateAutoMinus({ max_gap_enable_per_tick: Math.round(numOrZero(e.target.value)) })}
                  className={inputCls}
                />
              </label>
            </div>

            <label className="block space-y-1 text-xs">
              <span className="text-[var(--color-on-surface-variant)]">
                {ru ? "Белый список фраз (через запятую)" : "Whitelist phrases (comma-separated)"}
              </span>
              <input
                type="text"
                disabled={disabled}
                placeholder={ru ? "например: термокружка, кружка стальная" : "e.g. steel mug, travel mug"}
                value={whitelistText}
                onChange={(e) =>
                  updateAutoMinus({
                    whitelist_phrases: e.target.value
                      .split(",")
                      .map((s) => s.trim())
                      .filter(Boolean),
                  })
                }
                className="w-full rounded-lg border border-[var(--color-outline-variant)] bg-[var(--color-surface)] px-2.5 py-1.5 text-sm text-[var(--color-on-surface)]"
              />
            </label>

            <div className="flex flex-wrap gap-4 text-xs">
              <label className="inline-flex items-center gap-2 cursor-pointer">
                <input
                  type="checkbox"
                  disabled={disabled}
                  checked={Boolean(draft.auto_minus_config?.auto_shelf_exhausted_pause)}
                  onChange={(e) => updateAutoMinus({ auto_shelf_exhausted_pause: e.target.checked })}
                />
                <span>{ru ? "Авто-пауза при исчерпании теста" : "Auto-pause when test exhausted"}</span>
              </label>
              <label className="inline-flex items-center gap-2 cursor-pointer">
                <input
                  type="checkbox"
                  disabled={disabled}
                  checked={Boolean(draft.auto_minus_config?.pause_on_empty_keywords)}
                  onChange={(e) => updateAutoMinus({ pause_on_empty_keywords: e.target.checked })}
                />
                <span>{ru ? "Авто-пауза при пустых ключах" : "Auto-pause on empty keywords"}</span>
              </label>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
