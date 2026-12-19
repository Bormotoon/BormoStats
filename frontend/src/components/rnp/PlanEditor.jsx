import { useEffect, useMemo, useState } from "react";
import { Plus, Copy, Sparkle, Trash, Check, ShieldCheck } from "@phosphor-icons/react";
import { request } from "../../utils/api.js";
import { isoDay, marketplaceName, nullableMoneyFmt, nullableNumberFmt } from "../../utils/formats.js";
import { Badge, EmptyState, Spinner } from "../StatusChip.jsx";

function previewDecomposition(row, { ignoreManualOrders = false } = {}) {
  const marginRub = Number(row.plan_margin_rub || 0);
  const avgCheck = Number(row.plan_avg_check_rub || 0);
  const buyoutPct = Number(row.plan_buyout_pct || 0);
  const marginPct = Number(row.plan_margin_pct || 0);
  const drrPct = Number(row.plan_drr_pct || 0);
  const manualOrders =
    !ignoreManualOrders &&
    row.plan_orders_qty !== "" &&
    row.plan_orders_qty !== null &&
    row.plan_orders_qty !== undefined
      ? Number(row.plan_orders_qty)
      : null;

  const planRevenue = marginRub > 0 && marginPct > 0 ? Math.round((marginRub / (marginPct / 100)) * 100) / 100 : 0;
  const planOrdersRub = planRevenue > 0 && buyoutPct > 0 ? Math.round((planRevenue / (buyoutPct / 100)) * 100) / 100 : 0;
  const computedQty = planOrdersRub > 0 && avgCheck > 0 ? Math.ceil(planOrdersRub / avgCheck) : 0;
  const planOrdersQty = manualOrders && manualOrders > 0 ? manualOrders : computedQty;
  const planAdSpend = planRevenue > 0 && drrPct >= 0 ? Math.round((planRevenue * (drrPct / 100)) * 100) / 100 : 0;
  return { planRevenue, planOrdersRub, planOrdersQty, planAdSpend };
}

const inputCls =
  "w-full rounded-lg border border-[var(--color-outline-variant)] bg-[var(--color-surface)] px-2 py-1.5 text-xs text-[var(--color-on-surface)] focus:outline-none focus:border-[var(--color-primary)] tabular-nums";

export default function PlanEditor({
  canEdit,
  marketplace,
  accountId,
  accounts = [],
  onSaved,
}) {
  const [planMonth, setPlanMonth] = useState(() => isoDay(0).slice(0, 7));
  const [plans, setPlans] = useState([]);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [showCreate, setShowCreate] = useState(false);

  const monthIso = `${planMonth}-01`;

  const makeBlankDraft = () => ({
    marketplace: marketplace || "all",
    account_id: marketplace && accountId ? accountId : "",
    product_id: "",
    offer_id: "",
    group_sku: "",
    plan_margin_rub: "",
    plan_avg_check_rub: "",
    plan_buyout_pct: "75",
    plan_margin_pct: "20",
    plan_drr_pct: "10",
    plan_orders_qty: "",
    competitor_ref_url: "",
    competitor_monthly_qty: "0",
    competitor_avg_check_rub: "0",
  });

  const [draft, setDraft] = useState(makeBlankDraft);

  useEffect(() => {
    setDraft((prev) => ({
      ...prev,
      marketplace: marketplace || prev.marketplace || "all",
      account_id: marketplace && accountId ? accountId : (marketplace ? "" : ""),
    }));
  }, [marketplace, accountId]);

  const loadPlans = async () => {
    setLoading(true);
    setError("");
    try {
      const data = await request("/api/v1/rnp/plans", {
        query: {
          plan_month: monthIso,
          marketplace: marketplace || "all",
          account_id: accountId || undefined,
        },
      });
      setPlans(Array.isArray(data) ? data : []);
    } catch (err) {
      setError(err.message || "Не удалось загрузить планы продаж");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadPlans();
  }, [monthIso, marketplace, accountId]);

  const availableAccounts = useMemo(() => {
    if (!draft.marketplace || draft.marketplace === "all") return [];
    return accounts.filter((a) => a.marketplace === draft.marketplace);
  }, [accounts, draft.marketplace]);

  const draftPreview = useMemo(() => previewDecomposition(draft), [draft]);

  const handleCreate = async (e) => {
    e.preventDefault();
    if (!canEdit) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const mpVal = draft.marketplace || "all";
      const payload = {
        marketplace: mpVal,
        account_id: mpVal === "all" ? "" : (draft.account_id || "").trim(),
        plan_month: monthIso,
        product_id: (draft.product_id || "").trim(),
        offer_id: (draft.offer_id || "").trim(),
        group_sku: (draft.group_sku || "").trim(),
        plan_margin_rub: Number(draft.plan_margin_rub || 0),
        plan_avg_check_rub: Number(draft.plan_avg_check_rub || 0),
        plan_buyout_pct: Number(draft.plan_buyout_pct || 0),
        plan_margin_pct: Number(draft.plan_margin_pct || 0),
        plan_drr_pct: Number(draft.plan_drr_pct || 0),
        plan_orders_qty: draft.plan_orders_qty ? Number(draft.plan_orders_qty) : null,
        competitor_ref_url: (draft.competitor_ref_url || "").trim(),
        competitor_monthly_qty: Number(draft.competitor_monthly_qty || 0),
        competitor_avg_check_rub: Number(draft.competitor_avg_check_rub || 0),
      };
      await request("/api/v1/rnp/plans", { method: "PUT", body: payload });
      setNotice("План сохранён и декомпозирован");
      setShowCreate(false);
      setDraft(makeBlankDraft());
      await loadPlans();
      onSaved?.();
    } catch (err) {
      setError(err.message || "Ошибка сохранения плана");
    } finally {
      setBusy(false);
    }
  };

  const handleSaveExisting = async (row) => {
    if (!canEdit) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await request("/api/v1/rnp/plans", {
        method: "PUT",
        body: {
          plan_id: row.plan_id,
          marketplace: row.marketplace,
          account_id: row.marketplace === "all" ? "" : (row.account_id || ""),
          plan_month: monthIso,
          product_id: row.product_id || "",
          offer_id: row.offer_id || "",
          group_sku: row.group_sku || "",
          plan_margin_rub: Number(row.plan_margin_rub || 0),
          plan_avg_check_rub: Number(row.plan_avg_check_rub || 0),
          plan_buyout_pct: Number(row.plan_buyout_pct || 0),
          plan_margin_pct: Number(row.plan_margin_pct || 0),
          plan_drr_pct: Number(row.plan_drr_pct || 0),
          plan_orders_qty: row.plan_orders_qty ? Number(row.plan_orders_qty) : null,
          competitor_ref_url: row.competitor_ref_url || "",
          competitor_monthly_qty: Number(row.competitor_monthly_qty || 0),
          competitor_avg_check_rub: Number(row.competitor_avg_check_rub || 0),
        },
      });
      setNotice(`План ${row.offer_id || row.product_id || "кабинета"} обновлён`);
      await loadPlans();
      onSaved?.();
    } catch (err) {
      setError(err.message || "Ошибка обновления плана");
    } finally {
      setBusy(false);
    }
  };

  const handleDelete = async (planId) => {
    if (!canEdit) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await request(`/api/v1/rnp/plans/${planId}`, { method: "DELETE" });
      setNotice("План удалён");
      await loadPlans();
      onSaved?.();
    } catch (err) {
      setError(err.message || "Ошибка удаления плана");
    } finally {
      setBusy(false);
    }
  };

  const handleCopyPrevious = async () => {
    if (!canEdit) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const mpVal = marketplace || "all";
      const res = await request("/api/v1/rnp/plans/copy-previous", {
        method: "POST",
        body: {
          target_month: monthIso,
          marketplace: mpVal,
          account_id: mpVal === "all" ? "" : (accountId || ""),
          overwrite: true,
        },
      });
      setNotice(`Скопировано планов из предыдущего месяца: ${res?.copied ?? 0}`);
      await loadPlans();
      onSaved?.();
    } catch (err) {
      setError(err.message || "Не удалось скопировать планы");
    } finally {
      setBusy(false);
    }
  };

  const handleAutofill = async () => {
    if (!canEdit) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const mpVal = marketplace || "all";
      const res = await request("/api/v1/rnp/plans/autofill", {
        method: "POST",
        body: {
          target_month: monthIso,
          marketplace: mpVal,
          account_id: mpVal === "all" ? "" : (accountId || ""),
          lookback_days: 30,
          overwrite: false,
        },
      });
      setNotice(`Автозаполнено черновиков по факту 30д: ${res?.created ?? 0}`);
      await loadPlans();
      onSaved?.();
    } catch (err) {
      setError(err.message || "Не удалось выполнить автозаполнение");
    } finally {
      setBusy(false);
    }
  };

  const updateRowField = (planId, field, value) => {
    const isDriver =
      field === "plan_margin_rub" ||
      field === "plan_avg_check_rub" ||
      field === "plan_buyout_pct" ||
      field === "plan_margin_pct";
    setPlans((prev) =>
      prev.map((row) => {
        if (row.plan_id !== planId) return row;
        const updated = { ...row, [field]: value };
        const dec = previewDecomposition(updated, { ignoreManualOrders: isDriver });
        return {
          ...updated,
          ...(isDriver ? { plan_orders_qty: dec.planOrdersQty } : {}),
          plan_revenue_rub: dec.planRevenue,
          plan_orders_rub: dec.planOrdersRub,
          plan_ad_spend_rub: dec.planAdSpend,
        };
      }),
    );
  };

  return (
    <div className="space-y-4">
      <section className="md3-card-elevated p-4 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-3">
            <label className="flex items-center gap-2 text-xs font-semibold text-[var(--color-on-surface)]">
              <span>Месяц плана:</span>
              <input
                type="month"
                value={planMonth}
                onChange={(e) => e.target.value && setPlanMonth(e.target.value)}
                className="rounded-lg border border-[var(--color-outline-variant)] bg-[var(--color-surface)] px-2.5 py-1.5 text-sm font-mono text-[var(--color-on-surface)]"
              />
            </label>
            <Badge variant="info">Планов: {plans.length}</Badge>
          </div>

          {canEdit && (
            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                disabled={busy}
                onClick={handleCopyPrevious}
                className="inline-flex items-center gap-1.5 rounded-xl border border-[var(--color-outline-variant)] px-3 py-2 text-xs font-semibold text-[var(--color-on-surface)] hover:bg-[var(--color-surface-container)] disabled:opacity-50 active:scale-[0.96] transition-transform"
              >
                <Copy size={14} aria-hidden="true" />
                Копировать из прошлого месяца
              </button>
              <button
                type="button"
                disabled={busy}
                onClick={handleAutofill}
                className="inline-flex items-center gap-1.5 rounded-xl border border-[var(--color-outline-variant)] px-3 py-2 text-xs font-semibold text-[var(--color-on-surface)] hover:bg-[var(--color-surface-container)] disabled:opacity-50 active:scale-[0.96] transition-transform"
              >
                <Sparkle size={14} aria-hidden="true" />
                Автозаполнение по факту 30д
              </button>
              <button
                type="button"
                disabled={busy}
                onClick={() => setShowCreate((v) => !v)}
                className="inline-flex items-center gap-1.5 rounded-xl bg-[var(--color-primary)] px-3.5 py-2 text-xs font-semibold text-white hover:opacity-90 disabled:opacity-50 active:scale-[0.96] transition-transform"
              >
                <Plus size={14} aria-hidden="true" />
                {showCreate ? "Скрыть форму" : "Добавить план"}
              </button>
            </div>
          )}
        </div>

        {!canEdit && (
          <div className="flex items-center gap-2 rounded-xl border border-[var(--color-outline-variant)] bg-[var(--color-surface-container-low)] px-3 py-2 text-xs text-[var(--color-on-surface-variant)]">
            <ShieldCheck size={16} aria-hidden="true" />
            <span>Только просмотр: изменение планов доступно ролям Менеджер / Админ / Владелец.</span>
          </div>
        )}

        {notice && (
          <div role="status" className="rounded-xl border border-[var(--color-success)]/30 bg-[var(--color-success-container)]/50 px-3 py-2 text-xs text-[var(--color-success)]">
            {notice}
          </div>
        )}
        {error && (
          <div role="alert" className="rounded-xl border border-[var(--color-error)]/30 bg-[var(--color-error-container)] px-3 py-2 text-xs text-[var(--color-error)]">
            {error}
          </div>
        )}
      </section>

      {canEdit && showCreate && (
        <form onSubmit={handleCreate} className="md3-card-elevated p-4 space-y-4">
          <h3 className="text-sm font-bold text-[var(--color-on-surface)]">
            Новый план продаж на {planMonth}
          </h3>
          <div className="grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-6 gap-3">
            <label className="space-y-1 text-xs">
              <span className="font-semibold text-[var(--color-on-surface-variant)]">Площадка</span>
              <select
                value={draft.marketplace}
                onChange={(e) => {
                  const nextMp = e.target.value;
                  const matchingAccounts = nextMp === "all" ? [] : accounts.filter((a) => a.marketplace === nextMp);
                  setDraft((d) => {
                    const stillValid = nextMp !== "all" && matchingAccounts.some((a) => a.account_id === d.account_id);
                    return {
                      ...d,
                      marketplace: nextMp,
                      account_id:
                        nextMp === "all"
                          ? ""
                          : stillValid
                            ? d.account_id
                            : matchingAccounts[0]?.account_id || "",
                    };
                  });
                }}
                className={inputCls}
              >
                <option value="all">Все площадки</option>
                <option value="wb">Wildberries</option>
                <option value="ozon">Ozon</option>
                <option value="ym">Яндекс Маркет</option>
              </select>
            </label>

            <label className="space-y-1 text-xs">
              <span className="font-semibold text-[var(--color-on-surface-variant)]">Кабинет</span>
              {availableAccounts.length > 0 ? (
                <select
                  value={draft.account_id}
                  onChange={(e) => setDraft((d) => ({ ...d, account_id: e.target.value }))}
                  className={inputCls}
                >
                  <option value="">Все кабинеты</option>
                  {availableAccounts.map((a) => (
                    <option key={a.account_id} value={a.account_id}>{a.title || a.account_id}</option>
                  ))}
                </select>
              ) : (
                <input
                  type="text"
                  disabled={draft.marketplace === "all"}
                  placeholder={draft.marketplace === "all" ? "Не требуется" : "ID кабинета"}
                  value={draft.account_id}
                  onChange={(e) => setDraft((d) => ({ ...d, account_id: e.target.value }))}
                  className={inputCls}
                />
              )}
            </label>

            <label className="space-y-1 text-xs">
              <span className="font-semibold text-[var(--color-on-surface-variant)]">Артикул площадки</span>
              <input
                type="text"
                placeholder="Пусто = на кабинет"
                value={draft.product_id}
                onChange={(e) => setDraft((d) => ({ ...d, product_id: e.target.value }))}
                className={inputCls}
              />
            </label>

            <label className="space-y-1 text-xs">
              <span className="font-semibold text-[var(--color-on-surface-variant)]">Артикул продавца</span>
              <input
                type="text"
                placeholder="Опционально"
                value={draft.offer_id}
                onChange={(e) => setDraft((d) => ({ ...d, offer_id: e.target.value }))}
                className={inputCls}
              />
            </label>

            <label className="space-y-1 text-xs">
              <span className="font-semibold text-[var(--color-on-surface-variant)]">План маржи, ₽</span>
              <input
                type="number"
                step="0.01"
                min="0"
                required
                value={draft.plan_margin_rub}
                onChange={(e) => setDraft((d) => ({ ...d, plan_margin_rub: e.target.value }))}
                className={inputCls}
              />
            </label>

            <label className="space-y-1 text-xs">
              <span className="font-semibold text-[var(--color-on-surface-variant)]">План ср. чека, ₽</span>
              <input
                type="number"
                step="0.01"
                min="0"
                required
                value={draft.plan_avg_check_rub}
                onChange={(e) => setDraft((d) => ({ ...d, plan_avg_check_rub: e.target.value }))}
                className={inputCls}
              />
            </label>

            <label className="space-y-1 text-xs">
              <span className="font-semibold text-[var(--color-on-surface-variant)]">План % выкупа</span>
              <input
                type="number"
                step="0.1"
                min="0"
                max="100"
                required
                value={draft.plan_buyout_pct}
                onChange={(e) => setDraft((d) => ({ ...d, plan_buyout_pct: e.target.value }))}
                className={inputCls}
              />
            </label>

            <label className="space-y-1 text-xs">
              <span className="font-semibold text-[var(--color-on-surface-variant)]">Маржинальность, %</span>
              <input
                type="number"
                step="0.1"
                min="0"
                max="100"
                required
                value={draft.plan_margin_pct}
                onChange={(e) => setDraft((d) => ({ ...d, plan_margin_pct: e.target.value }))}
                className={inputCls}
              />
            </label>

            <label className="space-y-1 text-xs">
              <span className="font-semibold text-[var(--color-on-surface-variant)]">План ДРР, %</span>
              <input
                type="number"
                step="0.1"
                min="0"
                max="1000"
                value={draft.plan_drr_pct}
                onChange={(e) => setDraft((d) => ({ ...d, plan_drr_pct: e.target.value }))}
                className={inputCls}
              />
            </label>

            <label className="space-y-1 text-xs">
              <span className="font-semibold text-[var(--color-on-surface-variant)]">Конкурент (ссылка)</span>
              <input
                type="text"
                placeholder="https://..."
                value={draft.competitor_ref_url}
                onChange={(e) => setDraft((d) => ({ ...d, competitor_ref_url: e.target.value }))}
                className={inputCls}
              />
            </label>

            <label className="space-y-1 text-xs">
              <span className="font-semibold text-[var(--color-on-surface-variant)]">Продажи конк., шт/мес</span>
              <input
                type="number"
                min="0"
                value={draft.competitor_monthly_qty}
                onChange={(e) => setDraft((d) => ({ ...d, competitor_monthly_qty: e.target.value }))}
                className={inputCls}
              />
            </label>

            <label className="space-y-1 text-xs">
              <span className="font-semibold text-[var(--color-on-surface-variant)]">Чек конкурента, ₽</span>
              <input
                type="number"
                min="0"
                step="0.01"
                value={draft.competitor_avg_check_rub}
                onChange={(e) => setDraft((d) => ({ ...d, competitor_avg_check_rub: e.target.value }))}
                className={inputCls}
              />
            </label>
          </div>

          <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl bg-[var(--color-surface-container-low)] px-3.5 py-2.5 text-xs tabular-nums">
            <div className="flex flex-wrap gap-4">
              <span>Расчётный план выручки: <strong>{nullableMoneyFmt(draftPreview.planRevenue)}</strong></span>
              <span>План заказов: <strong>{nullableMoneyFmt(draftPreview.planOrdersRub)}</strong> ({nullableNumberFmt(draftPreview.planOrdersQty, 0)} шт)</span>
              <span>Бюджет рекламы: <strong>{nullableMoneyFmt(draftPreview.planAdSpend)}</strong></span>
            </div>
            <button
              type="submit"
              disabled={busy}
              className="rounded-xl bg-[var(--color-primary)] px-4 py-2 font-semibold text-white hover:opacity-90 disabled:opacity-50 active:scale-[0.96] transition-transform"
            >
              Сохранить план
            </button>
          </div>
        </form>
      )}

      {loading ? (
        <Spinner />
      ) : !plans.length ? (
        <EmptyState message={`Нет планов продаж на ${planMonth}. Создайте план вручную или используйте автозаполнение.`} />
      ) : (
        <section className="md3-card-elevated overflow-auto">
          <table className="w-full text-xs tabular-nums min-w-[1160px]">
            <thead>
              <tr className="border-b border-[var(--color-outline-variant)] bg-[var(--color-surface-container-low)] text-left text-[var(--color-on-surface-variant)]">
                <th className="p-2.5">Площадка / Кабинет</th>
                <th className="p-2.5">Товар (SKU)</th>
                <th className="p-2.5">Маржа, ₽</th>
                <th className="p-2.5">Ср. чек, ₽</th>
                <th className="p-2.5">Выкуп, %</th>
                <th className="p-2.5">Маржа, %</th>
                <th className="p-2.5">ДРР, %</th>
                <th className="p-2.5 text-right">План заказов</th>
                <th className="p-2.5 text-right">План выручки</th>
                <th className="p-2.5 text-right">План рекламы</th>
                <th className="p-2.5">Конкурент (шт / чек)</th>
                {canEdit && <th className="p-2.5 text-right">Действия</th>}
              </tr>
            </thead>
            <tbody>
              {plans.map((row) => (
                <tr key={row.plan_id} className="border-b border-[var(--color-outline-variant)]/60 hover:bg-[var(--color-surface-container-low)]/50">
                  <td className="p-2.5 whitespace-nowrap">
                    <div className="font-semibold text-[var(--color-on-surface)]">
                      {row.marketplace === "all" ? "Все площадки" : marketplaceName(row.marketplace)}
                    </div>
                    <div className="text-[11px] text-[var(--color-on-surface-variant)]">
                      {row.account_id || "Все кабинеты"}
                    </div>
                  </td>
                  <td className="p-2.5">
                    <div className="font-mono font-semibold text-[var(--color-on-surface)]">
                      {row.offer_id || row.product_id || "Весь кабинет"}
                    </div>
                    {row.product_id && (
                      <div className="text-[11px] font-mono text-[var(--color-on-surface-variant)]">{row.product_id}</div>
                    )}
                  </td>
                  <td className="p-2">
                    <input
                      type="number"
                      step="0.01"
                      disabled={!canEdit}
                      aria-label={`План маржи ${row.product_id || row.plan_id}`}
                      value={row.plan_margin_rub}
                      onChange={(e) => updateRowField(row.plan_id, "plan_margin_rub", e.target.value)}
                      className={`${inputCls} w-24`}
                    />
                  </td>
                  <td className="p-2">
                    <input
                      type="number"
                      step="0.01"
                      disabled={!canEdit}
                      value={row.plan_avg_check_rub}
                      onChange={(e) => updateRowField(row.plan_id, "plan_avg_check_rub", e.target.value)}
                      className={`${inputCls} w-20`}
                    />
                  </td>
                  <td className="p-2">
                    <input
                      type="number"
                      step="0.1"
                      min="0"
                      max="100"
                      disabled={!canEdit}
                      value={row.plan_buyout_pct}
                      onChange={(e) => updateRowField(row.plan_id, "plan_buyout_pct", e.target.value)}
                      className={`${inputCls} w-16`}
                    />
                  </td>
                  <td className="p-2">
                    <input
                      type="number"
                      step="0.1"
                      min="0"
                      max="100"
                      disabled={!canEdit}
                      value={row.plan_margin_pct}
                      onChange={(e) => updateRowField(row.plan_id, "plan_margin_pct", e.target.value)}
                      className={`${inputCls} w-16`}
                    />
                  </td>
                  <td className="p-2">
                    <input
                      type="number"
                      step="0.1"
                      min="0"
                      disabled={!canEdit}
                      value={row.plan_drr_pct}
                      onChange={(e) => updateRowField(row.plan_id, "plan_drr_pct", e.target.value)}
                      className={`${inputCls} w-16`}
                    />
                  </td>
                  <td className="p-2.5 text-right font-mono whitespace-nowrap">
                    <div>{nullableMoneyFmt(row.plan_orders_rub)}</div>
                    <div className="text-[11px] text-[var(--color-on-surface-variant)]">
                      {nullableNumberFmt(row.plan_orders_qty, 0)} шт
                    </div>
                  </td>
                  <td className="p-2.5 text-right font-mono font-semibold whitespace-nowrap">
                    {nullableMoneyFmt(row.plan_revenue_rub)}
                  </td>
                  <td className="p-2.5 text-right font-mono whitespace-nowrap">
                    {nullableMoneyFmt(row.plan_ad_spend_rub)}
                  </td>
                  <td className="p-2.5 whitespace-nowrap">
                    <div className="font-mono">
                      {row.competitor_monthly_qty ? `${nullableNumberFmt(row.competitor_monthly_qty, 0)} шт` : "—"}
                      {" / "}
                      {row.competitor_avg_check_rub ? nullableMoneyFmt(row.competitor_avg_check_rub) : "—"}
                    </div>
                  </td>
                  {canEdit && (
                    <td className="p-2.5 text-right whitespace-nowrap">
                      <div className="inline-flex items-center gap-1">
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() => handleSaveExisting(row)}
                          aria-label={`Сохранить план ${row.product_id || row.plan_id}`}
                          title="Сохранить строку"
                          className="p-1.5 rounded-lg bg-[var(--color-primary-container)] text-[var(--color-on-primary-container)] hover:opacity-90 active:scale-[0.96] transition-transform"
                        >
                          <Check size={14} />
                        </button>
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() => handleDelete(row.plan_id)}
                          aria-label={`Удалить план ${row.product_id || row.plan_id}`}
                          title="Удалить план"
                          className="p-1.5 rounded-lg text-[var(--color-error)] hover:bg-[var(--color-error-container)]/50 active:scale-[0.96] transition-transform"
                        >
                          <Trash size={14} />
                        </button>
                      </div>
                    </td>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}
    </div>
  );
}
