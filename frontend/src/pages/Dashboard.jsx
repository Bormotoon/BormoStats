import { useState, useEffect } from "react";
import { useSearchParams } from "react-router-dom";
import { useI18n } from "../utils/i18n.jsx";
import { request, requestAll, safeCall } from "../utils/api.js";
import { sum, groupSeries, totalsBy, numberFmt, isoDay, periodLabel, marketplaceName, DEFAULT_DATE_FROM_OFFSET } from "../utils/formats.js";
import MetricCard from "../components/MetricCard.jsx";
import StatusChip from "../components/StatusChip.jsx";
import DataTable from "../components/DataTable.jsx";
import { balanceCaption } from "./Finance.jsx";
import { AreaChartCard } from "../components/Chart.jsx";
import { Spinner } from "../components/StatusChip.jsx";
import { ListChecks, WarningCircle, Package, Megaphone } from "@phosphor-icons/react";

const moneyFmt = (value) =>
  Number(value || 0).toLocaleString("ru-RU", {
    style: "currency",
    currency: "RUB",
    maximumFractionDigits: 0,
    minimumFractionDigits: 0,
  });

export default function Dashboard() {
  const { t } = useI18n();
  const [searchParams] = useSearchParams();
  const [state, setState] = useState({
    loading: true,
    sales: [],
    ads: [],
    stocks: [],
    kpis: [],
    tasks: [],
    finance: [],
    balance: [],
    health: null,
    ready: null,
    pnl: null,
    failedWidgets: [],
    error: "",
  });

  useEffect(() => {
    let cancelled = false;
    setState((s) => ({ ...s, loading: true, failedWidgets: [], error: "" }));

    const get = (key, def) => searchParams.get(key) || def;
    const dateFrom = get("dateFrom", isoDay(DEFAULT_DATE_FROM_OFFSET));
    const dateTo = get("dateTo", isoDay(0));
    const marketplace = get("marketplace", "");
    const accountId = get("accountId", "");
    const limit = get("limit", "1000");

    const params = {
      date_from: dateFrom,
      date_to: dateTo,
      marketplace,
      account_id: accountId,
      limit: Number(limit),
    };
    const paramsNd = { marketplace, account_id: accountId, limit: Number(limit) };
    const failed = [];
    const track = (name, promise, fallback) =>
      promise.catch(() => {
        failed.push(name);
        return fallback;
      });

    const unpackItems = (r) => (Array.isArray(r) ? r : r?.items || []);

    const loadSummaryOrFallback = () =>
      request("/api/v1/dashboard/summary", { query: params })
        .then((summary) => ({
          sales: unpackItems(summary?.sales),
          ads: unpackItems(summary?.ads),
          stocks: unpackItems(summary?.stocks),
          kpis: unpackItems(summary?.kpis),
          finance: unpackItems(summary?.finance),
          balance: unpackItems(summary?.balance),
          pnl: summary?.pnl ?? null,
        }))
        .catch(() =>
          Promise.all([
            track("sales", requestAll("/api/v1/sales/daily", { query: params }).then(unpackItems), []),
            track("ads", requestAll("/api/v1/ads/daily", { query: params }).then(unpackItems), []),
            track("stocks", requestAll("/api/v1/stocks/current", { query: { ...paramsNd, as_of: dateTo } }).then(unpackItems), []),
            track("kpis", request("/api/v1/kpis", { query: paramsNd }).then(unpackItems), []),
            track("finance", requestAll("/api/v1/finance/daily", { query: params }).then(unpackItems), []),
            track("balance", requestAll("/api/v1/finance/balance", { query: { ...paramsNd, as_of: dateTo } }).then(unpackItems), []),
            safeCall(() => request("/api/v1/pnl/daily", { query: params, admin: true })),
          ]).then(([sales, ads, stocks, kpis, finance, balance, pnlRes]) => ({
            sales,
            ads,
            stocks,
            kpis,
            finance,
            balance,
            pnl: pnlRes.ok ? pnlRes.data : null,
          }))
        );

    Promise.all([
      loadSummaryOrFallback(),
      track("tasks", request("/api/v1/insights/tasks", { query: { status: "open" }, admin: true }).then(unpackItems), []),
      request("/health/live").catch(() => null),
      request("/health/ready").catch(() => null),
    ]).then(([summary, tasks, health, ready]) => {
      if (!cancelled) {
        setState({
          loading: false,
          sales: summary.sales,
          ads: summary.ads,
          stocks: summary.stocks,
          kpis: summary.kpis,
          tasks,
          finance: summary.finance,
          balance: summary.balance,
          health,
          ready,
          pnl: summary.pnl,
          failedWidgets: failed,
          error: "",
        });
      }
    });

    return () => {
      cancelled = true;
    };
  }, [searchParams]);

  if (state.loading) return <Spinner />;

  const { sales: salesRows, ads: adsRows, stocks: stockRows, tasks, health, ready } = state;
  const period = `${t("dashboard.periodFor")} ${periodLabel(
    searchParams.get("dateFrom") || isoDay(DEFAULT_DATE_FROM_OFFSET),
    searchParams.get("dateTo") || isoDay(0)
  )}`;
  const profitTo = searchParams.get("dateTo") || isoDay(0);

  const topProducts = totalsBy(
    salesRows,
    (r) => `${r.marketplace}|${r.account_id}|${r.product_id}`,
    ["qty", "revenue", "returns_qty", "payout"]
  )
    .sort((a, b) => b.revenue - a.revenue)
    .slice(0, 10)
    .map((row, i) => ({ ...row, rank: i + 1, marketplace: marketplaceName(row.marketplace) }));

  const taskIcons = { turnover: Package, stagnant: WarningCircle, bad_ad: Megaphone };
  const taskColors = { turnover: "text-blue-600", stagnant: "text-orange-600", bad_ad: "text-red-600" };

  const uncostedStockUnits = sum(
    stockRows.filter((row) => row.cost_price_rub == null),
    "stock_end"
  );
  const stockValuationAvailable =
    stockRows.length > 0 &&
    stockRows.some((row) => row.stock_value_rub != null || row.cost_price_rub != null);
  const totalStockCost = sum(stockRows, "stock_value_rub") || sum(stockRows, "stock_cost_rub");

  const daily = state.pnl?.items || [];
  const hasPnlData = Boolean(state.pnl && state.pnl.has_data !== false && daily.length > 0);
  const financeStatus = state.pnl?.finance_status || "complete";
  const financeComplete = !state.pnl || financeStatus === "complete";
  const pnlHasRevenue = sum(daily, "revenue") > 0 || sum(daily, "net_accrued") !== 0;
  const usePnlRevenue = hasPnlData && financeComplete && pnlHasRevenue;
  const profitAvailable = hasPnlData && financeComplete && state.pnl?.profit_available !== false;
  const adsLoaded = adsRows.length > 0 || state.pnl?.ads_status === "loaded" || sum(daily, "ads") > 0;
  const hasTax = daily.some(
    (r) => (r.tax || 0) > 0 || (r.tax_status && r.tax_status !== "disabled")
  );

  const profit = {
    available: profitAvailable,
    calculated: profitAvailable,
    estimated: daily.some((r) => r.tax_status === "estimated" || r.tax_status === "error"),
    net: sum(daily, "profit"),
    beforeTax: sum(daily, "before_tax"),
    expenses: sum(daily, "external"),
  };

  const dailyChart = profitAvailable
    ? daily.map((r) => ({ ...r, label: r.day, value: r.profit }))
    : [];

  const revenueChartData = usePnlRevenue
    ? daily.map((r) => ({ label: r.day, value: r.revenue }))
    : groupSeries(salesRows, "day", "revenue");

  const adChartData = adsLoaded && hasPnlData && sum(daily, "ads") > 0
    ? daily.map((r) => ({ label: r.day, value: r.ads }))
    : groupSeries(adsRows, "day", "cost");

  const dailyColumns = [
    { key: "day", label: "День", type: "date" },
    { key: "revenue", label: "Выручка", type: "money" },
    { key: "net_accrued", label: "Начислено", type: "money" },
    { key: "cogs", label: "Себестоимость", type: "money" },
    { key: "ads", label: "Реклама", type: "money" },
    { key: "external", label: "Косвенные", type: "money" },
    { key: "tax", label: "Налог", type: "money" },
    { key: "profit", label: "Чистая прибыль", type: "money" },
  ];

  return (
    <div className="space-y-4">
      {state.failedWidgets?.length > 0 && (
        <div
          role="alert"
          className="rounded-xl border border-amber-300 bg-amber-50 px-3 py-2 text-xs text-amber-900"
        >
          Не удалось загрузить виджеты: {state.failedWidgets.join(", ")}. Показаны только доступные данные.
        </div>
      )}
      {tasks.length > 0 && (
        <section className="md3-card-elevated p-4">
          <h3 data-tour="tasks" className="text-sm font-semibold text-[var(--color-on-surface)] mb-3 flex items-center gap-2">
            <ListChecks size={16} weight="fill" className="text-[var(--color-primary)]" />
            Задачи на сегодня ({tasks.length})
          </h3>
          <div className="space-y-2">
            {tasks.slice(0, 5).map((task) => {
              const Icon = taskIcons[task.trigger_type] || ListChecks;
              const color = taskColors[task.trigger_type] || "";
              return (
                <div
                  key={task.task_id}
                  className="flex items-start gap-3 p-2 rounded-lg bg-[var(--color-surface-container)]"
                >
                  <Icon size={18} className={`${color} mt-0.5 shrink-0`} />
                  <div className="min-w-0">
                    <p className="text-sm font-medium text-[var(--color-on-surface)]">{task.title}</p>
                    <p className="text-xs text-[var(--color-on-surface-variant)] mt-0.5 line-clamp-2">
                      {task.description}
                    </p>
                  </div>
                  <span
                    className={`shrink-0 px-2 py-0.5 rounded-full text-xs font-semibold ${
                      task.priority === "high"
                        ? "bg-red-100 text-red-700"
                        : "bg-yellow-100 text-yellow-700"
                    }`}
                  >
                    {task.priority}
                  </span>
                </div>
              );
            })}
          </div>
        </section>
      )}

      <div data-tour="summary" className="grid grid-cols-4 md:grid-cols-6 gap-3">
        <MetricCard
          label={t("common.health")}
          value={
            <StatusChip
              ok={health?.status === "ok"}
              okText={t("common.healthy")}
              failText={t("common.unhealthy")}
            />
          }
          subvalue="FastAPI"
          accent={health?.status === "ok" ? "success" : "error"}
        />
        <MetricCard
          label={t("common.ready")}
          value={
            <StatusChip
              ok={ready?.status === "ready"}
              okText={t("common.readyStatus")}
              failText={t("common.notReady")}
            />
          }
          subvalue="ClickHouse+Redis"
          accent={ready?.status === "ready" ? "success" : "error"}
        />
        <MetricCard
          label={t("dashboard.revenue")}
          value={usePnlRevenue ? moneyFmt(sum(daily, "revenue")) : moneyFmt(sum(salesRows, "revenue"))}
          subvalue={period}
          className="col-span-2"
        />
        <MetricCard
          label={t("dashboard.salesQty")}
          value={numberFmt(sum(salesRows, "qty"))}
          subvalue={`${t("dashboard.sumQty")} ${period}`}
        />
        <MetricCard
          label={t("dashboard.adCost")}
          value={
            !adsLoaded
              ? "Нет данных"
              : hasPnlData && sum(daily, "ads") > 0
              ? moneyFmt(sum(daily, "ads"))
              : moneyFmt(sum(adsRows, "cost"))
          }
          subvalue={!adsLoaded ? "Рекламный отчёт за период не загружен" : period}
        />
      </div>

      <div data-tour="balance" className="grid grid-cols-2 md:grid-cols-4 gap-3">
        {state.balance.map((b) => (
          <MetricCard
            key={`${b.marketplace}|${b.account_id}`}
            label={`${t("finance.balance")} ${marketplaceName(b.marketplace)}`}
            value={moneyFmt(b.balance)}
            subvalue={balanceCaption({ ...b, for_withdraw: null }, t)}
            accent="success"
          />
        ))}
        <MetricCard
          label={t("finance.netAccrued")}
          value={
            !financeComplete
              ? "Неполные финансовые данные"
              : hasPnlData
              ? moneyFmt(sum(daily, "net_accrued"))
              : moneyFmt(sum(state.finance, "net_accrued"))
          }
          subvalue={
            !financeComplete
              ? state.pnl?.finance_error_message || "Финансовый отчёт за период не загружен"
              : period
          }
          accent={!financeComplete ? "warning" : "success"}
        />
        <MetricCard
          label={hasTax ? "Чистая прибыль после налогов" : "Чистая прибыль до налогов"}
          value={
            !financeComplete
              ? "Неполные финансовые данные"
              : profit.calculated
              ? `${profit.estimated ? "≈ " : ""}${moneyFmt(profit.net)}`
              : "—"
          }
          accent={
            !financeComplete
              ? "warning"
              : profit.calculated
              ? profit.net >= 0
                ? "success"
                : "error"
              : undefined
          }
          subvalue={
            <>
              <span>{period}</span>
              <span className="block mt-1">
                {!financeComplete
                  ? state.pnl?.finance_error_message ||
                    "Финансовый отчёт ожидает лимита API, расчёт прибыли отложен до дозагрузки"
                  : !profit.available
                  ? "Нет данных P&L или доступа к ним"
                  : profit.estimated
                  ? "Предварительно: налог по ценам покупателя за вычетом возвратов. Пересчитается после получения полного отчёта"
                  : "После себестоимости, удержаний, рекламы, внешних расходов и налога"}
              </span>
              {profit.available && profit.estimated && (
                <span className="block mt-1">До налога: {moneyFmt(profit.beforeTax)}</span>
              )}
              {profit.available && (
                <span className="block mt-1">
                  Внешние расходы учтены: {moneyFmt(profit.expenses)}
                  {searchParams.get("marketplace") || searchParams.get("accountId")
                    ? " (общие по организации)"
                    : ""}
                </span>
              )}
            </>
          }
        />
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-4 gap-3">
        <MetricCard
          label={t("dashboard.stockUnits")}
          value={stockRows.length ? numberFmt(sum(stockRows, "stock_end")) : "—"}
          subvalue={
            <>
              <span>
                На {profitTo}; {numberFmt(state.stocks.length)} {t("dashboard.items")}
              </span>
              <span className="block mt-4">{t("dashboard.stockCost")}</span>
              <span className="block mt-1 text-xl font-bold tabular-nums text-[var(--color-on-surface)]">
                {stockValuationAvailable ? moneyFmt(totalStockCost) : "—"}
              </span>
              {!stockValuationAvailable && stockRows.length > 0 && (
                <span className="block mt-1">Данные себестоимости временно недоступны</span>
              )}
              {stockValuationAvailable && uncostedStockUnits > 0 && (
                <span className="block mt-1 text-[var(--color-warning)]">
                  {t("dashboard.stockWithoutCost")}: {numberFmt(uncostedStockUnits)}
                </span>
              )}
            </>
          }
          className="lg:col-span-1"
        />
        <div data-tour="revenue" className="lg:col-span-3">
          <AreaChartCard
            title={`${t("dashboard.revenueTrend")} ${period}`}
            data={revenueChartData}
            dataKey="value"
            name={t("dashboard.revenue")}
            currency
          />
        </div>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-4 gap-3">
        <div data-tour="adSpend" className="lg:col-span-3">
          <AreaChartCard
            title={`${t("dashboard.adSpendTrend")} ${period}`}
            data={adChartData}
            dataKey="value"
            name={t("dashboard.adCost")}
            color="var(--color-warning)"
            currency
          />
        </div>
        <MetricCard
          label={t("dashboard.stockItems")}
          value={numberFmt(new Set(state.stocks.map((r) => r.product_id)).size)}
          subvalue={t("dashboard.uniqueProducts")}
        />
      </div>

      {profitAvailable && (
        <>
          <AreaChartCard
            title={`Чистая прибыль по дням ${period}`}
            data={dailyChart}
            dataKey="value"
            name="Чистая прибыль"
            color="var(--color-success)"
            currency
          />
          <section className="md3-card-elevated p-4">
            <h3 data-tour="daily" className="text-sm font-semibold mb-3">Показатели по дням</h3>
            {state.pnl?.notes?.map((note) => (
              <p key={note} className="text-xs text-[var(--color-on-surface-variant)] mb-2">
                {note}
              </p>
            ))}
            {daily.some((r) => r.missing_costs > 0) && (
              <p className="text-sm text-[var(--color-warning)] mb-2">
                Часть товаров без себестоимости: прибыль предварительная.
              </p>
            )}
            <DataTable rows={daily} columns={dailyColumns} stateKey="dashboard-daily" />
          </section>
        </>
      )}

      <section className="md3-card-elevated p-4">
        <h3 data-tour="best" className="text-sm font-semibold text-[var(--color-on-surface)] mb-3">
          {t("dashboard.topProducts")} {period}
        </h3>
        {salesRows.some((row) => row.marketplace === "ym") && (
          <p className="mb-3 text-sm text-[var(--color-on-surface-variant)]">
            {t("sales.ymPayoutNotice")}
          </p>
        )}
        <DataTable
          rows={topProducts}
          filterable={false}
          preferredColumns={[
            "rank",
            "image_url",
            "title",
            "offer_id",
            "marketplace",
            "product_id",
            "qty",
            "revenue",
            "returns_qty",
            "payout",
          ]}
        />
      </section>
    </div>
  );
}
