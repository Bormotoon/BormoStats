import { useState, useEffect, useMemo, useCallback } from "react";
import { useSearchParams } from "react-router-dom";
import {
  FileXls,
  X,
  ArrowSquareOut,
  WarningCircle,
  CheckCircle,
  MinusCircle,
  Clock,
  Info,
  NotePencil,
} from "@phosphor-icons/react";
import { request, downloadFile, safeCall } from "../utils/api.js";
import {
  nullableMoneyFmt,
  nullableNumberFmt,
  percentFmt,
  isoDay,
  ruDate,
  periodLabel,
  marketplaceName,
  DEFAULT_DATE_FROM_OFFSET,
} from "../utils/formats.js";
import MetricCard from "../components/MetricCard.jsx";
import DataTable from "../components/DataTable.jsx";
import { Badge, EmptyState, Spinner } from "../components/StatusChip.jsx";

const TABS = [
  { id: "impressions", label: "Показы" },
  { id: "sales", label: "Продажи" },
  { id: "reviews", label: "Отзывы" },
  { id: "reconciliation", label: "Сверка" },
];

const SOURCE_LABELS = {
  ym_ads: "ЯМ: Буст показов (shows-boost)",
  "shows-boost": "ЯМ: Буст показов (shows-boost)",
  ym_ads_offers: "ЯМ: Товары в бусте показов",
  ym_marketplace_services: "ЯМ: Услуги продвижения и отзывов",
  wb_ads: "WB: Продвижение",
  ozon_ads: "Ozon: Performance",
};

const SERVICE_TYPE_LABELS = {
  boost_impressions: "Буст показов",
  boost_sales: "Буст продаж",
  reviews: "Баллы за отзывы",
  review_points: "Баллы за отзыв",
  review_photo_points: "Баллы за фото к отзыву",
  review_video_points: "Баллы за видео к отзыву",
};

const STATUS_META = {
  loaded: { label: "Загружено", variant: "success", icon: CheckCircle },
  ok: { label: "Загружено", variant: "success", icon: CheckCircle },
  success: { label: "Загружено", variant: "success", icon: CheckCircle },
  partial: { label: "Частично", variant: "warning", icon: Clock },
  no_activity: { label: "Нет активности", variant: "default", icon: MinusCircle },
  empty: { label: "Нет активности", variant: "default", icon: MinusCircle },
  no_data: { label: "Нет активности", variant: "default", icon: MinusCircle },
  error: { label: "Ошибка", variant: "error", icon: WarningCircle },
  failed: { label: "Ошибка", variant: "error", icon: WarningCircle },
  not_applicable: { label: "Не применимо", variant: "default", icon: MinusCircle },
  "загружено": { label: "Загружено", variant: "success", icon: CheckCircle },
  "частично": { label: "Частично", variant: "warning", icon: Clock },
  "нет активности": { label: "Нет активности", variant: "default", icon: MinusCircle },
  "ошибка": { label: "Ошибка", variant: "error", icon: WarningCircle },
};

function isFiniteNum(v) {
  return v !== null && v !== undefined && v !== "" && Number.isFinite(Number(v));
}

function pctPointsFmt(v) {
  if (!isFiniteNum(v)) return "—";
  return `${nullableNumberFmt(v, 2)}%`;
}

function roasFmt(v) {
  if (!isFiniteNum(v)) return "—";
  return `${nullableNumberFmt(v, 2)}x`;
}

function formatSyncDate(value) {
  if (!value) return null;
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return ruDate(String(value).slice(0, 10));
  return d.toLocaleString("ru-RU", {
    timeZone: "Europe/Moscow",
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function normalizeStatus(raw) {
  const key = String(raw || "").toLowerCase().trim();
  return STATUS_META[key] || { label: raw ? String(raw) : "Нет активности", variant: "default", icon: MinusCircle };
}

function sourceItemsFromPayload(overview, freshness) {
  const rawSources = overview?.sources_status || overview?.sources || overview?.source_statuses || overview?.source_coverage;
  const list = [];

  if (Array.isArray(rawSources)) {
    for (const s of rawSources) {
      if (!s || typeof s !== "object") continue;
      const key = s.source || s.name || s.id || "";
      list.push({
        key,
        label: s.label || SOURCE_LABELS[key] || key || "Источник",
        status: s.status || s.state || "no_activity",
        lastSync: s.last_sync_at || s.last_success_at || s.updated_at || null,
        rowCount: isFiniteNum(s.row_count ?? s.rows) ? Number(s.row_count ?? s.rows) : null,
        note: s.message || s.reason || null,
      });
    }
  } else if (rawSources && typeof rawSources === "object") {
    for (const [key, val] of Object.entries(rawSources)) {
      if (val && typeof val === "object") {
        list.push({
          key,
          label: val.label || SOURCE_LABELS[key] || key,
          status: val.status || val.state || "no_activity",
          lastSync: val.last_sync_at || val.last_success_at || val.updated_at || null,
          rowCount: isFiniteNum(val.row_count ?? val.rows) ? Number(val.row_count ?? val.rows) : null,
          note: val.message || val.reason || null,
        });
      } else {
        list.push({
          key,
          label: SOURCE_LABELS[key] || key,
          status: String(val || "no_activity"),
          lastSync: null,
          rowCount: null,
          note: null,
        });
      }
    }
  }

  if (!list.length && freshness?.marts) {
    const adsMart = freshness.marts.find((m) => m.table === "mrt_ads_daily");
    list.push({
      key: "mrt_ads_daily",
      label: "Витрина рекламы",
      status: adsMart?.updated_at ? "loaded" : "no_activity",
      lastSync: adsMart?.updated_at || null,
      rowCount: null,
      note: null,
    });
  }

  return list;
}

function ratioSubvalue(val, reason, fallback) {
  if (val === null || val === undefined || !isFiniteNum(val)) {
    return reason || fallback || "Не рассчитывается";
  }
  return fallback || "";
}

function DrilldownModal({ state, onClose }) {
  useEffect(() => {
    if (!state) return undefined;
    const onKey = (e) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [state, onClose]);

  if (!state) return null;
  const { title, subtitle, rows = [], columns } = state;

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4"
      role="dialog"
      aria-modal="true"
      aria-label={title}
      onClick={onClose}
    >
      <div
        className="w-full max-w-6xl max-h-[88vh] flex flex-col rounded-2xl border border-[var(--color-outline-variant)] bg-[var(--color-surface)] shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-start justify-between gap-4 border-b border-[var(--color-outline-variant)] px-5 py-4">
          <div className="min-w-0">
            <h3 className="text-base font-semibold text-[var(--color-on-surface)]">{title}</h3>
            {subtitle && (
              <p className="mt-0.5 text-xs text-[var(--color-on-surface-variant)]">{subtitle}</p>
            )}
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Закрыть"
            className="rounded-lg p-1.5 text-[var(--color-on-surface-variant)] hover:bg-[var(--color-surface-container)] hover:text-[var(--color-on-surface)]"
          >
            <X size={18} />
          </button>
        </div>
        <div className="flex-1 overflow-auto p-5">
          {rows.length ? (
            <DataTable
              rows={rows}
              columns={columns}
              exportName={title}
              maxHeight="62vh"
              minWidth={760}
            />
          ) : (
            <EmptyState message="Нет первичных строк для выбранного показателя" />
          )}
        </div>
      </div>
    </div>
  );
}

function ClickableCard({ label, value, subvalue, accent, onClick, title }) {
  return (
    <button
      type="button"
      onClick={onClick}
      title={title || "Открыть детализацию"}
      className="text-left w-full rounded-xl focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] group"
    >
      <MetricCard
        label={label}
        value={value}
        subvalue={subvalue}
        accent={accent}
        className="h-full cursor-pointer transition-colors hover:border-[var(--color-primary)]/50 group-hover:bg-[var(--color-surface-container)]/40"
      />
    </button>
  );
}

const SERVICE_COLUMNS = [
  { key: "service_date", label: "Дата услуги", type: "date", value: (r) => r.event_date ?? r.service_date ?? r.day ?? r.date ?? "" },
  { key: "delivery_date", label: "Дата доставки", type: "date", value: (r) => r.order_delivery_date ?? r.delivery_date ?? "" },
  { key: "service_type", label: "Тип услуги", value: (r) => r.service_name || r.service_type_label || SERVICE_TYPE_LABELS[r.service_type] || r.service_type || r.operation_name || "" },
  { key: "order_id", label: "Заказ", value: (r) => r.order_id ?? "" },
  { key: "sku", label: "SKU / Артикул", value: (r) => r.offer_id || r.sku || "" },
  { key: "campaign_id", label: "Кампания", value: (r) => r.ad_campaign_id || r.campaign_id || "" },
  { key: "payment_rub", label: "Оплата", type: "money", value: (r) => r.payment_amount ?? r.payment_rub ?? r.cost_before_discount_rub ?? null },
  { key: "bonuses_rub", label: "Бонусы", type: "money", value: (r) => r.promo_bonuses ?? r.bonuses_rub ?? r.bonus_payment_rub ?? r.deducted_bonuses_rub ?? null },
  { key: "cofinance_discount_rub", label: "Скидка за совместные акции", type: "money", value: (r) => r.joint_promo_discount ?? r.cofinance_discount_rub ?? r.joint_promo_discount_rub ?? r.discount_rub ?? null },
  { key: "cost_after_discounts_rub", label: "Стоимость после скидок", type: "money", value: (r) => r.cost_after_discounts ?? r.cost_after_discounts_rub ?? r.amount_rub ?? r.final_cost_rub ?? null },
];

const BOOST_SALES_COLUMNS = [
  { key: "service_date", label: "Дата услуги", type: "date", value: (r) => r.event_date ?? r.service_date ?? r.day ?? r.date ?? "" },
  { key: "order_id", label: "Заказ", value: (r) => r.order_id ?? "" },
  { key: "sku", label: "SKU / Артикул", value: (r) => r.offer_id || r.sku || "" },
  { key: "prepayment_rub", label: "Предоплата", type: "money", value: (r) => r.prepayment ?? r.prepayment_rub ?? null },
  { key: "postpayment_rub", label: "Постоплата", type: "money", value: (r) => r.postpayment ?? r.postpayment_rub ?? null },
  { key: "bonuses_rub", label: "Оплата бонусами", type: "money", value: (r) => r.promo_bonuses ?? r.bonuses_rub ?? r.bonus_payment_rub ?? null },
  { key: "cofinance_discount_rub", label: "Скидка за совместные акции", type: "money", value: (r) => r.joint_promo_discount ?? r.cofinance_discount_rub ?? r.joint_promo_discount_rub ?? r.discount_rub ?? null },
  { key: "cost_after_discounts_rub", label: "Стоимость после скидок", type: "money", value: (r) => r.cost_after_discounts ?? r.cost_after_discounts_rub ?? r.amount_rub ?? r.final_cost_rub ?? null },
];

const CAMPAIGN_COLUMNS = [
  { key: "day", label: "Дата", type: "date", value: (r) => r.day ?? r.date ?? "" },
  { key: "marketplace", label: "Площадка", value: (r) => marketplaceName(r.marketplace) },
  { key: "campaign_id", label: "Кампания", value: (r) => r.ad_campaign_id || r.campaign_id || "" },
  { key: "campaign_name", label: "Название", value: (r) => r.campaign_name ?? r.title ?? "" },
  { key: "real_cost_rub", label: "Реальный расход", type: "money", value: (r) => r.real_cost ?? r.real_cost_rub ?? null },
  { key: "calculated_cost_rub", label: "Расчётная стоимость", type: "money", value: (r) => r.calculated_cost ?? r.calculated_cost_rub ?? null },
  { key: "deducted_bonuses_rub", label: "Списано бонусов", type: "money", value: (r) => r.cost_bonuses ?? r.deducted_bonuses_rub ?? null },
  { key: "shows", label: "Показы", type: "number", value: (r) => r.shows ?? r.impressions ?? null },
  { key: "clicks", label: "Клики", type: "number", value: (r) => r.clicks ?? null },
  { key: "orders", label: "Заказы", type: "number", value: (r) => r.orders ?? null },
  { key: "ordered_amount_rub", label: "Заказано, ₽", type: "money", value: (r) => r.ordered_amount ?? r.ordered_amount_rub ?? r.revenue ?? null },
  { key: "ctr_pct", label: "CTR", type: "text", align: "right", render: (r) => <span className="font-mono whitespace-nowrap">{pctPointsFmt(r.ctr_pct)}</span>, value: (r) => (isFiniteNum(r.ctr_pct) ? Number(r.ctr_pct) : null) },
  { key: "cpc_rub", label: "CPC", type: "money", value: (r) => r.cpc_rub ?? null },
  { key: "cpm_rub", label: "CPM", type: "money", value: (r) => r.cpm_rub ?? null },
  { key: "drr_orders_pct", label: "ДРР по заказам", type: "text", align: "right", render: (r) => <span className="font-mono whitespace-nowrap">{pctPointsFmt(r.drr_orders_pct)}</span>, value: (r) => (isFiniteNum(r.drr_orders_pct) ? Number(r.drr_orders_pct) : null) },
  { key: "roas", label: "ROAS", type: "text", align: "right", render: (r) => <span className="font-mono whitespace-nowrap">{roasFmt(r.roas)}</span>, value: (r) => (isFiniteNum(r.roas) ? Number(r.roas) : null) },
];

const OFFER_COLUMNS = [
  { key: "sku", label: "SKU / Артикул", value: (r) => r.offer_id || r.sku || "" },
  { key: "campaign_id", label: "Кампания", value: (r) => r.ad_campaign_id || r.campaign_id || "" },
  { key: "marketplace", label: "Площадка", value: (r) => marketplaceName(r.marketplace) },
  { key: "calculated_cost_rub", label: "Расчётная стоимость", type: "money", value: (r) => r.calculated_cost ?? r.calculated_cost_rub ?? null },
  { key: "real_cost_rub", label: "Реальный расход", type: "money", value: (r) => (r.marketplace === "ym" ? null : (r.real_cost ?? r.real_cost_rub ?? null)) },
  { key: "shows", label: "Показы", type: "number", value: (r) => r.shows ?? r.impressions ?? null },
  { key: "clicks", label: "Клики", type: "number", value: (r) => r.clicks ?? null },
  { key: "orders", label: "Заказы", type: "number", value: (r) => r.orders ?? null },
  { key: "ordered_amount_rub", label: "Заказано, ₽", type: "money", value: (r) => r.ordered_amount ?? r.ordered_amount_rub ?? r.revenue ?? null },
  { key: "ctr_pct", label: "CTR", type: "text", align: "right", render: (r) => <span className="font-mono whitespace-nowrap">{pctPointsFmt(r.ctr_pct)}</span>, value: (r) => (isFiniteNum(r.ctr_pct) ? Number(r.ctr_pct) : null) },
  { key: "cpc_rub", label: "CPC", type: "money", value: (r) => (r.marketplace === "ym" ? null : (r.cpc_rub ?? null)) },
  { key: "cpm_rub", label: "CPM", type: "money", value: (r) => (r.marketplace === "ym" ? null : (r.cpm_rub ?? null)) },
  { key: "drr_orders_pct", label: "ДРР по заказам", type: "text", align: "right", render: (r) => <span className="font-mono whitespace-nowrap">{pctPointsFmt(r.drr_orders_pct)}</span>, value: (r) => (r.marketplace === "ym" ? null : (isFiniteNum(r.drr_orders_pct) ? Number(r.drr_orders_pct) : null)) },
  { key: "roas", label: "ROAS", type: "text", align: "right", render: (r) => <span className="font-mono whitespace-nowrap">{roasFmt(r.marketplace === "ym" ? null : r.roas)}</span>, value: (r) => (r.marketplace === "ym" ? null : (isFiniteNum(r.roas) ? Number(r.roas) : null)) },
];

const DISCREPANCY_COLUMNS = [
  { key: "service_date", label: "Дата услуги", type: "date", value: (r) => r.event_date ?? r.service_date ?? r.day ?? "" },
  { key: "delivery_date", label: "Дата доставки", type: "date", value: (r) => r.order_delivery_date ?? r.delivery_date ?? "" },
  { key: "order_id", label: "Заказ", value: (r) => r.order_id ?? "" },
  { key: "sku", label: "SKU / Артикул", value: (r) => r.offer_id || r.sku || "" },
  { key: "service_type", label: "Тип услуги", value: (r) => r.service_name || SERVICE_TYPE_LABELS[r.service_type] || r.service_type || "" },
  { key: "amount_rub", label: "Сумма", type: "money", value: (r) => r.cost_after_discounts ?? r.amount_rub ?? r.cost_after_discounts_rub ?? null },
  { key: "reason", label: "Причина расхождения", value: (r) => r.reason ?? r.description ?? "" },
];

const UNMATCHED_COLUMNS = [
  { key: "source", label: "Источник", value: (r) => r.source ?? "" },
  { key: "day", label: "Дата", type: "date", value: (r) => r.day ?? r.event_date ?? r.service_date ?? r.date ?? "" },
  { key: "campaign_id", label: "Кампания", value: (r) => r.ad_campaign_id || r.campaign_id || "" },
  { key: "sku", label: "SKU / Артикул", value: (r) => r.offer_id || r.sku || "" },
  { key: "amount_rub", label: "Сумма", type: "money", value: (r) => r.base_diff_rub ?? r.real_cost ?? r.cost_after_discounts ?? r.amount_rub ?? r.real_cost_rub ?? r.cost_after_discounts_rub ?? null },
  { key: "reason", label: "Комментарий", value: (r) => r.reason ?? r.mismatch_reason ?? "" },
];

export default function Ads() {
  const [searchParams, setSearchParams] = useSearchParams();
  const [overview, setOverview] = useState(null);
  const [freshness, setFreshness] = useState(null);
  const [timelineNotes, setTimelineNotes] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [activeTab, setActiveTab] = useState("impressions");
  const [exporting, setExporting] = useState(false);
  const [exportError, setExportError] = useState("");
  const [drilldown, setDrilldown] = useState(null);

  const dateFrom = searchParams.get("dateFrom") || isoDay(DEFAULT_DATE_FROM_OFFSET);
  const dateTo = searchParams.get("dateTo") || isoDay(0);
  const marketplace = searchParams.get("marketplace") || "";
  const accountId = searchParams.get("accountId") || "";
  const fulfillmentModel = searchParams.get("fulfillmentModel") || "";
  const attributionType = searchParams.get("attributionType") === "SHOWS" ? "SHOWS" : "CLICKS";

  const showAttributionToggle = marketplace === "ym" || marketplace === "";

  const apiQuery = useMemo(
    () => ({
      date_from: dateFrom,
      date_to: dateTo,
      marketplace,
      account_id: accountId,
      fulfillment_model: fulfillmentModel,
      attribution_type: attributionType,
    }),
    [dateFrom, dateTo, marketplace, accountId, fulfillmentModel, attributionType]
  );

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError("");
    Promise.all([
      request("/api/v1/ads/overview", { query: apiQuery }),
      safeCall(() => request("/api/v1/freshness")),
      safeCall(() =>
        request("/api/v1/notes/timeline", {
          query: {
            date_from: dateFrom,
            date_to: dateTo,
            marketplace: marketplace || "all",
            account_id: accountId || undefined,
          },
        }),
      ),
    ])
      .then(([res, freshRes, notesRes]) => {
        if (!cancelled) {
          setOverview(res);
          setFreshness(freshRes.ok ? freshRes.data : null);
          setTimelineNotes(notesRes.ok && Array.isArray(notesRes.data) ? notesRes.data : []);
          setLoading(false);
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setError(err.message || "Не удалось загрузить данные рекламы");
          setLoading(false);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [apiQuery]);

  const setAttributionType = useCallback(
    (next) => {
      const params = new URLSearchParams(searchParams);
      params.set("attributionType", next);
      setSearchParams(params);
    },
    [searchParams, setSearchParams]
  );

  const switchToCabinet = useCallback(() => {
    const params = new URLSearchParams(searchParams);
    params.delete("accountId");
    params.delete("fulfillmentModel");
    setSearchParams(params);
  }, [searchParams, setSearchParams]);

  const handleExportXlsx = useCallback(async () => {
    setExporting(true);
    setExportError("");
    try {
      const qs = new URLSearchParams();
      Object.entries(apiQuery).forEach(([k, v]) => {
        if (v !== "" && v !== null && v !== undefined) qs.set(k, String(v));
      });
      await downloadFile(
        `/api/v1/ads/export.xlsx?${qs.toString()}`,
        `ads_${dateFrom}_${dateTo}.xlsx`
      );
    } catch (err) {
      setExportError(err.message || "Ошибка экспорта XLSX");
    } finally {
      setExporting(false);
    }
  }, [apiQuery, dateFrom, dateTo]);

  if (loading) return <Spinner />;
  if (error) {
    return (
      <div className="rounded-xl border border-[var(--color-error)]/30 bg-[var(--color-error-container)] p-4 text-sm text-[var(--color-error)]">
        {error}
      </div>
    );
  }

  const level = overview?.filters?.level || overview?.level || (accountId || fulfillmentModel ? "shop" : "cabinet");
  const isShopLevel = level === "shop";
  const levelLabel = isShopLevel ? "Магазин / FBS" : "Кабинет / Бизнес";
  const effectiveAttribution = overview?.filters?.attribution_type || overview?.attribution_type || attributionType;
  const attributionCaption = effectiveAttribution === "SHOWS" ? "Атрибуция: показы" : "Атрибуция: клики";

  const summary = overview?.summary || overview?.kpis || {};
  const metricReasons = summary?.reasons || overview?.metric_reasons || {};

  const services = overview?.services || {};
  const boostImpressionsRows = Array.isArray(services?.shows?.rows)
    ? services.shows.rows
    : Array.isArray(services?.boost_impressions?.rows)
      ? services.boost_impressions.rows
      : Array.isArray(services?.boost_impressions)
        ? services.boost_impressions
        : [];
  const boostSalesRows = Array.isArray(services?.sales?.rows)
    ? services.sales.rows
    : Array.isArray(services?.boost_sales?.rows)
      ? services.boost_sales.rows
      : Array.isArray(services?.boost_sales)
        ? services.boost_sales
        : [];
  const reviewsRows = Array.isArray(services?.reviews?.rows)
    ? services.reviews.rows
    : Array.isArray(services?.reviews)
      ? services.reviews
      : [];
  const allServiceRows = [...boostImpressionsRows, ...boostSalesRows, ...reviewsRows];

  const cabinetCommon = services?.cabinet_common_expenses || {};
  const cabinetCommonAmount = Number(cabinetCommon?.amount_rub || 0);
  const cabinetCommonRows = Array.isArray(cabinetCommon?.rows) ? cabinetCommon.rows : [];

  const campaignRows = Array.isArray(overview?.campaigns)
    ? overview.campaigns
    : Array.isArray(overview?.impressions?.campaigns)
      ? overview.impressions.campaigns
      : [];
  const offersBlock = overview?.offers && !Array.isArray(overview.offers) ? overview.offers : null;
  const offersApplicable = offersBlock ? offersBlock.applicable !== false : true;
  const offersReason = offersBlock?.reason || null;
  const offersNote = offersBlock?.note || null;
  const offerRows = Array.isArray(offersBlock?.items)
    ? offersBlock.items
    : Array.isArray(overview?.offers)
      ? overview.offers
      : Array.isArray(overview?.impressions?.offers)
        ? overview.impressions.offers
        : [];

  const reviewsBreakdown = (() => {
    const raw = services?.reviews?.by_service_type || services?.reviews?.breakdown || overview?.reviews_breakdown;
    if (Array.isArray(raw) && raw.length) {
      return raw.map((item) => ({
        service_name: item.service_name || item.service_type || "Прочие услуги по отзывам",
        rows_count: item.rows_count ?? item.count ?? 0,
        discount: item.discount ?? item.cofinance_discount_rub ?? 0,
        promo_bonuses: item.promo_bonuses ?? item.bonuses_rub ?? 0,
        cost_after_discounts: item.cost_after_discounts ?? item.cost_after_discounts_rub ?? item.amount_rub ?? null,
      }));
    }
    const grouped = new Map();
    for (const row of reviewsRows) {
      const key = row.service_name || row.service_type_label || SERVICE_TYPE_LABELS[row.service_type] || row.service_type || "Прочие услуги по отзывам";
      const prev = grouped.get(key) || { service_name: key, rows_count: 0, discount: 0, promo_bonuses: 0, cost_after_discounts: 0 };
      prev.rows_count += 1;
      prev.discount += Number(row.joint_promo_discount ?? row.cofinance_discount_rub ?? row.joint_promo_discount_rub ?? row.discount_rub ?? 0);
      prev.promo_bonuses += Number(row.promo_bonuses ?? row.bonuses_rub ?? row.bonus_payment_rub ?? 0);
      prev.cost_after_discounts += Number(row.cost_after_discounts ?? row.cost_after_discounts_rub ?? row.amount_rub ?? 0);
      grouped.set(key, prev);
    }
    return [...grouped.values()];
  })();

  const dateDiscrepanciesBlock = overview?.date_discrepancies && !Array.isArray(overview.date_discrepancies)
    ? overview.date_discrepancies
    : null;
  const dateDiscrepancies = Array.isArray(dateDiscrepanciesBlock?.rows)
    ? dateDiscrepanciesBlock.rows
    : Array.isArray(services?.reviews?.date_discrepancies)
      ? services.reviews.date_discrepancies
      : Array.isArray(overview?.date_discrepancies)
        ? overview.date_discrepancies
        : Array.isArray(overview?.reconciliation?.date_discrepancies)
          ? overview.reconciliation.date_discrepancies
          : [];
  const dateDiscrepanciesTotal = dateDiscrepanciesBlock?.total_discrepancy_rub ?? null;
  const dateDiscrepanciesNote = dateDiscrepanciesBlock?.note ?? null;

  const reconciliation = overview?.reconciliation || {};
  const unmatchedRows = Array.isArray(reconciliation?.unmatched_rows) ? reconciliation.unmatched_rows : [];

  const sources = sourceItemsFromPayload(overview, freshness);

  const costAfterDiscounts =
    summary?.payable_cash_cost_rub ??
    summary?.services_after_discounts_rub ??
    summary?.real_cost ??
    null;
  const cofinanceDiscount = summary?.services_joint_promo_discount_rub ?? null;
  const bonusPayment = summary?.services_promo_bonuses_rub ?? summary?.cost_bonuses ?? null;
  const orderedAmount = summary?.ordered_amount ?? null;

  const ctrPct = summary?.ctr_pct ?? null;
  const cpcRub = summary?.cpc_rub ?? null;
  const cpmRub = summary?.cpm_rub ?? null;
  const drrOrdersPct = summary?.drr_orders_pct ?? null;
  const roas = summary?.roas ?? null;

  const isNonYmOnly = marketplace === "wb" || marketplace === "ozon";
  const marketplaceLabel = marketplace ? marketplaceName(marketplace) : "Все площадки";

  const openServicesDrilldown = (title, rows, cols = SERVICE_COLUMNS) => {
    setDrilldown({
      title,
      subtitle: `${marketplaceLabel} · ${periodLabel(dateFrom, dateTo)} · ${levelLabel}`,
      rows,
      columns: cols,
    });
  };

  return (
    <div className="space-y-4">
      {/* Top context bar */}
      <section className="md3-card-elevated p-4 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-2 text-sm">
            <Badge variant={isShopLevel ? "warning" : "info"}>{levelLabel}</Badge>
            <span className="font-medium text-[var(--color-on-surface)]">
              {marketplaceLabel}
            </span>
            <span className="text-[var(--color-on-surface-variant)]">·</span>
            <span className="font-mono text-xs text-[var(--color-on-surface-variant)]">
              {periodLabel(dateFrom, dateTo)}
            </span>
            {fulfillmentModel && (
              <Badge variant="default">Модель: {fulfillmentModel}</Badge>
            )}
            {isShopLevel && (
              <button
                type="button"
                onClick={switchToCabinet}
                className="inline-flex items-center gap-1 rounded-full border border-[var(--color-primary)]/40 px-2.5 py-1 text-xs font-medium text-[var(--color-primary)] hover:bg-[var(--color-primary-container)]/40"
              >
                <ArrowSquareOut size={13} aria-hidden="true" />
                Перейти к отчёту по всему кабинету
              </button>
            )}
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {showAttributionToggle && (
              <div
                data-tour="attribution"
                className="inline-flex rounded-full border border-[var(--color-outline-variant)] bg-[var(--color-surface-container)] p-0.5 text-xs"
                role="group"
                aria-label="Тип атрибуции"
              >
                <button
                  type="button"
                  onClick={() => setAttributionType("CLICKS")}
                  className={`rounded-full px-3 py-1 font-medium transition-colors ${
                    attributionType === "CLICKS"
                      ? "bg-[var(--color-primary)] text-[var(--color-on-primary)]"
                      : "text-[var(--color-on-surface-variant)] hover:text-[var(--color-on-surface)]"
                  }`}
                >
                  По кликам (CLICKS)
                </button>
                <button
                  type="button"
                  onClick={() => setAttributionType("SHOWS")}
                  className={`rounded-full px-3 py-1 font-medium transition-colors ${
                    attributionType === "SHOWS"
                      ? "bg-[var(--color-primary)] text-[var(--color-on-primary)]"
                      : "text-[var(--color-on-surface-variant)] hover:text-[var(--color-on-surface)]"
                  }`}
                >
                  По показам (SHOWS)
                </button>
              </div>
            )}

            <button
              type="button"
              data-tour="excel"
              onClick={handleExportXlsx}
              disabled={exporting}
              className="inline-flex items-center gap-1.5 rounded-full border border-[var(--color-outline-variant)] px-3 py-1.5 text-xs font-medium text-[var(--color-on-surface)] hover:bg-[var(--color-surface-container)] disabled:opacity-50 focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]"
            >
              <FileXls size={16} aria-hidden="true" />
              {exporting ? "Формирование…" : "Экспорт XLSX"}
            </button>
          </div>
        </div>

        {exportError && (
          <div className="rounded-lg border border-[var(--color-error)]/30 bg-[var(--color-error-container)] px-3 py-2 text-xs text-[var(--color-error)]">
            {exportError}
          </div>
        )}

        {/* Independent source status chips */}
        {sources.length > 0 && (
          <div data-tour="sources" className="flex flex-wrap items-center gap-2 pt-1 border-t border-[var(--color-outline-variant)]/60">
            {sources.map((src) => {
              const meta = normalizeStatus(src.status);
              const Icon = meta.icon;
              const syncText = formatSyncDate(src.lastSync);
              return (
                <div
                  key={src.key || src.label}
                  className="inline-flex flex-wrap items-center gap-1.5 rounded-lg border border-[var(--color-outline-variant)] bg-[var(--color-surface)] px-2.5 py-1 text-xs"
                  title={src.note || undefined}
                >
                  <Icon size={13} className="shrink-0 text-[var(--color-on-surface-variant)]" aria-hidden="true" />
                  <span className="font-medium text-[var(--color-on-surface)]">{src.label}</span>
                  <Badge variant={meta.variant}>{meta.label}</Badge>
                  {src.rowCount !== null && (
                    <span className="text-[var(--color-on-surface-variant)] font-mono">
                      ({nullableNumberFmt(src.rowCount, 0)})
                    </span>
                  )}
                  {syncText && (
                    <span className="text-[var(--color-on-surface-variant)] font-mono">
                      · {syncText}
                    </span>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </section>

      {/* Notes timeline markers */}
      {timelineNotes.length > 0 && (
        <section className="md3-card p-3.5 space-y-2">
          <div className="flex items-center gap-2 text-xs font-bold text-[var(--color-on-surface)]">
            <NotePencil size={15} className="text-[var(--color-primary)]" aria-hidden="true" />
            <span>Маркеры заметок и изменений за период ({timelineNotes.length})</span>
          </div>
          <div className="flex flex-wrap gap-2">
            {timelineNotes.map((n) => (
              <div
                key={n.note_id}
                className="inline-flex flex-wrap items-center gap-1.5 rounded-xl border border-[var(--color-outline-variant)] bg-[var(--color-surface)] px-2.5 py-1 text-xs"
              >
                <span className="font-mono font-semibold text-[var(--color-primary)]">{ruDate(n.note_date)}</span>
                <Badge variant={n.ab_hold_enabled ? "warning" : "info"}>{n.note_type}</Badge>
                <span className="font-medium text-[var(--color-on-surface)]">{n.title}</span>
                {n.product_id && (
                  <span className="font-mono text-[11px] text-[var(--color-on-surface-variant)]">
                    · {n.product_id}
                  </span>
                )}
              </div>
            ))}
          </div>
        </section>
      )}

      {/* Common cabinet expenses callout when at shop level */}
      {isShopLevel && cabinetCommonAmount > 0 && (
        <section className="rounded-xl border border-[var(--color-warning)]/40 bg-[var(--color-warning-container)]/50 p-4 flex flex-wrap items-center justify-between gap-3">
          <div className="space-y-1">
            <div className="flex items-center gap-2 text-sm font-semibold text-[var(--color-on-surface)]">
              <Info size={16} className="text-[var(--color-warning)]" aria-hidden="true" />
              Общие расходы кабинета (не включены в итог магазина)
            </div>
            <p className="text-xs text-[var(--color-on-surface-variant)]">
              Часть услуг продвижения и бонусных программ относится ко всему кабинету/бизнесу и не привязана к выбранному магазину.
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={() => openServicesDrilldown("Общие расходы кабинета", cabinetCommonRows)}
              className="rounded-full border border-[var(--color-outline-variant)] bg-[var(--color-surface)] px-3 py-1.5 text-sm font-mono font-semibold text-[var(--color-on-surface)] hover:bg-[var(--color-surface-container)]"
            >
              {nullableMoneyFmt(cabinetCommonAmount)}
            </button>
            <button
              type="button"
              onClick={switchToCabinet}
              className="inline-flex items-center gap-1 rounded-full bg-[var(--color-primary)] px-3 py-1.5 text-xs font-medium text-[var(--color-on-primary)] hover:opacity-90"
            >
              Открыть полный отчёт кабинета
            </button>
          </div>
        </section>
      )}

      {/* Summary KPI cards */}
      <section data-tour="summary" className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3">
        <ClickableCard
          label={isNonYmOnly ? "Денежный расход" : "Стоимость после скидок"}
          value={nullableMoneyFmt(costAfterDiscounts)}
          subvalue={allServiceRows.length ? `Нажмите для детализации (${allServiceRows.length} строк)` : (isNonYmOnly ? "По статистике кампаний" : "Нет строк услуг за период")}
          accent="error"
          onClick={() =>
            openServicesDrilldown(
              isNonYmOnly ? "Детализация: денежный расход" : "Детализация: стоимость после скидок",
              allServiceRows
            )
          }
        />
        <ClickableCard
          label="Скидка за совместные акции"
          value={isNonYmOnly ? "Не применимо" : nullableMoneyFmt(cofinanceDiscount)}
          subvalue={isNonYmOnly ? "Только для Яндекс Маркета" : "Учитывается отдельно от рекламных бонусов"}
          onClick={() =>
            openServicesDrilldown(
              "Скидка за совместные акции",
              allServiceRows.filter((r) => Number(r.joint_promo_discount ?? r.cofinance_discount_rub ?? r.joint_promo_discount_rub ?? r.discount_rub ?? 0) !== 0)
            )
          }
        />
        <ClickableCard
          label="Оплата рекламными бонусами"
          value={nullableMoneyFmt(bonusPayment)}
          subvalue="Не уменьшает денежный поток"
          onClick={() =>
            openServicesDrilldown(
              "Оплата рекламными бонусами",
              allServiceRows.filter((r) => Number(r.promo_bonuses ?? r.bonuses_rub ?? r.bonus_payment_rub ?? r.deducted_bonuses_rub ?? 0) !== 0)
            )
          }
        />
        <MetricCard
          label="Стоимость заказанных товаров"
          value={nullableMoneyFmt(orderedAmount)}
          subvalue={attributionCaption}
          accent="success"
        />
      </section>

      <section className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-5 gap-3">
        <MetricCard
          label="CTR"
          value={pctPointsFmt(ctrPct)}
          subvalue={ratioSubvalue(ctrPct, summary?.ctr_reason || metricReasons.ctr_pct || metricReasons.ctr, "Клики ÷ показы")}
        />
        <MetricCard
          label="CPC"
          value={nullableMoneyFmt(cpcRub)}
          subvalue={ratioSubvalue(cpcRub, summary?.cpc_reason || metricReasons.cpc_rub || metricReasons.cpc, "Расход ÷ клики")}
        />
        <MetricCard
          label="CPM"
          value={nullableMoneyFmt(cpmRub)}
          subvalue={ratioSubvalue(cpmRub, summary?.cpm_reason || metricReasons.cpm_rub || metricReasons.cpm, "Расход ÷ 1000 показов")}
        />
        <MetricCard
          label="ДРР по заказам"
          value={pctPointsFmt(drrOrdersPct)}
          subvalue={ratioSubvalue(drrOrdersPct, summary?.drr_reason || metricReasons.drr_orders_pct || metricReasons.drr, "Расход ÷ заказано")}
          accent="warning"
        />
        <MetricCard
          label="ROAS"
          value={roasFmt(roas)}
          subvalue={ratioSubvalue(roas, summary?.roas_reason || metricReasons.roas, "Заказано ÷ расход")}
        />
      </section>

      {/* Tabs */}
      <div data-tour="tabs" className="flex flex-wrap gap-1 border-b border-[var(--color-outline-variant)]" role="tablist" aria-label="Разделы рекламы">
        {TABS.map((tab) => {
          const active = activeTab === tab.id;
          return (
            <button
              key={tab.id}
              type="button"
              role="tab"
              aria-selected={active}
              onClick={() => setActiveTab(tab.id)}
              className={`px-4 py-2 text-sm font-medium border-b-2 transition-colors ${
                active
                  ? "border-[var(--color-primary)] text-[var(--color-primary)]"
                  : "border-transparent text-[var(--color-on-surface-variant)] hover:text-[var(--color-on-surface)]"
              }`}
            >
              {tab.label}
            </button>
          );
        })}
      </div>

      {/* Tab 1: Показы */}
      {activeTab === "impressions" && (
        <div className="space-y-4">
          <section className="md3-card-elevated p-4 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 className="text-sm font-semibold text-[var(--color-on-surface)]">
                Статистика кампаний
              </h3>
              <span className="text-xs text-[var(--color-on-surface-variant)]">
                {attributionCaption} · при нулевом знаменателе метрики выводятся как «—»
              </span>
            </div>
            <DataTable
              rows={campaignRows}
              columns={CAMPAIGN_COLUMNS}
              exportName={`Реклама кампании ${periodLabel(dateFrom, dateTo)}`}
              onRowClick={(row) => openServicesDrilldown(`Кампания ${row.campaign_id || ""}`, [row], CAMPAIGN_COLUMNS)}
            />
          </section>

          <section className="md3-card-elevated p-4 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 className="text-sm font-semibold text-[var(--color-on-surface)]">
                Товары / SKU в продвижении
              </h3>
              <span className="text-xs text-[var(--color-on-surface-variant)]">
                Для ЯМ на уровне SKU реальный расход и зависящие от него CPC / CPM / ДРР / ROAS не публикуются («—»)
              </span>
            </div>
            {(!offersApplicable || !offerRows.length) && (offersReason || offersNote) ? (
              <EmptyState message={offersReason || offersNote} />
            ) : (
              <>
                {offersNote && (
                  <p className="text-xs text-[var(--color-on-surface-variant)]">{offersNote}</p>
                )}
                <DataTable
                  rows={offerRows}
                  columns={OFFER_COLUMNS}
                  exportName={`Реклама SKU ${periodLabel(dateFrom, dateTo)}`}
                  onRowClick={(row) => openServicesDrilldown(`SKU ${row.offer_id || row.sku || ""}`, [row], OFFER_COLUMNS)}
                />
              </>
            )}
          </section>

          <section className="md3-card-elevated p-4 space-y-3">
            <h3 className="text-sm font-semibold text-[var(--color-on-surface)]">
              Услуги «Буст показов» (boost_impressions)
            </h3>
            <DataTable
              rows={boostImpressionsRows}
              columns={SERVICE_COLUMNS}
              exportName={`Буст показов услуги ${periodLabel(dateFrom, dateTo)}`}
              onRowClick={(row) => openServicesDrilldown("Строка услуги boost_impressions", [row], SERVICE_COLUMNS)}
            />
          </section>
        </div>
      )}

      {/* Tab 2: Продажи */}
      {activeTab === "sales" && (
        <section className="md3-card-elevated p-4 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 className="text-sm font-semibold text-[var(--color-on-surface)]">
              Услуги «Буст продаж» (boost_sales)
            </h3>
            <span className="text-xs text-[var(--color-on-surface-variant)]">
              Предоплата, постоплата, оплата бонусами и скидка за совместные акции
            </span>
          </div>
          {isNonYmOnly && !boostSalesRows.length ? (
            <EmptyState message="Не применимо для выбранной площадки" />
          ) : (
            <DataTable
              rows={boostSalesRows}
              columns={BOOST_SALES_COLUMNS}
              exportName={`Буст продаж ${periodLabel(dateFrom, dateTo)}`}
              onRowClick={(row) => openServicesDrilldown("Строка услуги boost_sales", [row], BOOST_SALES_COLUMNS)}
            />
          )}
        </section>
      )}

      {/* Tab 3: Отзывы */}
      {activeTab === "reviews" && (
        <div className="space-y-4">
          <section className="md3-card-elevated p-4 space-y-3">
            <h3 className="text-sm font-semibold text-[var(--color-on-surface)]">
              Разбивка по типам услуг отзывов
            </h3>
            {isNonYmOnly && !reviewsRows.length ? (
              <EmptyState message="Не применимо для выбранной площадки" />
            ) : (
              <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
                {reviewsBreakdown.length ? (
                  reviewsBreakdown.map((item) => (
                    <MetricCard
                      key={item.service_name}
                      label={item.service_name}
                      value={nullableMoneyFmt(item.cost_after_discounts ?? null)}
                      subvalue={`Операций: ${nullableNumberFmt(item.rows_count, 0)} · Бонусы: ${nullableMoneyFmt(item.promo_bonuses ?? 0)} · Скидка: ${nullableMoneyFmt(item.discount ?? 0)}`}
                    />
                  ))
                ) : (
                  <div className="md:col-span-3">
                    <EmptyState message="Нет начислений по услугам отзывов за период" />
                  </div>
                )}
              </div>
            )}
          </section>

          {dateDiscrepancies.length > 0 && (
            <section className="rounded-xl border border-[var(--color-warning)]/40 bg-[var(--color-warning-container)]/40 p-4 space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2 text-sm font-semibold text-[var(--color-on-surface)]">
                  <WarningCircle size={16} className="text-[var(--color-warning)]" aria-hidden="true" />
                  Расхождения дат: дата доставки vs дата услуги ({dateDiscrepancies.length})
                </div>
                {isFiniteNum(dateDiscrepanciesTotal) && (
                  <span className="font-mono text-xs font-semibold text-[var(--color-on-surface)]">
                    Сумма расхождений: {nullableMoneyFmt(dateDiscrepanciesTotal)}
                  </span>
                )}
              </div>
              {dateDiscrepanciesNote && (
                <p className="text-xs text-[var(--color-on-surface-variant)]">{dateDiscrepanciesNote}</p>
              )}
              <DataTable
                rows={dateDiscrepancies}
                columns={DISCREPANCY_COLUMNS}
                exportName={`Расхождения дат отзывы ${periodLabel(dateFrom, dateTo)}`}
              />
            </section>
          )}

          {!isNonYmOnly && (
            <section className="md3-card-elevated p-4 space-y-3">
              <h3 className="text-sm font-semibold text-[var(--color-on-surface)]">
                Все операции по отзывам
              </h3>
              <DataTable
                rows={reviewsRows}
                columns={SERVICE_COLUMNS}
                exportName={`Отзывы услуги ${periodLabel(dateFrom, dateTo)}`}
                onRowClick={(row) => openServicesDrilldown("Строка услуги по отзывам", [row], SERVICE_COLUMNS)}
              />
            </section>
          )}
        </div>
      )}

      {/* Tab 4: Сверка */}
      {activeTab === "reconciliation" && (
        <div className="space-y-4">
          <section className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3">
            <MetricCard
              label="shows-boost (реальный расход)"
              value={nullableMoneyFmt(reconciliation?.shows_boost_real_cost ?? reconciliation?.shows_boost_cost_rub ?? reconciliation?.shows_boost_total_rub ?? null)}
              subvalue="По статистике кампаний"
            />
            <MetricCard
              label="boost_impressions (услуги)"
              value={nullableMoneyFmt(reconciliation?.services_after_discounts ?? reconciliation?.services_cost_rub ?? reconciliation?.boost_impressions_total_rub ?? null)}
              subvalue="По отчёту услуг маркетплейса"
            />
            <MetricCard
              label="Разница"
              value={nullableMoneyFmt(reconciliation?.base_diff_rub ?? reconciliation?.diff_rub ?? null)}
              subvalue={
                isFiniteNum(reconciliation?.diff_pct)
                  ? `Отклонение: ${pctPointsFmt(reconciliation.diff_pct)}`
                  : reconciliation?.status || "shows-boost − boost_impressions"
              }
              accent={isFiniteNum(reconciliation?.base_diff_rub ?? reconciliation?.diff_rub) && Math.abs(Number(reconciliation?.base_diff_rub ?? reconciliation?.diff_rub)) > 0.01 ? "warning" : "success"}
            />
            <MetricCard
              label="Несопоставленные строки"
              value={nullableNumberFmt(unmatchedRows.length, 0)}
              subvalue={`Межпериодные расхождения: ${nullableNumberFmt(dateDiscrepancies.length, 0)}`}
            />
          </section>

          <section className="md3-card-elevated p-4 space-y-3">
            <h3 className="text-sm font-semibold text-[var(--color-on-surface)]">
              Несопоставленные строки (shows-boost vs boost_impressions)
            </h3>
            <DataTable
              rows={unmatchedRows}
              columns={UNMATCHED_COLUMNS}
              exportName={`Сверка несопоставленные ${periodLabel(dateFrom, dateTo)}`}
            />
          </section>

          <section className="md3-card-elevated p-4 space-y-3">
            <h3 className="text-sm font-semibold text-[var(--color-on-surface)]">
              Межпериодные расхождения дат (дата доставки vs дата услуги)
            </h3>
            <DataTable
              rows={dateDiscrepancies}
              columns={DISCREPANCY_COLUMNS}
              exportName={`Сверка расхождения дат ${periodLabel(dateFrom, dateTo)}`}
            />
          </section>
        </div>
      )}

      <DrilldownModal state={drilldown} onClose={() => setDrilldown(null)} />
    </div>
  );
}
