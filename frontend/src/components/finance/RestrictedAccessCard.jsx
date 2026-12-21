import { LockKey } from "@phosphor-icons/react";
import { useI18n } from "../../utils/i18n.jsx";

export default function RestrictedAccessCard({ sectionTitle, role }) {
  const { lang } = useI18n();
  const title =
    lang === "en"
      ? `Access restricted: ${sectionTitle}`
      : `Доступ ограничен: ${sectionTitle}`;
  const desc =
    lang === "en"
      ? "Cashflow (DDS), Loans, and Management Balance Sheet are available only to organization Owner and Admin roles."
      : "Разделы «ДДС и платежи», «Займы и инвестиции» и «Управленческий баланс» доступны только ролям Владелец (Owner) и Администратор (Admin).";
  const roleLabel =
    lang === "en" ? `Your current role: ${role || "unknown"}` : `Ваша текущая роль: ${role || "не определена"}`;

  return (
    <section
      role="alert"
      data-tour="restricted-access"
      className="md3-card-elevated p-6 max-w-2xl mx-auto my-6 flex items-start gap-4 border-[var(--color-warning)]/40"
    >
      <div className="w-11 h-11 rounded-xl bg-[var(--color-warning-container)] text-[var(--color-warning)] flex items-center justify-center shrink-0">
        <LockKey size={22} weight="duotone" aria-hidden="true" />
      </div>
      <div className="space-y-1.5">
        <h2 className="text-base font-bold text-[var(--color-on-surface)] text-balance">{title}</h2>
        <p className="text-sm text-[var(--color-on-surface-variant)] leading-relaxed">{desc}</p>
        {role && (
          <p className="text-xs font-mono text-[var(--color-on-surface-variant)] pt-1">{roleLabel}</p>
        )}
      </div>
    </section>
  );
}
