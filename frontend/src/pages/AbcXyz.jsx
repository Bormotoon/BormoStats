import { useCallback, useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { FileXls, Fire } from "@phosphor-icons/react";
import { downloadFile, request, safeCall } from "../utils/api.js";
import {
  marketplaceName,
  nullableMoneyFmt,
  nullableNumberFmt,
  numberFmt,
  percentFmt,
} from "../utils/formats.js";
import { Badge, EmptyState, Spinner } from "../components/StatusChip.jsx";
import DataTable from "../components/DataTable.jsx";
import BuyerCardLink from "../components/BuyerCardLink.jsx";

const ABC_LABELS = {
  A: { label: "A — Топ", color: "bg-green-100 text-green-800" },
  B: { label: "B — Средний", color: "bg-yellow-100 text-yellow-800" },
  C: { label: "C — Низкий", color: "bg-orange-100 text-orange-800" },
  D: { label: "Убыток (D)", color: "bg-red-100 text-red-800" },
  "—": { label: "—", color: "bg-slate-100 text-slate-600" },
};

const XYZ_LABELS = {
  X: { label: "X — Стабильный", color: "bg-green-100 text-green-800" },
  Y: { label: "Y — Средний", color: "bg-yellow-100 text-yellow-800" },
  Z: { label: "Z — Нестабильный", color: "bg-red-100 text-red-800" },
};

function ClassPill({ label, color }) {
  return (
    <span className={`inline-flex items-center px-2 py-0.5 rounded-full text-xs font-semibold ${color}`}>
      {label}
    </span>
  );
}

function formatPctPoints(val, digits = 1) {
  if (val === null || val === undefined || !Number.isFinite(Number(val))) return "—";
  return `${numberFmt(Number(val), digits)}%`;
}

export default function AbcXyz() {
  const [searchParams] = useSearchParams();
  const [data, setData] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [revFilter, setRevFilter] = useState("");
  const [marginFilter, setMarginFilter] = useState("");
  const [marginEatersOnly, setMarginEatersOnly] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [exportError, setExportError] = useState("");

  const mp = searchParams.get("marketplace") || "all";
  const aid = searchParams.get("accountId") || "";

  const apiQuery = useMemo(() => {
    const q = { marketplace: mp };
    if (aid) q.account_id = aid;
    if (revFilter) q.abc_revenue_class = revFilter;
    if (marginFilter) q.abc_margin_class = marginFilter;
    if (marginEatersOnly) q.margin_eaters_only = "true";
    return q;
  }, [mp, aid, revFilter, marginFilter, marginEatersOnly]);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError("");
    safeCall(() => request("/api/v1/abc-xyz", { query: apiQuery, admin: true })).then((res) => {
      if (cancelled) return;
      if (res.ok) {
        setData(Array.isArray(res.data) ? res.data : []);
      } else {
        setData([]);
        setError(res.error || "Ошибка загрузки ABC/XYZ");
      }
      setLoading(false);
    });
    return () => {
      cancelled = true;
    };
  }, [apiQuery]);

  const handleExportXlsx = useCallback(async () => {
    setExporting(true);
    setExportError("");
    try {
      const qs = new URLSearchParams();
      Object.entries(apiQuery).forEach(([k, v]) => {
        if (v !== "" && v !== null && v !== undefined) qs.set(k, String(v));
      });
      await downloadFile(
        `/api/v1/abc-xyz/export.xlsx?${qs.toString()}`,
        `abc_xyz_${mp || "all"}.xlsx`,
      );
    } catch (err) {
      setExportError(err.message || "Ошибка экспорта XLSX");
    } finally {
      setExporting(false);
    }
  }, [apiQuery, mp]);

  const summary = useMemo(() => {
    const revCounts = { A: 0, B: 0, C: 0 };
    const marginCounts = { A: 0, B: 0, C: 0, D: 0 };
    const xyzCounts = { X: 0, Y: 0, Z: 0 };
    let eaters = 0;
    let totalStockCost = 0;
    let hasStockCost = false;

    for (const row of data) {
      const rc = row.abc_revenue_class || row.abc_class;
      if (rc in revCounts) revCounts[rc] += 1;
      const mc = row.abc_margin_class;
      if (mc in marginCounts) marginCounts[mc] += 1;
      if (row.xyz_class in xyzCounts) xyzCounts[row.xyz_class] += 1;
      if (row.is_margin_eater) eaters += 1;
      if (row.stock_cost_rub !== null && row.stock_cost_rub !== undefined) {
        totalStockCost += Number(row.stock_cost_rub);
        hasStockCost = true;
      }
    }
    return {
      revCounts,
      marginCounts,
      xyzCounts,
      eaters,
      totalStockCost: hasStockCost ? totalStockCost : null,
    };
  }, [data]);

  return (
    <div className="space-y-4">
      {/* Filter & Export Bar */}
      <section className="md3-card-elevated p-4 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div data-tour="filters" className="flex flex-wrap items-center gap-2 text-xs">
            <Badge variant="default">
              {mp === "all" ? "Все площадки" : marketplaceName(mp)}
              {aid ? ` · ${aid}` : ""}
            </Badge>

            <label className="inline-flex items-center gap-1.5">
              <span className="font-semibold text-[var(--color-on-surface-variant)]">ABC Выручка:</span>
              <select
                aria-label="Фильтр ABC Выручка"
                value={revFilter}
                onChange={(e) => setRevFilter(e.target.value)}
                className="rounded-lg border border-[var(--color-outline-variant)] bg-[var(--color-surface)] px-2.5 py-1.5 text-xs"
              >
                <option value="">Все</option>
                <option value="A">A</option>
                <option value="B">B</option>
                <option value="C">C</option>
              </select>
            </label>

            <label className="inline-flex items-center gap-1.5">
              <span className="font-semibold text-[var(--color-on-surface-variant)]">ABC Маржа:</span>
              <select
                aria-label="Фильтр ABC Маржа"
                value={marginFilter}
                onChange={(e) => setMarginFilter(e.target.value)}
                className="rounded-lg border border-[var(--color-outline-variant)] bg-[var(--color-surface)] px-2.5 py-1.5 text-xs"
              >
                <option value="">Все</option>
                <option value="A">A</option>
                <option value="B">B</option>
                <option value="C">C</option>
                <option value="D">Убыток (D)</option>
              </select>
            </label>

            <button
              type="button"
              onClick={() => setMarginEatersOnly((v) => !v)}
              aria-pressed={marginEatersOnly}
              className={`inline-flex items-center gap-1.5 rounded-full px-3 py-1.5 text-xs font-semibold border transition-colors active:scale-[0.96] ${
                marginEatersOnly
                  ? "bg-[var(--color-error)] border-[var(--color-error)] text-white"
                  : "border-[var(--color-outline-variant)] text-[var(--color-on-surface)] hover:bg-[var(--color-surface-container)]"
              }`}
            >
              <Fire size={14} aria-hidden="true" />
              <span>Пожиратели маржи</span>
              {summary.eaters > 0 && !marginEatersOnly && (
                <span className="font-mono">({summary.eaters})</span>
              )}
            </button>
          </div>

          <button
            type="button"
            data-tour="excel"
            disabled={exporting}
            onClick={handleExportXlsx}
            className="inline-flex items-center gap-1.5 rounded-xl border border-[var(--color-outline-variant)] px-3 py-1.5 text-xs font-semibold text-[var(--color-on-surface)] hover:bg-[var(--color-surface-container)] disabled:opacity-50 active:scale-[0.96] transition-transform"
          >
            <FileXls size={15} aria-hidden="true" />
            <span>{exporting ? "Формирование…" : "Экспорт XLSX"}</span>
          </button>
        </div>

        {exportError && (
          <div role="alert" className="rounded-lg border border-[var(--color-error)]/30 bg-[var(--color-error-container)] px-3 py-2 text-xs text-[var(--color-error)]">
            {exportError}
          </div>
        )}
      </section>

      {loading ? (
        <Spinner />
      ) : error ? (
        <div role="alert" className="rounded-xl border border-[var(--color-error)]/30 bg-[var(--color-error-container)] p-4 text-sm text-[var(--color-error)]">
          {error}
        </div>
      ) : data.length === 0 ? (
        <EmptyState message="Нет данных двойного ABC/XYZ анализа за выбранный срез" />
      ) : (
        <>
          <div data-tour="classes" className="grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-8 gap-3 tabular-nums">
            {Object.entries({ A: "Выручка A", B: "Выручка B", C: "Выручка C" }).map(([k, v]) => (
              <div key={`rev-${k}`} className="md3-card-elevated p-3 text-center">
                <ClassPill label={v} color={ABC_LABELS[k].color} />
                <p className="text-xs text-[var(--color-on-surface-variant)] mt-1">{summary.revCounts[k]} SKU</p>
              </div>
            ))}
            {Object.entries({ A: "Маржа A", B: "Маржа B", C: "Маржа C", D: "Убыток (D)" }).map(([k, v]) => (
              <div key={`mrg-${k}`} className="md3-card-elevated p-3 text-center">
                <ClassPill label={v} color={ABC_LABELS[k].color} />
                <p className="text-xs text-[var(--color-on-surface-variant)] mt-1">{summary.marginCounts[k]} SKU</p>
              </div>
            ))}
            <div className="md3-card-elevated p-3 text-center">
              <div className="text-[11px] font-semibold text-[var(--color-on-surface-variant)]">Стоимость остатка</div>
              <p className="text-sm font-bold text-[var(--color-on-surface)] mt-1">
                {nullableMoneyFmt(summary.totalStockCost)}
              </p>
            </div>
          </div>

          <DataTable
            rows={data}
            exportName="Double-ABC-XYZ"
            stateKey="abc-xyz-v2"
            rowKey={(row) => `${row.marketplace}:${row.account_id}:${row.product_id}`}
            minWidth={1450}
            columns={[
              { key: "image_url", type: "image" },
              {
                key: "offer_id",
                label: "Артикул продавца",
                type: "text",
                width: 24,
                render: (row) => (
                  <div className="min-w-0">
                    <BuyerCardLink marketplace={row.marketplace} productId={row.product_id}>
                      {row.offer_id || row.product_id}
                    </BuyerCardLink>
                    {row.title && (
                      <div className="text-xs text-[var(--color-on-surface-variant)] truncate max-w-[220px]">
                        {row.title}
                      </div>
                    )}
                  </div>
                ),
              },
              {
                key: "product_id",
                label: "Артикул площадки",
                type: "text",
                render: (row) => <span className="font-mono text-xs">{row.product_id}</span>,
              },
              {
                key: "marketplace",
                label: "Площадка",
                type: "text",
                value: (row) => marketplaceName(row.marketplace),
              },
              {
                key: "revenue_60d",
                label: "Выручка 60д",
                type: "money",
                render: (row) => <span className="font-mono">{nullableMoneyFmt(row.revenue_60d)}</span>,
              },
              {
                key: "margin_60d",
                label: "Маржа 60д",
                type: "money",
                render: (row) => (
                  <span
                    className={`font-mono ${
                      row.margin_60d !== null && Number(row.margin_60d) < 0 ? "text-[var(--color-error)] font-semibold" : ""
                    }`}
                  >
                    {nullableMoneyFmt(row.margin_60d)}
                  </span>
                ),
              },
              {
                key: "abc_revenue_class",
                label: "ABC Выр.",
                type: "text",
                align: "center",
                value: (row) => row.abc_revenue_class || row.abc_class,
                render: (row) => {
                  const rc = row.abc_revenue_class || row.abc_class || "—";
                  return <ClassPill label={rc} color={(ABC_LABELS[rc] || ABC_LABELS["—"]).color} />;
                },
              },
              {
                key: "abc_margin_class",
                label: "ABC Маржа",
                type: "text",
                align: "center",
                value: (row) => (row.abc_margin_class === "D" ? "Убыток (D)" : row.abc_margin_class || "—"),
                render: (row) => {
                  const mc = row.abc_margin_class || "—";
                  const label = mc === "D" ? "Убыток (D)" : mc;
                  return <ClassPill label={label} color={(ABC_LABELS[mc] || ABC_LABELS["—"]).color} />;
                },
              },
              {
                key: "abc_combined",
                label: "ABC (В×М)",
                type: "text",
                align: "center",
                render: (row) => (
                  <div className="inline-flex items-center gap-1">
                    <span className="font-mono font-bold text-xs">{row.abc_combined || `${row.abc_class}—`}</span>
                    {row.is_margin_eater && (
                      <Badge variant="error">Пожиратель маржи</Badge>
                    )}
                  </div>
                ),
              },
              {
                key: "xyz_class",
                label: "XYZ",
                type: "text",
                align: "center",
                render: (row) => (
                  <ClassPill label={row.xyz_class} color={(XYZ_LABELS[row.xyz_class] || ABC_LABELS["—"]).color} />
                ),
              },
              {
                key: "roi_pct",
                label: "ROI %",
                type: "number",
                render: (row) => <span className="font-mono">{formatPctPoints(row.roi_pct, 1)}</span>,
              },
              {
                key: "gmroi",
                label: "GMROI",
                type: "number",
                render: (row) => <span className="font-mono">{nullableNumberFmt(row.gmroi, 2)}</span>,
              },
              {
                key: "gmroi_annualized",
                label: "GMROI год.",
                type: "number",
                render: (row) => <span className="font-mono">{nullableNumberFmt(row.gmroi_annualized, 2)}</span>,
              },
              {
                key: "stock_qty",
                label: "Остаток, шт",
                type: "number",
                render: (row) => <span className="font-mono">{nullableNumberFmt(row.stock_qty, 0)}</span>,
              },
              {
                key: "stock_cost_rub",
                label: "Стоимость остатка",
                type: "money",
                render: (row) => <span className="font-mono">{nullableMoneyFmt(row.stock_cost_rub)}</span>,
              },
              {
                key: "turnover_days",
                label: "Оборачиваемость (дн)",
                type: "number",
                render: (row) => <span className="font-mono">{nullableNumberFmt(row.turnover_days, 1)}</span>,
              },
              {
                key: "share_pct",
                label: "Доля выр.",
                type: "percent",
                render: (row) => <span className="font-mono">{percentFmt(row.share_pct)}</span>,
              },
              {
                key: "data_status_reason",
                label: "Статус",
                type: "text",
                value: (row) => (row.is_estimated ? `Оценка: ${row.data_status_reason || ""}` : "Подтверждено"),
                render: (row) => (
                  <span title={row.data_status_reason || undefined}>
                    <Badge variant={row.is_estimated ? "warning" : "success"}>
                      {row.is_estimated ? "Оценка" : "Подтверждено"}
                    </Badge>
                  </span>
                ),
              },
            ]}
          />
        </>
      )}
    </div>
  );
}
