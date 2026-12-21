import { useState, useEffect, useMemo } from "react";
import { useSearchParams } from "react-router-dom";
import { Package, Warehouse } from "@phosphor-icons/react";
import { useI18n } from "../utils/i18n.jsx";
import { getCurrentPrincipal, request, requestAll, safeCall } from "../utils/api.js";
import { sum, numberFmt, ruDate, marketplaceName } from "../utils/formats.js";
import MetricCard from "../components/MetricCard.jsx";
import DataTable from "../components/DataTable.jsx";
import { BarChartCard } from "../components/Chart.jsx";
import { Spinner, EmptyState } from "../components/StatusChip.jsx";
import FulfillmentModelFilter, { FulfillmentModelBadge } from "../components/FulfillmentModelFilter.jsx";
import SupplyBatchesTab from "../components/finance/SupplyBatchesTab.jsx";
import {
  isAdminOrOwner,
  isManagerOrAbove,
  useFinanceStrings,
} from "../components/finance/financeUtils.js";

// a product with this many units or fewer on a marketplace is highlighted
export const LOW_STOCK_UNITS = 5;

export default function Stocks() {
  const { t } = useI18n();
  const suppliesStr = useFinanceStrings().supplies;
  const [searchParams] = useSearchParams();
  const fulfillmentModel = searchParams.get("fulfillmentModel") || "";
  const marketplace = searchParams.get("marketplace") || "";
  const accountId = searchParams.get("accountId") || "";

  const [principal, setPrincipal] = useState(null);
  const [activeTab, setActiveTab] = useState("stocks");

  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [draftNotice, setDraftNotice] = useState("");
  const [draftBusy, setDraftBusy] = useState(false);

  useEffect(() => {
    let cancelled = false;
    safeCall(getCurrentPrincipal).then((res) => {
      if (!cancelled && res.ok) setPrincipal(res.data);
    });
    return () => {
      cancelled = true;
    };
  }, []);

  const canViewBatches = useMemo(() => isManagerOrAbove(principal), [principal]);
  const canEditBatches = useMemo(() => isAdminOrOwner(principal), [principal]);

  useEffect(() => {
    if (!canViewBatches && activeTab === "batches") {
      setActiveTab("stocks");
    }
  }, [canViewBatches, activeTab]);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError("");
    const query = { marketplace, account_id: accountId };
    if (fulfillmentModel) query.fulfillment_model = fulfillmentModel;
    requestAll("/api/v1/stocks/current", { query })
      .then((res) => { if (!cancelled) { setData(res); setLoading(false); } })
      .catch((err) => { if (!cancelled) { setError(err.message); setLoading(false); } });
    return () => { cancelled = true; };
  }, [marketplace, accountId, fulfillmentModel]);

  const rows = data?.items || [];

  // units per product on its marketplace, over every warehouse
  const productTotals = useMemo(() => {
    const totals = new Map();
    for (const r of rows) {
      const key = `${r.marketplace}|${r.product_id}`;
      const cur = totals.get(key) || { marketplace: r.marketplace, offer_id: r.offer_id, title: r.title, units: 0 };
      cur.units += Number(r.stock_end || 0);
      totals.set(key, cur);
    }
    return totals;
  }, [rows]);

  const warehouses = useMemo(() => {
    const byWarehouse = new Map();
    for (const r of rows) {
      const key = `${r.marketplace}|${r.warehouse_id ?? r.warehouse_name ?? ""}|${r.fulfillment_model || ""}`;
      const cur = byWarehouse.get(key) || {
        marketplace: r.marketplace,
        warehouse_name: r.warehouse_name || String(r.warehouse_id ?? "—"),
        fulfillment_model: r.fulfillment_model || "",
        units: 0,
        products: new Set(),
      };
      cur.units += Number(r.stock_end || 0);
      if (Number(r.stock_end || 0) > 0) cur.products.add(r.product_id);
      byWarehouse.set(key, cur);
    }
    return [...byWarehouse.values()]
      .map((w) => ({ ...w, products: w.products.size }))
      .sort((a, b) => b.units - a.units);
  }, [rows]);

  const tabSwitcher = canViewBatches ? (
    <div
      data-tour="stocks-tabs"
      className="flex flex-wrap items-center gap-1.5"
      role="tablist"
      aria-label={t("nav.stocks")}
    >
      <button
        type="button"
        role="tab"
        aria-selected={activeTab === "stocks"}
        onClick={() => setActiveTab("stocks")}
        className={`inline-flex items-center gap-1.5 rounded-xl px-3.5 py-2 text-xs font-semibold transition-colors active:scale-[0.96] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] ${
          activeTab === "stocks"
            ? "bg-[var(--color-primary)] text-white"
            : "border border-[var(--color-outline-variant)] text-[var(--color-on-surface-variant)] hover:bg-[var(--color-surface-container)] hover:text-[var(--color-on-surface)]"
        }`}
      >
        <Warehouse size={15} weight={activeTab === "stocks" ? "fill" : "regular"} aria-hidden="true" />
        <span>{suppliesStr.tabStocks}</span>
      </button>
      <button
        type="button"
        role="tab"
        aria-selected={activeTab === "batches"}
        onClick={() => setActiveTab("batches")}
        className={`inline-flex items-center gap-1.5 rounded-xl px-3.5 py-2 text-xs font-semibold transition-colors active:scale-[0.96] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] ${
          activeTab === "batches"
            ? "bg-[var(--color-primary)] text-white"
            : "border border-[var(--color-outline-variant)] text-[var(--color-on-surface-variant)] hover:bg-[var(--color-surface-container)] hover:text-[var(--color-on-surface)]"
        }`}
      >
        <Package size={15} weight={activeTab === "batches" ? "fill" : "regular"} aria-hidden="true" />
        <span>{suppliesStr.tabBatches}</span>
      </button>
    </div>
  ) : null;

  if (canViewBatches && activeTab === "batches") {
    return (
      <div className="space-y-4">
        {tabSwitcher}
        <SupplyBatchesTab
          canEdit={canEditBatches}
          marketplace={marketplace}
          accountId={accountId}
        />
      </div>
    );
  }

  const filterBar = <FulfillmentModelFilter />;

  if (loading) return <div className="space-y-4">{tabSwitcher}{filterBar}<Spinner /></div>;
  if (error) return <div className="space-y-4">{tabSwitcher}{filterBar}<div className="rounded-xl border border-[var(--color-error)]/30 bg-[var(--color-error-container)] p-4 text-sm text-[var(--color-error)]">{error}</div></div>;
  if (!rows.length) return <div className="space-y-4">{tabSwitcher}{filterBar}<EmptyState message={t("stocks.empty")} /></div>;

  const isLow = (row) => (productTotals.get(`${row.marketplace}|${row.product_id}`)?.units ?? 0) <= LOW_STOCK_UNITS;
  const lowProducts = [...productTotals.values()].filter((p) => p.units <= LOW_STOCK_UNITS).length;
  const topStock = [...productTotals.values()]
    .sort((a, b) => b.units - a.units)
    .slice(0, 15)
    .map((p) => ({ label: p.offer_id || "—", value: p.units, title: p.title, marketplace: p.marketplace }));
  const asOf = rows[0]?.day;

  const handleCreateErpDraft = async (row) => {
    setDraftBusy(true);
    setDraftNotice("");
    try {
      await request("/api/v1/bridge/erp-drafts", {
        method: "POST",
        body: {
          draft_type: "purchaseorder",
          offer_id: row.offer_id,
          assortment_id: row.assortment_id || null,
          quantity: Number(row.reorder_qty || 1),
          price_rub: Number(row.cost_price_rub || 0),
        },
      });
      setDraftNotice(`Черновик заказа поставщику для ${row.offer_id} (${row.reorder_qty} шт.) создан в BormoSklad`);
    } catch (err) {
      setError(err.message || "Не удалось создать черновик в BormoSklad");
    } finally {
      setDraftBusy(false);
    }
  };

  return (
    <div className="space-y-4">
      {tabSwitcher}
      {filterBar}
      {draftNotice && (
        <div className="rounded-xl border border-emerald-500/30 bg-emerald-500/10 p-3 text-sm text-emerald-800">
          {draftNotice}
        </div>
      )}
      <div data-tour="summary" className="grid grid-cols-2 md:grid-cols-4 gap-3">
        <MetricCard
          label={t("stocks.totalStock")}
          value={`${numberFmt(sum(rows, "stock_end"))} шт`}
          subvalue={`${t("stocks.asOf")} ${ruDate(asOf)} · ${numberFmt(productTotals.size)} ${t("stocks.products")}`}
          className="col-span-2"
        />
        {["wb", "ozon", "ym"].map((mp) => {
          const mpRows = rows.filter((r) => r.marketplace === mp);
          if (!mpRows.length) return null;
          return <MetricCard key={mp} label={`${t("stocks.totalStock")} ${marketplaceName(mp)}`} value={`${numberFmt(sum(mpRows, "stock_end"))} шт`} subvalue={`${t("stocks.warehousesWithStock")}: ${new Set(mpRows.filter((r) => Number(r.stock_end) > 0).map((r) => r.warehouse_name)).size}`} />;
        })}
      </div>

      <BarChartCard
        title={t("stocks.topByStock")}
        subtitle={t("stocks.topByStockHint")}
        data={topStock}
        dataKey="value"
        name={t("stocks.units")}
        unit="шт"
        categorical
        labelText={(label, row) => `${label} · ${marketplaceName(row?.marketplace)}${row?.title ? ` — ${row.title}` : ""}`}
        color="var(--color-primary)"
      />

      <section className="md3-card-elevated p-4">
        <h3 data-tour="warehouse" className="text-sm font-semibold text-[var(--color-on-surface)] mb-3">{t("stocks.byWarehouse")}</h3>
        <DataTable
          rows={warehouses}
          minWidth={480}
          maxHeight="40vh"
          exportName="Остатки по складам"
          columns={[
            { key: "marketplace", label: t("columns.marketplace") },
            { key: "warehouse_name", label: t("columns.warehouse_name") },
            {
              key: "fulfillment_model",
              label: t("columns.fulfillment_model"),
              render: (row) => <FulfillmentModelBadge model={row.fulfillment_model} />,
            },
            { key: "units", label: t("columns.stock_end"), type: "number" },
            { key: "products", label: t("stocks.productsInStock"), type: "number" },
          ]}
        />
      </section>

      <section className="md3-card-elevated p-4">
        <div data-tour="stock" className="flex flex-wrap items-baseline justify-between gap-2 mb-3">
          <h3 className="text-sm font-semibold text-[var(--color-on-surface)]">{t("stocks.currentStocks")}</h3>
          <p className="text-xs text-[var(--color-on-surface-variant)] flex items-center gap-2">
            <span className="inline-block w-3 h-3 rounded-sm bg-[var(--color-error-container)] border border-[var(--color-error)]/40" aria-hidden="true" />
            {t("stocks.lowHighlight")} ({numberFmt(lowProducts)})
          </p>
        </div>
        <DataTable
          rows={rows}
          columns={[
            "day",
            "image_url",
            "offer_id",
            "title",
            "marketplace",
            "product_id",
            "warehouse_name",
            {
              key: "fulfillment_model",
              label: t("columns.fulfillment_model"),
              render: (row) => <FulfillmentModelBadge model={row.fulfillment_model} />,
            },
            "stock_end",
            "avg_daily_sales_14d",
            "days_until_stockout",
            "reorder_qty",
            "erp_available_qty",
            "erp_intransit_qty",
            {
              key: "erp_draft_action",
              label: "Заказ в ERP",
              exportable: false,
              render: (row) =>
                Number(row.reorder_qty || 0) > 0 && row.offer_id ? (
                  <button data-tour="draft"
                    type="button"
                    disabled={draftBusy}
                    onClick={() => handleCreateErpDraft(row)}
                    className="px-2.5 py-1 rounded-full text-xs font-medium bg-[var(--color-primary-container)] text-[var(--color-on-primary-container)] hover:opacity-80 disabled:opacity-50 whitespace-nowrap"
                  >
                    + Черновик в Sklad
                  </button>
                ) : (
                  "—"
                ),
            },
          ]}
          exportName={`Остатки ${ruDate(asOf)}`}
          rowClassName={(row) => (isLow(row) ? "bg-[var(--color-error-container)]/60" : "")}
        />
      </section>
    </div>
  );
}
