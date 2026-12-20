import { useState } from "react";
import { Clock } from "@phosphor-icons/react";
import { useI18n } from "../../utils/i18n.jsx";

const WEEKDAYS_RU = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"];
const WEEKDAYS_EN = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const HOURS = Array.from({ length: 24 }, (_, i) => i);

const MODE_META = {
  active: {
    ru: "Активно",
    en: "Active",
    cellCls: "bg-[var(--color-success-container)] text-[var(--color-success)] border-[var(--color-success)]/40",
    pillCls: "bg-[var(--color-success)] text-white",
  },
  standby: {
    ru: "Дежурная",
    en: "Standby",
    cellCls: "bg-[var(--color-warning-container)] text-[var(--color-warning)] border-[var(--color-warning)]/40",
    pillCls: "bg-[var(--color-warning)] text-white",
  },
  paused: {
    ru: "Пауза",
    en: "Paused",
    cellCls: "bg-[var(--color-surface-container-high)] text-[var(--color-on-surface-variant)] border-[var(--color-outline-variant)]",
    pillCls: "bg-[var(--color-secondary)] text-white",
  },
};

export function scheduleSlotKey(weekday, hour) {
  return `${weekday}_${String(hour).padStart(2, "0")}`;
}

export default function ScheduleGrid7x24({
  schedule = {},
  onChange,
  disabled = false,
}) {
  const { lang, t } = useI18n();
  const ru = lang === "ru";
  const weekdays = ru ? WEEKDAYS_RU : WEEKDAYS_EN;
  const [brushMode, setBrushMode] = useState("active");
  const [brushMult, setBrushMult] = useState(1.0);

  const getSlot = (weekday, hour) => {
    const key = scheduleSlotKey(weekday, hour);
    const raw = schedule?.[key];
    if (!raw || typeof raw !== "object") {
      return { mode: "active", multiplier: 1.0 };
    }
    return {
      mode: raw.mode === "standby" || raw.mode === "paused" ? raw.mode : "active",
      multiplier: Number.isFinite(Number(raw.multiplier)) ? Number(raw.multiplier) : 1.0,
    };
  };

  const applySlot = (weekday, hour) => {
    if (disabled || !onChange) return;
    const key = scheduleSlotKey(weekday, hour);
    const next = { ...(schedule || {}) };
    const mult = brushMode === "active" ? Math.max(0, Math.min(5, Number(brushMult) || 1.0)) : 1.0;
    if (brushMode === "active" && mult === 1.0) {
      delete next[key];
    } else {
      next[key] = { mode: brushMode, multiplier: mult };
    }
    onChange(next);
  };

  const applyPreset = (preset) => {
    if (disabled || !onChange) return;
    if (preset === "clear") {
      onChange({});
      return;
    }
    const next = {};
    for (let w = 0; w < 7; w++) {
      for (let h = 0; h < 24; h++) {
        const key = scheduleSlotKey(w, h);
        if (preset === "daytime") {
          if (h < 8 || h >= 23) {
            next[key] = { mode: "standby", multiplier: 1.0 };
          }
        } else if (preset === "night_pause") {
          if (h >= 0 && h < 7) {
            next[key] = { mode: "paused", multiplier: 1.0 };
          }
        } else if (preset === "peak_boost") {
          if (h >= 18 && h <= 22) {
            next[key] = { mode: "active", multiplier: 1.2 };
          } else if (h >= 0 && h < 7) {
            next[key] = { mode: "standby", multiplier: 1.0 };
          }
        }
      }
    }
    onChange(next);
  };

  const customSlotsCount = Object.keys(schedule || {}).length;

  return (
    <div
      data-testid="schedule-grid-7x24"
      className="rounded-xl border border-[var(--color-outline-variant)] bg-[var(--color-surface-container-low)] p-3 space-y-3"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2 text-xs font-bold text-[var(--color-on-surface)]">
          <Clock size={15} className="text-[var(--color-primary)]" aria-hidden="true" />
          <span>{t("bidder.labels.scheduleTitle")}</span>
          <span className="font-mono text-[11px] font-normal text-[var(--color-on-surface-variant)] tabular-nums">
            ({ru ? `особых слотов: ${customSlotsCount}` : `custom slots: ${customSlotsCount}`})
          </span>
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          {["active", "standby", "paused"].map((mode) => {
            const meta = MODE_META[mode];
            const selected = brushMode === mode;
            return (
              <button
                key={mode}
                type="button"
                disabled={disabled}
                onClick={() => setBrushMode(mode)}
                aria-pressed={selected}
                className={`px-2.5 py-1 rounded-lg text-[11px] font-semibold border transition-colors active:scale-[0.96] ${
                  selected
                    ? `${meta.pillCls} border-transparent`
                    : "border-[var(--color-outline-variant)] bg-[var(--color-surface)] text-[var(--color-on-surface-variant)] hover:bg-[var(--color-surface-container)]"
                }`}
              >
                {ru ? meta.ru : meta.en}
              </button>
            );
          })}

          {brushMode === "active" && (
            <label className="inline-flex items-center gap-1 text-[11px] text-[var(--color-on-surface-variant)] ml-1">
              <span>×</span>
              <input
                type="number"
                min="0.1"
                max="5"
                step="0.1"
                disabled={disabled}
                aria-label={ru ? "Множитель ставки" : "Bid multiplier"}
                value={brushMult}
                onChange={(e) => setBrushMult(e.target.value)}
                className="w-14 px-1.5 py-1 rounded-lg border border-[var(--color-outline-variant)] bg-[var(--color-surface)] font-mono text-xs tabular-nums text-[var(--color-on-surface)]"
              />
            </label>
          )}
        </div>
      </div>

      <div className="flex flex-wrap gap-1.5 text-[11px]">
        <button
          type="button"
          disabled={disabled}
          onClick={() => applyPreset("daytime")}
          className="px-2 py-1 rounded-lg border border-[var(--color-outline-variant)] bg-[var(--color-surface)] hover:bg-[var(--color-surface-container)] text-[var(--color-on-surface-variant)] active:scale-[0.96] transition-transform"
        >
          {ru ? "День 08–22 (ночь standby)" : "Day 08–22 (night standby)"}
        </button>
        <button
          type="button"
          disabled={disabled}
          onClick={() => applyPreset("night_pause")}
          className="px-2 py-1 rounded-lg border border-[var(--color-outline-variant)] bg-[var(--color-surface)] hover:bg-[var(--color-surface-container)] text-[var(--color-on-surface-variant)] active:scale-[0.96] transition-transform"
        >
          {ru ? "Ночная пауза 00–06" : "Night pause 00–06"}
        </button>
        <button
          type="button"
          disabled={disabled}
          onClick={() => applyPreset("peak_boost")}
          className="px-2 py-1 rounded-lg border border-[var(--color-outline-variant)] bg-[var(--color-surface)] hover:bg-[var(--color-surface-container)] text-[var(--color-on-surface-variant)] active:scale-[0.96] transition-transform"
        >
          {ru ? "Прайм 18–22 (×1.2)" : "Prime 18–22 (×1.2)"}
        </button>
        <button
          type="button"
          disabled={disabled}
          onClick={() => applyPreset("clear")}
          className="px-2 py-1 rounded-lg border border-[var(--color-outline-variant)] bg-[var(--color-surface)] hover:bg-[var(--color-surface-container)] text-[var(--color-on-surface-variant)] active:scale-[0.96] transition-transform"
        >
          {ru ? "Сбросить 24/7" : "Reset 24/7"}
        </button>
      </div>

      <div className="overflow-x-auto">
        <div className="min-w-[640px] space-y-1">
          <div className="grid grid-cols-[36px_repeat(24,minmax(0,1fr))] gap-0.5 text-[10px] font-mono text-[var(--color-on-surface-variant)] text-center tabular-nums">
            <span />
            {HOURS.map((h) => (
              <span key={h}>{String(h).padStart(2, "0")}</span>
            ))}
          </div>
          {weekdays.map((dayLabel, w) => (
            <div key={dayLabel} className="grid grid-cols-[36px_repeat(24,minmax(0,1fr))] gap-0.5 items-center">
              <span className="text-[11px] font-semibold text-[var(--color-on-surface-variant)] pr-1">
                {dayLabel}
              </span>
              {HOURS.map((h) => {
                const slot = getSlot(w, h);
                const meta = MODE_META[slot.mode];
                const multText = slot.mode === "active" && slot.multiplier !== 1 ? `×${slot.multiplier}` : "";
                const label = `${dayLabel} ${String(h).padStart(2, "0")}:00 — ${ru ? meta.ru : meta.en}${multText ? ` ${multText}` : ""}`;
                return (
                  <button
                    key={h}
                    type="button"
                    disabled={disabled}
                    onClick={() => applySlot(w, h)}
                    aria-label={label}
                    title={label}
                    data-slot={scheduleSlotKey(w, h)}
                    data-mode={slot.mode}
                    className={`h-6 rounded border text-[9px] font-mono tabular-nums flex items-center justify-center transition-transform active:scale-[0.96] disabled:opacity-60 ${meta.cellCls}`}
                  >
                    {slot.mode === "paused" ? "II" : slot.mode === "standby" ? "S" : multText || ""}
                  </button>
                );
              })}
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
