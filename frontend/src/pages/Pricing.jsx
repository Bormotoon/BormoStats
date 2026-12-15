import { useState, useEffect, useMemo, useRef } from "react";
import { useSearchParams } from "react-router-dom";
import { request, safeCall } from "../utils/api.js";
import { moneyFmt, numberFmt, formatAsOf, isSafeImageUrl } from "../utils/formats.js";
import { downloadXlsx, readTableFile } from "../utils/xlsx.js";
import { Spinner } from "../components/StatusChip.jsx";
import DataTable from "../components/DataTable.jsx";
import BuyerCardLink from "../components/BuyerCardLink.jsx";
import { Trash, UploadSimple, Info, FileXls, Warning, ArrowsLeftRight, ArrowRight, CheckCircle } from "@phosphor-icons/react";

const TABS = [
  { id: "breakdown", label: "Разбор цены" },
  { id: "compare", label: "Сравнение цен" },
  { id: "costs", label: "Себестоимость" },
];
// prices are changed on one marketplace at a time, picked first and shown in its brand colour
const MARKETPLACES = [
  { id: "wb", label: "WB", name: "Wildberries", color: "#CB11AB" },
  { id: "ozon", label: "Ozon", name: "Ozon", color: "#005BFF" },
  { id: "ym", label: "Я.Маркет", name: "Яндекс Маркет", color: "#FC3F1D" },
];
// the desired price is the price the buyer sees on the marketplace, after its discounts;
// older rules made on the repricer page may keep another price
const MODE_SHORT = { seller_price: "держит цену со скидкой продавца", margin: "держит маржу" };
// the repricer keeps a buyer price on a discount measured on the card's own sales (3+ on WB, any
// on Ozon), or on WB on the account's median over 10+ orders (workers/app/tasks/repricer.py)
function minSamples(marketplace) {
  return marketplace === "ozon" || marketplace === "ym" ? 1 : 3;
}
function discountUsable(row) {
  if (row.mp_discount_scope === "product") return row.mp_discount_samples >= minSamples(row.marketplace);
  return row.mp_discount_scope === "account" && row.marketplace === "wb" && row.mp_discount_samples >= 10;
}
// what a buyer-price rule does while the card's discount cannot be measured (no_discount_fallback);
// the account's median only on WB: Ozon's discounts ("баллы за скидки") are given per card
const FALLBACKS = [
  { id: "", label: "ждать продаж", note: "" },
  { id: "account_median", label: "по медиане кабинета", note: "пока нет продаж — по скидке-медиане кабинета", only: "wb" },
  { id: "seller_price", label: "как цену продавца", note: "пока скидка не измерена — держит как цену продавца" },
];
function fallbacksFor(marketplace) {
  return FALLBACKS.filter((f) => !f.only || f.only === marketplace);
}
/** Whether a buyer-price rule has a discount to act on: the card's own or its fallback. */
function ruleCanAct(row) {
  if (row.mode !== "buyer_price" || discountUsable(row)) return true;
  if (row.no_discount_fallback === "seller_price") return true;
  return row.no_discount_fallback === "account_median" && row.marketplace === "wb" && row.mp_discount_pct !== null && row.mp_discount_pct !== undefined;
}
/** The price a rule keeps on the card now: the buyer's, or the seller's under that fallback. */
function keptPrice(row) {
  if (row.mode === "buyer_price" && !discountUsable(row) && row.no_discount_fallback === "seller_price") return row.seller_price;
  return row.mode === "buyer_price" ? row.buyer_price : row.mode === "seller_price" ? row.seller_price : null;
}
// a kept price this far from the desired one is highlighted
const GAP_WARN_PCT = 1;

const inputClass =
  "w-24 px-2 py-1 rounded border border-[var(--color-outline)] bg-[var(--color-surface)] text-sm font-mono text-right";
const thClass =
  "text-center px-3 py-2.5 text-[11px] font-semibold text-[var(--color-on-surface-variant)] tracking-wide uppercase sticky top-0 bg-[var(--color-surface-container)] z-10 align-bottom";
const tdClass = "px-3 py-2 text-[var(--color-on-surface)] align-top";

function pct(value, digits = 1) {
  return value === null || value === undefined ? null : `${numberFmt(value, digits)}%`;
}

/** A 0..100 percentage as the 0..1 share DataTable filters, sorts and exports. */
function fraction(value) {
  return value === null || value === undefined ? null : value / 100;
}

function Dash() {
  return <span className="text-[var(--color-on-surface-variant)]">&mdash;</span>;
}

function Money({ value, className = "" }) {
  if (value === null || value === undefined) return <Dash />;
  return <span className={`font-mono whitespace-nowrap ${className}`}>{moneyFmt(value)}</span>;
}

function TabButton({ active, onClick, children }) {
  return (
    <button
      onClick={onClick}
      className={`px-4 py-1.5 rounded-full text-sm font-medium transition-colors ${
        active
          ? "bg-[var(--color-primary)] text-white"
          : "text-[var(--color-on-surface-variant)] hover:bg-[var(--color-surface-container)]"
      }`}
    >
      {children}
    </button>
  );
}

function parsePrice(text) {
  const value = Number(String(text).replace(/\s/g, "").replace(",", "."));
  return Number.isFinite(value) && value > 0 ? value : null;
}

/** A number cell edited in place; saves on Enter or blur when the value changed. */
function EditableNumber({ value, onSave, label }) {
  const [draft, setDraft] = useState(value ?? "");
  const [state, setState] = useState("idle");

  useEffect(() => setDraft(value ?? ""), [value]);

  const commit = async () => {
    const parsed = parsePrice(draft);
    if (parsed === null) {
      setDraft(value ?? "");
      return;
    }
    if (parsed === value) return;
    setState("saving");
    const ok = await onSave(parsed);
    setState(ok ? "idle" : "error");
    if (!ok) setDraft(value ?? "");
  };

  return (
    <input
      aria-label={label}
      inputMode="decimal"
      className={`${inputClass} ${state === "error" ? "border-red-500" : ""} ${state === "saving" ? "opacity-60" : ""}`}
      value={draft}
      placeholder="—"
      onChange={(e) => setDraft(e.target.value)}
      onBlur={commit}
      onKeyDown={(e) => {
        if (e.key === "Enter") e.currentTarget.blur();
        if (e.key === "Escape") {
          setDraft(value ?? "");
          e.currentTarget.blur();
        }
      }}
    />
  );
}

/** Margin recomputed in the browser after a cost change; the mart catches up on its next run. */
function withCost(row, cost) {
  const margin = row.seller_price - row.fees_rub - cost;
  const share = 1 - row.commission_pct / 100;
  return {
    ...row,
    cost_price: cost,
    margin_rub: Math.round(margin * 100) / 100,
    margin_pct: row.seller_price > 0 ? Math.round((margin / row.seller_price) * 10000) / 100 : null,
    breakeven_price: share > 0 ? Math.round(((cost + row.acquiring_rub + row.logistics_rub) / share) * 100) / 100 : null,
  };
}

function DiscountCell({ row }) {
  if (row.mp_discount_pct === null || row.mp_discount_pct === undefined) {
    const title =
      row.marketplace === "ozon"
        ? "Нет продаж товара за 60 дней. Скидку Ozon («баллы за скидки») Ozon даёт каждому товару свою, у новых её почти нет — на витрине, скорее всего, цена со скидкой продавца"
        : row.marketplace === "ym"
          ? "Нет продаж или данных витрины за 30 дней: скидка софинансирования Яндекс Маркета пока не измерена"
          : "Нет продаж за последние 30 дней, скидку не на чем измерить";
    return <span title={title}><Dash /></span>;
  }
  const estimate = row.mp_discount_scope !== "product";
  const title = estimate
    ? `Оценка: у товара мало недавних продаж, взята медиана по кабинету (${row.mp_discount_samples} продаж)`
    : row.marketplace === "ozon"
      ? `Медиана по ${row.mp_discount_samples} последним продажам товара: скидка Ozon за его счёт («баллы за скидки»). Ozon меняет её, сейчас на витрине она может быть другой`
      : `Медиана по ${row.mp_discount_samples} последним продажам товара`;
  return (
    <span title={title} className={`font-mono whitespace-nowrap ${estimate ? "text-[var(--color-on-surface-variant)]" : ""}`}>
      {estimate ? "≈ " : ""}
      {pct(row.mp_discount_pct)}
    </span>
  );
}

function ruleStatus(row) {
  if (!row.rule_is_active) return "правило выключено";
  if (!ruleCanAct(row)) return "не действует: ждёт продаж для замера скидки";
  const prefix = row.rule_dry_run ? "симуляция: " : "";
  if (row.marketplace === "ozon" && row.mode === "buyer_price") {
    // Ozon cuts its points while the price index is red: the measured discount no longer holds
    if (row.price_index_color === "RED") return `${prefix}индекс цены Ozon красный — снижаем`;
    if (row.price_index_color === "YELLOW") return `${prefix}индекс цены Ozon жёлтый — не поднимаем`;
  }
  return row.rule_dry_run ? "симуляция" : "держится на площадке";
}

function TargetCell({ row, onSave, onFallback, fromFile }) {
  const gap = row.target_gap_pct;
  const off = gap !== null && gap !== undefined && Math.abs(gap) > GAP_WARN_PCT;
  const noDiscount = row.mode === "buyer_price" && !discountUsable(row);
  const fallbacks = fallbacksFor(row.marketplace);
  const fallback = fallbacks.find((f) => f.id === (row.no_discount_fallback || "")) || fallbacks[0];
  return (
    <div className="space-y-1">
      <EditableNumber value={row.target_price} onSave={(v) => onSave(row, v)} label={`Желаемая цена ${row.offer_id}`} />
      {fromFile && <span className="block text-[11px] leading-tight font-medium text-[var(--color-primary)] whitespace-nowrap">загружено из файла</span>}
      {row.rule_id && (
        <div className="text-[11px] leading-tight text-[var(--color-on-surface-variant)]">
          {MODE_SHORT[row.mode] && <span className="block">{MODE_SHORT[row.mode]}</span>}
          {off && (
            <span className="block text-amber-700 dark:text-amber-400 font-medium">
              сейчас {gap > 0 ? "+" : ""}
              {numberFmt(gap, 1)}%
            </span>
          )}
          <span className="block" title={noDiscount ? (row.marketplace === "ozon" ? "Скидку Ozon нужно измерить хотя бы на одной продаже этого товара" : row.marketplace === "ym" ? "Скидку софинансирования Яндекс Маркета нужно измерить хотя бы на одной продаже или цене витрины этого товара" : "Скидку маркетплейса нужно измерить хотя бы на 3 продажах этого товара") : undefined}>
            {ruleStatus(row)}
          </span>
          {noDiscount && ruleCanAct(row) && fallback.note && <span className="block">{fallback.note}</span>}
          {(noDiscount || fallback.id) && row.mode === "buyer_price" && (
            <label data-tour="fallback" className="relative block pt-0.5">
              <span className="sr-only">Пока нет продаж для замера скидки {row.offer_id}</span>
              <select
                className="select-inline"
                value={fallback.id}
                title="Что делать, пока скидку маркетплейса не на чем измерить"
                onChange={(e) => onFallback(row, e.target.value)}
              >
                {fallbacks.map((f) => (
                  <option key={f.id} value={f.id}>
                    без продаж: {f.label}
                  </option>
                ))}
              </select>
            </label>
          )}
        </div>
      )}
    </div>
  );
}

function FeesCell({ row }) {
  if (row.marketplace === "ym" && row.ym_costs_ready === false) {
    return <span title="Недостаточно данных о комиссиях и услугах для полной оценки">Недостаточно данных</span>;
  }
  const parts = [`комиссия ${pct(row.commission_pct)} = ${moneyFmt(row.commission_rub)}`];
  if (row.marketplace === "ym") {
    parts.push(row.ym_fee_source === "actual" ? "комиссия по заказам; другие расходы могут быть прогнозом" : "прогноз тарифа");
  }
  if (row.acquiring_rub) parts.push(`эквайринг ${moneyFmt(row.acquiring_rub)}`);
  parts.push(`логистика ${moneyFmt(row.logistics_rub)} за шт.`);
  return (
    <div title={parts.join("\n")}>
      <Money value={row.fees_rub} />
      <div className="text-[11px] text-[var(--color-on-surface-variant)] whitespace-nowrap">комиссия {pct(row.commission_pct)}</div>
    </div>
  );
}

const buttonClass =
  "flex items-center gap-1 px-3 py-1.5 rounded-full border border-[var(--color-outline-variant)] text-sm font-medium hover:bg-[var(--color-surface-container)] disabled:opacity-50 focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]";

/** Two-column rows of an uploaded .xlsx / .csv as the "article<TAB>value" text the API parses. */
async function fileToText(file) {
  const rows = await readTableFile(file);
  return rows.map((r) => `${r[0] ?? ""}\t${r[1] ?? ""}`).join("\n");
}

function fileError(error) {
  const code = error instanceof Error ? error.message : String(error);
  if (code === "old_xls") return "Старый формат .xls не поддерживается — сохраните файл как .xlsx (Книга Excel)";
  if (code === "not_a_zip" || code === "bad_zip" || code === "no_sheet") return "Не удалось прочитать файл — нужен .xlsx или .csv";
  return code;
}

/** A button that opens a file picker and hands the file's rows to `onText` as text. */
function FileImportButton({ onText, busy, children }) {
  const input = useRef(null);
  const [error, setError] = useState("");
  return (
    <>
      <input
        ref={input}
        type="file"
        accept=".xlsx,.csv,.txt,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet,text/csv"
        className="hidden"
        onChange={async (e) => {
          const file = e.target.files?.[0];
          e.target.value = "";
          if (!file) return;
          setError("");
          try {
            await onText(await fileToText(file));
          } catch (err) {
            setError(fileError(err));
          }
        }}
      />
      <button type="button" className={buttonClass} disabled={busy} onClick={() => input.current?.click()}>
        <UploadSimple size={16} aria-hidden="true" /> {children}
      </button>
      {error && <span role="alert" className="text-xs text-red-700">{error}</span>}
    </>
  );
}

/** Shows only the articles of the last upload, which are also highlighted in the table. */
function LoadedToggle({ count, on, onChange }) {
  if (!count) return null;
  return (
    <label data-tour="loaded" className="inline-flex items-center gap-2 text-sm cursor-pointer">
      <input type="checkbox" checked={on} onChange={(e) => onChange(e.target.checked)} className="accent-[var(--color-primary)]" />
      Показать только загруженные ({count})
    </label>
  );
}

function ImportResult({ result, what, onlyLoaded, setOnlyLoaded }) {
  if (!result) return null;
  return (
    <div className="text-sm space-y-1" role="status">
      <p>
        {what}: {result.imported}
        {result.errors.length > 0 && <span className="text-red-600"> · ошибок: {result.errors.length}</span>}
        {result.not_found?.length > 0 && <span className="text-amber-700"> · нет на площадке: {result.not_found.length}</span>}
      </p>
      {result.updated?.length > 0 && (
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
          <span className="text-xs text-[var(--color-on-surface-variant)]">Загруженные строки подсвечены в таблице ниже.</span>
          {setOnlyLoaded && <LoadedToggle count={result.updated.length} on={onlyLoaded} onChange={setOnlyLoaded} />}
        </div>
      )}
      {result.errors.length > 0 && (
        <ul className="text-xs text-red-700 font-mono list-disc pl-5">
          {result.errors.map((e) => <li key={e}>{e}</li>)}
        </ul>
      )}
      {result.not_found?.length > 0 && (
        <p className="text-xs text-amber-800 font-mono break-words">Не найдены: {result.not_found.join(", ")}</p>
      )}
    </div>
  );
}

/** Desired prices of one marketplace: a template, an upload and whether they are kept live. */
function TargetsPanel({ marketplace, accountId = "", rows, onImported, actionsEnabled, onlyLoaded, setOnlyLoaded }) {
  const label = MARKETPLACES.find((m) => m.id === marketplace)?.label || marketplace;
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState(null);
  const [message, setMessage] = useState("");
  useEffect(() => {
    setResult(null);
    setMessage("");
  }, [marketplace]);

  const withTarget = rows.filter((r) => r.rule_id && r.mode === "buyer_price" && r.target_price);
  const live = withTarget.filter((r) => r.rule_is_active && !r.rule_dry_run).length;
  const idle = withTarget.filter((r) => r.rule_is_active && !ruleCanAct(r)).length;
  const priceColumn = `Желаемая цена для МП (${label})`;

  // only the headers: the seller pastes their own articles and prices under them
  const downloadTemplate = () =>
    downloadXlsx(`Желаемые цены ${label}`, `Желаемые цены ${label}`, [
      { label: "Артикул продавца", type: "text", width: 30 },
      { label: priceColumn, type: "money", width: 28 },
    ], []);

  const upload = async (text) => {
    setBusy(true);
    const body = accountId ? { marketplace, account_id: accountId, text } : { marketplace, text };
    const res = await safeCall(() => request("/api/v1/pricing/targets/import", { method: "POST", admin: true, body }));
    setBusy(false);
    setResult(res.ok ? res.data : { imported: 0, errors: [res.error] });
    onImported(res.ok ? res.data.updated : []);
  };

  const keep = async (value) => {
    setBusy(true);
    const body = accountId ? { marketplace, account_id: accountId, keep: value } : { marketplace, keep: value };
    const res = await safeCall(() => request("/api/v1/pricing/targets/keep", { method: "POST", admin: true, body }));
    setBusy(false);
    if (!res.ok) {
      setMessage(res.error.includes("403") ? "Нет права менять цены на площадке (нужна роль администратора с правом execute_marketplace)" : res.error);
      return;
    }
    setMessage(value ? `Держатся на ${label}: ${res.data.rules} цен` : `Переведено в симуляцию: ${res.data.rules} цен`);
    onImported();
  };

  return (
    <div className="md3-card-elevated p-4 space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 data-tour="targets" className="text-sm font-semibold">Желаемые цены {label}</h3>
          <p className="text-xs text-[var(--color-on-surface-variant)]">
            Задано: {withTarget.length} · на площадке: {live} · в симуляции: {withTarget.length - live}
            {idle > 0 && ` · не действуют без продаж: ${idle}`}
          </p>
        </div>
        <div data-tour="template" className="flex flex-wrap items-center gap-2">
          <button type="button" className={buttonClass} onClick={downloadTemplate}>
            <FileXls size={16} aria-hidden="true" /> Шаблон Excel
          </button>
          <FileImportButton onText={upload} busy={busy}>Загрузить из Excel</FileImportButton>
        </div>
      </div>
      <p className="text-xs text-[var(--color-on-surface-variant)]">
        В шаблоне для {label} только заголовки «Артикул продавца» и «{priceColumn}». Вставьте под них два столбца из своей
        таблицы — в любом порядке и сколько угодно артикулов — и загрузите файл: цена встанет к своему артикулу. Артикулы,
        которых нет в файле, и пустые цены не меняются. Цены другой площадки загружаются отдельным файлом — смените площадку.
      </p>
      <ImportResult result={result} what="Загружено цен" onlyLoaded={onlyLoaded} setOnlyLoaded={setOnlyLoaded} />

      <div data-tour="live" className="flex flex-wrap items-center gap-2 pt-1 border-t border-[var(--color-outline-variant)]">
        <button
          type="button"
          disabled={busy || !withTarget.length}
          onClick={() => keep(true)}
          className="px-4 py-1.5 rounded-full bg-[var(--color-primary)] text-white text-sm font-medium disabled:opacity-50"
        >
          Держать цены на {label}
        </button>
        <button type="button" disabled={busy || !live} onClick={() => keep(false)} className={buttonClass}>
          Только симуляция
        </button>
        {message && <span className="text-sm" role="status">{message}</span>}
      </div>
      {!actionsEnabled && (
        <p className="flex items-start gap-2 text-xs text-amber-800 dark:text-amber-300">
          <Warning size={14} className="mt-0.5 shrink-0" aria-hidden="true" />
          Запись цен на площадки выключена на сервере (MARKETPLACE_ACTIONS_ENABLED=false): даже «держащиеся» цены пока
          только записываются в журнал репрайсера. Включите переключатель в настройках сервера, чтобы цены менялись на площадке.
        </p>
      )}
    </div>
  );
}

/**
 * WB cards without the "documents are not required" tick: WB then marks them "Документы не
 * загружены" and may block them. Read from the hourly catalogue snapshot.
 */
function WbDocumentsCheck() {
  const [check, setCheck] = useState(null);
  const [open, setOpen] = useState(false);
  useEffect(() => {
    safeCall(() => request("/api/v1/pricing/wb-documents", { admin: true })).then((res) => res.ok && setCheck(res.data));
  }, []);
  if (!Array.isArray(check?.cards)) return null;
  const when = check.checked_at ? formatAsOf(check.checked_at) : "—";
  if (!check.cards.length) {
    return (
      <p className="flex items-center gap-2 text-xs text-[var(--color-on-surface-variant)]">
        <CheckCircle size={14} className="shrink-0 text-[var(--color-success)]" aria-hidden="true" />
        У всех карточек WB стоит галочка «Документы, подтверждающие безопасность, не требуются» (снимок каталога {when}).
      </p>
    );
  }
  const shown = open ? check.cards : check.cards.slice(0, 8);
  return (
    <div role="alert" className="rounded-xl border border-amber-400 bg-amber-50 dark:bg-amber-950/40 p-3 space-y-2 text-sm">
      <p className="flex items-start gap-2 font-medium text-amber-900 dark:text-amber-200">
        <Warning size={16} className="mt-0.5 shrink-0" aria-hidden="true" />
        Карточки WB без галочки «Документы, подтверждающие безопасность, не требуются»: {check.cards.length}
      </p>
      <p className="text-xs text-amber-900/80 dark:text-amber-200/80">
        WB помечает такие карточки «Документы не загружены» и может их заблокировать. Галочка ставится в кабинете WB:
        карточка → «Документы». Репрайсер меняет только цены и галочку не трогает. Снимок каталога {when}, обновляется
        раз в час.
      </p>
      <ul className="flex flex-wrap gap-x-4 gap-y-1">
        {shown.map((c) => (
          <li key={`${c.account_id}:${c.product_id}`} className="flex items-center gap-1.5" title={c.title || undefined}>
            <BuyerCardLink marketplace="wb" productId={c.product_id}>{c.offer_id}</BuyerCardLink>
            <span className="font-mono text-[11px] text-[var(--color-on-surface-variant)]">{c.product_id}</span>
          </li>
        ))}
      </ul>
      {check.cards.length > shown.length && (
        <button data-tour="documents" type="button" onClick={() => setOpen(true)} className="text-xs font-medium text-[var(--color-primary)] hover:underline">
          Показать все ({check.cards.length})
        </button>
      )}
    </div>
  );
}

/** The first step of the breakdown: which marketplace's prices are being changed. */
function MarketplaceChoice({ rows, onChoose }) {
  return (
    <div className="space-y-3">
      <p className="text-sm text-[var(--color-on-surface-variant)]">Выберите площадку, на которой будете смотреть и менять цены.</p>
      <div data-tour="market" className="grid gap-4 sm:grid-cols-3">
        {MARKETPLACES.map((m) => {
          const cards = rows.filter((r) => r.marketplace === m.id);
          const targets = cards.filter((r) => r.rule_id && r.mode === "buyer_price" && r.target_price).length;
          return (
            <button
              key={m.id}
              type="button"
              onClick={() => onChoose(m.id)}
              className="group flex items-center justify-between gap-4 rounded-2xl p-6 text-left text-white shadow-sm transition-transform hover:-translate-y-0.5 hover:shadow-md focus:outline-none focus-visible:ring-4 focus-visible:ring-[var(--color-primary)]/40"
              style={{ backgroundColor: m.color }}
            >
              <span>
                <span className="block text-xs font-medium uppercase tracking-wide opacity-90">Цены на</span>
                <span className="block text-3xl font-bold leading-tight">{m.name}</span>
                <span className="mt-2 block text-sm opacity-90">
                  Товаров: {cards.length} · желаемых цен: {targets}
                </span>
              </span>
              <ArrowRight size={28} aria-hidden="true" className="shrink-0 transition-transform group-hover:translate-x-1" />
            </button>
          );
        })}
      </div>
    </div>
  );
}

/** A row of the breakdown as DataTable keys it, and as the address bar keeps the selected one. */
function rowKeyOf(row) {
  return `${row.account_id}:${row.offer_id}`;
}

function Breakdown({ rows, setRows, onError, onReload, actionsEnabled, params, setParam }) {
  // the marketplace, search and selected row live in the address bar: a reload keeps them
  const urlMarketplace = params.get("marketplace") || "";
  const rawAccountId = params.get("accountId") || "";
  const marketplace = params.get("mp") || urlMarketplace || "wb";
  const accountId =
    rawAccountId && (!urlMarketplace || urlMarketplace === marketplace) ? rawAccountId : "";
  const mp = MARKETPLACES.find((m) => m.id === marketplace) || MARKETPLACES[0];
  const query = params.get("q") || "";
  const selected = params.get("offer") || undefined;
  const setQuery = (q) => setParam({ q });
  // articles of the last desired-price upload on this marketplace, highlighted in the table
  const [loaded, setLoaded] = useState(new Set());
  const [onlyLoaded, setOnlyLoaded] = useState(false);
  useEffect(() => {
    setLoaded(new Set());
    setOnlyLoaded(false);
  }, [marketplace]);

  const visible = useMemo(() => {
    const q = query.trim().toLowerCase();
    return rows.filter(
      (r) =>
        r.marketplace === marketplace &&
        (!onlyLoaded || loaded.has(r.offer_id)) &&
        (!q || r.offer_id.toLowerCase().includes(q) || (r.title || "").toLowerCase().includes(q))
    );
  }, [rows, marketplace, query, onlyLoaded, loaded]);

  const onImported = (offers = []) => {
    const list = Array.isArray(offers) ? offers : [];
    setLoaded(new Set(list));
    setOnlyLoaded(false);
    onReload();
  };

  const multiAccounts = useMemo(
    () => new Set(visible.map((r) => r.account_id).filter(Boolean)).size > 1,
    [visible]
  );

  const seenAt = visible[0]?.price_seen_at;

  const saveTarget = async (row, value, extra = {}) => {
    const res = await safeCall(() =>
      request(`/api/v1/pricing/target/${row.marketplace}/${encodeURIComponent(row.offer_id)}`, {
        method: "PUT",
        admin: true,
        body: { account_id: row.account_id, target_price: value, mode: "buyer_price", ...extra },
      })
    );
    if (!res.ok) {
      onError(res.error);
      return false;
    }
    const rule = res.data;
    setRows((prev) =>
      prev.map((r) => {
        if (r.marketplace !== row.marketplace || r.account_id !== row.account_id || r.offer_id !== row.offer_id) return r;
        const next = {
          ...r,
          rule_id: rule.rule_id,
          mode: rule.mode,
          target_price: rule.target_price,
          no_discount_fallback: rule.no_discount_fallback,
          rule_is_active: rule.is_active,
          rule_dry_run: rule.dry_run,
        };
        const kept = keptPrice(next);
        next.target_gap_pct = kept === null || kept === undefined ? null : Math.round(((kept - value) / value) * 10000) / 100;
        return next;
      })
    );
    onError("");
    return true;
  };

  const saveFallback = (row, fallback) => saveTarget(row, row.target_price, { no_discount_fallback: fallback });

  const saveCost = async (row, value) => {
    const res = await safeCall(() =>
      request(`/api/v1/pricing/costs/${encodeURIComponent(row.offer_id)}`, {
        method: "PUT",
        admin: true,
        body: { cost_price_rub: value },
      })
    );
    if (!res.ok) {
      onError(res.error);
      return false;
    }
    // the cost belongs to the article, on every marketplace
    setRows((prev) => prev.map((r) => (r.offer_id === row.offer_id ? withCost(r, value) : r)));
    onError("");
    return true;
  };

  return (
    // the stripe of the marketplace's colour stays in sight while the long list scrolls
    <div className="pricing-stack space-y-3 border-l-4 pl-3" style={{ borderColor: mp.color }}>
      <div className="flex flex-wrap items-stretch gap-2">
        <div
          className="flex items-center gap-3 rounded-xl pl-4 pr-2 py-2 text-white shadow-sm"
          style={{ backgroundColor: mp.color }}
        >
          <span className="text-xs font-medium uppercase tracking-wide opacity-90">Цены на</span>
          <span className="text-xl font-bold leading-none">{mp.name}</span>
          <button data-tour="change"
            type="button"
            onClick={() =>
              setParam({ mp: null, marketplace: null, accountId: null, offer: null, q: null })
            }
            className="ml-2 flex items-center gap-1 rounded-full bg-white/20 px-3 py-1 text-xs font-medium hover:bg-white/30 focus:outline-none focus-visible:ring-2 focus-visible:ring-white"
          >
            <ArrowsLeftRight size={14} aria-hidden="true" /> Сменить площадку
          </button>
        </div>
        <input data-tour="search"
          type="search"
          placeholder="Артикул или название"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          className="flex-1 min-w-[180px] px-3 py-1.5 rounded-lg border border-[var(--color-outline)] bg-[var(--color-surface)] text-sm"
        />
      </div>

      {marketplace === "wb" && <WbDocumentsCheck />}

      <TargetsPanel
        marketplace={marketplace}
        accountId={accountId}
        rows={rows.filter((r) => r.marketplace === marketplace)}
        onImported={onImported}
        actionsEnabled={actionsEnabled}
        onlyLoaded={onlyLoaded}
        setOnlyLoaded={setOnlyLoaded}
      />

      <div className="flex items-start gap-2 text-xs text-[var(--color-on-surface-variant)]">
        <Info size={14} className="mt-0.5 shrink-0" />
        <p>
          Желаемая цена — цена для покупателя на площадке после всех её скидок (СПП у WB, скидки и баллы за счёт Ozon).
          Скидка площадки измеряется по последним продажам товара; «≈» — оценка по кабинету. Репрайсер каждые 10 минут
          подбирает цену продавца так, чтобы покупатель видел желаемую. Цены со скидкой продавца сняты{" "}
          {seenAt ? formatAsOf(seenAt) : "—"}. В фильтрах под заголовками столбцов можно писать «&gt; 500», «&lt; 300» или
          «200-400».
        </p>
      </div>

      {visible.length === 0 ? (
        <div className="rounded-xl border border-dashed border-[var(--color-outline-variant)] text-[var(--color-on-surface-variant)] text-center py-12 px-4 text-sm">
          Нет товаров. Витрина цен собирается каждые 30 минут после снимка каталога.
        </div>
      ) : (
        <DataTable
          className="pricing-stack"
          maxHeight="none"
          rows={visible}
          key={marketplace}
          stateKey={`pricing-breakdown-${marketplace}`}
          rowKey={rowKeyOf}
          selectedKey={selected}
          onRowClick={(row) => rowKeyOf(row) !== selected && setParam({ offer: rowKeyOf(row) })}
          rowClassName={(row) => (loaded.has(row.offer_id) ? "bg-[var(--color-primary-container)]/50" : "")}
          exportName={`Разбор цены ${mp.label}`}
          minWidth={1100}
          columns={[
            { key: "image_url", type: "image" },
            {
              key: "offer_id",
              label: "Артикул продавца",
              type: "text",
              width: 24,
              render: (row) => (
                <div className="min-w-0">
                  <div className="flex items-center gap-1.5">
                    {multiAccounts && row.account_id && (
                      <span className="px-1.5 py-0.5 rounded text-[10px] font-medium bg-[var(--color-surface-container-low)] border border-[var(--color-outline-variant)] text-[var(--color-on-surface-variant)] tabular-nums shrink-0">
                        {row.account_id}
                      </span>
                    )}
                    <BuyerCardLink marketplace={row.marketplace} productId={row.product_id}>{row.offer_id}</BuyerCardLink>
                  </div>
                  {row.title && <div className="text-xs text-[var(--color-on-surface-variant)] truncate max-w-[220px]">{row.title}</div>}
                </div>
              ),
            },
            {
              key: "product_id",
              label: "Артикул площадки",
              type: "text",
              render: (r) => (
                <span className="font-mono text-xs" title={r.marketplace === "ym" ? "SKU на Яндекс Маркете" : r.marketplace === "ozon" ? "SKU на Ozon" : "Артикул WB (nmID)"}>
                  {r.product_id}
                </span>
              ),
            },
            { key: "list_price", label: "Цена зачёркнутая", type: "money" },
            { key: "seller_discount_pct", label: "Скидка продавца", type: "percent", value: (r) => fraction(r.seller_discount_pct), render: (r) => <span className="font-mono">{pct(r.seller_discount_pct, 0)}</span> },
            { key: "seller_price", label: "Цена со скидкой", type: "money" },
            { key: "mp_discount_pct", label: "Скидка МП", type: "percent", value: (r) => fraction(r.mp_discount_pct), render: (r) => <DiscountCell row={r} /> },
            { key: "buyer_price", label: "Цена для покупателя", type: "money", render: (r) => <Money value={r.buyer_price} className="font-semibold" /> },
            {
              key: "target_price",
              label: `Желаемая цена на ${mp.label}`,
              type: "money",
              align: "left",
              render: (r) => <TargetCell row={r} onSave={saveTarget} onFallback={saveFallback} fromFile={loaded.has(r.offer_id)} />,
            },
            {
              key: "cost_price",
              label: "Себестоимость",
              type: "money",
              render: (r) => (
                <div className="flex items-center gap-1.5">
                  <EditableNumber value={r.cost_price} onSave={(v) => saveCost(r, v)} label={`Себестоимость ${r.offer_id}`} />
                  {r.cost_source === "bormosklad_fifo" && (
                    <span
                      title={
                        r.replacement_cost_price != null && r.replacement_cost_price > (r.cost_price ?? 0)
                          ? `Восстановительная себестоимость: ${r.replacement_cost_price} ₽`
                          : "Себестоимость FIFO из BormoSklad"
                      }
                      className="px-1.5 py-0.5 rounded text-[10px] font-medium bg-emerald-100 text-emerald-800 whitespace-nowrap"
                    >
                      FIFO Sklad
                    </span>
                  )}
                </div>
              ),
            },
            { key: "fees_rub", label: "Комиссии", type: "money", render: (r) => <FeesCell row={r} /> },
            {
              key: "margin_pct",
              label: "Маржа, %",
              type: "percent",
              value: (r) => fraction(r.margin_pct),
              render: (r) =>
                r.margin_pct === null ? <Dash /> : <span className={`font-mono ${r.margin_rub < 0 ? "text-red-600 font-semibold" : ""}`}>{pct(r.margin_pct)}</span>,
            },
            {
              key: "margin_rub",
              label: "Маржа, ₽",
              type: "money",
              render: (r) => (
                <>
                  {r.margin_rub === null ? (
                    <span title={r.marketplace === "ym" && r.ym_costs_ready === false ? "Недостаточно данных о расходах Маркета" : "Укажите себестоимость"}><Dash /></span>
                  ) : (
                    <Money value={r.margin_rub} className={r.margin_rub < 0 ? "text-red-600 font-semibold" : ""} />
                  )}
                  {r.breakeven_price !== null && (
                    <div className="text-[11px] text-[var(--color-on-surface-variant)] whitespace-nowrap">
                      безубыточность {moneyFmt(r.breakeven_price)}
                    </div>
                  )}
                </>
              ),
            },
          ]}
        />
      )}
    </div>
  );
}

function priceCell(buyer, seller) {
  if (seller === null || seller === undefined) return <Dash />;
  return (
    <div className="text-right">
      <Money value={buyer} className="font-semibold" />
      <div className="text-[11px] text-[var(--color-on-surface-variant)] font-mono whitespace-nowrap">со скидкой продавца {moneyFmt(seller)}</div>
    </div>
  );
}

function Compare({ rows }) {
  return (
    <div className="pricing-stack space-y-3">
      <p data-tour="compare" className="text-xs text-[var(--color-on-surface-variant)]">
        Цена для покупателя — после скидки маркетплейса, измеренной на продажах товара; на Ozon без продаж — прочерк, там на
        витрине обычно цена со скидкой продавца. Товары сопоставлены по артикулу продавца. В фильтрах цен можно писать
        «&gt; 500», «&lt; 300» или «200-400».
      </p>
      <DataTable
        className="pricing-stack"
        maxHeight="none"
        rows={rows}
        exportName="Сравнение цен"
        columns={[
          { key: "image_url", type: "image" },
          { key: "offer_id", label: "Артикул продавца", type: "text", render: (r) => <span className="font-mono text-xs">{r.offer_id}</span> },
          { key: "title", label: "Название", type: "text", width: 40 },
          { key: "wb_buyer_price", label: "Цена на WB", type: "money", render: (r) => priceCell(r.wb_buyer_price, r.wb_seller_price) },
          { key: "ozon_buyer_price", label: "Цена на Ozon", type: "money", render: (r) => priceCell(r.ozon_buyer_price, r.ozon_seller_price) },
          { key: "ym_buyer_price", label: "Цена на Я.Маркет", type: "money", render: (r) => priceCell(r.ym_buyer_price, r.ym_seller_price) },
          { key: "buyer_spread_pct", label: "Разница", type: "percent", value: (r) => (r.buyer_spread_pct === null || r.buyer_spread_pct === undefined ? null : r.buyer_spread_pct / 100) },
        ]}
      />
    </div>
  );
}

function Costs({ onImported }) {
  const [costs, setCosts] = useState([]);
  const [text, setText] = useState("");
  const [result, setResult] = useState(null);
  const [busy, setBusy] = useState(false);
  const [onlyLoaded, setOnlyLoaded] = useState(false);
  const loaded = useMemo(() => new Set(result?.updated ?? []), [result]);
  const shown = onlyLoaded ? costs.filter((c) => loaded.has(c.offer_id)) : costs;

  const load = () =>
    safeCall(() => request("/api/v1/pricing/costs", { admin: true })).then((res) => setCosts(res.ok ? res.data : []));

  useEffect(() => {
    load();
  }, []);

  const importText = async (body) => {
    setBusy(true);
    const res = await safeCall(() => request("/api/v1/pricing/costs/import", { method: "POST", admin: true, body: { text: body } }));
    setBusy(false);
    setResult(res.ok ? res.data : { imported: 0, errors: [res.error] });
    setOnlyLoaded(false);
    if (res.ok && res.data.imported) {
      setText("");
      load();
      onImported();
    }
  };
  const handleImport = () => importText(text);

  // only the headers: the seller pastes their own articles and costs under them
  const downloadTemplate = () =>
    downloadXlsx("Себестоимость", "Себестоимость", [
      { label: "Артикул продавца", type: "text", width: 30 },
      { label: "Себестоимость", type: "money", width: 18 },
    ], []);

  const handleDelete = async (offerId) => {
    const res = await safeCall(() => request(`/api/v1/pricing/costs/${encodeURIComponent(offerId)}`, { method: "DELETE", admin: true }));
    if (res.ok) setCosts((prev) => prev.filter((c) => c.offer_id !== offerId));
  };

  return (
    <div className="pricing-stack space-y-4">
      <div className="md3-card-elevated p-4 space-y-3">
        <div data-tour="costUpload" className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="text-sm font-semibold">Загрузить себестоимость</h3>
          <div className="flex flex-wrap items-center gap-2">
            <button type="button" className={buttonClass} onClick={downloadTemplate}>
              <FileXls size={16} aria-hidden="true" /> Шаблон Excel
            </button>
            <FileImportButton onText={importText} busy={busy}>Загрузить из Excel</FileImportButton>
          </div>
        </div>
        <p className="text-xs text-[var(--color-on-surface-variant)]">
          В шаблоне только заголовки «Артикул продавца» и «Себестоимость». Вставьте под них два столбца из своей таблицы —
          в любом порядке и сколько угодно артикулов — и загрузите файл (.xlsx или CSV). Себестоимость одна для артикула на
          всех площадках, поэтому загружается один раз; повторная загрузка обновляет значения, артикулы не из файла и пустые
          ячейки не меняются. Можно и просто вставить два столбца из таблицы в поле ниже.
        </p>
        <textarea
          className="w-full px-3 py-2 rounded-lg border border-[var(--color-outline)] bg-[var(--color-surface)] text-sm min-h-[140px] font-mono"
          value={text}
          onChange={(e) => setText(e.target.value)}
          placeholder={"btn30pgf05BK9b\t120,50\nbtn204pgf10gorc\t95"}
        />
        <div className="flex items-center gap-3">
          <button
            onClick={handleImport}
            disabled={busy || !text.trim()}
            className="flex items-center gap-1 px-4 py-1.5 rounded-full bg-[var(--color-primary)] text-white text-sm font-medium disabled:opacity-50"
          >
            <UploadSimple size={14} /> Загрузить
          </button>
          {result && (
            <span className="text-sm" role="status">
              Загружено: {result.imported}
              {result.errors.length > 0 && <span className="text-red-600"> · ошибок: {result.errors.length}</span>}
              {result.updated?.length > 0 && <span className="text-[var(--color-on-surface-variant)]"> · подсвечены в списке ниже</span>}
            </span>
          )}
        </div>
        {result?.errors?.length > 0 && (
          <ul className="text-xs text-red-700 font-mono list-disc pl-5">
            {result.errors.map((e) => (
              <li key={e}>{e}</li>
            ))}
          </ul>
        )}
      </div>

      <section className="pricing-stack md3-card-elevated p-4">
        <div className="flex flex-wrap items-center justify-between gap-2 mb-3">
          <h3 data-tour="costs" className="text-sm font-semibold">Себестоимость по артикулам ({costs.length})</h3>
          <LoadedToggle count={loaded.size} on={onlyLoaded} onChange={setOnlyLoaded} />
        </div>
        {costs.length === 0 ? (
          <p className="text-sm text-[var(--color-on-surface-variant)]">Пока пусто. Без себестоимости маржа не считается.</p>
        ) : (
          <div className="table-scroll rounded-xl">
            <table className="w-full text-sm">
              <thead>
                <tr>
                  <th className={thClass}><span className="sr-only">Фото</span></th>
                  <th className={thClass}>Артикул</th>
                  <th className={thClass}>Себестоимость</th>
                  <th className={thClass}>Обновлено</th>
                  <th className={thClass}><span className="sr-only">Удалить</span></th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[var(--color-outline-variant)]">
                {shown.map((c) => (
                  <tr key={c.offer_id} className={loaded.has(c.offer_id) ? "bg-[var(--color-primary-container)]/50" : ""}>
                    <td className={`${tdClass} w-12`}>
                      {isSafeImageUrl(c.image_url) && (
                        <img src={c.image_url} alt="" loading="lazy" referrerPolicy="no-referrer" className="h-10 w-8 rounded object-cover" />
                      )}
                    </td>
                    <td className={tdClass}>
                      <div className="font-mono text-xs">{c.offer_id}</div>
                      {c.title && <div className="text-xs text-[var(--color-on-surface-variant)] truncate max-w-[260px]">{c.title}</div>}
                    </td>
                    <td className={tdClass}>
                      <div className="flex items-center gap-1.5">
                        <Money value={c.cost_price_rub} />
                        {c.source === "bormosklad_fifo" && (
                          <span
                            title={
                              c.replacement_cost_rub != null && c.replacement_cost_rub > c.cost_price_rub
                                ? `Восстановительная: ${c.replacement_cost_rub} ₽`
                                : "FIFO из BormoSklad"
                            }
                            className="px-1.5 py-0.5 rounded text-[10px] font-medium bg-emerald-100 text-emerald-800 whitespace-nowrap"
                          >
                            FIFO Sklad
                          </span>
                        )}
                      </div>
                    </td>
                    <td className={`${tdClass} text-xs text-[var(--color-on-surface-variant)]`}>{formatAsOf(c.updated_at)}</td>
                    <td className={tdClass}>
                      <button data-tour="removeCost"
                        onClick={() => handleDelete(c.offer_id)}
                        aria-label={`Удалить себестоимость ${c.offer_id}`}
                        className="p-1.5 rounded-lg hover:bg-red-50 text-red-500 transition-colors"
                      >
                        <Trash size={14} />
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}

export default function Pricing() {
  const [params, setParams] = useSearchParams();
  // changes replace the history entry, so "Back" leaves the page instead of undoing a click
  const setParam = (changes) =>
    setParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        for (const [key, value] of Object.entries(changes)) {
          if (value) next.set(key, value);
          else next.delete(key);
        }
        return next;
      },
      { replace: true }
    );
  const tab = TABS.some((t) => t.id === params.get("tab")) ? params.get("tab") : "breakdown";
  const setTab = (id) => setParam({ tab: id === "breakdown" ? null : id });
  const [breakdown, setBreakdown] = useState([]);
  const [compare, setCompare] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [actionsEnabled, setActionsEnabled] = useState(true);

  const urlMarketplace = params.get("marketplace") || "";
  const accountId = params.get("accountId") || "";
  const selectedMp = params.get("mp") || urlMarketplace;
  const hasMarketplace = MARKETPLACES.some((m) => m.id === selectedMp);
  const effectiveAccountId =
    accountId && (!urlMarketplace || !hasMarketplace || urlMarketplace === selectedMp)
      ? accountId
      : "";
  const load = () => {
    const query = effectiveAccountId ? { account_id: effectiveAccountId } : undefined;
    return Promise.all([
      safeCall(() => request("/api/v1/pricing/breakdown", { admin: true, query })),
      safeCall(() => request("/api/v1/pricing/compare", { admin: true, query })),
      safeCall(() => request("/api/v1/pricing/status", { admin: true })),
    ]).then(([bRes, cRes, sRes]) => {
      setBreakdown(bRes.ok ? bRes.data : []);
      setCompare(cRes.ok ? cRes.data : []);
      if (sRes.ok) setActionsEnabled(Boolean(sRes.data.marketplace_actions_enabled));
      setError(bRes.ok ? "" : bRes.error);
      setLoading(false);
    });
  };

  useEffect(() => {
    load();
  }, [effectiveAccountId]);

  if (loading) return <Spinner />;

  return (
    <div className="pricing-stack h-full space-y-4">
      {error && (
        <div role="alert" className="md3-card-elevated p-3 border-l-4 border-red-500 text-sm text-red-700">
          {error}
        </div>
      )}
      <div data-tour="tabs" className="flex flex-wrap gap-2">
        {TABS.map((t) => (
          <TabButton key={t.id} active={tab === t.id} onClick={() => setTab(t.id)}>
            {t.label}
          </TabButton>
        ))}
      </div>
      {tab === "breakdown" && !hasMarketplace && (
        <MarketplaceChoice
          rows={breakdown}
          onChoose={(mp) =>
            setParam({
              mp,
              marketplace: mp,
              accountId: urlMarketplace === mp && accountId ? accountId : null,
              offer: null,
            })
          }
        />
      )}
      {tab === "breakdown" && hasMarketplace && (
        <Breakdown
          rows={breakdown}
          setRows={setBreakdown}
          onError={setError}
          onReload={load}
          actionsEnabled={actionsEnabled}
          params={params}
          setParam={setParam}
        />
      )}
      {tab === "compare" && <Compare rows={compare} />}
      {tab === "costs" && <Costs onImported={load} />}
    </div>
  );
}
