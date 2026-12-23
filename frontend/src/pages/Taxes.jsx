import { useState, useEffect, useCallback } from "react";
import { useI18n } from "../utils/i18n.jsx";
import { getCurrentPrincipal, requestAll, request, safeCall } from "../utils/api.js";
import { usePageFilters } from "../utils/usePageFilters.js";
import { sum, moneyFmt } from "../utils/formats.js";
import { calculateUsnIncomeTax } from "../utils/taxCalc.js";
import { Spinner, EmptyState } from "../components/StatusChip.jsx";
import DataTable from "../components/DataTable.jsx";

const REGIME_OPTIONS = [
  { id: "none", label: "Без налога", defaultRate: 0, presets: [] },
  { id: "usn_income", label: "УСН «Доходы»", defaultRate: 6, presets: [1, 4, 6, 8] },
  { id: "usn_income_expense", label: "УСН «Доходы − Расходы»", defaultRate: 15, presets: [5, 7, 10, 15] },
  { id: "osno", label: "ОСНО (налог на прибыль)", defaultRate: 20, presets: [20, 25] },
];

const VAT_PRESETS = [5, 7, 10, 20, 22];

const MP_LABELS = {
  ozon: "Ozon",
  wb: "Wildberries",
  ym: "Яндекс Маркет",
};

const SOURCE_LABELS = {
  account: "Кабинет",
  marketplace: "Площадка",
  organization: "Организация",
  env: "ENV (по умолч.)",
  disabled: "Отключено",
};

function TaxSettingRow({ item, canEdit, onSaved, isOrgDefault = false }) {
  const [regime, setRegime] = useState(item.tax_regime || "none");
  const [rate, setRate] = useState(String(item.tax_rate_pct ?? 0));
  const [vatEnabled, setVatEnabled] = useState(Boolean(item.vat_enabled));
  const [vatRate, setVatRate] = useState(String(item.vat_rate_pct ?? 0));
  const [vatMode, setVatMode] = useState(item.vat_mode || "included");
  const [minTaxRate, setMinTaxRate] = useState(String(item.min_tax_rate_pct ?? 1));
  const [saving, setSaving] = useState(false);
  const [statusMsg, setStatusMsg] = useState("");
  const [errMsg, setErrMsg] = useState("");

  useEffect(() => {
    setRegime(item.tax_regime || "none");
    setRate(String(item.tax_rate_pct ?? 0));
    setVatEnabled(Boolean(item.vat_enabled));
    setVatRate(String(item.vat_rate_pct ?? 0));
    setVatMode(item.vat_mode || "included");
    setMinTaxRate(String(item.min_tax_rate_pct ?? 1));
  }, [item]);

  const regimeMeta = REGIME_OPTIONS.find((r) => r.id === regime) || REGIME_OPTIONS[0];
  const isActive = regime !== "none";

  const handleRegimeChange = (nextRegime) => {
    setRegime(nextRegime);
    const meta = REGIME_OPTIONS.find((r) => r.id === nextRegime);
    if (nextRegime === "none") {
      setRate("0");
      setVatEnabled(false);
      setVatRate("0");
    } else if (meta && (Number(rate) === 0 || regime === "none")) {
      setRate(String(meta.defaultRate));
      if (nextRegime === "osno" && !vatEnabled) {
        setVatEnabled(true);
        setVatRate("20");
      }
    }
    setStatusMsg("");
    setErrMsg("");
  };

  const handleSave = async () => {
    setSaving(true);
    setStatusMsg("");
    setErrMsg("");
    const parsedRate = Number(rate);
    const parsedVatRate = Number(vatRate);
    const parsedMinTax = Number(minTaxRate);
    if (!Number.isFinite(parsedRate) || parsedRate < 0 || parsedRate > 100) {
      setErrMsg("Ставка налога должна быть от 0 до 100%");
      setSaving(false);
      return;
    }
    if (vatEnabled && (!Number.isFinite(parsedVatRate) || parsedVatRate < 0 || parsedVatRate > 100)) {
      setErrMsg("Ставка НДС должна быть от 0 до 100%");
      setSaving(false);
      return;
    }
    const res = await safeCall(() =>
      request("/api/v1/tax-settings", {
        method: "PUT",
        admin: true,
        body: {
          marketplace: isOrgDefault ? "" : item.marketplace,
          account_id: isOrgDefault ? "" : item.account_id,
          enabled: isActive,
          tax_regime: regime,
          tax_rate_pct: isActive ? parsedRate : 0,
          vat_enabled: isActive && vatEnabled,
          vat_rate_pct: isActive && vatEnabled ? parsedVatRate : 0,
          vat_mode: vatMode,
          min_tax_rate_pct: regime === "usn_income_expense" && Number.isFinite(parsedMinTax) ? parsedMinTax : 1,
        },
      })
    );
    setSaving(false);
    if (!res.ok) {
      setErrMsg(res.error || "Не удалось сохранить настройки");
      return;
    }
    setStatusMsg("Сохранено");
    onSaved();
  };

  const handleReset = async () => {
    if (isOrgDefault) return;
    setSaving(true);
    setStatusMsg("");
    setErrMsg("");
    const res = await safeCall(() =>
      request(`/api/v1/tax-settings/${encodeURIComponent(item.marketplace)}/${encodeURIComponent(item.account_id)}`, {
        method: "DELETE",
        admin: true,
      })
    );
    setSaving(false);
    if (!res.ok) {
      setErrMsg(res.error || "Не удалось сбросить настройку");
      return;
    }
    setStatusMsg("Сброшено");
    onSaved();
  };

  return (
    <div className="rounded-xl border border-[var(--color-outline-variant)] bg-[var(--color-surface-container-low)] p-3 space-y-2.5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          {!isOrgDefault && (
            <span className="px-2 py-0.5 rounded text-xs font-semibold bg-[var(--color-surface-container-high)] text-[var(--color-on-surface)]">
              {MP_LABELS[item.marketplace] || item.marketplace.toUpperCase()}
            </span>
          )}
          <span className="text-sm font-semibold text-[var(--color-on-surface)]">
            {isOrgDefault ? "По умолчанию для всей организации" : `${item.account_name || item.account_id} (${item.account_id})`}
          </span>
          <span className="text-xs px-2 py-0.5 rounded-full border border-[var(--color-outline-variant)] text-[var(--color-on-surface-variant)]">
            Источник: {SOURCE_LABELS[item.source] || item.source}
          </span>
        </div>
        <span className="text-xs font-medium text-[var(--color-on-surface-variant)]">
          Текущий режим: <strong className="text-[var(--color-on-surface)]">{item.summary_label}</strong>
        </span>
      </div>

      <div className="grid grid-cols-1 md:grid-cols-12 gap-2.5 items-end">
        <label className="md:col-span-3 flex flex-col gap-1 text-xs">
          <span className="text-[var(--color-on-surface-variant)]">Система налогообложения</span>
          <select
            className="min-h-[38px] rounded-lg border border-[var(--color-outline-variant)] bg-[var(--color-surface)] px-2.5 py-1.5 text-sm"
            value={regime}
            disabled={!canEdit || saving}
            onChange={(e) => handleRegimeChange(e.target.value)}
          >
            {REGIME_OPTIONS.map((opt) => (
              <option key={opt.id} value={opt.id}>{opt.label}</option>
            ))}
          </select>
        </label>

        {isActive && (
          <div className="md:col-span-3 flex flex-col gap-1 text-xs">
            <span className="text-[var(--color-on-surface-variant)]">
              {regime === "osno" ? "Налог на прибыль, %" : "Ставка налога, %"}
            </span>
            <div className="flex items-center gap-1.5">
              <input
                type="number"
                min="0"
                max="100"
                step="0.1"
                disabled={!canEdit || saving}
                value={rate}
                onChange={(e) => { setRate(e.target.value); setStatusMsg(""); }}
                className="w-20 min-h-[38px] rounded-lg border border-[var(--color-outline-variant)] bg-[var(--color-surface)] px-2.5 py-1.5 text-sm font-mono"
              />
              <div className="flex flex-wrap gap-1">
                {regimeMeta.presets.map((p) => (
                  <button
                    key={p}
                    type="button"
                    disabled={!canEdit || saving}
                    onClick={() => { setRate(String(p)); setStatusMsg(""); }}
                    className={`px-2 py-1 rounded text-xs border ${
                      Number(rate) === p
                        ? "bg-[var(--color-primary)] text-white border-[var(--color-primary)]"
                        : "border-[var(--color-outline-variant)] hover:bg-[var(--color-surface-container-high)]"
                    }`}
                  >
                    {p}%
                  </button>
                ))}
              </div>
            </div>
          </div>
        )}

        {regime === "usn_income_expense" && (
          <label className="md:col-span-2 flex flex-col gap-1 text-xs">
            <span className="text-[var(--color-on-surface-variant)]">Мин. налог, %</span>
            <input
              type="number"
              min="0"
              max="100"
              step="0.1"
              disabled={!canEdit || saving}
              value={minTaxRate}
              onChange={(e) => { setMinTaxRate(e.target.value); setStatusMsg(""); }}
              className="min-h-[38px] rounded-lg border border-[var(--color-outline-variant)] bg-[var(--color-surface)] px-2.5 py-1.5 text-sm font-mono"
            />
          </label>
        )}

        {isActive && (
          <div className={`${regime === "usn_income_expense" ? "md:col-span-4" : "md:col-span-6"} flex flex-wrap items-end gap-2`}>
            <label className="flex items-center gap-1.5 min-h-[38px] text-xs cursor-pointer">
              <input
                type="checkbox"
                checked={vatEnabled}
                disabled={!canEdit || saving}
                onChange={(e) => {
                  const checked = e.target.checked;
                  setVatEnabled(checked);
                  if (checked && Number(vatRate) === 0) {
                    setVatRate(regime === "osno" ? "20" : "5");
                  }
                  setStatusMsg("");
                }}
              />
              <span className="font-medium">НДС</span>
            </label>
            {vatEnabled && (
              <>
                <input
                  type="number"
                  min="0"
                  max="100"
                  step="0.5"
                  aria-label="Ставка НДС, %"
                  disabled={!canEdit || saving}
                  value={vatRate}
                  onChange={(e) => { setVatRate(e.target.value); setStatusMsg(""); }}
                  className="w-16 min-h-[38px] rounded-lg border border-[var(--color-outline-variant)] bg-[var(--color-surface)] px-2 py-1.5 text-sm font-mono"
                />
                <div className="flex flex-wrap gap-1">
                  {VAT_PRESETS.map((v) => (
                    <button
                      key={v}
                      type="button"
                      disabled={!canEdit || saving}
                      onClick={() => { setVatRate(String(v)); setStatusMsg(""); }}
                      className={`px-1.5 py-1 rounded text-xs border ${
                        Number(vatRate) === v
                          ? "bg-[var(--color-primary)] text-white border-[var(--color-primary)]"
                          : "border-[var(--color-outline-variant)] hover:bg-[var(--color-surface-container-high)]"
                      }`}
                    >
                      {v}%
                    </button>
                  ))}
                </div>
                <select
                  aria-label="Способ расчёта НДС"
                  disabled={!canEdit || saving}
                  value={vatMode}
                  onChange={(e) => { setVatMode(e.target.value); setStatusMsg(""); }}
                  className="min-h-[38px] rounded-lg border border-[var(--color-outline-variant)] bg-[var(--color-surface)] px-2 py-1.5 text-xs"
                >
                  <option value="included">НДС в цене</option>
                  <option value="on_top">НДС сверх</option>
                </select>
              </>
            )}
          </div>
        )}
      </div>

      {canEdit && (
        <div className="flex flex-wrap items-center gap-2 pt-1">
          <button
            type="button"
            disabled={saving}
            onClick={handleSave}
            className="min-h-[36px] px-3 py-1.5 rounded-lg bg-[var(--color-primary)] text-white text-xs font-medium hover:opacity-90 disabled:opacity-50"
          >
            {saving ? "Сохранение…" : "Сохранить"}
          </button>
          {!isOrgDefault && item.source === "account" && (
            <button
              type="button"
              disabled={saving}
              onClick={handleReset}
              className="min-h-[36px] px-3 py-1.5 rounded-lg border border-[var(--color-outline-variant)] text-xs font-medium hover:bg-[var(--color-surface-container-high)] disabled:opacity-50"
            >
              Сбросить к общему правилу
            </button>
          )}
          {statusMsg && <span className="text-xs text-emerald-700 font-medium">{statusMsg}</span>}
          {errMsg && <span className="text-xs text-red-700 font-medium">{errMsg}</span>}
        </div>
      )}
    </div>
  );
}

export default function Taxes() {
  const { t } = useI18n();
  const { searchParams, query, period, dateFrom, dateTo, marketplace, accountId } = usePageFilters();
  const [data, setData] = useState(null);
  const [pnlData, setPnlData] = useState([]);
  const [dailyTaxSummary, setDailyTaxSummary] = useState(null);
  const [taxSettings, setTaxSettings] = useState(null);
  const [canEdit, setCanEdit] = useState(false);
  const [hasEmployees, setHasEmployees] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [reloadTick, setReloadTick] = useState(0);

  const isCustomSubMonth = Boolean(dateFrom && dateTo && (
    dateFrom.slice(8, 10) !== "01" ||
    dateTo.slice(0, 7) !== dateFrom.slice(0, 7)
  ));

  const triggerReload = useCallback(() => setReloadTick((n) => n + 1), []);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError("");
    Promise.all([
      requestAll("/api/v1/finance/daily", { query }),
      isCustomSubMonth
        ? safeCall(() => request("/api/v1/pnl/daily", { query, admin: true }))
        : safeCall(() => request("/api/v1/pnl", { query, admin: true })),
      safeCall(() => request("/api/v1/tax-settings", { admin: true })),
      safeCall(getCurrentPrincipal),
    ])
      .then(([res, pnlRes, settingsRes, meRes]) => {
        if (!cancelled) {
          setData(res);
          setTaxSettings(settingsRes?.ok ? settingsRes.data : null);
          setCanEdit(
            Boolean(
              meRes?.ok &&
                (meRes.data.auth_method === "admin_key" ||
                  ["owner", "admin"].includes(meRes.data.role))
            )
          );
          if (isCustomSubMonth) {
            const items = pnlRes?.ok && Array.isArray(pnlRes.data?.items) ? pnlRes.data.items : [];
            const taxSum = items.reduce((s, r) => s + Number(r.tax || 0), 0);
            const buyerSum = items.reduce((s, r) => s + Number(r.buyer || 0), 0);
            const hasTax = items.some((r) => r.tax_status && r.tax_status !== "disabled");
            setDailyTaxSummary(hasTax ? { taxSum, buyerSum, items } : null);
            setPnlData([]);
          } else {
            setDailyTaxSummary(null);
            const pnlRows = pnlRes?.ok && Array.isArray(pnlRes.data) ? pnlRes.data : [];
            setPnlData(
              pnlRows.filter(
                (r) =>
                  r.month?.slice(0, 7) >= dateFrom.slice(0, 7) &&
                  r.month?.slice(0, 7) <= dateTo.slice(0, 7) &&
                  (!r.marketplace ||
                    ((!marketplace || r.marketplace === marketplace) &&
                      (!accountId || r.account_id === accountId)))
              )
            );
          }
          setLoading(false);
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setError(err.message);
          setLoading(false);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [searchParams, dateFrom, dateTo, marketplace, accountId, isCustomSubMonth, reloadTick]);

  if (loading) return <Spinner />;
  if (error)
    return (
      <div className="rounded-xl border border-[var(--color-error)]/30 bg-[var(--color-error-container)] p-4 text-sm text-[var(--color-error)]">
        {error}
      </div>
    );

  const settingsSection = taxSettings && (
    <section className="md3-card-elevated p-4 space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-base font-semibold text-[var(--color-on-surface)]">
            Настройки налогообложения по кабинетам
          </h2>
          <p className="text-xs text-[var(--color-on-surface-variant)] mt-0.5">
            Единые настройки для Экономики по артикулам, P&amp;L, РНП, Дашборда и Excel-экспорта по всем площадкам (WB, Ozon, Яндекс Маркет).
          </p>
        </div>
        {!canEdit && (
          <span className="text-xs text-[var(--color-on-surface-variant)]">
            Изменять настройки может администратор организации.
          </span>
        )}
      </div>

      {taxSettings.accounts?.length > 0 && (
        <div className="space-y-2.5">
          {taxSettings.accounts.map((acc) => (
            <TaxSettingRow
              key={`${acc.marketplace}:${acc.account_id}`}
              item={acc}
              canEdit={canEdit}
              onSaved={triggerReload}
            />
          ))}
        </div>
      )}

      {taxSettings.default_setting && (
        <details className="pt-1">
          <summary className="cursor-pointer text-xs font-medium text-[var(--color-on-surface-variant)] hover:text-[var(--color-on-surface)]">
            Общее правило по умолчанию для организации (для кабинетов без индивидуальной настройки)
          </summary>
          <div className="mt-2">
            <TaxSettingRow
              item={taxSettings.default_setting}
              canEdit={canEdit}
              onSaved={triggerReload}
              isOrgDefault
            />
          </div>
        </details>
      )}
    </section>
  );

  const rows = data?.items || [];
  const taxEnabled = pnlData.some((r) => r.tax_enabled);
  const taxRows = pnlData.filter((r) => r.tax_enabled && r.marketplace);

  if (!rows.length && !taxRows.length) {
    return (
      <div className="space-y-4">
        {settingsSection}
        <EmptyState message={t("taxes.empty")} />
      </div>
    );
  }

  const grossSales = rows.reduce((acc, r) => acc + Number(r.sales || 0) + Number(r.returns || 0), 0);
  const income = grossSales > 0 ? grossSales : (sum(rows, "revenue") || 0);
  const netAccrued = sum(rows, "net_accrued") || 0;
  const calc = calculateUsnIncomeTax({
    income,
    rate: 0.06,
    fixedContributions: 0,
    hasEmployees,
  });
  const usn = calc.usnCalculated;
  const over300k = calc.over300k;
  const fixed = calc.fixedContributions;
  const total = dailyTaxSummary ? dailyTaxSummary.taxSum : calc.totalPayable;

  if (taxEnabled && taxRows.length > 0) {
    const isEstimated = taxRows.some((r) => r.tax_status !== "confirmed");
    const taxErrors = taxRows.map((r) => r.tax_error_reason).filter(Boolean);
    const totalTaxBase = taxRows.reduce((s, r) => s + (r.tax_base_rub || 0), 0);
    const totalTaxRub = taxRows.reduce((s, r) => s + (r.tax_rub || 0), 0);
    const totalVatRub = taxRows.reduce((s, r) => s + (r.vat_rub || 0), 0);
    const uniqueLabels = [...new Set(taxRows.map((r) => r.tax_label || `${r.tax_rate_pct}%`))];
    const regimeSummary = uniqueLabels.length === 1 ? uniqueLabels[0] : "Смешанные режимы";

    const monthlyTable = taxRows.map((r) => ({
      month: r.month,
      marketplace: MP_LABELS[r.marketplace] || (r.marketplace ? r.marketplace.toUpperCase() : "Все"),
      account_id: r.account_id || "Все",
      tax_label: r.tax_label || `${r.tax_rate_pct}%`,
      tax_base_rub: r.tax_base_rub,
      income_tax_rub: r.income_tax_rub ?? r.tax_rub,
      vat_rub: r.vat_rub ?? 0,
      tax_rub: r.tax_rub,
      tax_status:
        r.tax_status === "confirmed"
          ? "Подтверждён"
          : r.tax_status === "error"
            ? `Ошибка: ${r.tax_error_reason || "расчёт не выполнен"}`
            : "Оценка (открытый/неполный период)",
    }));

    return (
      <div className="space-y-4">
        {settingsSection}

        {taxErrors.length > 0 && (
          <div role="alert" className="rounded-xl border border-amber-300 bg-amber-50 p-3 text-sm text-amber-950">
            <strong>Внимание по расчёту налога:</strong> {taxErrors.join(" · ")}
          </div>
        )}

        <div data-tour="summary" className="grid grid-cols-2 md:grid-cols-4 gap-3">
          <div className="md3-card-elevated p-4">
            <div className="text-xs text-[var(--color-on-surface-variant)] uppercase tracking-wider">
              Налогооблагаемая база
            </div>
            <div className="text-xl font-bold font-mono mt-1 text-[var(--color-on-surface)]">
              {moneyFmt(totalTaxBase)}
            </div>
            <div className="text-xs text-[var(--color-on-surface-variant)] mt-0.5">
              {isEstimated ? "Предварительно по отчётам" : "По закрытым отчётам реализации"}
            </div>
          </div>

          <div className="md3-card-elevated p-4">
            <div className="text-xs text-[var(--color-on-surface-variant)] uppercase tracking-wider">
              Режим и ставка
            </div>
            <div className="text-base font-bold mt-1.5 text-[var(--color-on-surface)]">
              {regimeSummary}
            </div>
            <div className="text-xs text-[var(--color-on-surface-variant)] mt-0.5">
              {totalVatRub > 0 ? `В том числе НДС: ${moneyFmt(totalVatRub)}` : "Без НДС"}
            </div>
          </div>

          <div className="md3-card-elevated p-4">
            <div className="text-xs text-[var(--color-on-surface-variant)] uppercase tracking-wider">
              Расчётный налог
            </div>
            <div className="text-xl font-bold font-mono mt-1 text-[var(--color-primary)]">
              {isEstimated ? "≈ " : ""}
              {moneyFmt(totalTaxRub)}
            </div>
            <div className="text-xs text-[var(--color-on-surface-variant)] mt-0.5">
              За выбранный период {period}
            </div>
          </div>

          <div className="md3-card-elevated p-4">
            <div data-tour="status" className="text-xs text-[var(--color-on-surface-variant)] uppercase tracking-wider">
              Статус расчёта
            </div>
            <div
              className={`text-base font-bold mt-1.5 ${
                isEstimated ? "text-amber-700" : "text-emerald-700"
              }`}
            >
              {isEstimated ? "Оценка / открытый период" : "Подтверждён отчётами"}
            </div>
            <div className="text-xs text-[var(--color-on-surface-variant)] mt-0.5">
              {isEstimated ? "Уточняется после закрытия" : "Данные сверены с отчётами реализации"}
            </div>
          </div>
        </div>

        <section className="md3-card-elevated p-4">
          <h3 data-tour="tax" className="text-sm font-semibold text-[var(--color-on-surface)] mb-3">
            Налоги по маркетплейсам и периодам (единый расчёт)
          </h3>
          <DataTable
            rows={monthlyTable}
            columns={[
              { key: "month", label: "Месяц" },
              { key: "marketplace", label: "Площадка" },
              { key: "account_id", label: "Кабинет" },
              { key: "tax_label", label: "Режим и ставка" },
              { key: "tax_base_rub", label: "База налога", type: "money" },
              { key: "income_tax_rub", label: "Основной налог", type: "money" },
              { key: "vat_rub", label: "НДС", type: "money" },
              { key: "tax_rub", label: "Итого налог", type: "money" },
              { key: "tax_status", label: "Статус" },
            ]}
            exportName={`Налоги ${period}`}
          />
        </section>
      </div>
    );
  }

  const summary = [{ period, income, net_accrued: netAccrued, usn, over300k, fixed, total }];

  return (
    <div className="space-y-4">
      {settingsSection}
      <div data-tour="summary" className="grid grid-cols-2 md:grid-cols-5 gap-3">
        <div className="md3-card-elevated p-4">
          <div className="text-xs text-[var(--color-on-surface-variant)]">Налогооблагаемая база</div>
          <div className="text-lg font-semibold">{moneyFmt(income)}</div>
          <div className="text-xs text-[var(--color-on-surface-variant)] mt-0.5">Реализация за вычетом возвратов</div>
        </div>
        <div className="md3-card-elevated p-4">
          <div className="text-xs text-[var(--color-on-surface-variant)]">Начислено к выплате после комиссий</div>
          <div className="text-lg font-semibold">{moneyFmt(netAccrued)}</div>
          <div className="text-xs text-[var(--color-on-surface-variant)] mt-0.5">Справочно для сравнения с базой УСН</div>
        </div>
        <div className="md3-card-elevated p-4">
          <div className="text-xs text-[var(--color-on-surface-variant)]">УСН 6% (справочно)</div>
          <div className="text-lg font-semibold">{moneyFmt(usn)}</div>
        </div>
        <div className="md3-card-elevated p-4">
          <div className="text-xs text-[var(--color-on-surface-variant)]">{t("taxes.over300kAnnual")}</div>
          <div className="text-lg font-semibold">{moneyFmt(over300k)}</div>
          <div className="text-xs text-[var(--color-on-surface-variant)] mt-0.5">
            {t("taxes.deductedContributions")}: {moneyFmt(calc.deductedContributions)}
          </div>
        </div>
        <div className="md3-card-elevated p-4">
          <div className="text-xs text-[var(--color-on-surface-variant)]">Итого налоги</div>
          <div className="text-lg font-semibold">{moneyFmt(total)}</div>
          <label className="mt-1 flex items-center gap-1.5 text-xs text-[var(--color-on-surface-variant)] cursor-pointer">
            <input
              type="checkbox"
              checked={hasEmployees}
              onChange={(e) => setHasEmployees(e.target.checked)}
            />
            {t("taxes.hasEmployees")}
          </label>
        </div>
      </div>
      <section className="md3-card-elevated p-4">
        <h3 data-tour="tax" className="text-sm font-semibold text-[var(--color-on-surface)] mb-3">Сводная таблица</h3>
        <DataTable
          rows={summary}
          preferredColumns={["period", "income", "net_accrued", "usn", "over300k", "fixed", "total"]}
          exportName={`Налоги ${period}`}
        />
      </section>
    </div>
  );
}
