import { useState, useEffect, useCallback } from "react";
import { useI18n } from "../utils/i18n.jsx";
import { request, requestAll, safeCall } from "../utils/api.js";
import { usePageFilters } from "../utils/usePageFilters.js";
import { sum, groupSeries, moneyFmt, formatAsOf, ruDate, periodLabel, marketplaceName } from "../utils/formats.js";
import { downloadMultiSheetXlsx } from "../utils/xlsx.js";
import MetricCard from "../components/MetricCard.jsx";
import DataTable from "../components/DataTable.jsx";
import { AreaChartCard } from "../components/Chart.jsx";
import { Spinner, EmptyState } from "../components/StatusChip.jsx";
import { FileXls } from "@phosphor-icons/react";

// the order of common/finance.py: the categories add up to net_accrued
const CATEGORIES = [
  "sales", "returns", "commission", "acquiring", "logistics", "reverse_logistics",
  "storage", "acceptance", "penalties", "other",
];
const MARKETPLACES = ["ozon", "wb", "ym"];

const asText = (value) => (value === null || value === undefined ? "" : String(value));

function isFiniteNumber(value) {
  return value !== null && value !== undefined && value !== "" && Number.isFinite(Number(value));
}

function sumOrNull(rows, key) {
  if (!Array.isArray(rows) || !rows.length) return null;
  let found = false;
  let total = 0;
  for (const row of rows) {
    const val = row?.[key];
    if (isFiniteNumber(val)) {
      found = true;
      total += Number(val);
    }
  }
  return found ? total : null;
}

function pickKpi(summary, keys, fallback) {
  const sources = [summary?.kpis, summary].filter((s) => s && typeof s === "object");
  for (const src of sources) {
    for (const key of keys) {
      if (Object.prototype.hasOwnProperty.call(src, key)) {
        const val = src[key];
        return isFiniteNumber(val) ? Number(val) : null;
      }
    }
  }
  return isFiniteNumber(fallback) ? Number(fallback) : null;
}

function extractOps(payload) {
  if (Array.isArray(payload?.operations)) return payload.operations;
  if (Array.isArray(payload?.items)) return payload.items;
  return [];
}

/** The caption of a balance card: when it was taken and what period it has accrued over. */
export function balanceCaption(b, t) {
  const parts = [`${t("finance.asOf")} ${formatAsOf(b.as_of)}`];
  if (b.last_payout_day) parts.push(`${t("finance.sincePayout")} ${ruDate(b.last_payout_day)}`);
  else if (b.marketplace === "wb") parts.push(t("finance.wbBalanceHint"));
  if (b.for_withdraw !== null && b.for_withdraw !== undefined) parts.push(`${t("finance.forWithdraw")}: ${moneyFmt(b.for_withdraw)}`);
  return parts.join(" · ");
}

function extractPayoutOrders(summary) {
  const list = summary?.payout_orders ?? summary?.payouts;
  return Array.isArray(list) ? list : [];
}

function extractBonusSummary(summary) {
  const raw = summary?.bonus_movements ?? summary?.bonuses ?? null;
  if (!raw) return null;
  if (Array.isArray(raw)) {
    const accrued = sumOrNull(raw, "accrued_rub");
    const netted = sumOrNull(raw, "netted_rub");
    const balance = sumOrNull(raw, "balance_rub");
    return {
      accrued_rub: accrued,
      netted_rub: netted,
      balance_rub: balance ?? (accrued !== null || netted !== null ? (accrued || 0) - (netted || 0) : null),
      items: raw,
    };
  }
  if (typeof raw === "object") {
    if (raw.available === false) return null;
    const items = Array.isArray(raw.items) ? raw.items : [];
    const accruedBucket = raw.confirmed_accrual?.amount_rub;
    const nettedBucket = raw.confirmed_netting?.amount_rub;
    const diffRub = raw.netting_vs_services_diff?.diff_rub;
    const byDate = Array.isArray(raw.netting_vs_services_diff?.by_date) ? raw.netting_vs_services_diff.by_date : [];
    const accrued = isFiniteNumber(raw.accrued_rub)
      ? Number(raw.accrued_rub)
      : isFiniteNumber(accruedBucket)
        ? Number(accruedBucket)
        : sumOrNull(items, "accrued_rub");
    const netted = isFiniteNumber(raw.netted_rub)
      ? Number(raw.netted_rub)
      : isFiniteNumber(nettedBucket)
        ? Number(nettedBucket)
        : sumOrNull(items, "netted_rub");
    const balance = isFiniteNumber(raw.balance_rub)
      ? Number(raw.balance_rub)
      : isFiniteNumber(diffRub)
        ? Number(diffRub)
        : null;
    return {
      accrued_rub: accrued,
      netted_rub: netted,
      balance_rub: balance,
      items: items.length ? items : byDate.map((d) => ({
        day: d?.date ?? d?.day ?? "",
        marketplace: "ym",
        movement_type: Array.isArray(d?.bonus_statuses) ? d.bonus_statuses.join(", ") : "",
        accrued_rub: null,
        netted_rub: d?.bonus_netting_rub ?? null,
        balance_rub: d?.diff_rub ?? null,
        description: d?.reason ?? "",
      })),
    };
  }
  return null;
}

export default function Finance() {
  const { t, lang } = useI18n();
  const { searchParams, query, period, dateFrom, dateTo, marketplace, accountId } = usePageFilters();
  const [state, setState] = useState({ loading: true, daily: [], balance: [], pnlMeta: null, summary: null, error: "" });
  const [syncNotice, setSyncNotice] = useState("");
  const [exporting, setExporting] = useState(false);
  const [exportError, setExportError] = useState("");
  const [drilldown, setDrilldown] = useState(null);
  const [drillOps, setDrillOps] = useState([]);
  const [drillLoading, setDrillLoading] = useState(false);
  const [drillError, setDrillError] = useState("");

  useEffect(() => {
    let cancelled = false;
    setState((s) => ({ ...s, loading: true, error: "" }));
    Promise.all([
      requestAll("/api/v1/finance/daily", { query }),
      requestAll("/api/v1/finance/balance", { query: { marketplace, account_id: accountId } }),
      safeCall(() => request("/api/v1/pnl/daily", { query, admin: true })),
      safeCall(() => request("/api/v1/finance/summary", { query })),
    ])
      .then(([daily, balance, pnlRes, summaryRes]) => {
        if (!cancelled) {
          setState({
            loading: false,
            daily: daily.items || [],
            balance: balance.items || [],
            pnlMeta: pnlRes.ok ? pnlRes.data : null,
            summary: summaryRes.ok ? summaryRes.data : null,
            error: "",
          });
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setState({ loading: false, daily: [], balance: [], pnlMeta: null, summary: null, error: err.message });
        }
      });
    return () => { cancelled = true; };
  }, [searchParams]);

  const closeDrilldown = useCallback(() => {
    setDrilldown(null);
    setDrillOps([]);
    setDrillError("");
  }, []);

  useEffect(() => {
    if (!drilldown) return undefined;
    const onKeyDown = (e) => {
      if (e.key === "Escape") closeDrilldown();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [drilldown, closeDrilldown]);

  if (state.loading) return <Spinner />;
  if (state.error) return <div className="rounded-xl border border-[var(--color-error)]/30 bg-[var(--color-error-container)] p-4 text-sm text-[var(--color-error)]">{state.error}</div>;

  const { daily, balance, pnlMeta, summary } = state;
  const financeStatus = summary?.finance_status || pnlMeta?.finance_status || "complete";
  const financeComplete = financeStatus === "complete";
  const bridge = summary?.reconciliation_bridge || pnlMeta?.reconciliation_bridge;
  const payoutOrders = extractPayoutOrders(summary);
  const bonusSummary = extractBonusSummary(summary);
  const summaryServices = Array.isArray(summary?.services) ? summary.services : [];
  const summaryReconciliation = Array.isArray(summary?.reconciliation)
    ? summary.reconciliation
    : Array.isArray(summary?.agent_reconciliation?.months)
      ? summary.agent_reconciliation.months
      : [];
  const hasSummaryData = Boolean(
    summary && (
      summary.kpis
      || payoutOrders.length
      || bonusSummary
      || summaryServices.length
      || summaryReconciliation.length
    )
  );

  const moneyOrNoData = (value) => (isFiniteNumber(value) ? moneyFmt(value) : t("common.noData"));

  const triggerFinanceSync = async () => {
    setSyncNotice("Запуск дозагрузки финансовых данных...");
    const res = await safeCall(() =>
      request("/api/v1/sync/run", {
        method: "POST",
        body: { marketplace: marketplace || "all", datasets: ["finance"], date_from: dateFrom, date_to: dateTo },
      })
    );
    setSyncNotice(res.ok ? "Задача дозагрузки финансового отчёта поставлена в очередь." : `Ошибка запуска: ${res.error}`);
  };

  if (!daily.length && !balance.length && !hasSummaryData && financeComplete) return <EmptyState message={t("finance.empty")} />;

  const byMarketplace = (mp) => daily.filter((r) => r.marketplace === mp);
  const columns = MARKETPLACES.filter((mp) => byMarketplace(mp).length);
  const payoutsKnown = (rows) => rows.some((r) => r.payouts !== null && r.payouts !== undefined);
  const dailyNetAccrued = sumOrNull(daily, "net_accrued");
  const dailyPayoutsRaw = sumOrNull(daily, "payouts");
  const dailyPayoutsPaid = dailyPayoutsRaw !== null ? -dailyPayoutsRaw : null;
  const balanceTotalFallback = balance.length ? sumOrNull(balance, "balance") : null;
  const pnlProfitBeforeTaxFallback = isFiniteNumber(pnlMeta?.total?.profit_before_tax)
    ? Number(pnlMeta.total.profit_before_tax)
    : isFiniteNumber(pnlMeta?.profit_before_tax_rub)
      ? Number(pnlMeta.profit_before_tax_rub)
      : null;

  const accruedToTransfer = pickKpi(summary, ["accrued_to_transfer_rub", "accrued_to_transfer", "net_accrued_rub", "net_accrued"], dailyNetAccrued);
  const paidOut = pickKpi(summary, ["paid_out_rub", "transferred_rub", "payouts_rub", "payouts"], dailyPayoutsPaid);
  const debtChange = pickKpi(
    summary,
    ["debt_delta_rub", "debt_delta", "debt_change_rub", "debt_change", "balance_change_rub"],
    accruedToTransfer !== null && paidOut !== null ? accruedToTransfer - paidOut : null
  );
  const balanceToReceive = pickKpi(summary, ["balance_to_receive_rub", "balance_to_receive", "closing_balance_rub", "balance_rub"], balanceTotalFallback);
  const profitBeforeTax = pickKpi(summary, ["profit_before_tax_rub", "profit_before_tax"], pnlProfitBeforeTaxFallback);

  const wbPresent =
    marketplace === "wb"
    || (!marketplace && (
      byMarketplace("wb").length > 0
      || balance.some((b) => b.marketplace === "wb")
      || (Array.isArray(summary?.marketplaces) && summary.marketplaces.includes("wb"))
    ));
  const showWbNote = marketplace !== "ym" && marketplace !== "ozon" && wbPresent;

  const ymPresent =
    marketplace === "ym"
    || (!marketplace && (
      byMarketplace("ym").length > 0
      || balance.some((b) => b.marketplace === "ym")
      || (Array.isArray(summary?.marketplaces) && summary.marketplaces.includes("ym"))
    ));
  const showBonusSummary = Boolean(
    bonusSummary && (ymPresent || bonusSummary.items.length > 0 || isFiniteNumber(bonusSummary.accrued_rub) || isFiniteNumber(bonusSummary.netted_rub))
  );

  const payoutsLabel = marketplace === "ym" ? t("finance.transferredYm") : t("finance.payouts");
  const payoutsHint = marketplace === "ym"
    ? t("finance.payoutsHintYm")
    : marketplace === "ozon"
      ? (lang === "en" ? "transferred to the bank account in the period" : "переведено на счёт за период")
      : marketplace === "wb"
        ? (isFiniteNumber(paidOut)
          ? (lang === "en" ? "transferred in the period per WB data" : "переведено за период по данным WB")
          : (lang === "en" ? "WB does not publish payout history" : "WB не отдаёт историю выплат"))
        : t("finance.payoutsHintAll");

  const openOperations = async (title, extraQuery = {}) => {
    setDrilldown({ title, extraQuery });
    setDrillLoading(true);
    setDrillError("");
    setDrillOps([]);
    const res = await safeCall(() =>
      request("/api/v1/finance/operations", {
        query: {
          ...query,
          limit: 500,
          ...extraQuery,
        },
      })
    );
    if (res.ok) {
      setDrillOps(extractOps(res.data));
    } else {
      setDrillError(res.error || t("common.error"));
    }
    setDrillLoading(false);
  };

  const exportMultiSheet = async () => {
    if (exporting) return;
    setExporting(true);
    setExportError("");
    try {
      const opsRes = await safeCall(() =>
        request("/api/v1/finance/operations", {
          query: { ...query, limit: 5000 },
        })
      );
      const operations = opsRes.ok ? extractOps(opsRes.data) : [];

      const summaryColumns = [
        { label: t("finance.item"), type: "text", width: 42 },
        ...columns.map((mp) => ({ label: marketplaceName(mp), type: "money", width: 16 })),
        { label: t("finance.total"), type: "money", width: 18 },
        { label: "Примечание", type: "text", width: 34 },
      ];
      const padMp = (val, note = "") => [...columns.map(() => null), isFiniteNumber(val) ? Number(val) : null, note];
      const categoryLine = (label, key) => [
        label,
        ...columns.map((mp) => sumOrNull(byMarketplace(mp), key)),
        sumOrNull(daily, key),
        "",
      ];
      const summaryRows = [
        [t("finance.accruedToTransfer"), ...padMp(accruedToTransfer, isFiniteNumber(accruedToTransfer) ? period : t("common.noData"))],
        [payoutsLabel, ...padMp(paidOut, isFiniteNumber(paidOut) ? period : t("common.noData"))],
        [t("finance.debtChange"), ...padMp(debtChange, isFiniteNumber(debtChange) ? period : t("common.noData"))],
        [t("finance.balanceToReceive"), ...padMp(balanceToReceive, isFiniteNumber(balanceToReceive) ? "" : t("common.noData"))],
        [t("finance.profitBeforeTax"), ...padMp(profitBeforeTax, isFiniteNumber(profitBeforeTax) ? period : t("common.noData"))],
        ...balance.map((b) => [
          `${t("finance.balance")} ${marketplaceName(b.marketplace)}${b.account_id ? ` (${b.account_id})` : ""}`,
          ...columns.map((mp) => (mp === b.marketplace && isFiniteNumber(b.balance) ? Number(b.balance) : null)),
          isFiniteNumber(b.balance) ? Number(b.balance) : null,
          balanceCaption(b, t),
        ]),
        ...CATEGORIES.map((c) => categoryLine(t(`finance.categories.${c}`), c)),
        categoryLine(t("finance.netAccrued"), "net_accrued"),
        [
          t("finance.payouts"),
          ...columns.map((mp) => {
            const rows = byMarketplace(mp);
            return payoutsKnown(rows) ? -sum(rows, "payouts") : null;
          }),
          dailyPayoutsPaid,
          "",
        ],
      ];

      const operationsColumns = [
        { label: "Дата", type: "date", width: 14 },
        { label: "Площадка", type: "text", width: 16 },
        { label: "Магазин", type: "text", width: 20 },
        { label: "Номер заказа", type: "text", width: 22 },
        { label: "Артикул продавца", type: "text", width: 22 },
        { label: "SKU", type: "text", width: 18 },
        { label: "Источник", type: "text", width: 20 },
        { label: "ID операции", type: "text", width: 24 },
        { label: "Тип", type: "text", width: 28 },
        { label: "Категория", type: "text", width: 22 },
        { label: "Сумма со знаком", type: "money", width: 18 },
        { label: "Основание привязки", type: "text", width: 28 },
        { label: "Статус заказа", type: "text", width: 18 },
        { label: "ID позиции", type: "text", width: 20 },
        { label: "Первичный ключ события", type: "text", width: 32 },
        { label: "Ссылка на сторно", type: "text", width: 24 },
      ];
      const operationsRows = operations.map((op) => [
        op?.day ?? op?.event_date ?? "",
        op?.marketplace ? marketplaceName(op.marketplace) : "",
        asText(op?.account_id ?? op?.shop_name ?? ""),
        asText(op?.order_id ?? op?.order_number ?? op?.posting_number ?? ""),
        asText(op?.offer_id ?? ""),
        asText(op?.sku ?? ""),
        asText(op?.source ?? ""),
        asText(op?.operation_id ?? ""),
        asText(op?.operation_type ?? ""),
        asText(op?.category ?? op?.service_category ?? ""),
        isFiniteNumber(op?.amount_rub ?? op?.amount) ? Number(op?.amount_rub ?? op?.amount) : null,
        asText(op?.attribution_basis ?? op?.binding_reason ?? op?.allocation_basis ?? ""),
        asText(op?.order_status ?? op?.status ?? ""),
        asText(op?.item_id ?? op?.order_item_id ?? ""),
        asText(op?.event_pk ?? op?.event_key ?? ""),
        asText(op?.reversal_ref ?? op?.storno_ref ?? ""),
      ]);

      const payoutsColumns = [
        { label: "Дата выплаты", type: "date", width: 14 },
        { label: "Площадка", type: "text", width: 16 },
        { label: "Магазин", type: "text", width: 20 },
        { label: "№ платёжного документа", type: "text", width: 26 },
        { label: "Сумма", type: "money", width: 18 },
        { label: "Кол-во строк", type: "integer", width: 14 },
        { label: "Статус", type: "text", width: 18 },
        { label: "Комментарий", type: "text", width: 30 },
      ];
      const payoutsRows = payoutOrders.map((p) => [
        p?.bank_order_date ?? p?.payout_date ?? p?.day ?? p?.date ?? "",
        p?.marketplace ? marketplaceName(p.marketplace) : "",
        asText(p?.account_id ?? ""),
        asText(p?.bank_order_id ?? p?.payment_order_id ?? p?.payout_id ?? p?.document_number ?? p?.order_number ?? ""),
        isFiniteNumber(p?.amount_rub ?? p?.amount) ? Number(p.amount_rub ?? p.amount) : null,
        isFiniteNumber(p?.transaction_count ?? p?.orders_count ?? p?.rows_count ?? p?.items_count) ? Number(p.transaction_count ?? p.orders_count ?? p.rows_count ?? p.items_count) : null,
        asText(p?.status ?? ""),
        asText(p?.comment ?? p?.note ?? ""),
      ]);

      const notApplicableMpLabel = marketplace
        ? marketplaceName(marketplace)
        : (columns.length ? columns.map(marketplaceName).join(", ") : "Все");

      const bonusesColumns = [
        { label: "Дата", type: "date", width: 14 },
        { label: "Площадка", type: "text", width: 16 },
        { label: "Магазин", type: "text", width: 20 },
        { label: "Номер заказа", type: "text", width: 22 },
        { label: "Тип движения", type: "text", width: 24 },
        { label: "Начислено баллов", type: "money", width: 18 },
        { label: "Зачтено баллов", type: "money", width: 18 },
        { label: "Сальдо", type: "money", width: 18 },
        { label: "Описание", type: "text", width: 34 },
      ];
      const bonusesRows = bonusSummary?.items?.length
        ? bonusSummary.items.map((b) => [
            b?.day ?? b?.event_date ?? "",
            b?.marketplace ? marketplaceName(b.marketplace) : "",
            asText(b?.account_id ?? ""),
            asText(b?.order_id ?? ""),
            asText(b?.movement_type ?? b?.type ?? ""),
            isFiniteNumber(b?.accrued_rub) ? Number(b.accrued_rub) : null,
            isFiniteNumber(b?.netted_rub) ? Number(b.netted_rub) : null,
            isFiniteNumber(b?.balance_rub) ? Number(b.balance_rub) : null,
            asText(b?.description ?? b?.note ?? ""),
          ])
        : showBonusSummary
          ? [[
              dateTo,
              ymPresent ? marketplaceName("ym") : "",
              asText(accountId),
              "",
              "Итого за период",
              bonusSummary.accrued_rub,
              bonusSummary.netted_rub,
              bonusSummary.balance_rub,
              period,
            ]]
          : !ymPresent
            ? [[
                "",
                notApplicableMpLabel,
                asText(accountId),
                "",
                "Не применимо",
                null,
                null,
                null,
                "Не применимо для данной площадки",
              ]]
            : [];

      const servicesColumns = [
        { label: "Дата", type: "date", width: 14 },
        { label: "Площадка", type: "text", width: 16 },
        { label: "Магазин", type: "text", width: 20 },
        { label: "Категория услуги", type: "text", width: 26 },
        { label: "Наименование услуги", type: "text", width: 34 },
        { label: "Номер заказа", type: "text", width: 22 },
        { label: "Артикул / SKU", type: "text", width: 20 },
        { label: "Сумма со знаком", type: "money", width: 18 },
        { label: "Источник", type: "text", width: 20 },
      ];
      const servicesRows = summaryServices.length
        ? summaryServices.map((s) => [
            s?.day ?? s?.event_date ?? "",
            s?.marketplace ? marketplaceName(s.marketplace) : "",
            asText(s?.account_id ?? ""),
            asText(s?.category ?? s?.service_category ?? ""),
            asText(s?.service_name ?? s?.name ?? s?.description ?? ""),
            asText(s?.order_id ?? ""),
            asText(s?.offer_id ?? s?.sku ?? ""),
            isFiniteNumber(s?.amount_rub ?? s?.amount) ? Number(s.amount_rub ?? s.amount) : null,
            asText(s?.source ?? ""),
          ])
        : CATEGORIES.flatMap((cat) =>
            columns.map((mp) => {
              const amount = sumOrNull(byMarketplace(mp), cat);
              if (amount === null || amount === 0) return null;
              return [
                dateTo,
                marketplaceName(mp),
                asText(accountId),
                cat,
                t(`finance.categories.${cat}`),
                "",
                "",
                amount,
                "finance_daily",
              ];
            }).filter(Boolean)
          );

      const reconciliationColumns = [
        { label: "Показатель", type: "text", width: 36 },
        { label: "Площадка", type: "text", width: 16 },
        { label: "По отчёту МП", type: "money", width: 18 },
        { label: "По операциям / BormoStats", type: "money", width: 22 },
        { label: "Разница", type: "money", width: 18 },
        { label: "Статус", type: "text", width: 20 },
        { label: "Комментарий", type: "text", width: 36 },
      ];
      const reconciliationRows = summaryReconciliation.length
        ? summaryReconciliation.map((rec) => [
            asText(rec?.metric ?? rec?.label ?? rec?.name ?? (rec?.period_month ? `Отчёт агента ${rec.period_month}` : "")),
            rec?.marketplace ? marketplaceName(rec.marketplace) : (marketplace ? marketplaceName(marketplace) : (rec?.period_month ? marketplaceName("ym") : "Все")),
            isFiniteNumber(rec?.agent_total_rub ?? rec?.mp_amount_rub ?? rec?.report_amount ?? rec?.source_amount) ? Number(rec?.agent_total_rub ?? rec?.mp_amount_rub ?? rec?.report_amount ?? rec?.source_amount) : null,
            isFiniteNumber(rec?.ledger_total_rub ?? rec?.bormostats_amount_rub ?? rec?.calculated_amount ?? rec?.internal_amount) ? Number(rec?.ledger_total_rub ?? rec?.bormostats_amount_rub ?? rec?.calculated_amount ?? rec?.internal_amount) : null,
            isFiniteNumber(rec?.diff_rub ?? rec?.delta_rub ?? rec?.delta ?? rec?.diff) ? Number(rec?.diff_rub ?? rec?.delta_rub ?? rec?.delta ?? rec?.diff) : null,
            asText(rec?.status ?? ""),
            asText(rec?.comment ?? rec?.note ?? rec?.reason ?? ""),
          ])
        : bridge
          ? [
              ["Продажи (брутто)", marketplace ? marketplaceName(marketplace) : "Все", isFiniteNumber(bridge.sales_gross_rub) ? Number(bridge.sales_gross_rub) : null, null, null, financeStatus, ""],
              ["Возвраты", marketplace ? marketplaceName(marketplace) : "Все", isFiniteNumber(bridge.returns_rub) ? -Number(bridge.returns_rub) : null, null, null, financeStatus, ""],
              ["Комиссия и удержания", marketplace ? marketplaceName(marketplace) : "Все", isFiniteNumber(bridge.commission_and_fees_rub) ? -Number(bridge.commission_and_fees_rub) : null, null, null, financeStatus, ""],
              ["Начислено к выплате", marketplace ? marketplaceName(marketplace) : "Все", isFiniteNumber(bridge.net_accrued_rub) ? Number(bridge.net_accrued_rub) : null, dailyNetAccrued, isFiniteNumber(bridge.net_accrued_rub) && dailyNetAccrued !== null ? Number(bridge.net_accrued_rub) - dailyNetAccrued : null, financeStatus, ""],
            ]
          : !ymPresent
            ? [[
                "Не применимо для данной площадки",
                notApplicableMpLabel,
                null,
                null,
                null,
                "—",
                "",
              ]]
            : [];

      downloadMultiSheetXlsx(`Финансы ${periodLabel(dateFrom, dateTo)}`, [
        { name: t("finance.sheets.summary"), columns: summaryColumns, rows: summaryRows },
        { name: t("finance.sheets.operations"), columns: operationsColumns, rows: operationsRows },
        { name: t("finance.sheets.payouts"), columns: payoutsColumns, rows: payoutsRows },
        { name: t("finance.sheets.bonuses"), columns: bonusesColumns, rows: bonusesRows },
        { name: t("finance.sheets.services"), columns: servicesColumns, rows: servicesRows },
        { name: t("finance.sheets.reconciliation"), columns: reconciliationColumns, rows: reconciliationRows },
      ]);
    } catch (err) {
      setExportError(String(err?.message || err));
    } finally {
      setExporting(false);
    }
  };

  return (
    <div className="space-y-4">
      {!financeComplete && (
        <div className="rounded-xl border border-amber-300 bg-amber-50 p-4 text-sm text-amber-900 space-y-2">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p className="font-semibold">
              Статус финансовых данных: {financeStatus === "rate_limited" ? (marketplace === "ym" ? "Ожидание лимита API (HTTP 420)" : marketplace ? "Ожидание лимита API (HTTP 429)" : "Ожидание лимита API") : financeStatus === "partial" ? "Загружены частично" : "Не загружены за период"}
            </p>
            <button data-tour="syncFinance"
              type="button"
              onClick={triggerFinanceSync}
              className="rounded-lg border border-amber-400 bg-white px-3 py-1.5 text-xs font-medium hover:bg-amber-100"
            >
              Дозагрузить финансовые данные
            </button>
          </div>
          <p>{summary?.finance_error_message || pnlMeta?.finance_error_message || "Финансовый отчёт за выбранный период отсутствует или загружен частично."}</p>
          {(summary?.last_complete_import_at || summary?.last_finance_report_at || pnlMeta?.last_finance_report_at) && (
            <p className="text-xs">Последний успешный финансовый отчёт: {summary?.last_complete_import_at || summary?.last_finance_report_at || pnlMeta?.last_finance_report_at}</p>
          )}
          {syncNotice && <p className="text-xs font-medium">{syncNotice}</p>}
        </div>
      )}

      {exportError && (
        <p role="alert" className="rounded-xl border border-red-300 bg-red-50 p-3 text-sm text-red-800">{exportError}</p>
      )}

      {bridge && (
        <div className="md3-card-elevated p-4 text-sm space-y-2">
          <h3 data-tour="bridge" className="font-semibold">Мост сверки (Продажи → Возвраты → Комиссия и удержания → Начислено к выплате)</h3>
          <div className="grid grid-cols-2 md:grid-cols-4 gap-3 font-mono text-xs">
            <div><span className="block text-[var(--color-on-surface-variant)]">Продажи (брутто)</span><span>{moneyOrNoData(bridge.sales_gross_rub)}</span></div>
            <div><span className="block text-[var(--color-on-surface-variant)]">Возвраты</span><span>{isFiniteNumber(bridge.returns_rub) ? `−${moneyFmt(bridge.returns_rub)}` : t("common.noData")}</span></div>
            <div><span className="block text-[var(--color-on-surface-variant)]">Комиссия и удержания</span><span>{isFiniteNumber(bridge.commission_and_fees_rub) ? `−${moneyFmt(bridge.commission_and_fees_rub)}` : t("common.noData")}</span></div>
            <div><span className="block text-[var(--color-on-surface-variant)]">Начислено к выплате</span><span>{bridge.net_accrued_rub != null ? moneyFmt(bridge.net_accrued_rub) : "Ожидает фин. отчёт"}</span></div>
          </div>
        </div>
      )}

      <div className="grid grid-cols-2 md:grid-cols-3 xl:grid-cols-5 gap-3">
        <MetricCard
          label={t("finance.accruedToTransfer")}
          value={moneyOrNoData(accruedToTransfer)}
          subvalue={`${t("finance.netAccruedHint")}; ${period}`}
          accent={isFiniteNumber(accruedToTransfer) ? "success" : undefined}
        />
        <MetricCard
          label={payoutsLabel}
          value={moneyOrNoData(paidOut)}
          subvalue={`${payoutsHint}; ${period}`}
        />
        <MetricCard
          label={t("finance.debtChange")}
          value={moneyOrNoData(debtChange)}
          subvalue={isFiniteNumber(debtChange) ? period : t("common.noData")}
        />
        <MetricCard
          label={t("finance.balanceToReceive")}
          value={moneyOrNoData(balanceToReceive)}
          subvalue={balance.length ? `${balance.length} ${t("common.account").toLowerCase()}` : t("common.noData")}
          accent={isFiniteNumber(balanceToReceive) ? "blue" : undefined}
        />
        <MetricCard
          label={t("finance.profitBeforeTax")}
          value={moneyOrNoData(profitBeforeTax)}
          subvalue={isFiniteNumber(profitBeforeTax) ? period : t("common.noData")}
          accent={isFiniteNumber(profitBeforeTax) ? (profitBeforeTax < 0 ? "error" : "success") : undefined}
        />
      </div>

      {balance.length > 0 && (
        <div data-tour="balance" className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3">
          {balance.map((b) => (
            <MetricCard
              key={`${b.marketplace}|${b.account_id}`}
              label={`${t("finance.balance")} ${marketplaceName(b.marketplace)}${b.account_id ? ` · ${b.account_id}` : ""}`}
              value={moneyOrNoData(b.balance)}
              subvalue={balanceCaption(b, t)}
              accent="success"
            />
          ))}
        </div>
      )}

      {showBonusSummary && (
        <section className="md3-card-elevated p-4 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 className="text-sm font-semibold text-[var(--color-on-surface)]">{t("finance.bonusSummaryTitle")}</h3>
            <button
              type="button"
              onClick={() => openOperations(t("finance.bonusSummaryTitle"), { category: "bonuses" })}
              className="px-3 py-1.5 rounded-full border border-[var(--color-outline-variant)] text-xs font-medium hover:bg-[var(--color-surface-container)]"
            >
              {t("finance.allOperations")}
            </button>
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-3 text-sm">
            <div className="rounded-lg bg-[var(--color-surface-container-low)] p-3">
              <div className="text-xs text-[var(--color-on-surface-variant)]">{t("finance.bonusAccrued")}</div>
              <div className="mt-1 font-mono font-semibold">{moneyOrNoData(bonusSummary.accrued_rub)}</div>
            </div>
            <div className="rounded-lg bg-[var(--color-surface-container-low)] p-3">
              <div className="text-xs text-[var(--color-on-surface-variant)]">{t("finance.bonusNetted")}</div>
              <div className="mt-1 font-mono font-semibold">{moneyOrNoData(bonusSummary.netted_rub)}</div>
            </div>
            <div className="rounded-lg bg-[var(--color-surface-container-low)] p-3">
              <div className="text-xs text-[var(--color-on-surface-variant)]">{t("finance.bonusBalance")}</div>
              <div className="mt-1 font-mono font-semibold">{moneyOrNoData(bonusSummary.balance_rub)}</div>
            </div>
          </div>
        </section>
      )}

      {(payoutOrders.length > 0 || (summary && ("payout_orders" in summary || "payouts" in summary))) && (
        <section className="md3-card-elevated p-4 overflow-x-auto">
          <div className="flex flex-wrap items-center justify-between gap-2 mb-3">
            <h3 className="text-sm font-semibold text-[var(--color-on-surface)]">{t("finance.payoutOrdersTitle")}</h3>
          </div>
          {payoutOrders.length > 0 ? (
            <table className="w-full text-sm">
              <thead>
                <tr className="text-[var(--color-on-surface-variant)] border-b border-[var(--color-outline-variant)]">
                  <th className="text-left py-2 pr-3 font-medium">Дата</th>
                  <th className="text-left py-2 px-3 font-medium">{t("common.marketplace")}</th>
                  <th className="text-left py-2 px-3 font-medium">{t("common.account")}</th>
                  <th className="text-left py-2 px-3 font-medium">№ документа</th>
                  <th className="text-right py-2 px-3 font-medium">Сумма</th>
                  <th className="text-right py-2 px-3 font-medium">Строк</th>
                  <th className="text-left py-2 pl-3 font-medium">Статус</th>
                </tr>
              </thead>
              <tbody>
                {payoutOrders.map((p, idx) => {
                  const docId = p?.bank_order_id ?? p?.payment_order_id ?? p?.payout_id ?? p?.document_number ?? p?.order_number ?? "";
                  const amt = p?.amount_rub ?? p?.amount;
                  const rowsCount = p?.transaction_count ?? p?.orders_count ?? p?.rows_count ?? p?.items_count;
                  return (
                    <tr
                      key={`${p?.marketplace || ""}:${p?.account_id || ""}:${docId || idx}`}
                      onClick={() => openOperations(
                        `${t("finance.payoutOrdersTitle")}${docId ? ` · ${docId}` : ""}`,
                        {
                          ...(docId ? { payout_id: docId } : {}),
                          ...(p?.marketplace ? { marketplace: p.marketplace } : {}),
                          ...(p?.account_id ? { account_id: p.account_id } : {}),
                        }
                      )}
                      className="border-b border-[var(--color-outline-variant)]/50 cursor-pointer hover:bg-[var(--color-surface-container)]/60 transition-colors"
                    >
                      <td className="py-2 pr-3 font-mono whitespace-nowrap">{ruDate(p?.bank_order_date ?? p?.payout_date ?? p?.day ?? p?.date ?? "") || "—"}</td>
                      <td className="py-2 px-3 whitespace-nowrap">{p?.marketplace ? marketplaceName(p.marketplace) : "—"}</td>
                      <td className="py-2 px-3 font-mono whitespace-nowrap">{p?.account_id || "—"}</td>
                      <td className="py-2 px-3 font-mono whitespace-nowrap">{docId || "—"}</td>
                      <td className="py-2 px-3 text-right font-mono whitespace-nowrap">{moneyOrNoData(amt)}</td>
                      <td className="py-2 px-3 text-right font-mono whitespace-nowrap">{isFiniteNumber(rowsCount) ? Number(rowsCount).toLocaleString("ru-RU") : "—"}</td>
                      <td className="py-2 pl-3 whitespace-nowrap">{p?.status || "—"}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          ) : (
            <p className="text-xs text-[var(--color-on-surface-variant)]">{t("finance.payoutOrdersEmpty")}</p>
          )}
        </section>
      )}

      <section className="md3-card-elevated p-4 overflow-x-auto">
        <div className="flex flex-wrap items-start justify-between gap-2 mb-3">
          <div>
            <h3 data-tour="breakdown" className="text-sm font-semibold text-[var(--color-on-surface)] mb-1">{t("finance.breakdown")} {period}</h3>
            <p className="text-xs text-[var(--color-on-surface-variant)]">{t("finance.breakdownHint")}</p>
          </div>
          <div className="flex flex-wrap gap-2">
            <button
              type="button"
              onClick={() => openOperations(t("finance.allOperations"))}
              className="px-3 py-1.5 rounded-full border border-[var(--color-outline-variant)] text-sm font-medium hover:bg-[var(--color-surface-container)] focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]"
            >
              {t("finance.allOperations")}
            </button>
            <button data-tour="breakdownExport"
              type="button"
              disabled={exporting}
              onClick={exportMultiSheet}
              className="flex items-center gap-1 px-3 py-1.5 rounded-full border border-[var(--color-outline-variant)] text-sm font-medium hover:bg-[var(--color-surface-container)] disabled:opacity-60 focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]"
            >
              <FileXls size={16} aria-hidden="true" /> {exporting ? t("finance.exporting") : t("table.excel")}
            </button>
          </div>
        </div>
        <table className="w-full text-sm">
          <thead>
            <tr className="text-[var(--color-on-surface-variant)] border-b border-[var(--color-outline-variant)]">
              <th className="text-left py-2 pr-4 font-medium" />
              {columns.map((mp) => <th key={mp} className="text-right py-2 px-3 font-medium">{marketplaceName(mp)}</th>)}
              <th className="text-right py-2 pl-3 font-medium">{t("finance.total")}</th>
            </tr>
          </thead>
          <tbody>
            {CATEGORIES.map((category) => (
              <tr
                key={category}
                onClick={() => openOperations(t(`finance.categories.${category}`), { category })}
                className="border-b border-[var(--color-outline-variant)]/50 cursor-pointer hover:bg-[var(--color-surface-container)]/60 transition-colors"
              >
                <td className="py-1.5 pr-4">{t(`finance.categories.${category}`)}</td>
                {columns.map((mp) => <td key={mp} className="text-right py-1.5 px-3 font-mono whitespace-nowrap">{moneyOrNoData(sumOrNull(byMarketplace(mp), category))}</td>)}
                <td className="text-right py-1.5 pl-3 font-mono whitespace-nowrap">{moneyOrNoData(sumOrNull(daily, category))}</td>
              </tr>
            ))}
            <tr className="font-semibold">
              <td className="py-2 pr-4">{t("finance.netAccrued")}</td>
              {columns.map((mp) => <td key={mp} className="text-right py-2 px-3 font-mono whitespace-nowrap">{moneyOrNoData(sumOrNull(byMarketplace(mp), "net_accrued"))}</td>)}
              <td className="text-right py-2 pl-3 font-mono whitespace-nowrap">{moneyOrNoData(dailyNetAccrued)}</td>
            </tr>
            <tr className="text-[var(--color-on-surface-variant)]">
              <td className="py-1.5 pr-4">{t("finance.payouts")}</td>
              {columns.map((mp) => {
                const rows = byMarketplace(mp);
                return <td key={mp} className="text-right py-1.5 px-3 font-mono whitespace-nowrap">{payoutsKnown(rows) ? moneyFmt(-sum(rows, "payouts")) : "—"}</td>;
              })}
              <td className="text-right py-1.5 pl-3 font-mono whitespace-nowrap">{moneyOrNoData(dailyPayoutsPaid)}</td>
            </tr>
          </tbody>
        </table>
        {showWbNote && <p className="text-xs text-[var(--color-on-surface-variant)] mt-3">{t("finance.wbNote")}</p>}
      </section>

      <AreaChartCard title={`${t("finance.netByDay")} ${period}`} data={groupSeries(daily, "day", "net_accrued")} dataKey="value" name={t("finance.netAccrued")} color="var(--color-success)" currency />

      <section className="md3-card-elevated p-4">
        <h3 data-tour="daily" className="text-sm font-semibold text-[var(--color-on-surface)] mb-3">{t("finance.daily")} {period}</h3>
        <DataTable
          rows={daily}
          exportName={`Финансы по дням ${periodLabel(dateFrom, dateTo)}`}
          minWidth={1100}
          columns={[
            "day",
            "marketplace",
            ...((() => {
              const byMp = {};
              for (const r of daily) {
                if (!r.marketplace || !r.account_id) continue;
                (byMp[r.marketplace] ??= new Set()).add(r.account_id);
              }
              return Object.values(byMp).some((s) => s.size > 1) ? ["account_id"] : [];
            })()),
            "sales", "returns", "commission", "acquiring", "logistics", "reverse_logistics", "storage",
            "acceptance", "penalties", "other", "net_accrued",
            // stored as a withdrawal (negative); shown as the amount paid out, as in the cards
            { key: "payouts", type: "money", value: (r) => (r.payouts === null || r.payouts === undefined ? null : -r.payouts) },
            "closing_balance", "for_withdraw",
          ]}
        />
      </section>

      {drilldown && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label={t("finance.operationsTitle")}
          onClick={(e) => { if (e.target === e.currentTarget) closeDrilldown(); }}
          className="fixed inset-0 z-50 bg-black/40 flex items-center justify-center p-4"
        >
          <div className="bg-[var(--color-surface)] text-[var(--color-on-surface)] rounded-xl max-w-6xl w-full max-h-[85vh] flex flex-col p-4 space-y-3 shadow-xl border border-[var(--color-outline-variant)]">
            <div className="flex items-center justify-between gap-2">
              <div>
                <h3 className="font-semibold text-base">{t("finance.operationsTitle")} · {drilldown.title}</h3>
                <p className="text-xs text-[var(--color-on-surface-variant)]">{period}</p>
              </div>
              <button
                type="button"
                onClick={closeDrilldown}
                className="min-h-[36px] rounded-lg border border-[var(--color-outline-variant)] px-3 py-1.5 text-sm hover:bg-[var(--color-surface-container)]"
              >
                {t("finance.close")}
              </button>
            </div>
            <div className="overflow-auto flex-1 border border-[var(--color-outline-variant)] rounded-lg">
              {drillLoading ? (
                <p className="p-4 text-sm">{t("finance.operationsLoading")}</p>
              ) : drillError ? (
                <p role="alert" className="p-4 text-sm text-[var(--color-error)]">{drillError}</p>
              ) : (
                <table className="w-full text-xs">
                  <thead className="bg-[var(--color-surface-container)] sticky top-0">
                    <tr>
                      <th className="p-2 text-left">Дата</th>
                      <th className="p-2 text-left">{t("common.marketplace")}</th>
                      <th className="p-2 text-left">{t("common.account")}</th>
                      <th className="p-2 text-left">Номер заказа</th>
                      <th className="p-2 text-left">ID операции</th>
                      <th className="p-2 text-left">Тип</th>
                      <th className="p-2 text-left">Категория</th>
                      <th className="p-2 text-left">Основание привязки</th>
                      <th className="p-2 text-right">Сумма</th>
                    </tr>
                  </thead>
                  <tbody>
                    {drillOps.map((op, idx) => (
                      <tr key={op?.event_pk || op?.operation_id || idx} className="border-t border-[var(--color-outline-variant)]/60">
                        <td className="p-2 font-mono whitespace-nowrap">{ruDate(op?.day ?? op?.event_date ?? "") || "—"}</td>
                        <td className="p-2 whitespace-nowrap">{op?.marketplace ? marketplaceName(op.marketplace) : "—"}</td>
                        <td className="p-2 font-mono whitespace-nowrap">{op?.account_id || "—"}</td>
                        <td className="p-2 font-mono whitespace-nowrap">{op?.order_id || op?.posting_number || "—"}</td>
                        <td className="p-2 font-mono whitespace-nowrap">{op?.operation_id || "—"}</td>
                        <td className="p-2">{op?.operation_type || op?.description || "—"}</td>
                        <td className="p-2 whitespace-nowrap">{op?.category || op?.service_category || "—"}</td>
                        <td className="p-2 text-[var(--color-on-surface-variant)]">{op?.attribution_basis || op?.binding_reason || "—"}</td>
                        <td className={`p-2 text-right font-mono whitespace-nowrap ${isFiniteNumber(op?.amount_rub ?? op?.amount) && Number(op?.amount_rub ?? op?.amount) < 0 ? "text-red-700" : ""}`}>
                          {moneyOrNoData(op?.amount_rub ?? op?.amount)}
                        </td>
                      </tr>
                    ))}
                    {!drillOps.length && (
                      <tr>
                        <td colSpan={9} className="p-4 text-center text-[var(--color-on-surface-variant)]">{t("finance.operationsEmpty")}</td>
                      </tr>
                    )}
                  </tbody>
                </table>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
