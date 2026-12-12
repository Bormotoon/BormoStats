import { useState, useEffect } from "react";
import { useSearchParams } from "react-router-dom";
import { useI18n } from "../utils/i18n.jsx";
import { request, requestAll, safeCall } from "../utils/api.js";
import { sum, ratio, groupSeries, commonParams, moneyFmt, numberFmt, percentFmt, isoDay, periodLabel, DEFAULT_DATE_FROM_OFFSET } from "../utils/formats.js";
import MetricCard from "../components/MetricCard.jsx";
import DataTable from "../components/DataTable.jsx";
import { AreaChartCard } from "../components/Chart.jsx";
import { Spinner } from "../components/StatusChip.jsx";

export default function Ads() {
  const { t } = useI18n();
  const [searchParams] = useSearchParams();
  const [data, setData] = useState(null);
  const [freshness, setFreshness] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const filters = {
    dateFrom: searchParams.get("dateFrom") || isoDay(DEFAULT_DATE_FROM_OFFSET),
    dateTo: searchParams.get("dateTo") || isoDay(0),
    marketplace: searchParams.get("marketplace") || "",
    accountId: searchParams.get("accountId") || "",
    limit: searchParams.get("limit") || "1000",
  };

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError("");
    const params = commonParams(filters);
    Promise.all([
      requestAll("/api/v1/ads/daily", { query: params }),
      safeCall(() => request("/api/v1/freshness")),
    ])
      .then(([res, freshRes]) => {
        if (!cancelled) {
          setData(res);
          setFreshness(freshRes.ok ? freshRes.data : null);
          setLoading(false);
        }
      })
      .catch((err) => { if (!cancelled) { setError(err.message); setLoading(false); } });
    return () => { cancelled = true; };
  }, [searchParams]);

  if (loading) return <Spinner />;
  if (error) return <div className="rounded-xl border border-[var(--color-error)]/30 bg-[var(--color-error-container)] p-4 text-sm text-[var(--color-error)]">{error}</div>;

  const rows = data?.items || [];
  const adsMart = freshness?.marts?.find((m) => m.table === "mrt_ads_daily");
  const lastAdsUpdate = adsMart?.updated_at ? String(adsMart.updated_at).slice(0, 16).replace("T", " ") : null;

  const mp = filters.marketplace;
  const noticeTitle =
    mp === "wb"
      ? "Справка по рекламе Wildberries (Продвижение)"
      : mp === "ozon"
        ? "Справка по рекламе Ozon Performance"
        : "Справка по отчётам продвижения маркетплейсов";
  const noticeBody =
    mp === "wb"
      ? "Расходы на продвижение Wildberries учитываются по данным кабинета продвижения (fullstats / upd) и отчёта реализации; денежные списания (cost_cash_rub) отражаются отдельно от бонусов."
      : mp === "ozon"
        ? "Расходы на продвижение Ozon учитываются по отчётам Ozon Performance; денежные списания (cost_cash_rub) отражаются в полном объёме отдельно от бонусов."
        : "Показатель «Буст продаж» на дашборде ЯМ (например, «2 071») отражает агрегированную метрику виджета без разделения на денежные списания и бонусы. В BormoStats денежные расходы (cost_cash_rub) и бонусы (cost_bonuses) учитываются раздельно по отчётам shows-boost и united-netting для ЯМ, а также по Ozon Performance и WB Продвижению; бонусы не вычитаются из денежной прибыли.";

  const boostNotice = (
    <div className="rounded-xl border border-slate-200 bg-slate-50 p-3 text-xs text-[var(--color-on-surface-variant)] space-y-1">
      <p className="font-semibold text-[var(--color-on-surface)]">{noticeTitle}</p>
      <p>{noticeBody}</p>
      <p>
        Покрытие рекламы: {rows.length > 0 ? `загружено (${rows.length} строк)` : "Нет данных за выбранный период"}{lastAdsUpdate ? ` · последнее обновление витрины: ${lastAdsUpdate}` : ""}.
      </p>
    </div>
  );

  if (!rows.length) {
    return (
      <div className="space-y-4">
        <div data-tour="summary" className="grid grid-cols-2 md:grid-cols-4 gap-3">
          <MetricCard label="Денежный расход на рекламу" value="Нет данных" subvalue="Отчёт за период не загружен" />
          <MetricCard label="Списано бонусов" value="Нет данных" subvalue="Бонусы учитываются отдельно от денег" />
          <MetricCard label={t("ads.revenue")} value="Нет данных" />
          <MetricCard label={t("ads.orders")} value="Нет данных" />
        </div>
        {boostNotice}
      </div>
    );
  }

  const totalCashCost = rows.reduce((acc, r) => {
    const cash = Number(r.cost_cash_rub || 0);
    const bonuses = Number(r.cost_bonuses || 0);
    return acc + (cash > 0 || bonuses > 0 ? cash : Number(r.cost || 0));
  }, 0);
  const totalBonusesSpent = sum(rows, "cost_bonuses");
  const totalBonusesAccrued = sum(rows, "bonus_accrued") + sum(rows, "bonus_compensated");

  return (
    <div className="space-y-4">
      {boostNotice}
      <div data-tour="summary" className="grid grid-cols-2 md:grid-cols-6 gap-3">
        <MetricCard label="Денежный расход" value={moneyFmt(totalCashCost)} subvalue="Реальные списания бюджета" accent="error" />
        <MetricCard label="Списано бонусов" value={numberFmt(totalBonusesSpent)} subvalue="Не уменьшают денежную прибыль" />
        <MetricCard label="Бонусы начислено/комп." value={numberFmt(totalBonusesAccrued)} />
        <MetricCard label={t("ads.revenue")} value={moneyFmt(sum(rows, "revenue"))} accent="success" />
        <MetricCard label={t("ads.clicks")} value={numberFmt(sum(rows, "clicks"))} />
        <MetricCard label={t("ads.avgAcos")} value={percentFmt(ratio(rows, "cost", "revenue"))} subvalue={t("ads.acosHint")} accent="warning" />
      </div>

      <div data-tour="trends" className="grid grid-cols-1 lg:grid-cols-4 gap-3">
        <div className="lg:col-span-2">
          <AreaChartCard title={t("ads.costByDay")} data={groupSeries(rows, "day", "cost")} dataKey="value" name={t("ads.cost")} color="var(--color-error)" currency />
        </div>
        <div className="lg:col-span-2">
          <AreaChartCard title={t("ads.revenueByDay")} data={groupSeries(rows, "day", "revenue")} dataKey="value" name={t("ads.revenue")} color="var(--color-success)" currency />
        </div>
      </div>

      <section className="md3-card-elevated p-4">
        <h3 data-tour="daily" className="text-sm font-semibold text-[var(--color-on-surface)] mb-3">{t("ads.adsDaily")}</h3>
        <DataTable rows={rows} exportName={`Реклама ${periodLabel(filters.dateFrom, filters.dateTo)}`} preferredColumns={["day", "marketplace", "campaign_id", "impressions", "clicks", "cost", "orders", "revenue", "acos", "romi"]} />
      </section>
    </div>
  );
}
