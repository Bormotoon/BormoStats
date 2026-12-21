import { useCallback, useEffect, useMemo, useState } from "react";
import {
  ArrowsClockwise,
  FileXls,
  GearSix,
  PencilSimple,
  Plus,
  ShieldCheck,
  Trash,
  UploadSimple,
} from "@phosphor-icons/react";
import { request, safeCall } from "../../utils/api.js";
import { useI18n } from "../../utils/i18n.jsx";
import { isoDay, moneyFmt, numberFmt, ruDate } from "../../utils/formats.js";
import MetricCard from "../MetricCard.jsx";
import DataTable from "../DataTable.jsx";
import { Badge, EmptyState, Spinner } from "../StatusChip.jsx";
import {
  formatMarketplaceLabel,
  readFileAsBase64,
  triggerProtectedDownload,
  useFinanceStrings,
} from "./financeUtils.js";

const inputCls =
  "w-full rounded-lg border border-[var(--color-outline-variant)] bg-[var(--color-surface)] px-2.5 py-1.5 text-xs text-[var(--color-on-surface)] focus:outline-none focus:border-[var(--color-primary)]";

const STAGE_BADGE_VARIANT = {
  in_transit: "warning",
  own_warehouse: "info",
  mp_warehouse: "success",
  written_off: "default",
};

export default function SupplyBatchesTab({
  canEdit,
  marketplace,
  accountId,
}) {
  const { lang } = useI18n();
  const str = useFinanceStrings().supplies;

  const [settings, setSettings] = useState(null);
  const [settingsForm, setSettingsForm] = useState({
    cogs_method: "flat",
    ebitda_multiplier: "2",
    headcount: "1",
    payroll_monthly_rub: "0",
    tax_reserve_rate_pct: "0",
  });
  const [batchesData, setBatchesData] = useState(null);
  const [accounts, setAccounts] = useState([]);
  const [bridgeConnected, setBridgeConnected] = useState(false);

  const [stageFilter, setStageFilter] = useState("");
  const [offerFilter, setOfferFilter] = useState("");
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [settingsOpen, setSettingsOpen] = useState(false);

  const [editingBatchId, setEditingBatchId] = useState(null);
  const [batchForm, setBatchForm] = useState({
    marketplace: marketplace && marketplace !== "all" ? marketplace : "",
    account_id: accountId || "",
    offer_id: "",
    product_id: "",
    size: "",
    batch_date: isoDay(0),
    stage: "own_warehouse",
    qty_initial: "",
    qty_remaining: "",
    purchase_rub: "0",
    inbound_logistics_rub: "0",
    fulfillment_rub: "0",
    packaging_rub: "0",
    other_cost_rub: "0",
    comment: "",
  });

  const mpParam = marketplace || "all";

  const loadAll = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const [settingsRes, batchesRes, accountsRes, bridgeRes] = await Promise.all([
        request("/api/v1/supplies/settings"),
        request("/api/v1/supplies/batches", {
          query: {
            marketplace: mpParam,
            account_id: accountId || undefined,
            stage: stageFilter || undefined,
            offer_id: offerFilter.trim() || undefined,
            limit: 500,
          },
        }),
        safeCall(() => request("/api/v1/accounts", { admin: true })),
        safeCall(() => request("/api/v1/bridge/status")),
      ]);

      setSettings(settingsRes);
      if (settingsRes) {
        setSettingsForm({
          cogs_method: settingsRes.cogs_method || "flat",
          ebitda_multiplier: String(settingsRes.ebitda_multiplier ?? 2),
          headcount: String(settingsRes.headcount ?? 1),
          payroll_monthly_rub: String(settingsRes.payroll_monthly_rub ?? 0),
          tax_reserve_rate_pct: String(settingsRes.tax_reserve_rate_pct ?? 0),
        });
      }
      setBatchesData(batchesRes);
      if (accountsRes.ok && Array.isArray(accountsRes.data)) setAccounts(accountsRes.data);
      if (bridgeRes.ok) setBridgeConnected(Boolean(bridgeRes.data?.connected));
    } catch (err) {
      setError(err.message || "Не удалось загрузить партии и настройки себестоимости");
    } finally {
      setLoading(false);
    }
  }, [mpParam, accountId, stageFilter, offerFilter]);

  useEffect(() => {
    loadAll();
  }, [loadAll]);

  const items = batchesData?.items || [];
  const summary = batchesData?.summary || {
    total_batches: 0,
    total_qty_initial: 0,
    total_qty_remaining: 0,
    total_landed_value_rub: 0,
    by_stage: { in_transit: 0, own_warehouse: 0, mp_warehouse: 0, written_off: 0 },
  };

  const availableAccounts = useMemo(
    () => (batchForm.marketplace ? accounts.filter((a) => a.marketplace === batchForm.marketplace) : []),
    [accounts, batchForm.marketplace],
  );

  const previewUnitCost = useMemo(() => {
    const qty = Number(batchForm.qty_initial || 0);
    if (!Number.isFinite(qty) || qty <= 0) return 0;
    const total =
      Number(batchForm.purchase_rub || 0) +
      Number(batchForm.inbound_logistics_rub || 0) +
      Number(batchForm.fulfillment_rub || 0) +
      Number(batchForm.packaging_rub || 0) +
      Number(batchForm.other_cost_rub || 0);
    return total / qty;
  }, [batchForm]);

  const handleCogsMethodChange = async (nextMethod) => {
    if (!canEdit) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const updated = await request("/api/v1/supplies/settings", {
        method: "PUT",
        body: { cogs_method: nextMethod },
      });
      setSettings(updated);
      setSettingsForm((prev) => ({ ...prev, cogs_method: updated.cogs_method }));
      setNotice(
        lang === "en"
          ? `COGS method updated to ${updated.cogs_method}`
          : `Метод списания себестоимости изменён на «${str.cogsMethods[updated.cogs_method] || updated.cogs_method}»`,
      );
    } catch (err) {
      setError(err.message || "Не удалось обновить метод себестоимости");
    } finally {
      setBusy(false);
    }
  };

  const handleSaveSettings = async (e) => {
    e.preventDefault();
    if (!canEdit) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const updated = await request("/api/v1/supplies/settings", {
        method: "PUT",
        body: {
          cogs_method: settingsForm.cogs_method,
          ebitda_multiplier: Number(settingsForm.ebitda_multiplier || 2),
          headcount: Math.max(0, Math.round(Number(settingsForm.headcount || 1))),
          payroll_monthly_rub: Number(settingsForm.payroll_monthly_rub || 0),
          tax_reserve_rate_pct: Number(settingsForm.tax_reserve_rate_pct || 0),
        },
      });
      setSettings(updated);
      setNotice(lang === "en" ? "Accounting settings saved" : "Учётные настройки сохранены");
      setSettingsOpen(false);
    } catch (err) {
      setError(err.message || "Не удалось сохранить настройки");
    } finally {
      setBusy(false);
    }
  };

  const resetBatchForm = () => {
    setEditingBatchId(null);
    setBatchForm({
      marketplace: marketplace && marketplace !== "all" ? marketplace : "",
      account_id: accountId || "",
      offer_id: "",
      product_id: "",
      size: "",
      batch_date: isoDay(0),
      stage: "own_warehouse",
      qty_initial: "",
      qty_remaining: "",
      purchase_rub: "0",
      inbound_logistics_rub: "0",
      fulfillment_rub: "0",
      packaging_rub: "0",
      other_cost_rub: "0",
      comment: "",
    });
  };

  const handleSaveBatch = async (e) => {
    e.preventDefault();
    if (!canEdit) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const qtyInit = Number(batchForm.qty_initial || 0);
      if (!Number.isFinite(qtyInit) || qtyInit <= 0) {
        throw new Error(lang === "en" ? "Initial quantity must be > 0" : "Начальное количество должно быть больше 0");
      }
      const qtyRem = batchForm.qty_remaining !== "" ? Number(batchForm.qty_remaining) : qtyInit;
      const mpVal = batchForm.marketplace || "";
      const payload = {
        marketplace: mpVal,
        account_id: mpVal ? batchForm.account_id.trim() : "",
        offer_id: batchForm.offer_id.trim(),
        product_id: batchForm.product_id.trim(),
        size: batchForm.size.trim(),
        batch_date: batchForm.batch_date,
        stage: batchForm.stage,
        qty_initial: qtyInit,
        qty_remaining: qtyRem,
        purchase_rub: Number(batchForm.purchase_rub || 0),
        inbound_logistics_rub: Number(batchForm.inbound_logistics_rub || 0),
        fulfillment_rub: Number(batchForm.fulfillment_rub || 0),
        packaging_rub: Number(batchForm.packaging_rub || 0),
        other_cost_rub: Number(batchForm.other_cost_rub || 0),
        comment: batchForm.comment.trim(),
      };

      if (editingBatchId) {
        await request(`/api/v1/supplies/batches/${editingBatchId}`, { method: "PATCH", body: payload });
        setNotice(lang === "en" ? "Batch updated" : "Партия обновлена");
      } else {
        await request("/api/v1/supplies/batches", { method: "POST", body: payload });
        setNotice(lang === "en" ? "Supply batch created" : "Партия поставки добавлена");
      }
      resetBatchForm();
      await loadAll();
    } catch (err) {
      setError(err.message || "Ошибка сохранения партии");
    } finally {
      setBusy(false);
    }
  };

  const handleEditBatch = (batch) => {
    setEditingBatchId(batch.batch_id);
    setBatchForm({
      marketplace: batch.marketplace || "",
      account_id: batch.marketplace ? batch.account_id || "" : "",
      offer_id: batch.offer_id || "",
      product_id: batch.product_id || "",
      size: batch.size || "",
      batch_date: String(batch.batch_date || isoDay(0)).slice(0, 10),
      stage: batch.stage || "own_warehouse",
      qty_initial: String(batch.qty_initial ?? ""),
      qty_remaining: String(batch.qty_remaining ?? ""),
      purchase_rub: String(batch.purchase_rub ?? 0),
      inbound_logistics_rub: String(batch.inbound_logistics_rub ?? 0),
      fulfillment_rub: String(batch.fulfillment_rub ?? 0),
      packaging_rub: String(batch.packaging_rub ?? 0),
      other_cost_rub: String(batch.other_cost_rub ?? 0),
      comment: batch.comment || "",
    });
  };

  const handleDeleteBatch = async (batchId) => {
    if (!canEdit) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await request(`/api/v1/supplies/batches/${batchId}`, { method: "DELETE" });
      if (editingBatchId === batchId) resetBatchForm();
      setNotice(lang === "en" ? "Batch deleted" : "Партия удалена");
      await loadAll();
    } catch (err) {
      setError(err.message || "Ошибка удаления партии");
    } finally {
      setBusy(false);
    }
  };

  const handleImportFile = async (e) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file || !canEdit) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const isXlsx = /\.xlsx$/i.test(file.name);
      const body = {
        filename: file.name,
        default_marketplace: marketplace && marketplace !== "all" ? marketplace : "",
        default_account_id: marketplace && marketplace !== "all" ? accountId || "" : "",
        default_stage: "own_warehouse",
      };
      if (isXlsx) body.xlsx_base64 = await readFileAsBase64(file);
      else body.csv_text = await file.text();

      const res = await request("/api/v1/supplies/batches/import", { method: "POST", body });
      setNotice(
        lang === "en"
          ? `Imported batches: ${res.imported}, skipped: ${res.skipped}`
          : `Импортировано партий: ${res.imported}, пропущено: ${res.skipped}${res.errors?.length ? `, ошибок: ${res.errors.length}` : ""}`,
      );
      await loadAll();
    } catch (err) {
      setError(err.message || "Ошибка импорта партий");
    } finally {
      setBusy(false);
    }
  };

  const handleSyncBridge = async () => {
    if (!canEdit) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const res = await request("/api/v1/supplies/batches/sync-bridge", { method: "POST" });
      setNotice(
        lang === "en"
          ? `BormoSklad sync: ${res.synced} batches (${res.created} created, ${res.updated} updated)`
          : `Синхронизация с BormoSklad: ${res.synced} партий (новых: ${res.created}, обновлено: ${res.updated})`,
      );
      await loadAll();
    } catch (err) {
      setError(err.message || "Не удалось синхронизировать партии с BormoSklad");
    } finally {
      setBusy(false);
    }
  };

  const handleExportXlsx = async () => {
    setExporting(true);
    setError("");
    try {
      const qs = new URLSearchParams({ marketplace: mpParam });
      if (accountId) qs.set("account_id", accountId);
      if (stageFilter) qs.set("stage", stageFilter);
      if (offerFilter.trim()) qs.set("offer_id", offerFilter.trim());

      const fallbackSheets = [
        {
          name: "Партии поставок",
          columns: [
            { label: "Дата", type: "date" },
            { label: "Артикул", type: "text" },
            { label: "Площадка", type: "text" },
            { label: "Этап", type: "text" },
            { label: "Нач., шт", type: "number" },
            { label: "Ост., шт", type: "number" },
            { label: "Себестоимость ед., ₽", type: "money" },
            { label: "Остаток, ₽", type: "money" },
          ],
          rows: items.map((b) => [
            b.batch_date,
            b.offer_id,
            formatMarketplaceLabel(b.marketplace, lang),
            str.stages[b.stage] || b.stage,
            b.qty_initial,
            b.qty_remaining,
            b.unit_landed_cost_rub,
            b.remaining_value_rub,
          ]),
        },
      ];

      await triggerProtectedDownload(
        `/api/v1/supplies/export.xlsx?${qs.toString()}`,
        "supply_batches.xlsx",
        fallbackSheets,
      );
    } catch (err) {
      setError(err.message || "Ошибка экспорта XLSX");
    } finally {
      setExporting(false);
    }
  };

  return (
    <div className="space-y-4">
      {/* Top summary KPIs */}
      <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-5 gap-3 tabular-nums">
        <MetricCard label={lang === "en" ? "Total Batches" : "Всего партий"} value={numberFmt(summary.total_batches)} />
        <MetricCard
          label={lang === "en" ? "Remaining Value" : "Остаток в деньгах"}
          value={moneyFmt(summary.total_landed_value_rub)}
          subvalue={`${numberFmt(summary.total_qty_remaining)} / ${numberFmt(summary.total_qty_initial)} шт`}
          accent="blue"
        />
        <MetricCard label={str.stages.mp_warehouse} value={moneyFmt(summary.by_stage?.mp_warehouse)} accent="success" />
        <MetricCard label={str.stages.own_warehouse} value={moneyFmt(summary.by_stage?.own_warehouse)} />
        <MetricCard label={str.stages.in_transit} value={moneyFmt(summary.by_stage?.in_transit)} accent="warning" />
      </div>

      {/* COGS Method + Actions Toolbar */}
      <section className="md3-card-elevated p-4 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-2">
            <label data-tour="cogs-method" className="inline-flex items-center gap-2 text-xs font-semibold text-[var(--color-on-surface)]">
              <span>{str.cogsMethod}:</span>
              <select
                aria-label={str.cogsMethod}
                disabled={!canEdit || busy}
                value={settings?.cogs_method || "flat"}
                onChange={(e) => handleCogsMethodChange(e.target.value)}
                className="rounded-xl border border-[var(--color-outline-variant)] bg-[var(--color-surface)] px-3 py-1.5 text-xs font-semibold text-[var(--color-on-surface)] disabled:opacity-70"
              >
                <option value="flat">{str.cogsMethods.flat}</option>
                <option value="fifo">{str.cogsMethods.fifo}</option>
                <option value="weighted_avg">{str.cogsMethods.weighted_avg}</option>
              </select>
            </label>

            {canEdit && (
              <button
                type="button"
                onClick={() => setSettingsOpen((v) => !v)}
                aria-expanded={settingsOpen}
                className="inline-flex items-center gap-1.5 rounded-xl border border-[var(--color-outline-variant)] px-3 py-2 text-xs font-semibold text-[var(--color-on-surface)] hover:bg-[var(--color-surface-container)] active:scale-[0.96] transition-transform"
              >
                <GearSix size={15} aria-hidden="true" />
                <span>{lang === "en" ? "Accounting Params" : "Параметры учёта"}</span>
              </button>
            )}
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {canEdit && (
              <>
                <button
                  type="button"
                  data-tour="sync-bridge"
                  disabled={busy}
                  onClick={handleSyncBridge}
                  title={
                    bridgeConnected
                      ? lang === "en"
                        ? "Pull batches from connected BormoSklad"
                        : "Загрузить партии из подключённого BormoSklad"
                      : lang === "en"
                        ? "Connect BormoBridge in Settings first"
                        : "Сначала подключите BormoBridge в Настройках"
                  }
                  className="inline-flex items-center gap-1.5 rounded-xl border border-[var(--color-outline-variant)] px-3 py-2 text-xs font-semibold text-[var(--color-on-surface)] hover:bg-[var(--color-surface-container)] disabled:opacity-50 active:scale-[0.96] transition-transform"
                >
                  <ArrowsClockwise size={15} aria-hidden="true" />
                  <span>{str.syncBridge}</span>
                  <Badge variant={bridgeConnected ? "success" : "default"}>
                    {bridgeConnected ? "ON" : "OFF"}
                  </Badge>
                </button>

                <label className="inline-flex items-center gap-1.5 rounded-xl border border-[var(--color-outline-variant)] px-3 py-2 text-xs font-semibold text-[var(--color-on-surface)] hover:bg-[var(--color-surface-container)] cursor-pointer active:scale-[0.96] transition-transform">
                  <UploadSimple size={15} aria-hidden="true" />
                  <span>{str.importBatches}</span>
                  <input
                    type="file"
                    accept=".csv,.tsv,.xlsx"
                    disabled={busy}
                    onChange={handleImportFile}
                    className="sr-only"
                  />
                </label>
              </>
            )}

            <button
              type="button"
              data-tour="excel-supplies"
              disabled={exporting}
              onClick={handleExportXlsx}
              className="inline-flex items-center gap-1.5 rounded-xl border border-[var(--color-outline-variant)] px-3 py-2 text-xs font-semibold text-[var(--color-on-surface)] hover:bg-[var(--color-surface-container)] disabled:opacity-50 active:scale-[0.96] transition-transform"
            >
              <FileXls size={15} aria-hidden="true" />
              <span>{exporting ? "..." : str.exportXlsx}</span>
            </button>
          </div>
        </div>

        {/* Stage & Offer filters */}
        <div className="flex flex-wrap items-center gap-2 pt-1">
          {[
            ["", lang === "en" ? "All stages" : "Все этапы"],
            ["in_transit", str.stages.in_transit],
            ["own_warehouse", str.stages.own_warehouse],
            ["mp_warehouse", str.stages.mp_warehouse],
            ["written_off", str.stages.written_off],
          ].map(([id, label]) => (
            <button
              key={id || "all"}
              type="button"
              onClick={() => setStageFilter(id)}
              aria-pressed={stageFilter === id}
              className={`px-3 py-1 rounded-full text-xs font-semibold border transition-colors active:scale-[0.96] ${
                stageFilter === id
                  ? "bg-[var(--color-primary)] border-[var(--color-primary)] text-white"
                  : "border-[var(--color-outline-variant)] text-[var(--color-on-surface-variant)] hover:bg-[var(--color-surface-container)]"
              }`}
            >
              {label}
            </button>
          ))}

          <input
            type="search"
            value={offerFilter}
            onChange={(e) => setOfferFilter(e.target.value)}
            aria-label={lang === "en" ? "Filter by seller SKU" : "Поиск по артикулу"}
            placeholder={lang === "en" ? "Filter SKU…" : "Поиск артикула…"}
            className="ml-auto rounded-lg border border-[var(--color-outline-variant)] bg-[var(--color-surface)] px-2.5 py-1 text-xs text-[var(--color-on-surface)] w-48"
          />
        </div>

        {!canEdit && (
          <div className="flex items-center gap-2 rounded-xl border border-[var(--color-outline-variant)] bg-[var(--color-surface-container-low)] px-3 py-2 text-xs text-[var(--color-on-surface-variant)]">
            <ShieldCheck size={16} aria-hidden="true" />
            <span>
              {lang === "en"
                ? "Read-only mode: batch mutations, BormoSklad sync, and COGS method changes require Owner or Admin role."
                : "Режим просмотра: изменение метода списания, создание партий, импорт и синхронизация с BormoSklad доступны ролям Owner и Admin."}
            </span>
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

        {/* Accounting Params Editor */}
        {canEdit && settingsOpen && (
          <form
            onSubmit={handleSaveSettings}
            className="rounded-xl border border-[var(--color-outline-variant)] bg-[var(--color-surface-container-low)] p-3.5 space-y-3"
          >
            <h4 className="text-xs font-bold text-[var(--color-on-surface)]">
              {lang === "en" ? "Organization Accounting Parameters" : "Учётные параметры организации"}
            </h4>
            <div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5">
              <label className="space-y-1 text-xs">
                <span className="font-semibold text-[var(--color-on-surface-variant)]">EBITDA Multiplier</span>
                <input
                  type="number"
                  min="0"
                  max="100"
                  step="0.1"
                  value={settingsForm.ebitda_multiplier}
                  onChange={(e) => setSettingsForm((f) => ({ ...f, ebitda_multiplier: e.target.value }))}
                  className={inputCls}
                />
              </label>
              <label className="space-y-1 text-xs">
                <span className="font-semibold text-[var(--color-on-surface-variant)]">
                  {lang === "en" ? "Headcount" : "Штат, чел."}
                </span>
                <input
                  type="number"
                  min="0"
                  step="1"
                  value={settingsForm.headcount}
                  onChange={(e) => setSettingsForm((f) => ({ ...f, headcount: e.target.value }))}
                  className={inputCls}
                />
              </label>
              <label className="space-y-1 text-xs">
                <span className="font-semibold text-[var(--color-on-surface-variant)]">
                  {lang === "en" ? "Monthly Payroll, ₽" : "ФОТ в месяц, ₽"}
                </span>
                <input
                  type="number"
                  min="0"
                  step="0.01"
                  value={settingsForm.payroll_monthly_rub}
                  onChange={(e) => setSettingsForm((f) => ({ ...f, payroll_monthly_rub: e.target.value }))}
                  className={inputCls}
                />
              </label>
              <label className="space-y-1 text-xs">
                <span className="font-semibold text-[var(--color-on-surface-variant)]">
                  {lang === "en" ? "Tax Reserve, %" : "Резерв налога, %"}
                </span>
                <input
                  type="number"
                  min="0"
                  max="100"
                  step="0.1"
                  value={settingsForm.tax_reserve_rate_pct}
                  onChange={(e) => setSettingsForm((f) => ({ ...f, tax_reserve_rate_pct: e.target.value }))}
                  className={inputCls}
                />
              </label>
            </div>
            <div className="flex justify-end">
              <button
                type="submit"
                disabled={busy}
                className="rounded-lg bg-[var(--color-primary)] px-3.5 py-1.5 text-xs font-semibold text-white hover:opacity-90 disabled:opacity-50 active:scale-[0.96] transition-transform"
              >
                {lang === "en" ? "Save parameters" : "Сохранить параметры"}
              </button>
            </div>
          </form>
        )}

        {/* Create / Edit Batch Form */}
        {canEdit && (
          <form
            onSubmit={handleSaveBatch}
            className="rounded-xl border border-[var(--color-outline-variant)] bg-[var(--color-surface-container-low)] p-3.5 space-y-3"
          >
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h4 className="text-xs font-bold text-[var(--color-on-surface)]">
                {editingBatchId
                  ? lang === "en"
                    ? "Edit / Partial Write-off Batch"
                    : "Редактирование / частичное списание партии"
                  : str.addBatch}
              </h4>
              <div className="flex items-center gap-3">
                <span className="text-xs text-[var(--color-on-surface-variant)] tabular-nums">
                  Landed Cost / шт: <strong className="font-mono text-[var(--color-on-surface)]">{moneyFmt(previewUnitCost)}</strong>
                </span>
                {editingBatchId && (
                  <button
                    type="button"
                    onClick={resetBatchForm}
                    className="text-xs font-semibold text-[var(--color-primary)] hover:underline"
                  >
                    {lang === "en" ? "Cancel" : "Отмена"}
                  </button>
                )}
              </div>
            </div>

            <div className="grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-6 gap-2.5">
              <label className="space-y-1 text-xs">
                <span className="font-semibold text-[var(--color-on-surface-variant)]">
                  {lang === "en" ? "Seller SKU" : "Артикул продавца"}
                </span>
                <input
                  type="text"
                  required
                  placeholder="ART-101"
                  value={batchForm.offer_id}
                  onChange={(e) => setBatchForm((f) => ({ ...f, offer_id: e.target.value }))}
                  className={inputCls}
                />
              </label>

              <label className="space-y-1 text-xs">
                <span className="font-semibold text-[var(--color-on-surface-variant)]">
                  {lang === "en" ? "Batch Date" : "Дата партии"}
                </span>
                <input
                  type="date"
                  required
                  value={batchForm.batch_date}
                  onChange={(e) => setBatchForm((f) => ({ ...f, batch_date: e.target.value }))}
                  className={inputCls}
                />
              </label>

              <label className="space-y-1 text-xs">
                <span className="font-semibold text-[var(--color-on-surface-variant)]">
                  {lang === "en" ? "Stage" : "Этап"}
                </span>
                <select
                  value={batchForm.stage}
                  onChange={(e) => setBatchForm((f) => ({ ...f, stage: e.target.value }))}
                  className={inputCls}
                >
                  {Object.entries(str.stages).map(([k, label]) => (
                    <option key={k} value={k}>
                      {label}
                    </option>
                  ))}
                </select>
              </label>

              <label className="space-y-1 text-xs">
                <span className="font-semibold text-[var(--color-on-surface-variant)]">
                  {lang === "en" ? "Marketplace Pool" : "Пул / Площадка"}
                </span>
                <select
                  value={batchForm.marketplace}
                  onChange={(e) => {
                    const nextMp = e.target.value;
                    const firstAid = nextMp ? accounts.find((a) => a.marketplace === nextMp)?.account_id || "" : "";
                    setBatchForm((f) => ({ ...f, marketplace: nextMp, account_id: firstAid }));
                  }}
                  className={inputCls}
                >
                  <option value="">{lang === "en" ? "Shared warehouse" : "Общий склад"}</option>
                  <option value="wb">Wildberries</option>
                  <option value="ozon">Ozon</option>
                  <option value="ym">Яндекс Маркет</option>
                </select>
              </label>

              {batchForm.marketplace && (
                <label className="space-y-1 text-xs">
                  <span className="font-semibold text-[var(--color-on-surface-variant)]">
                    {lang === "en" ? "Account" : "Кабинет"}
                  </span>
                  {availableAccounts.length > 0 ? (
                    <select
                      value={batchForm.account_id}
                      onChange={(e) => setBatchForm((f) => ({ ...f, account_id: e.target.value }))}
                      className={inputCls}
                    >
                      <option value="">{lang === "en" ? "All accounts" : "Все кабинеты"}</option>
                      {availableAccounts.map((a) => (
                        <option key={a.account_id} value={a.account_id}>
                          {a.title || a.account_id}
                        </option>
                      ))}
                    </select>
                  ) : (
                    <input
                      type="text"
                      value={batchForm.account_id}
                      onChange={(e) => setBatchForm((f) => ({ ...f, account_id: e.target.value }))}
                      className={inputCls}
                    />
                  )}
                </label>
              )}

              <label className="space-y-1 text-xs">
                <span className="font-semibold text-[var(--color-on-surface-variant)]">
                  {lang === "en" ? "Initial Qty" : "Кол-во приход, шт"}
                </span>
                <input
                  type="number"
                  min="1"
                  step="1"
                  required
                  value={batchForm.qty_initial}
                  onChange={(e) => setBatchForm((f) => ({ ...f, qty_initial: e.target.value }))}
                  className={inputCls}
                />
              </label>

              <label className="space-y-1 text-xs">
                <span className="font-semibold text-[var(--color-on-surface-variant)]">
                  {lang === "en" ? "Remaining Qty" : "Остаток, шт"}
                </span>
                <input
                  type="number"
                  min="0"
                  step="1"
                  placeholder={batchForm.qty_initial || "auto"}
                  value={batchForm.qty_remaining}
                  onChange={(e) => setBatchForm((f) => ({ ...f, qty_remaining: e.target.value }))}
                  className={inputCls}
                />
              </label>

              <label className="space-y-1 text-xs">
                <span className="font-semibold text-[var(--color-on-surface-variant)]">
                  {lang === "en" ? "Purchase, ₽" : "Закуп, ₽"}
                </span>
                <input
                  type="number"
                  min="0"
                  step="0.01"
                  value={batchForm.purchase_rub}
                  onChange={(e) => setBatchForm((f) => ({ ...f, purchase_rub: e.target.value }))}
                  className={inputCls}
                />
              </label>

              <label className="space-y-1 text-xs">
                <span className="font-semibold text-[var(--color-on-surface-variant)]">
                  {lang === "en" ? "Inbound Logistics, ₽" : "Доставка / карго, ₽"}
                </span>
                <input
                  type="number"
                  min="0"
                  step="0.01"
                  value={batchForm.inbound_logistics_rub}
                  onChange={(e) => setBatchForm((f) => ({ ...f, inbound_logistics_rub: e.target.value }))}
                  className={inputCls}
                />
              </label>

              <label className="space-y-1 text-xs">
                <span className="font-semibold text-[var(--color-on-surface-variant)]">
                  {lang === "en" ? "Fulfillment, ₽" : "Фулфилмент, ₽"}
                </span>
                <input
                  type="number"
                  min="0"
                  step="0.01"
                  value={batchForm.fulfillment_rub}
                  onChange={(e) => setBatchForm((f) => ({ ...f, fulfillment_rub: e.target.value }))}
                  className={inputCls}
                />
              </label>

              <label className="space-y-1 text-xs">
                <span className="font-semibold text-[var(--color-on-surface-variant)]">
                  {lang === "en" ? "Packaging, ₽" : "Упаковка / маркировка, ₽"}
                </span>
                <input
                  type="number"
                  min="0"
                  step="0.01"
                  value={batchForm.packaging_rub}
                  onChange={(e) => setBatchForm((f) => ({ ...f, packaging_rub: e.target.value }))}
                  className={inputCls}
                />
              </label>

              <label className="space-y-1 text-xs">
                <span className="font-semibold text-[var(--color-on-surface-variant)]">
                  {lang === "en" ? "Other Cost, ₽" : "Прочее (таможня и т.д.), ₽"}
                </span>
                <input
                  type="number"
                  min="0"
                  step="0.01"
                  value={batchForm.other_cost_rub}
                  onChange={(e) => setBatchForm((f) => ({ ...f, other_cost_rub: e.target.value }))}
                  className={inputCls}
                />
              </label>

              <label className="space-y-1 text-xs sm:col-span-2">
                <span className="font-semibold text-[var(--color-on-surface-variant)]">
                  {lang === "en" ? "Comment" : "Комментарий"}
                </span>
                <input
                  type="text"
                  value={batchForm.comment}
                  onChange={(e) => setBatchForm((f) => ({ ...f, comment: e.target.value }))}
                  className={inputCls}
                />
              </label>
            </div>

            <div className="flex justify-end">
              <button
                type="submit"
                disabled={busy}
                className="inline-flex items-center gap-1.5 rounded-xl bg-[var(--color-primary)] px-4 py-2 text-xs font-semibold text-white hover:opacity-90 disabled:opacity-50 active:scale-[0.96] transition-transform"
              >
                <Plus size={14} aria-hidden="true" />
                <span>{editingBatchId ? (lang === "en" ? "Save batch" : "Сохранить партию") : str.addBatch}</span>
              </button>
            </div>
          </form>
        )}
      </section>

      {loading ? (
        <Spinner />
      ) : !items.length ? (
        <EmptyState message={lang === "en" ? "No supply batches found" : "Партии поставок не найдены"} />
      ) : (
        <DataTable
          rows={items}
          rowKey={(r) => r.batch_id}
          minWidth={1120}
          stateKey="supplies-batches"
          columns={[
            {
              key: "batch_date",
              label: lang === "en" ? "Date" : "Дата",
              type: "date",
              render: (r) => <span className="font-mono text-xs">{ruDate(r.batch_date)}</span>,
            },
            { key: "offer_id", label: lang === "en" ? "Seller SKU" : "Артикул", type: "text" },
            {
              key: "marketplace",
              label: lang === "en" ? "Pool" : "Площадка",
              type: "text",
              value: (r) => formatMarketplaceLabel(r.marketplace, lang),
            },
            {
              key: "stage",
              label: lang === "en" ? "Stage" : "Этап",
              type: "text",
              value: (r) => str.stages[r.stage] || r.stage,
              render: (r) => (
                <Badge variant={STAGE_BADGE_VARIANT[r.stage] || "default"}>
                  {str.stages[r.stage] || r.stage}
                </Badge>
              ),
            },
            { key: "qty_initial", label: lang === "en" ? "Initial" : "Приход, шт", type: "number" },
            { key: "qty_remaining", label: lang === "en" ? "Remaining" : "Остаток, шт", type: "number" },
            { key: "purchase_rub", label: lang === "en" ? "Purchase" : "Закуп", type: "money" },
            {
              key: "landed_extras",
              label: lang === "en" ? "Logistics+FF+Pack" : "Доставка+ФФ+Упак",
              type: "money",
              value: (r) =>
                Number(r.inbound_logistics_rub || 0) +
                Number(r.fulfillment_rub || 0) +
                Number(r.packaging_rub || 0) +
                Number(r.other_cost_rub || 0),
            },
            { key: "unit_landed_cost_rub", label: "Landed Cost / шт", type: "money" },
            { key: "remaining_value_rub", label: lang === "en" ? "Remaining Value" : "Остаток, ₽", type: "money" },
            { key: "source", label: lang === "en" ? "Source" : "Источник", type: "text" },
            ...(canEdit
              ? [
                  {
                    key: "actions",
                    label: "",
                    exportable: false,
                    render: (r) => (
                      <div className="inline-flex items-center gap-1">
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() => handleEditBatch(r)}
                          aria-label={`${lang === "en" ? "Edit batch" : "Редактировать партию"} ${r.offer_id}`}
                          className="p-2 rounded-lg text-[var(--color-on-surface-variant)] hover:bg-[var(--color-surface-container)] active:scale-[0.96] transition-transform"
                        >
                          <PencilSimple size={14} aria-hidden="true" />
                        </button>
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() => handleDeleteBatch(r.batch_id)}
                          aria-label={`${lang === "en" ? "Delete batch" : "Удалить партию"} ${r.offer_id}`}
                          className="p-2 rounded-lg text-[var(--color-error)] hover:bg-[var(--color-error-container)]/50 active:scale-[0.96] transition-transform"
                        >
                          <Trash size={14} aria-hidden="true" />
                        </button>
                      </div>
                    ),
                  },
                ]
              : []),
          ]}
        />
      )}
    </div>
  );
}
