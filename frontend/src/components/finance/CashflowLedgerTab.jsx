import { useMemo, useState } from "react";
import {
  CheckCircle,
  PencilSimple,
  Plus,
  Trash,
  UploadSimple,
  Wallet,
  WarningCircle,
} from "@phosphor-icons/react";
import { request } from "../../utils/api.js";
import { useI18n } from "../../utils/i18n.jsx";
import { isoDay, moneyFmt, ruDate } from "../../utils/formats.js";
import MetricCard from "../MetricCard.jsx";
import DataTable from "../DataTable.jsx";
import { Badge, EmptyState, Spinner } from "../StatusChip.jsx";
import { formatMarketplaceLabel, readFileAsBase64, useFinanceStrings } from "./financeUtils.js";

const inputCls =
  "w-full rounded-lg border border-[var(--color-outline-variant)] bg-[var(--color-surface)] px-2.5 py-1.5 text-xs text-[var(--color-on-surface)] focus:outline-none focus:border-[var(--color-primary)]";

const SOURCE_LABELS = {
  manual: { ru: "Вручную", en: "Manual", variant: "default" },
  mp_auto_payout: { ru: "Выплата МП", en: "MP Payout", variant: "info" },
  bank_import: { ru: "Импорт выписки", en: "Bank Import", variant: "success" },
  loan_schedule: { ru: "График займа", en: "Loan Schedule", variant: "warning" },
};

const GROUP_LABELS = {
  operating: { ru: "Операционная", en: "Operating" },
  investing: { ru: "Инвестиционная", en: "Investing" },
  financing: { ru: "Финансовая", en: "Financing" },
};

const ACCOUNT_KIND_LABELS = {
  bank: { ru: "Расчётный счёт", en: "Bank account" },
  cash: { ru: "Касса / наличные", en: "Cash" },
  acquiring: { ru: "Эквайринг", en: "Acquiring" },
  other: { ru: "Прочее", en: "Other" },
};

export default function CashflowLedgerTab({
  ledger,
  loading,
  error,
  cashAccounts = [],
  mpAccounts = [],
  selectedCashAccountId,
  categoryGroupFilter,
  onCategoryGroupFilterChange,
  sourceFilter,
  onSourceFilterChange,
  dateTo,
  marketplace,
  accountId,
  onChanged,
}) {
  const { lang } = useI18n();
  const str = useFinanceStrings().cashflow;

  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [actionError, setActionError] = useState("");

  // Cash account drawer/panel
  const [accountsOpen, setAccountsOpen] = useState(false);
  const [acctForm, setAcctForm] = useState({
    name: "",
    kind: "bank",
    opening_balance_rub: "0",
    opening_date: isoDay(-30),
  });

  // Operation create/edit form
  const defaultCashAccount = selectedCashAccountId || cashAccounts[0]?.cash_account_id || "main";
  const defaultMp = marketplace && marketplace !== "all" ? marketplace : "";
  const [editingOpId, setEditingOpId] = useState(null);
  const [opForm, setOpForm] = useState({
    cash_account_id: defaultCashAccount,
    op_date: dateTo || isoDay(0),
    direction: "outflow",
    amount_abs: "",
    category_group: "operating",
    category: "supplier",
    counterparty: "",
    marketplace: defaultMp,
    account_id: defaultMp ? accountId || "" : "",
    comment: "",
  });

  // Statement import
  const [importText, setImportText] = useState("");
  const [importOpen, setImportOpen] = useState(false);
  const [importGroup, setImportGroup] = useState("operating");
  const [importCategory, setImportCategory] = useState("other");
  const [importFormat, setImportFormat] = useState("auto");

  const items = ledger?.items || [];

  const availableMpAccounts = useMemo(
    () => (opForm.marketplace ? mpAccounts.filter((a) => a.marketplace === opForm.marketplace) : []),
    [mpAccounts, opForm.marketplace],
  );

  const resetOpForm = () => {
    setEditingOpId(null);
    setOpForm({
      cash_account_id: selectedCashAccountId || cashAccounts[0]?.cash_account_id || "main",
      op_date: dateTo || isoDay(0),
      direction: "outflow",
      amount_abs: "",
      category_group: "operating",
      category: "supplier",
      counterparty: "",
      marketplace: marketplace && marketplace !== "all" ? marketplace : "",
      account_id: marketplace && marketplace !== "all" ? accountId || "" : "",
      comment: "",
    });
  };

  const handleSaveOperation = async (e) => {
    e.preventDefault();
    setBusy(true);
    setNotice("");
    setActionError("");
    try {
      const absAmount = Math.abs(Number(opForm.amount_abs || 0));
      if (!Number.isFinite(absAmount) || absAmount <= 0) {
        throw new Error(lang === "en" ? "Enter a positive amount" : "Укажите положительную сумму операции");
      }
      const signedAmount = opForm.direction === "outflow" ? -absAmount : absAmount;
      const mpVal = opForm.marketplace || "";
      const payload = {
        cash_account_id: opForm.cash_account_id || "main",
        op_date: opForm.op_date,
        amount_rub: signedAmount,
        category_group: opForm.category_group,
        category: opForm.category.trim() || "other",
        counterparty: opForm.counterparty.trim(),
        marketplace: mpVal,
        account_id: mpVal ? opForm.account_id.trim() : "",
        comment: opForm.comment.trim(),
      };
      if (editingOpId) {
        await request(`/api/v1/cashflow/operations/${editingOpId}`, { method: "PATCH", body: payload });
        setNotice(lang === "en" ? "Operation updated" : "Операция обновлена");
      } else {
        await request("/api/v1/cashflow/operations", {
          method: "POST",
          body: { ...payload, source: "manual" },
        });
        setNotice(lang === "en" ? "Operation added to DDS ledger" : "Операция добавлена в журнал ДДС");
      }
      resetOpForm();
      onChanged?.();
    } catch (err) {
      setActionError(err.message || "Ошибка сохранения операции");
    } finally {
      setBusy(false);
    }
  };

  const handleStartEdit = (row) => {
    setEditingOpId(row.op_id);
    const amt = Number(row.amount_rub || 0);
    setOpForm({
      cash_account_id: row.cash_account_id || "main",
      op_date: String(row.op_date || isoDay(0)).slice(0, 10),
      direction: amt < 0 ? "outflow" : "inflow",
      amount_abs: String(Math.abs(amt)),
      category_group: row.category_group || "operating",
      category: row.category || "other",
      counterparty: row.counterparty || "",
      marketplace: row.marketplace || "",
      account_id: row.marketplace ? row.account_id || "" : "",
      comment: row.comment || "",
    });
  };

  const handleDeleteOp = async (opId) => {
    setBusy(true);
    setNotice("");
    setActionError("");
    try {
      await request(`/api/v1/cashflow/operations/${opId}`, { method: "DELETE" });
      setNotice(lang === "en" ? "Operation deleted" : "Операция удалена");
      if (editingOpId === opId) resetOpForm();
      onChanged?.();
    } catch (err) {
      setActionError(err.message || "Ошибка удаления операции");
    } finally {
      setBusy(false);
    }
  };

  const handleImportFile = async (e) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file) return;
    setBusy(true);
    setNotice("");
    setActionError("");
    try {
      const isXlsx = /\.xlsx$/i.test(file.name);
      const body = {
        filename: file.name,
        cash_account_id: selectedCashAccountId || cashAccounts[0]?.cash_account_id || "main",
        format: importFormat,
        default_category_group: importGroup,
        default_category: importCategory.trim() || "other",
      };
      if (isXlsx) {
        body.file_base64 = await readFileAsBase64(file);
      } else {
        body.content = await file.text();
      }
      const res = await request("/api/v1/cashflow/operations/import", { method: "POST", body });
      setNotice(
        lang === "en"
          ? `Imported (${res.detected_format}): ${res.imported}, duplicates skipped: ${res.skipped_duplicates}`
          : `Импортировано (${res.detected_format}): ${res.imported}, пропущено дублей: ${res.skipped_duplicates}${res.errors?.length ? `, предупреждений: ${res.errors.length}` : ""}`,
      );
      onChanged?.();
    } catch (err) {
      setActionError(err.message || "Ошибка импорта выписки");
    } finally {
      setBusy(false);
    }
  };

  const handleImportPasted = async (e) => {
    e.preventDefault();
    if (!importText.trim()) return;
    setBusy(true);
    setNotice("");
    setActionError("");
    try {
      const res = await request("/api/v1/cashflow/operations/import", {
        method: "POST",
        body: {
          content: importText,
          filename: "statement.txt",
          cash_account_id: selectedCashAccountId || cashAccounts[0]?.cash_account_id || "main",
          format: importFormat,
          default_category_group: importGroup,
          default_category: importCategory.trim() || "other",
        },
      });
      setNotice(
        lang === "en"
          ? `Imported (${res.detected_format}): ${res.imported}, duplicates skipped: ${res.skipped_duplicates}`
          : `Импортировано (${res.detected_format}): ${res.imported}, пропущено дублей: ${res.skipped_duplicates}`,
      );
      setImportText("");
      onChanged?.();
    } catch (err) {
      setActionError(err.message || "Ошибка импорта текста выписки");
    } finally {
      setBusy(false);
    }
  };

  const handleCreateAccount = async (e) => {
    e.preventDefault();
    setBusy(true);
    setNotice("");
    setActionError("");
    try {
      await request("/api/v1/cashflow/accounts", {
        method: "POST",
        body: {
          name: acctForm.name.trim(),
          kind: acctForm.kind,
          currency: "RUB",
          opening_balance_rub: Number(acctForm.opening_balance_rub || 0),
          opening_date: acctForm.opening_date,
          is_active: true,
        },
      });
      setAcctForm({ name: "", kind: "bank", opening_balance_rub: "0", opening_date: isoDay(-30) });
      setNotice(lang === "en" ? "Cash account created" : "Денежный счёт создан");
      onChanged?.();
    } catch (err) {
      setActionError(err.message || "Ошибка создания счёта");
    } finally {
      setBusy(false);
    }
  };

  const handleDeleteAccount = async (cashAccountId) => {
    setBusy(true);
    setActionError("");
    try {
      await request(`/api/v1/cashflow/accounts/${cashAccountId}`, { method: "DELETE" });
      setNotice(lang === "en" ? "Cash account deleted" : "Денежный счёт удалён");
      onChanged?.();
    } catch (err) {
      setActionError(err.message || "Ошибка удаления счёта");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-4">
      {ledger && (
        <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-5 gap-3 tabular-nums">
          <MetricCard label={str.openingCash} value={moneyFmt(ledger.opening_cash_rub)} />
          <MetricCard label={str.inflows} value={moneyFmt(ledger.total_inflows_rub)} accent="success" />
          <MetricCard label={str.outflows} value={moneyFmt(ledger.total_outflows_rub)} accent="error" />
          <MetricCard
            label={str.netCashflow}
            value={moneyFmt(ledger.net_cashflow_rub)}
            accent={Number(ledger.net_cashflow_rub) >= 0 ? "success" : "error"}
          />
          <MetricCard
            label={str.closingCash}
            value={moneyFmt(ledger.closing_cash_rub)}
            subvalue={ledger.reconciliation_ok ? str.reconciliationOk : str.reconciliationWarn}
            accent="blue"
          />
        </div>
      )}

      {/* Toolbar: filters + accounts + statement import toggle */}
      <section className="md3-card-elevated p-4 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-2">
            <select
              aria-label={lang === "en" ? "Activity group" : "Вид деятельности"}
              value={categoryGroupFilter}
              onChange={(e) => onCategoryGroupFilterChange(e.target.value)}
              className="rounded-lg border border-[var(--color-outline-variant)] bg-[var(--color-surface)] px-2.5 py-1.5 text-xs font-medium text-[var(--color-on-surface)]"
            >
              <option value="">{lang === "en" ? "All activities" : "Все виды деятельности"}</option>
              <option value="operating">{str.operating}</option>
              <option value="investing">{str.investing}</option>
              <option value="financing">{str.financing}</option>
            </select>

            <select
              aria-label={lang === "en" ? "Source" : "Источник операции"}
              value={sourceFilter}
              onChange={(e) => onSourceFilterChange(e.target.value)}
              className="rounded-lg border border-[var(--color-outline-variant)] bg-[var(--color-surface)] px-2.5 py-1.5 text-xs font-medium text-[var(--color-on-surface)]"
            >
              <option value="">{lang === "en" ? "All sources" : "Все источники"}</option>
              {Object.entries(SOURCE_LABELS).map(([k, v]) => (
                <option key={k} value={k}>
                  {v[lang === "en" ? "en" : "ru"]}
                </option>
              ))}
            </select>

            {ledger && (
              <Badge variant={ledger.reconciliation_ok ? "success" : "warning"}>
                {ledger.reconciliation_ok ? (
                  <span className="inline-flex items-center gap-1">
                    <CheckCircle size={13} weight="fill" aria-hidden="true" />
                    {str.reconciliationOk}
                  </span>
                ) : (
                  <span className="inline-flex items-center gap-1">
                    <WarningCircle size={13} weight="fill" aria-hidden="true" />
                    {str.reconciliationWarn}
                  </span>
                )}
              </Badge>
            )}
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={() => setAccountsOpen((v) => !v)}
              aria-expanded={accountsOpen}
              className="inline-flex items-center gap-1.5 rounded-xl border border-[var(--color-outline-variant)] px-3 py-2 text-xs font-semibold text-[var(--color-on-surface)] hover:bg-[var(--color-surface-container)] active:scale-[0.96] transition-transform"
            >
              <Wallet size={15} aria-hidden="true" />
              <span>{str.accountsManage} ({cashAccounts.length})</span>
            </button>

            <button
              type="button"
              onClick={() => setImportOpen((v) => !v)}
              aria-expanded={importOpen}
              className="inline-flex items-center gap-1.5 rounded-xl border border-[var(--color-outline-variant)] px-3 py-2 text-xs font-semibold text-[var(--color-on-surface)] hover:bg-[var(--color-surface-container)] active:scale-[0.96] transition-transform"
            >
              <UploadSimple size={15} aria-hidden="true" />
              <span>{lang === "en" ? "Import Statement" : "Импорт выписки"}</span>
            </button>
          </div>
        </div>

        {notice && (
          <div role="status" className="rounded-xl border border-[var(--color-success)]/30 bg-[var(--color-success-container)]/50 px-3 py-2 text-xs text-[var(--color-success)]">
            {notice}
          </div>
        )}
        {(actionError || error) && (
          <div role="alert" className="rounded-xl border border-[var(--color-error)]/30 bg-[var(--color-error-container)] px-3 py-2 text-xs text-[var(--color-error)]">
            {actionError || error}
          </div>
        )}

        {/* Cash Accounts Panel */}
        {accountsOpen && (
          <div className="rounded-xl border border-[var(--color-outline-variant)] bg-[var(--color-surface-container-low)] p-3.5 space-y-3">
            <h4 className="text-xs font-bold text-[var(--color-on-surface)]">{str.accountsManage}</h4>
            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-2.5 tabular-nums">
              {cashAccounts.map((acc) => (
                <div
                  key={acc.cash_account_id}
                  className="rounded-lg border border-[var(--color-outline-variant)] bg-[var(--color-surface)] p-2.5 flex items-center justify-between gap-2"
                >
                  <div className="min-w-0">
                    <p className="text-xs font-semibold truncate">{acc.name}</p>
                    <p className="text-[11px] text-[var(--color-on-surface-variant)]">
                      {ACCOUNT_KIND_LABELS[acc.kind]?.[lang === "en" ? "en" : "ru"] || acc.kind} ·{" "}
                      <span className="font-mono font-semibold text-[var(--color-on-surface)]">
                        {moneyFmt(acc.current_balance_rub)}
                      </span>
                    </p>
                  </div>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => handleDeleteAccount(acc.cash_account_id)}
                    aria-label={`${lang === "en" ? "Delete account" : "Удалить счёт"} ${acc.name}`}
                    className="p-2 rounded-lg text-[var(--color-error)] hover:bg-[var(--color-error-container)]/50 active:scale-[0.96] transition-transform"
                  >
                    <Trash size={14} aria-hidden="true" />
                  </button>
                </div>
              ))}
            </div>

            <form onSubmit={handleCreateAccount} className="grid grid-cols-2 sm:grid-cols-5 gap-2 items-end">
              <label className="space-y-1 text-xs sm:col-span-2">
                <span className="font-semibold text-[var(--color-on-surface-variant)]">
                  {lang === "en" ? "Account name" : "Название счёта"}
                </span>
                <input
                  type="text"
                  required
                  placeholder={lang === "en" ? "Tinkoff Business" : "Т-Банк расчётный"}
                  value={acctForm.name}
                  onChange={(e) => setAcctForm((f) => ({ ...f, name: e.target.value }))}
                  className={inputCls}
                />
              </label>
              <label className="space-y-1 text-xs">
                <span className="font-semibold text-[var(--color-on-surface-variant)]">
                  {lang === "en" ? "Type" : "Тип"}
                </span>
                <select
                  value={acctForm.kind}
                  onChange={(e) => setAcctForm((f) => ({ ...f, kind: e.target.value }))}
                  className={inputCls}
                >
                  {Object.entries(ACCOUNT_KIND_LABELS).map(([k, v]) => (
                    <option key={k} value={k}>
                      {v[lang === "en" ? "en" : "ru"]}
                    </option>
                  ))}
                </select>
              </label>
              <label className="space-y-1 text-xs">
                <span className="font-semibold text-[var(--color-on-surface-variant)]">
                  {lang === "en" ? "Opening balance" : "Нач. остаток, ₽"}
                </span>
                <input
                  type="number"
                  step="0.01"
                  value={acctForm.opening_balance_rub}
                  onChange={(e) => setAcctForm((f) => ({ ...f, opening_balance_rub: e.target.value }))}
                  className={inputCls}
                />
              </label>
              <button
                type="submit"
                disabled={busy}
                className="inline-flex items-center justify-center gap-1 rounded-lg bg-[var(--color-primary)] px-3 py-1.5 text-xs font-semibold text-white hover:opacity-90 disabled:opacity-50 active:scale-[0.96] transition-transform min-h-[32px]"
              >
                <Plus size={14} aria-hidden="true" />
                <span>{lang === "en" ? "Add" : "Создать счёт"}</span>
              </button>
            </form>
          </div>
        )}

        {/* Statement Import Panel */}
        {importOpen && (
          <div className="rounded-xl border border-[var(--color-outline-variant)] bg-[var(--color-surface-container-low)] p-3.5 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <h4 className="text-xs font-bold text-[var(--color-on-surface)]">{str.importTitle}</h4>
                <p className="text-[11px] text-[var(--color-on-surface-variant)]">{str.importHint}</p>
              </div>
              <label className="inline-flex items-center gap-1.5 rounded-xl bg-[var(--color-primary)] px-3 py-2 text-xs font-semibold text-white hover:opacity-90 cursor-pointer active:scale-[0.96] transition-transform">
                <UploadSimple size={14} aria-hidden="true" />
                <span>{lang === "en" ? "Upload file (.csv / .xlsx / .txt)" : "Загрузить файл (.csv / .xlsx / .txt)"}</span>
                <input
                  type="file"
                  accept=".csv,.tsv,.txt,.xlsx"
                  disabled={busy}
                  onChange={handleImportFile}
                  className="sr-only"
                />
              </label>
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
              <label className="space-y-1 text-xs">
                <span className="font-semibold text-[var(--color-on-surface-variant)]">
                  {lang === "en" ? "Format" : "Формат"}
                </span>
                <select value={importFormat} onChange={(e) => setImportFormat(e.target.value)} className={inputCls}>
                  <option value="auto">{lang === "en" ? "Auto-detect" : "Автоопределение"}</option>
                  <option value="csv">CSV / TSV</option>
                  <option value="xlsx">XLSX</option>
                  <option value="1c">1CClientBankExchange (.txt)</option>
                </select>
              </label>
              <label className="space-y-1 text-xs">
                <span className="font-semibold text-[var(--color-on-surface-variant)]">
                  {lang === "en" ? "Default activity" : "Группа по умолчанию"}
                </span>
                <select value={importGroup} onChange={(e) => setImportGroup(e.target.value)} className={inputCls}>
                  <option value="operating">{str.operating}</option>
                  <option value="investing">{str.investing}</option>
                  <option value="financing">{str.financing}</option>
                </select>
              </label>
              <label className="space-y-1 text-xs">
                <span className="font-semibold text-[var(--color-on-surface-variant)]">
                  {lang === "en" ? "Default category" : "Статья по умолчанию"}
                </span>
                <input
                  type="text"
                  value={importCategory}
                  onChange={(e) => setImportCategory(e.target.value)}
                  className={inputCls}
                />
              </label>
            </div>

            <form onSubmit={handleImportPasted} className="space-y-2">
              <textarea
                rows={3}
                value={importText}
                onChange={(e) => setImportText(e.target.value)}
                aria-label={lang === "en" ? "Paste statement text" : "Вставьте текст выписки (CSV или 1С)"}
                placeholder={
                  lang === "en"
                    ? "Paste CSV or 1CClientBankExchange content here…"
                    : "Или вставьте строки CSV / 1CClientBankExchange сюда…"
                }
                className={inputCls}
              />
              <div className="flex justify-end">
                <button
                  type="submit"
                  disabled={busy || !importText.trim()}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-[var(--color-outline-variant)] bg-[var(--color-surface)] px-3 py-1.5 text-xs font-semibold hover:bg-[var(--color-surface-container)] disabled:opacity-50 active:scale-[0.96] transition-transform"
                >
                  {lang === "en" ? "Import pasted text" : "Импортировать текст"}
                </button>
              </div>
            </form>
          </div>
        )}

        {/* Create / Edit Operation Form */}
        <form
          onSubmit={handleSaveOperation}
          className="rounded-xl border border-[var(--color-outline-variant)] bg-[var(--color-surface-container-low)] p-3.5 space-y-3"
        >
          <div className="flex items-center justify-between gap-2">
            <h4 className="text-xs font-bold text-[var(--color-on-surface)]">
              {editingOpId
                ? lang === "en"
                  ? "Edit Cashflow Operation"
                  : "Редактирование операции"
                : lang === "en"
                  ? "Add Cashflow Operation"
                  : "Добавить операцию ДДС"}
            </h4>
            {editingOpId && (
              <button
                type="button"
                onClick={resetOpForm}
                className="text-xs font-semibold text-[var(--color-primary)] hover:underline"
              >
                {lang === "en" ? "Cancel edit" : "Отменить редактирование"}
              </button>
            )}
          </div>

          <div className="grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-6 gap-2.5">
            <label className="space-y-1 text-xs">
              <span className="font-semibold text-[var(--color-on-surface-variant)]">
                {lang === "en" ? "Date" : "Дата"}
              </span>
              <input
                type="date"
                required
                value={opForm.op_date}
                onChange={(e) => setOpForm((f) => ({ ...f, op_date: e.target.value }))}
                className={inputCls}
              />
            </label>

            <label className="space-y-1 text-xs">
              <span className="font-semibold text-[var(--color-on-surface-variant)]">
                {lang === "en" ? "Cash Account" : "Счёт"}
              </span>
              <select
                value={opForm.cash_account_id}
                onChange={(e) => setOpForm((f) => ({ ...f, cash_account_id: e.target.value }))}
                className={inputCls}
              >
                {cashAccounts.length > 0 ? (
                  cashAccounts.map((acc) => (
                    <option key={acc.cash_account_id} value={acc.cash_account_id}>
                      {acc.name}
                    </option>
                  ))
                ) : (
                  <option value="main">Основной счёт</option>
                )}
              </select>
            </label>

            <label className="space-y-1 text-xs">
              <span className="font-semibold text-[var(--color-on-surface-variant)]">
                {lang === "en" ? "Direction" : "Тип движения"}
              </span>
              <select
                value={opForm.direction}
                onChange={(e) => setOpForm((f) => ({ ...f, direction: e.target.value }))}
                className={inputCls}
              >
                <option value="inflow">{str.inflow}</option>
                <option value="outflow">{str.outflow}</option>
              </select>
            </label>

            <label className="space-y-1 text-xs">
              <span className="font-semibold text-[var(--color-on-surface-variant)]">
                {lang === "en" ? "Amount, ₽" : "Сумма, ₽"}
              </span>
              <input
                type="number"
                min="0.01"
                step="0.01"
                required
                value={opForm.amount_abs}
                onChange={(e) => setOpForm((f) => ({ ...f, amount_abs: e.target.value }))}
                className={inputCls}
              />
            </label>

            <label className="space-y-1 text-xs">
              <span className="font-semibold text-[var(--color-on-surface-variant)]">
                {lang === "en" ? "Activity" : "Деятельность"}
              </span>
              <select
                value={opForm.category_group}
                onChange={(e) => setOpForm((f) => ({ ...f, category_group: e.target.value }))}
                className={inputCls}
              >
                <option value="operating">{str.operating}</option>
                <option value="investing">{str.investing}</option>
                <option value="financing">{str.financing}</option>
              </select>
            </label>

            <label className="space-y-1 text-xs">
              <span className="font-semibold text-[var(--color-on-surface-variant)]">
                {lang === "en" ? "Category" : "Статья"}
              </span>
              <input
                type="text"
                required
                placeholder="supplier / tax / payroll / payout"
                value={opForm.category}
                onChange={(e) => setOpForm((f) => ({ ...f, category: e.target.value }))}
                className={inputCls}
              />
            </label>

            <label className="space-y-1 text-xs">
              <span className="font-semibold text-[var(--color-on-surface-variant)]">
                {lang === "en" ? "Counterparty" : "Контрагент"}
              </span>
              <input
                type="text"
                placeholder={lang === "en" ? "Supplier / Tax Office" : "Поставщик / ФНС"}
                value={opForm.counterparty}
                onChange={(e) => setOpForm((f) => ({ ...f, counterparty: e.target.value }))}
                className={inputCls}
              />
            </label>

            <label className="space-y-1 text-xs">
              <span className="font-semibold text-[var(--color-on-surface-variant)]">
                {lang === "en" ? "Marketplace" : "Площадка"}
              </span>
              <select
                value={opForm.marketplace}
                onChange={(e) => {
                  const nextMp = e.target.value;
                  const firstAid = nextMp ? mpAccounts.find((a) => a.marketplace === nextMp)?.account_id || "" : "";
                  setOpForm((f) => ({ ...f, marketplace: nextMp, account_id: firstAid }));
                }}
                className={inputCls}
              >
                <option value="">{lang === "en" ? "Organization level" : "Уровень организации"}</option>
                <option value="wb">Wildberries</option>
                <option value="ozon">Ozon</option>
                <option value="ym">Яндекс Маркет</option>
              </select>
            </label>

            {opForm.marketplace && (
              <label className="space-y-1 text-xs">
                <span className="font-semibold text-[var(--color-on-surface-variant)]">
                  {lang === "en" ? "MP Account" : "Кабинет МП"}
                </span>
                {availableMpAccounts.length > 0 ? (
                  <select
                    value={opForm.account_id}
                    onChange={(e) => setOpForm((f) => ({ ...f, account_id: e.target.value }))}
                    className={inputCls}
                  >
                    <option value="">{lang === "en" ? "All accounts" : "Любой кабинет"}</option>
                    {availableMpAccounts.map((a) => (
                      <option key={a.account_id} value={a.account_id}>
                        {a.title || a.account_id}
                      </option>
                    ))}
                  </select>
                ) : (
                  <input
                    type="text"
                    value={opForm.account_id}
                    onChange={(e) => setOpForm((f) => ({ ...f, account_id: e.target.value }))}
                    className={inputCls}
                  />
                )}
              </label>
            )}

            <label className={`space-y-1 text-xs ${opForm.marketplace ? "sm:col-span-3" : "sm:col-span-4"}`}>
              <span className="font-semibold text-[var(--color-on-surface-variant)]">
                {lang === "en" ? "Comment" : "Комментарий"}
              </span>
              <input
                type="text"
                value={opForm.comment}
                onChange={(e) => setOpForm((f) => ({ ...f, comment: e.target.value }))}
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
              <span>{editingOpId ? (lang === "en" ? "Save changes" : "Сохранить") : (lang === "en" ? "Add operation" : "Добавить операцию")}</span>
            </button>
          </div>
        </form>
      </section>

      {loading ? (
        <Spinner />
      ) : !items.length ? (
        <EmptyState message={lang === "en" ? "No cashflow operations for selected filters" : "Нет операций ДДС за выбранный период"} />
      ) : (
        <DataTable
          rows={items}
          rowKey={(r) => r.op_id}
          stateKey="cashflow-ledger"
          minWidth={1050}
          exportName={`ДДС_операции`}
          columns={[
            {
              key: "op_date",
              label: lang === "en" ? "Date" : "Дата",
              type: "date",
              render: (r) => <span className="font-mono text-xs">{ruDate(r.op_date)}</span>,
            },
            {
              key: "cash_account_id",
              label: lang === "en" ? "Account" : "Счёт",
              type: "text",
              value: (r) => cashAccounts.find((a) => a.cash_account_id === r.cash_account_id)?.name || r.cash_account_id,
            },
            {
              key: "category_group",
              label: lang === "en" ? "Activity" : "Группа",
              type: "text",
              value: (r) => GROUP_LABELS[r.category_group]?.[lang === "en" ? "en" : "ru"] || r.category_group,
            },
            { key: "category", label: lang === "en" ? "Category" : "Статья", type: "text" },
            { key: "counterparty", label: lang === "en" ? "Counterparty" : "Контрагент", type: "text" },
            {
              key: "marketplace",
              label: lang === "en" ? "Marketplace" : "Площадка",
              type: "text",
              value: (r) => formatMarketplaceLabel(r.marketplace, lang),
            },
            {
              key: "source",
              label: lang === "en" ? "Source" : "Источник",
              type: "text",
              value: (r) => SOURCE_LABELS[r.source]?.[lang === "en" ? "en" : "ru"] || r.source,
              render: (r) => {
                const sm = SOURCE_LABELS[r.source] || { ru: r.source, en: r.source, variant: "default" };
                return <Badge variant={sm.variant}>{sm[lang === "en" ? "en" : "ru"]}</Badge>;
              },
            },
            {
              key: "amount_rub",
              label: lang === "en" ? "Amount" : "Сумма",
              type: "money",
              render: (r) => {
                const val = Number(r.amount_rub || 0);
                return (
                  <span className={`font-mono font-semibold whitespace-nowrap ${val >= 0 ? "text-[var(--color-success)]" : "text-[var(--color-error)]"}`}>
                    {val >= 0 ? "+" : ""}
                    {moneyFmt(val)}
                  </span>
                );
              },
            },
            { key: "comment", label: lang === "en" ? "Comment" : "Комментарий", type: "text" },
            {
              key: "actions",
              label: "",
              exportable: false,
              render: (r) => (
                <div className="inline-flex items-center gap-1">
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => handleStartEdit(r)}
                    aria-label={`${lang === "en" ? "Edit" : "Редактировать"} ${r.op_id}`}
                    className="p-2 rounded-lg text-[var(--color-on-surface-variant)] hover:bg-[var(--color-surface-container)] active:scale-[0.96] transition-transform"
                  >
                    <PencilSimple size={14} aria-hidden="true" />
                  </button>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => handleDeleteOp(r.op_id)}
                    aria-label={`${lang === "en" ? "Delete" : "Удалить"} ${r.op_id}`}
                    className="p-2 rounded-lg text-[var(--color-error)] hover:bg-[var(--color-error-container)]/50 active:scale-[0.96] transition-transform"
                  >
                    <Trash size={14} aria-hidden="true" />
                  </button>
                </div>
              ),
            },
          ]}
        />
      )}
    </div>
  );
}
