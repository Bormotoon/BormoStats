import { ShieldCheck, Link as LinkIcon, X } from "@phosphor-icons/react";
import { useI18n } from "../../utils/i18n.jsx";

export default function AbHoldBadge({
  rule,
  activeNotes = [],
  canEdit = false,
  proMode = false,
  onChangeNoteId,
}) {
  const { lang, t } = useI18n();
  const ru = lang === "ru";

  const linkedNote = activeNotes.find((n) => n.note_id === rule?.ab_hold_note_id) || null;
  const matchingNotes = activeNotes.filter(
    (n) =>
      n.ab_hold_enabled &&
      n.status === "active" &&
      (n.marketplace === "all" || n.marketplace === rule?.marketplace) &&
      (!n.product_id || !rule?.product_id || n.product_id === rule.product_id),
  );
  const autoMatchedNote = linkedNote || matchingNotes[0] || null;
  const isHoldActive = Boolean(rule?.ab_hold_active || rule?.ab_hold_note_id || autoMatchedNote);

  if (!isHoldActive && (!proMode || !canEdit || !rule)) {
    return null;
  }

  return (
    <div
      data-testid="ab-hold-badge"
      className={`rounded-xl border px-3 py-2 text-xs flex flex-wrap items-center justify-between gap-2 ${
        isHoldActive
          ? "border-[var(--color-warning)]/40 bg-[var(--color-warning-container)]/55 text-[var(--color-on-surface)]"
          : "border-[var(--color-outline-variant)] bg-[var(--color-surface-container-low)] text-[var(--color-on-surface-variant)]"
      }`}
    >
      <div className="flex items-start gap-2 min-w-0">
        <ShieldCheck
          size={16}
          weight={isHoldActive ? "fill" : "regular"}
          className={isHoldActive ? "text-[var(--color-warning)] shrink-0 mt-0.5" : "shrink-0 mt-0.5"}
          aria-hidden="true"
        />
        <div className="min-w-0">
          <div className="font-semibold flex flex-wrap items-center gap-1.5">
            <span>
              {isHoldActive
                ? t("bidder.labels.abHoldActive")
                : ru
                  ? "A/B Hold не активен"
                  : "A/B Hold inactive"}
            </span>
            {(linkedNote?.title || autoMatchedNote?.title || rule?.ab_hold_note_id) && (
              <span className="font-mono text-[11px] px-1.5 py-0.5 rounded bg-[var(--color-surface)] border border-[var(--color-outline-variant)] truncate max-w-[260px]">
                {linkedNote?.title || autoMatchedNote?.title || rule?.ab_hold_note_id}
              </span>
            )}
          </div>
          {isHoldActive && (
            <p className="text-[11px] text-[var(--color-on-surface-variant)] mt-0.5">
              {t("bidder.labels.abHoldDesc")}
            </p>
          )}
        </div>
      </div>

      {proMode && canEdit && rule && typeof onChangeNoteId === "function" && (
        <div className="flex items-center gap-1.5">
          <LinkIcon size={14} className="text-[var(--color-on-surface-variant)]" aria-hidden="true" />
          <select
            aria-label={ru ? "Привязать A/B гипотезу" : "Link A/B hypothesis"}
            value={rule.ab_hold_note_id || ""}
            onChange={(e) => onChangeNoteId(e.target.value)}
            className="rounded-lg border border-[var(--color-outline-variant)] bg-[var(--color-surface)] px-2 py-1 text-xs text-[var(--color-on-surface)]"
          >
            <option value="">{ru ? "Авто-подбор по SKU" : "Auto-match by SKU"}</option>
            {matchingNotes.map((n) => (
              <option key={n.note_id} value={n.note_id}>
                {n.title} ({n.note_id})
              </option>
            ))}
          </select>
          {rule.ab_hold_note_id && (
            <button
              type="button"
              onClick={() => onChangeNoteId("")}
              aria-label={ru ? "Отвязать A/B гипотезу" : "Unlink A/B hypothesis"}
              className="p-1 rounded-lg hover:bg-[var(--color-surface)] text-[var(--color-on-surface-variant)] active:scale-[0.96] transition-transform"
            >
              <X size={14} />
            </button>
          )}
        </div>
      )}
    </div>
  );
}
