import { useSearchParams } from "react-router-dom";
import { useI18n } from "../utils/i18n.jsx";

const MODEL_BADGE_STYLES = {
  FBW: "bg-indigo-500/15 text-indigo-700 border-indigo-500/30",
  FBO: "bg-indigo-500/15 text-indigo-700 border-indigo-500/30",
  FBY: "bg-indigo-500/15 text-indigo-700 border-indigo-500/30",
  FBS: "bg-emerald-500/15 text-emerald-700 border-emerald-500/30",
  RFBS: "bg-amber-500/15 text-amber-800 border-amber-500/30",
  DBS: "bg-amber-500/15 text-amber-800 border-amber-500/30",
  DBW: "bg-amber-500/15 text-amber-800 border-amber-500/30",
  EXPRESS: "bg-amber-500/15 text-amber-800 border-amber-500/30",
  PICKUP: "bg-amber-500/15 text-amber-800 border-amber-500/30",
  EDBS: "bg-amber-500/15 text-amber-800 border-amber-500/30",
  MIXED: "bg-slate-500/15 text-slate-700 border-slate-500/30",
};

export function FulfillmentModelBadge({ model, models }) {
  const { t } = useI18n();
  if (Array.isArray(models) && models.length > 1) {
    return (
      <span className="inline-flex flex-wrap items-center gap-1">
        {models.map((m) => (
          <FulfillmentModelBadge key={m} model={m} />
        ))}
      </span>
    );
  }
  const raw = Array.isArray(models) && models.length === 1 ? models[0] : model;
  const code = String(raw || "").toUpperCase();
  if (!code) return <span>—</span>;
  const label = code === "RFBS" ? "rFBS" : code === "MIXED" ? t("fulfillment.mixed") : code;
  const cls =
    MODEL_BADGE_STYLES[code] ||
    "bg-[var(--color-surface-container)] text-[var(--color-on-surface-variant)] border-[var(--color-outline-variant)]";
  return (
    <span
      className={`inline-flex items-center px-2 py-0.5 rounded-full text-[11px] font-semibold border whitespace-nowrap ${cls}`}
    >
      {label}
    </span>
  );
}

export function FulfillmentModelFilter({ value, onChange, className = "" }) {
  const { t } = useI18n();
  const [searchParams, setSearchParams] = useSearchParams();
  const current = value !== undefined ? value : searchParams.get("fulfillmentModel") || "";

  const handleSelect = (next) => {
    if (onChange) {
      onChange(next);
      return;
    }
    const params = new URLSearchParams(searchParams);
    if (next) params.set("fulfillmentModel", next);
    else params.delete("fulfillmentModel");
    setSearchParams(params, { replace: true });
  };

  const options = [
    { key: "", label: t("fulfillment.filterAll") },
    { key: "fbo", label: t("fulfillment.filterFbo") },
    { key: "fbs", label: t("fulfillment.filterFbs") },
    { key: "dbs", label: t("fulfillment.filterDbs") },
  ];

  return (
    <div
      data-tour="fulfillment"
      className={`flex flex-wrap items-center gap-1.5 ${className}`.trim()}
      role="group"
      aria-label={t("columns.fulfillment_model")}
    >
      {options.map((opt) => {
        const active = current === opt.key;
        return (
          <button
            key={opt.key || "all"}
            type="button"
            onClick={() => handleSelect(opt.key)}
            aria-pressed={active}
            className={`px-3 py-1 rounded-full text-xs font-medium border transition-colors active:scale-[0.96] ${
              active
                ? "bg-[var(--color-primary)] text-white border-[var(--color-primary)]"
                : "bg-[var(--color-surface)] text-[var(--color-on-surface-variant)] border-[var(--color-outline-variant)] hover:bg-[var(--color-surface-container)]"
            }`}
          >
            {opt.label}
          </button>
        );
      })}
    </div>
  );
}

export default FulfillmentModelFilter;
