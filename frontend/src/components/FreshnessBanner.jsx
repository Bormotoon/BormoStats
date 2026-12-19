import { useEffect, useState } from "react";
import { Link, useLocation } from "react-router-dom";
import { ClockCounterClockwise, Warning } from "@phosphor-icons/react";
import { request, subscribeSettings, getSettings } from "../utils/api.js";

const STALE_AFTER_MS = 2 * 60 * 60 * 1000;

const PAGE_SCOPE = {
  "/dashboard": { label: "Сводка", marts: ["mrt_sales_daily", "mrt_finance_daily", "mrt_ads_daily"], sources: ["ym_orders", "ym_finance", "ym_ads"] },
  "/finance": { label: "Финансы", marts: ["mrt_finance_daily"], sources: ["ym_finance", "united-netting"] },
  "/pnl": { label: "P&L", marts: ["mrt_finance_daily", "mrt_sales_daily"], sources: ["ym_finance", "united-netting", "ym_orders"] },
  "/sales": { label: "Продажи", marts: ["mrt_sales_daily"], sources: ["ym_orders"] },
  "/salesMonthly": { label: "Продажи по месяцам", marts: ["mrt_sales_daily"], sources: ["ym_orders"] },
  "/ads": { label: "Реклама", marts: ["mrt_ads_daily"], sources: ["ym_ads", "shows-boost", "ym_marketplace_services"] },
  "/economics": { label: "Экономика по артикулам", marts: ["mrt_sales_daily", "mrt_finance_daily", "mrt_ads_daily"], sources: ["ym_orders", "ym_finance", "ym_ads"] },
  "/stocks": { label: "Остатки", marts: ["mrt_stock_daily"], sources: ["ym_stocks"] },
  "/funnel": { label: "Воронка", marts: ["mrt_funnel_daily"], sources: ["ym_funnel"] },
  "/taxes": { label: "Налоги", marts: ["mrt_finance_daily", "mrt_sales_daily"], sources: ["ym_finance", "ym_orders"] },
  "/pricing": { label: "Цены и себестоимость", marts: ["mrt_sales_daily", "mrt_stock_daily"], sources: ["ym_orders", "ym_stocks"] },
  "/abcXyz": { label: "ABC/XYZ анализ", marts: ["mrt_abc_xyz_analysis", "mrt_sales_daily"], sources: ["ym_orders"] },
};

function latest(marts, allowedTables) {
  const scoped = allowedTables
    ? marts.filter((m) => allowedTables.includes(m.table))
    : marts;
  const target = scoped.length ? scoped : marts;
  const stamps = target.map((m) => (m.updated_at ? new Date(m.updated_at).getTime() : 0)).filter(Boolean);
  return stamps.length ? Math.max(...stamps) : null;
}

export default function FreshnessBanner({ lang }) {
  const { pathname } = useLocation();
  const [data, setData] = useState(null);
  const [apiKey, setApiKey] = useState(getSettings().apiKey);

  useEffect(() => subscribeSettings((s) => setApiKey(s.apiKey)), []);

  useEffect(() => {
    let cancelled = false;
    if (!apiKey) {
      setData(null);
      return undefined;
    }
    request("/api/v1/freshness")
      .then((payload) => { if (!cancelled) setData(payload); })
      .catch(() => { if (!cancelled) setData(null); });
    return () => { cancelled = true; };
  }, [apiKey]);

  const currentPath = pathname.replace(/^\/+/, "").split("/")[0] || "dashboard";
  if (currentPath === "settings" || !data) return null;
  const scope = PAGE_SCOPE[`/${currentPath}`];
  const updatedAt = latest(data.marts || [], scope?.marts);
  const stale = !updatedAt || Date.now() - updatedAt > STALE_AFTER_MS;
  const errors = (data.source_errors_24h || []).reduce((sum, row) => sum + Number(row.failures || 0), 0);
  const ru = lang !== "en";
  const when = updatedAt ? new Date(updatedAt).toLocaleString(ru ? "ru-RU" : "en-GB") : ru ? "нет данных" : "no data";

  return (
    <div data-tour="freshness"
      role="status"
      className={`flex flex-wrap items-center gap-x-4 gap-y-1 px-4 lg:px-6 py-1.5 text-xs border-b border-[var(--color-outline-variant)] ${
        stale || errors ? "bg-[var(--color-warning-container)] text-[var(--color-on-surface)]" : "text-[var(--color-on-surface-variant)]"
      }`}
    >
      <span className="flex items-center gap-1">
        <ClockCounterClockwise size={14} aria-hidden="true" />
        {scope ? `${scope.label}: ` : ""}
        {ru ? "обновлено " : "Data updated: "}
        <span className="tabular-nums">{when}</span>
        {stale && (ru ? " — данные устарели" : " — data is stale")}
      </span>
      {errors > 0 && (
        <span className="flex items-center gap-1">
          <Warning size={14} aria-hidden="true" />
          {ru ? `Ошибки источников за 24 ч: ${errors}` : `Source errors in 24h: ${errors}`}
        </span>
      )}
      <Link to="/integrations?tab=sync" className="ml-auto underline hover:no-underline">
        {ru ? "Синхронизация данных" : "Data sync"}
      </Link>
    </div>
  );
}
