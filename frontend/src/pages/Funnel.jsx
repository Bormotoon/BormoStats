import { useState, useEffect, useMemo } from "react";
import { useSearchParams } from "react-router-dom";
import { ArrowsLeftRight, NotePencil } from "@phosphor-icons/react";
import OzonFunnel from "./OzonFunnel.jsx";
import { useI18n } from "../utils/i18n.jsx";
import { request, requestAll } from "../utils/api.js";
import { usePageFilters } from "../utils/usePageFilters.js";
import {
  sum,
  ratio,
  groupSeries,
  numberFmt,
  nullableNumberFmt,
  nullableMoneyFmt,
  percentFmt,
  ruDate,
  marketplaceName,
} from "../utils/formats.js";
import MetricCard from "../components/MetricCard.jsx";
import DataTable from "../components/DataTable.jsx";
import { AreaChartCard } from "../components/Chart.jsx";
import { Badge, Spinner, EmptyState } from "../components/StatusChip.jsx";

function shiftIsoDay(iso, deltaDays) {
  const ts = Date.parse(`${iso}T00:00:00Z`);
  if (!Number.isFinite(ts)) return iso;
  return new Date(ts + deltaDays * 86_400_000).toISOString().slice(0, 10);
}

function formatStepValue(val, unit, isApplicable) {
  if (!isApplicable) return "Не применимо";
  if (val === null || val === undefined || !Number.isFinite(Number(val))) return "—";
  if (unit === "rub") return nullableMoneyFmt(val);
  if (unit === "percent") return `${nullableNumberFmt(val, 2)}%`;
  return nullableNumberFmt(val, 0);
}

function formatDeltaAbs(val, unit, isApplicable) {
  if (!isApplicable || val === null || val === undefined || !Number.isFinite(Number(val))) return "—";
  const num = Number(val);
  const sign = num > 0 ? "+" : "";
  if (unit === "rub") return `${sign}${nullableMoneyFmt(num)}`;
  if (unit === "percent") return `${sign}${nullableNumberFmt(num, 2)} п.п.`;
  return `${sign}${nullableNumberFmt(num, 0)}`;
}

function formatDeltaPct(val, isApplicable) {
  if (!isApplicable || val === null || val === undefined || !Number.isFinite(Number(val))) return "—";
  const num = Number(val);
  const sign = num > 0 ? "+" : "";
  return `${sign}${nullableNumberFmt(num, 1)}%`;
}

export default function Funnel() {
  const { marketplace, accountId, query, period, dateFrom, dateTo } = usePageFilters();
  const [searchParams, setSearchParams] = useSearchParams();
  const [viewTab, setViewTab] = useState("cohorts");

  const selectedSingle = marketplace === "ozon" ? "ozon" : (marketplace === "ym" ? "ym" : "wb");
  const selectedCompare = ["wb", "ozon", "ym"].includes(marketplace) ? marketplace : "all";

  function selectMarketplace(nextMarketplace) {
    const next = new URLSearchParams(searchParams);
    if (nextMarketplace === "all") {
      next.delete("marketplace");
      next.delete("accountId");
    } else {
      if (nextMarketplace !== marketplace) next.delete("accountId");
      next.set("marketplace", nextMarketplace);
    }
    setSearchParams(next);
  }

  const activeQuery = { ...query, marketplace: selectedSingle };

  const marketButtons = viewTab === "compare"
    ? [
        ["all", "Все площадки"],
        ["wb", "Wildberries"],
        ["ozon", "Ozon"],
        ["ym", "Яндекс Маркет"],
      ]
    : [
        ["wb", "Wildberries"],
        ["ozon", "Ozon"],
        ["ym", "Яндекс Маркет"],
      ];

  const activeMarket = viewTab === "compare" ? selectedCompare : selectedSingle;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div data-tour="market" role="group" aria-label="Площадка воронки" className="flex flex-wrap gap-2">
          {marketButtons.map(([id, label]) => (
            <button
              key={id}
              type="button"
              aria-pressed={activeMarket === id}
              onClick={() => selectMarketplace(id)}
              className={`px-4 py-2 rounded-full border text-sm font-semibold transition-colors active:scale-[0.96] ${
                activeMarket === id
                  ? "bg-[var(--color-primary)] border-[var(--color-primary)] text-white"
                  : "border-[var(--color-outline-variant)] hover:bg-[var(--color-surface-container)]"
              }`}
            >
              {label}
            </button>
          ))}
        </div>

        <div data-tour="tabs" className="flex flex-wrap items-center gap-1 border border-[var(--color-outline-variant)] rounded-xl p-0.5 text-xs">
          <button
            type="button"
            className={`px-3 py-1.5 rounded-lg font-medium transition-colors ${
              viewTab === "cohorts"
                ? "bg-[var(--color-primary)] text-white"
                : "hover:bg-[var(--color-surface-container)]"
            }`}
            onClick={() => setViewTab("cohorts")}
          >
            Воронка и когорты SKU
          </button>
          <button
            type="button"
            className={`px-3 py-1.5 rounded-lg font-medium transition-colors ${
              viewTab === "daily"
                ? "bg-[var(--color-primary)] text-white"
                : "hover:bg-[var(--color-surface-container)]"
            }`}
            onClick={() => setViewTab("daily")}
          >
            Сводная по дням
          </button>
          <button
            type="button"
            className={`inline-flex items-center gap-1 px-3 py-1.5 rounded-lg font-medium transition-colors ${
              viewTab === "compare"
                ? "bg-[var(--color-primary)] text-white"
                : "hover:bg-[var(--color-surface-container)]"
            }`}
            onClick={() => setViewTab("compare")}
          >
            <ArrowsLeftRight size={14} aria-hidden="true" />
            Сравнение «До / После»
          </button>
        </div>
      </div>

      {viewTab === "cohorts" ? (
        <OzonFunnel
          query={activeQuery}
          accountId={accountId}
          period={period}
          onOpenCompare={() => setViewTab("compare")}
        />
      ) : viewTab === "daily" ? (
        <WbFunnel query={activeQuery} />
      ) : (
        <FunnelCompare
          marketplace={selectedCompare}
          accountId={accountId}
          defaultFrom={dateFrom}
          defaultTo={dateTo}
        />
      )}
    </div>
  );
}

function FunnelCompare({ marketplace, accountId, defaultFrom, defaultTo }) {
  const spanDays = useMemo(() => {
    const a = Date.parse(`${defaultFrom}T00:00:00Z`);
    const b = Date.parse(`${defaultTo}T00:00:00Z`);
    if (!Number.isFinite(a) || !Number.isFinite(b) || b < a) return 13;
    return Math.min(90, Math.round((b - a) / 86_400_000));
  }, [defaultFrom, defaultTo]);

  const [periodBFrom, setPeriodBFrom] = useState(defaultFrom);
  const [periodBTo, setPeriodBTo] = useState(defaultTo);
  const [periodAFrom, setPeriodAFrom] = useState(() => shiftIsoDay(defaultFrom, -(spanDays + 1)));
  const [periodATo, setPeriodATo] = useState(() => shiftIsoDay(defaultFrom, -1));
  const [productId, setProductId] = useState("");
  const [offerId, setOfferId] = useState("");

  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  useEffect(() => {
    setPeriodBFrom(defaultFrom);
    setPeriodBTo(defaultTo);
    setPeriodAFrom(shiftIsoDay(defaultFrom, -(spanDays + 1)));
    setPeriodATo(shiftIsoDay(defaultFrom, -1));
  }, [defaultFrom, defaultTo, spanDays]);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError("");
    request("/api/v1/funnel/compare", {
      query: {
        period_a_from: periodAFrom,
        period_a_to: periodATo,
        period_b_from: periodBFrom,
        period_b_to: periodBTo,
        marketplace: marketplace || "all",
        account_id: accountId || undefined,
        product_id: productId.trim() || undefined,
        offer_id: offerId.trim() || undefined,
      },
    })
      .then((res) => {
        if (!cancelled) {
          setData(res);
          setLoading(false);
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setError(err.message || "Не удалось загрузить сравнение воронок");
          setLoading(false);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [periodAFrom, periodATo, periodBFrom, periodBTo, marketplace, accountId, productId, offerId]);

  const steps = Array.isArray(data?.steps) ? data.steps : [];
  const notes = Array.isArray(data?.notes) ? data.notes : [];

  return (
    <div className="space-y-4">
      <section className="md3-card-elevated p-4 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="text-base font-bold text-[var(--color-on-surface)]">
              Сравнение воронок «До / После» · {marketplace === "all" ? "Все площадки" : marketplaceName(marketplace)}
            </h2>
            <p className="text-xs text-[var(--color-on-surface-variant)]">
              Сопоставление двух окон дат с учётом дельт и заметок/гипотез, попавших в интервал
            </p>
          </div>
          {data?.is_estimated && (
            <Badge variant="warning">
              Оценка: {data.data_status_reason || "неполное покрытие шагов"}
            </Badge>
          )}
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-6 gap-2.5 text-xs">
          <label className="space-y-1">
            <span className="font-semibold text-[var(--color-on-surface-variant)]">Период «До» с</span>
            <input
              type="date"
              value={periodAFrom}
              max={periodATo}
              onChange={(e) => e.target.value && setPeriodAFrom(e.target.value)}
              className="w-full rounded-lg border border-[var(--color-outline-variant)] bg-[var(--color-surface)] px-2.5 py-1.5 text-xs"
            />
          </label>
          <label className="space-y-1">
            <span className="font-semibold text-[var(--color-on-surface-variant)]">Период «До» по</span>
            <input
              type="date"
              value={periodATo}
              min={periodAFrom}
              onChange={(e) => e.target.value && setPeriodATo(e.target.value)}
              className="w-full rounded-lg border border-[var(--color-outline-variant)] bg-[var(--color-surface)] px-2.5 py-1.5 text-xs"
            />
          </label>
          <label className="space-y-1">
            <span className="font-semibold text-[var(--color-on-surface-variant)]">Период «После» с</span>
            <input
              type="date"
              value={periodBFrom}
              max={periodBTo}
              onChange={(e) => e.target.value && setPeriodBFrom(e.target.value)}
              className="w-full rounded-lg border border-[var(--color-outline-variant)] bg-[var(--color-surface)] px-2.5 py-1.5 text-xs"
            />
          </label>
          <label className="space-y-1">
            <span className="font-semibold text-[var(--color-on-surface-variant)]">Период «После» по</span>
            <input
              type="date"
              value={periodBTo}
              min={periodBFrom}
              onChange={(e) => e.target.value && setPeriodBTo(e.target.value)}
              className="w-full rounded-lg border border-[var(--color-outline-variant)] bg-[var(--color-surface)] px-2.5 py-1.5 text-xs"
            />
          </label>
          <label className="space-y-1">
            <span className="font-semibold text-[var(--color-on-surface-variant)]">Артикул площадки</span>
            <input
              type="text"
              placeholder="Все товары"
              value={productId}
              onChange={(e) => setProductId(e.target.value)}
              className="w-full rounded-lg border border-[var(--color-outline-variant)] bg-[var(--color-surface)] px-2.5 py-1.5 text-xs"
            />
          </label>
          <label className="space-y-1">
            <span className="font-semibold text-[var(--color-on-surface-variant)]">Артикул продавца</span>
            <input
              type="text"
              placeholder="Опционально"
              value={offerId}
              onChange={(e) => setOfferId(e.target.value)}
              className="w-full rounded-lg border border-[var(--color-outline-variant)] bg-[var(--color-surface)] px-2.5 py-1.5 text-xs"
            />
          </label>
        </div>
      </section>

      {notes.length > 0 && (
        <section className="md3-card p-4 space-y-2">
          <div className="flex items-center gap-2 text-xs font-bold text-[var(--color-on-surface)]">
            <NotePencil size={15} className="text-[var(--color-primary)]" aria-hidden="true" />
            <span>Заметки и гипотезы за период ({notes.length})</span>
          </div>
          <div className="flex flex-wrap gap-2">
            {notes.map((n) => (
              <div
                key={n.note_id}
                className="inline-flex flex-wrap items-center gap-1.5 rounded-xl border border-[var(--color-outline-variant)] bg-[var(--color-surface)] px-3 py-1.5 text-xs"
              >
                <span className="font-mono font-semibold text-[var(--color-primary)]">{ruDate(n.note_date)}</span>
                <Badge variant="info">{n.note_type}</Badge>
                <span className="font-medium text-[var(--color-on-surface)]">{n.title}</span>
                {n.product_id && <span className="font-mono text-[11px] text-[var(--color-on-surface-variant)]">({n.product_id})</span>}
              </div>
            ))}
          </div>
        </section>
      )}

      {loading ? (
        <Spinner />
      ) : error ? (
        <div role="alert" className="rounded-xl border border-[var(--color-error)]/30 bg-[var(--color-error-container)] p-4 text-sm text-[var(--color-error)]">
          {error}
        </div>
      ) : !steps.length ? (
        <EmptyState message="Нет шагов воронки для сравнения за выбранные периоды" />
      ) : (
        <section className="md3-card-elevated overflow-auto">
          <table className="w-full text-sm tabular-nums">
            <thead>
              <tr className="border-b border-[var(--color-outline-variant)] bg-[var(--color-surface-container-low)] text-left text-xs text-[var(--color-on-surface-variant)]">
                <th className="p-3">Этап воронки</th>
                <th className="p-3 text-right">До ({ruDate(periodAFrom)} – {ruDate(periodATo)})</th>
                <th className="p-3 text-right">После ({ruDate(periodBFrom)} – {ruDate(periodBTo)})</th>
                <th className="p-3 text-right">Изменение (абс.)</th>
                <th className="p-3 text-right">Изменение (%)</th>
              </tr>
            </thead>
            <tbody>
              {steps.map((s) => {
                const positive = s.delta_abs !== null && Number(s.delta_abs) > 0;
                const negative = s.delta_abs !== null && Number(s.delta_abs) < 0;
                const deltaCls = positive
                  ? "text-[var(--color-success)]"
                  : negative
                    ? "text-[var(--color-error)]"
                    : "text-[var(--color-on-surface-variant)]";

                return (
                  <tr key={s.step} className="border-b border-[var(--color-outline-variant)]/60 hover:bg-[var(--color-surface-container-low)]/40">
                    <td className="p-3 font-medium text-[var(--color-on-surface)]">{s.label}</td>
                    <td className="p-3 text-right font-mono">
                      {formatStepValue(s.value_a, s.unit, s.is_applicable)}
                    </td>
                    <td className="p-3 text-right font-mono font-semibold">
                      {formatStepValue(s.value_b, s.unit, s.is_applicable)}
                    </td>
                    <td className={`p-3 text-right font-mono font-semibold ${deltaCls}`}>
                      {formatDeltaAbs(s.delta_abs, s.unit, s.is_applicable)}
                    </td>
                    <td className={`p-3 text-right font-mono font-semibold ${deltaCls}`}>
                      {formatDeltaPct(s.delta_pct, s.is_applicable)}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </section>
      )}
    </div>
  );
}

function WbFunnel({ query: propQuery }) {
  const { t } = useI18n();
  const { searchParams, query: pageQuery, period } = usePageFilters();
  const activeQuery = propQuery || pageQuery;
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError("");
    requestAll("/api/v1/funnel/daily", { query: activeQuery })
      .then((res) => {
        if (!cancelled) {
          setData(res);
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
  }, [searchParams, activeQuery.marketplace]);

  if (loading) return <Spinner />;
  if (error)
    return (
      <div className="rounded-xl border border-[var(--color-error)]/30 bg-[var(--color-error-container)] p-4 text-sm text-[var(--color-error)]">
        {error}
      </div>
    );

  const rows = data?.items || [];
  if (!rows.length) return <EmptyState message={t("funnel.empty")} />;

  return (
    <div className="space-y-4">
      <div data-tour="summary" className="grid grid-cols-2 md:grid-cols-6 gap-3">
        <MetricCard label={t("funnel.views")} value={numberFmt(sum(rows, "views"))} subvalue={period} />
        <MetricCard label={t("funnel.addsToCart")} value={numberFmt(sum(rows, "adds_to_cart"))} subvalue={period} />
        <MetricCard label={t("funnel.orders")} value={numberFmt(sum(rows, "orders"))} subvalue={period} accent="success" />
        <MetricCard label={t("funnel.avgCrOrder")} value={percentFmt(ratio(rows, "orders", "views"))} subvalue={t("funnel.crHint")} />
        <MetricCard label={t("funnel.avgCrCart")} value={percentFmt(ratio(rows, "adds_to_cart", "views"))} subvalue={t("funnel.crHint")} />
        <MetricCard label={t("funnel.conversionRate")} value={percentFmt(ratio(rows, "orders", "adds_to_cart"))} subvalue={period} accent="success" />
      </div>

      <AreaChartCard
        title={`${t("funnel.ordersByDay")} ${period}`}
        data={groupSeries(rows, "day", "orders")}
        dataKey="value"
        name={t("funnel.orders")}
        color="var(--color-success)"
      />

      <section className="md3-card-elevated p-4">
        <h3 data-tour="daily" className="text-sm font-semibold text-[var(--color-on-surface)] mb-3">
          {t("funnel.funnelDaily")} {period}
        </h3>
        <DataTable
          rows={rows}
          columns={[
            { key: "day", label: t("common.date"), type: "date" },
            { key: "marketplace", label: t("common.marketplace") },
            { key: "account_id", label: t("common.account") },
            { key: "views", label: t("funnel.views"), type: "number" },
            { key: "adds_to_cart", label: t("funnel.addsToCart"), type: "number" },
            { key: "orders", label: t("funnel.orders"), type: "number" },
            { key: "cr_cart_to_order", label: t("funnel.conversionRate"), type: "percent" },
          ]}
        />
      </section>
    </div>
  );
}
